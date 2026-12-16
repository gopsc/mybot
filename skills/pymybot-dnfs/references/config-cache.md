# dnfs 配置、映射与缓存

Source: `dnfs.toml` 解析与缓存/物化逻辑以 `pymybot/source.py`（`load_dnfs_config`、`DnfsSource`、`Layout`）和 `pymybot/qsont_notes.py` 为准；标注示例见 [`docs/dnfs.toml.example`](../../../docs/dnfs.toml.example)，操作员文档见 [`docs/cli.md`](../../../docs/cli.md#dnfs-content-source)。本文件供 agent 查阅，不替代权威实现。

## 1. `dnfs.toml` 结构

配置**由操作者维护**，远端树节点不能修改它决定加载哪些驱动/脚本。

### `[server]`（整段可省略）

| 键 | 默认值 | 含义 |
| --- | --- | --- |
| `base_url` | `https://qsont.me` | dnfs 站点根地址 |
| `target_url` | `http://127.0.0.1:8006` | 写请求的 `Target-Url` 中继；只读加载忽略它 |
| `username` | 无 | 配置后，访问私有节点或回写需要登录 |
| `cache_dir` | `$MYBOT_HOME/cache/dnfs` | 缓存根目录；每个机器人落在 `<cache_dir>/<domain>/<robot>/` |

**不要把密码写进 `dnfs.toml`**：只从环境变量 `MYBOT_DNFS_PASSWORD` 读取（`config.toml` 也一样）。

### `[robots.<name>]`

| 键 | 必填 | 含义 |
| --- | --- | --- |
| `root` | 是 | 机器人子树根：整数 pid 或 pid 0 下的节点标题（如 `"mybot"`） |
| `structure` | 是 | 相对 `root` 的 `/` 分隔节点路径，如 `"A2/spider1.sql"` |
| `modules` | 否 | 驱动组列表；每个子节点标题按模块相对路径落盘（标题可含 `/`，如 `lib/hal/i2c.lua`） |
| `scripts` | 否 | 脚本组列表；元素为字符串（等价 `group == subdir`）或 `{ group = "...", subdir = "..." }`；组内子节点标题必须是单段文件名 |
| `prompts` | 否 | 提示词节点：单个路径或路径列表（按列表顺序组合）；路径相对该机器人 `root`，找不到再回退 pid 0 |
| `world` | 否 | world spec 节点路径；相对模型/贴图按该节点所在 dnfs 目录解析 |
| `bindings` | 否 | 事件绑定 TOML 节点路径；脚本路径相对 `scripts` 目录校验 |

注意：

- `modules` 中组节点的子标题是**模块相对路径**（允许 `/`）；`scripts` 中组节点的子标题是**单段脚本名**（不允许 `/`）。两者都拒绝 `..`、绝对路径、盘符、反斜杠和 Windows 非法字符。
- `scripts` 的子目录会写到 `<scripts>/<subdir>/<title>`；多个条目可以共用库目录或叠加存在。
- 同一个 `[robots.<name>]` 名是 CLI `--source dnfs --robot <name>`（或 `--dnfs-robot`）选择的名字，不是 SQL 文件名。

## 2. 配置查找顺序

`load_dnfs_config(path=None)` / `discover_config_path()`：

1. 显式 `--dnfs-config PATH` 或环境变量 `MYBOT_DNFS_CONFIG`（空字符串视为未设置）；
2. 可执行文件/脚本旁的 `dnfs.toml`（PyInstaller：exe 目录与 `sys._MEIPASS`；源码 checkout：仓库根）；
3. `$MYBOT_HOME/dnfs.toml`（无 `MYBOT_HOME` 时由 `pymybot/paths.py` 决定运行根，如 `.mybot` 或 `~/.mybot`）；
4. 都不存在时返回运行时路径，用于错误提示。

`pymybot dnfs init` 写默认路径时用 `default_config_path()`：`MYBOT_DNFS_CONFIG` 或 `$MYBOT_HOME/dnfs.toml`，**不会**覆盖可执行文件旁已有的清单（除非显式 `--path`/`--force`）。文件支持 UTF-8 BOM。

## 3. 远端树形状

```text
<robot root>                  # pid 1044 或 pid 0 下的 "mybot" 标题
├── A2/spider1.sql            # structure（节点路径可按层级嵌套）
├── multi_world.toml          # world（其中的相对模型/贴图节点在其同一父目录下）
│   ├── models/...            # 模型/子 world spec
│   └── textures/...          # 贴图（_sp="file" 或文本节点）
├── basic/                    # modules 组；子节点标题即模块相对路径
│   ├── Servo.lua
│   └── lib/hal/i2c.lua
├── spider/                   # scripts 组；子节点标题即文件名
│   └── jump.mt
├── controls.toml             # bindings（可选）
└── H1/prompts/               # prompts（可选）；编号子节点组成层
    ├── 000_core.md
    └── 010_identity.md
```

## 4. 缓存与准备流程

缓存位置：`$MYBOT_HOME/cache/dnfs/<sanitized-domain>/<sanitized-robot>/`（或 `[server].cache_dir` 下）。典型内容：

```text
.fingerprint
robots/<structure basename>
modules/<relative paths>
scripts/<subdir?>/<title>
world.toml + 相对模型/贴图文件
instances/<instance-id>/<structure> + modules/ + INCLUDE 的 .mt
bindings.toml
```

`DnfsSource.prepare(robot)` 顺序：

1. 名字不在 `config.robots` → `SourceError("robot ... is not in dnfs config; known: ...")`。
2. `cached_only=True` 且 `refresh=False`：缓存存在 `.fingerprint` 且 `_layout` 完整校验通过 → 直接返回，**不联网**；否则继续正常拉取。
3. 需要登录且有 `username`：从 `MYBOT_DNFS_PASSWORD` 取密码，调用 `client.login(...)`；缓存本次会话的登录状态。
4. 解析 root id（标题在 pid 0 下查找），计算指纹：
   - 遍历 `client.walk(root_id)` 所有节点的 `(id, updated_at)`，排序后拼成 `id:updated\n` 做 SHA-256；
   - 若配置 `world`，再混入 `\nworld:<path>`；若配置 `bindings`，再混入 `\nbindings:<path>`，各自再做 SHA-256。
5. `refresh=False` 且 `.fingerprint` 等于当前指纹且 `_layout` 完整 → 复用缓存，不拉取任何节点内容。
6. 否则下载到唯一临时目录 `<cache>.<pid>.<随机hex>.tmp`（并发 prepare 安全）；超过 1 天的残留 `*.tmp` 会被清理；下载完写入 `.fingerprint` 再原子安装到缓存目录。
7. 安装时若已有同指纹且布局完整的快照，采用已存在的赢家；替换因 Windows delete-pending/ENOTEMPTY 失败会退避重试。
8. 网络/API 错误（`QsontNotesError`）但本地有 `.fingerprint`：发 `RuntimeWarning("dnfs unreachable (...); using cached copy at ...")` 并回退到缓存；无缓存则抛 `SourceError("dnfs download failed and no cache exists: ...")`。

**不完整缓存会被自动修复**：即使指纹一致，`_layout` 校验失败也会重新下载。校验点包括：

- 结构文件存在；
- 配置了 `modules` 且结构 SQL 声明了有数据行的驱动表（`Daemon` 除外）时，`modules/` 必须存在且非空；
- 配置了 `world` 时 `world.toml` 存在且可解析（实例结构路径以 `cache/instances/<id>/` 解析）；
- 每个带 `structure` 的实例：结构文件、SQL `INCLUDE` 的 `.mt` 文件、`instances/<id>/modules` 中声明驱动齐全；
- 配置了 `bindings` 时存在且能相对 `scripts/` 通过 `load_bindings` 校验。

## 5. 选择性驱动预取

不是整组下载，而是按结构需要取：

1. `_module_index`：列出 `modules` 各组的子节点，标题 → 节点索引（只读元数据，不取内容）。
2. `_needed_module_titles`：用 `load_structure(topology_only=True)` 解析结构 SQL，对每个有数据行（`rows > 1`）且不在 `Alias`/`Vars`/`Action` 的表：
   - 匹配 `<表名>.py` 或 `<表名>.lua`（同根 Python 优先）；
   - 有 `Daemon` 表 → 返回 `None`（整组回退，安全）；
   - 某个表名在索引里找不到驱动 → 返回 `None`（整组回退，安全）；
   - 解析失败 → 返回 `None`（整组回退，安全）。
3. 始终附带：标题以 `lib/` 开头、`bitcompat.lua`、`dummy.lua` 的所有节点，以及所有 `.py` 驱动。
4. `_fetch_closure`：对每个 `.lua` 静态扫描 `require(...)`，转成模块标题（`a.b` → `a/b.lua`；已带 `.lua` 保留），排除运行时内置模块 `mpath/ffi/bit/bit32/jit/string/table/math/os/io/coroutine/utf8/package/debug/python`。缺失依赖立即报 `SourceError("driver '...' required by '...' is not available")`。
5. 整组回退时，如果配置了 `modules` 但索引为空而结构声明了驱动 → `SourceError("configured modules groups provide no drivers for this structure")`。

## 6. world 与场景实例物化

- world 节点下载为 `world.toml`；`parse_world_spec` 用 `model_resolver` / `texture_resolver` 按 world 节点父目录解析相对路径，节点路径加相对路径后从 root 解析。
- 贴图：最多 64 张、合计最多 16 MiB，逐张 `validate_texture`；同名模型/贴图路径按小写比较不得冲突，且不能一个路径是另一个的前缀。
- 每个 world 实例若声明 `structure`（节点路径相对机器人 root），下载到 `instances/<id>/<name>`；同时下载该结构 `INCLUDE` 引用的同目录脚本/文件夹，并用操作者的 `modules` 组把所需驱动（同样选择性+闭包，支持 `Daemon`/未知驱动整组回退）写入 `instances/<id>/modules/`。
- 所有校验失败都在安装缓存之前发生，坏 world/bindings 不会进入缓存。

## 7. 编写映射的操作流程

```sh
pymybot dnfs init                         # 生成 ~/.mybot/dnfs.toml 模板
pymybot dnfs groups --pid 0               # 只读查看顶层节点，找机器人根
pymybot dnfs groups --pid <root-pid>      # 查看结构/驱动组/脚本组/提示词节点
pymybot dnfs list [--dnfs-config FILE]    # 校验清单并列出 robots
pymybot check --source dnfs --robot <name>   # 静态检查（会触发一次准备/缓存）
```
