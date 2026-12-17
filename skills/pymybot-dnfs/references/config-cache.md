# dnfs 配置、映射与缓存

Source: `dnfs.toml` 解析与缓存校验以 `pymybot/source.py`（`load_dnfs_config`、`DnfsSource`、`Layout`）为准；所有网络拉取/推送实现位于技能脚本 `skills/pymybot-dnfs/scripts/`（`_dnfs_client.py`、`_dnfs_remote.py`、`_dnfs_prompt_cache.py`）。标注示例见 [`docs/dnfs.toml.example`](../../../docs/dnfs.toml.example)，操作员文档见 [`docs/cli.md`](../../../docs/cli.md#dnfs-content-source)。

## 1. `dnfs.toml` 结构

配置**由操作者维护**，远端树节点不能修改它决定加载哪些驱动/脚本。程序本身只读取该清单来定位本地缓存；`[server].base_url` 用于推导缓存域名目录，`target_url`/`username` 主要供技能脚本联网使用。

### `[server]`（整段可省略）

| 键 | 默认值 | 含义 |
| --- | --- | --- |
| `base_url` | `https://qsont.me` | dnfs 站点根地址；也参与缓存路径 `<cache_root>/<domain>/...` 推导 |
| `target_url` | `http://127.0.0.1:8006` | 技能脚本写请求的 `Target-Url` 中继；程序只读不使用 |
| `username` | 无 | 技能脚本读私有节点或写入时登录使用 |
| `cache_dir` | `$MYBOT_HOME/cache/dnfs` | 缓存根目录；每个机器人落在 `<cache_dir>/<domain>/<robot>/` |

**不要把密码写进 `dnfs.toml`**：技能脚本只从环境变量 `MYBOT_DNFS_PASSWORD` 读取。

### `[robots.<name>]`

| 键 | 必填 | 含义 |
| --- | --- | --- |
| `root` | 是 | 机器人子树根：整数 pid 或 pid 0 下的节点标题（如 `"mybot"`） |
| `structure` | 是 | 相对 `root` 的 `/` 分隔节点路径，如 `"A2/spider1.sql"`；缓存里按文件名落在 `robots/` |
| `modules` | 否 | 驱动组列表；每个子节点标题按模块相对路径缓存（标题可含 `/`，如 `lib/hal/i2c.lua`） |
| `scripts` | 否 | 脚本组列表；元素为字符串（等价 `group == subdir`）或 `{ group = "...", subdir = "..." }`；组内子节点标题必须是单段文件名 |
| `prompts` | 否 | 提示词节点：单个路径或路径列表（按列表顺序组合）；路径相对该机器人 `root`，找不到再回退 pid 0 |
| `world` | 否 | world spec 节点路径；相对模型/贴图按该节点所在 dnfs 目录解析 |
| `bindings` | 否 | 事件绑定 TOML 节点路径；脚本路径相对 `scripts` 目录校验 |

注意：

- `modules` 中组节点的子标题是**模块相对路径**（允许 `/`）；`scripts` 中组节点的子标题是**单段脚本名**（不允许 `/`）。两者都拒绝 `..`、绝对路径、盘符、反斜杠和 Windows 非法字符。
- `scripts` 的子目录写到 `<scripts>/<subdir>/<title>`；多个条目可以共用库目录或叠加存在。
- 同一个 `[robots.<name>]` 名是 CLI `--source dnfs --robot <name>`（或 `--dnfs-robot`）选择的名字，不是 SQL 文件名。

## 2. 配置查找顺序

`load_dnfs_config(path=None)` / `discover_config_path()`：

1. 显式 `--dnfs-config PATH` 或环境变量 `MYBOT_DNFS_CONFIG`（空字符串视为未设置）；
2. 可执行文件/脚本/checkout 所在目录的 `.mybot/dnfs.toml`（可移植运行根；PyInstaller 为 exe 目录，源码运行为仓库根及调用脚本目录）；
3. 可执行文件/脚本/checkout 旁的裸 `dnfs.toml`（兼容旧的可移植布局；PyInstaller 还检查 `sys._MEIPASS`）；
4. `$MYBOT_HOME/dnfs.toml`（无 `MYBOT_HOME` 时由 `pymybot/paths.py` 决定运行根，如 `.mybot` 或 `~/.mybot`）；
5. 都不存在时返回运行时路径，用于错误提示。

配置文件中显式写下的 `dnfs_config` 若指向已不存在的旧位置（例如可移植 `.mybot` 迁移后残留的绝对路径），会回退到上述自动发现；相对路径按配置文件所在运行根解析。

脚本/客户端支持 UTF-8 BOM。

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

## 4. 缓存布局（程序只读）

缓存位置：`$MYBOT_HOME/cache/dnfs/<sanitized-domain>/<robot>/`（或 `[server].cache_dir` 下；域名取 `base_url` 主机部分并把非法字符替换为 `_`）。机器人缓存内容：

```text
.fingerprint
robots/<structure basename>
modules/<relative paths>
scripts/<subdir?>/<title>
world.toml + 相对模型/贴图文件
instances/<instance-id>/<structure> + modules/ + INCLUDE 的 .mt
bindings.toml
```

提示词缓存另存为：

```text
<cache_root>/<sanitized-domain>/prompts/<sha256>.json
```

文件名由 `prompt_cache_path(config, node_spec, root)` 生成：对规范化后的 `{"root": root, "nodes": [spec, ...]}` 做 SHA-256；格式为 `{"version": 1, "nodes": [...], "root": ..., "node_ids": [...], "layers": [{slot, number, file, node_id, pid, sp_type, content}, ...]}`。

### 程序侧：`DnfsSource` 只读缓存

`pymybot/source.py` 的 `DnfsSource(config)` **没有 HTTP/下载/刷新代码**，只做：

1. 在 `config.robots` 查找机器人名；不存在 → `SourceError("robot ... is not in dnfs config; known: ...")`。
2. 计算缓存目录；没有 `.fingerprint` → `SourceError("dnfs cache for robot ... is missing ...; run the pymybot-dnfs skill script scripts/dnfs_prepare.py --robot ...")`。
3. `_layout` 校验缓存完整性与安全性：
   - 结构文件 `robots/<basename>` 存在；
   - 配置了 `modules` 且结构 SQL 声明了有数据行的驱动表（`Daemon` 除外）时，`modules/` 必须存在且非空；
   - 配置了 `world` 时 `world.toml` 存在且可解析（实例结构路径以 `cache/instances/<id>/` 解析）；
   - 每个带 `structure` 的实例：结构文件、SQL `INCLUDE` 的 `.mt` 文件、`instances/<id>/modules` 中声明驱动齐全；
   - 配置了 `bindings` 时存在且能相对 `scripts/` 通过 `load_bindings` 校验。
   校验失败 → `SourceError("dnfs cache ... is incomplete ...")`，提示用技能脚本刷新。
4. `has_complete_cache(robot)` 仅检查磁盘缓存是否完整（不联网）。

### 技能侧：`scripts/dnfs_prepare.py` 拉取缓存

网络拉取实现在技能 `scripts/_dnfs_remote.py`（`RemoteDnfsSource`），`scripts/dnfs_prepare.py` 是入口：

1. 缓存已有 `.fingerprint` 且 `--cached-only` 且非 `--refresh` → 直接返回缓存，不联网。
2. 需要登录且有 `username` → 从 `MYBOT_DNFS_PASSWORD` 取密码登录。
3. 解析 root id（标题在 pid 0 下查找），计算指纹：遍历 `client.walk(root_id)` 所有节点的 `(id, updated_at)`，排序后拼成 `id:updated\n` 做 SHA-256；若配置 `world`/`bindings` 再分别混入 `\nworld:<path>`/`\nbindings:<path>` 并再做 SHA-256。
4. `--refresh` 为假且 `.fingerprint` 等于当前指纹且 `_layout` 完整 → 复用缓存，不拉取内容。
5. 否则下载到唯一临时目录 `<cache>.<pid>.<随机hex>.tmp`（并发安全；超过 1 天的残留会被清理）；下载完写入 `.fingerprint` 再原子安装到缓存目录。安装时若已有同指纹且布局完整的快照，采用已存在的赢家；替换因 Windows delete-pending/ENOTEMPTY 失败会退避重试。
6. 网络/API 错误（`QsontNotesError`）但本地有 `.fingerprint`：发 `RuntimeWarning("dnfs unreachable (...); using cached copy at ...")` 并回退到缓存；无缓存则抛 `SourceError("dnfs download failed and no cache exists: ...")`。
7. 若机器人配置了 `prompts`：非 `--cached-only` 时用同一个客户端拉取提示词层并写入提示词缓存文件（见上）；刷新失败时若旧提示词缓存存在则给 warning 并沿用，否则报 `SourceError("dnfs prompt cache download failed and no cache exists: ...")`。`--cached-only` 不联网，缓存缺失只加 warning。

## 5. 选择性驱动预取（技能拉取时）

不是整组下载，而是按结构需要取：

1. `_module_index`：列出 `modules` 各组的子节点，标题 → 节点索引（只读元数据，不取内容）。
2. `_needed_module_titles`：用 `load_structure(topology_only=True)` 解析结构 SQL，对每个有数据行（`rows > 1`）且不在 `Alias`/`Vars`/`Action` 的表：
   - 匹配 `<表名>.py` 或 `<表名>.lua`；
   - 有 `Daemon` 表 / 某表名在索引里找不到驱动 / 解析失败 → 返回 `None`（整组回退，安全）。
3. 始终附带：标题以 `lib/` 开头、`bitcompat.lua`、`dummy.lua` 的所有节点，以及所有 `.py` 驱动。
4. `_fetch_closure`：对每个 `.lua` 静态扫描 `require(...)`，转成模块标题（`a.b` → `a/b.lua`；已带 `.lua` 保留），排除运行时内置模块 `mpath/ffi/bit/bit32/jit/string/table/math/os/io/coroutine/utf8/package/debug/python`。缺失依赖立即报 `SourceError("driver '...' required by '...' is not available")`。
5. 整组回退时，如果配置了 `modules` 但索引为空而结构声明了驱动 → `SourceError("configured modules groups provide no drivers for this structure")`。

## 6. world 与场景实例物化（技能拉取时）

- world 节点下载为 `world.toml`；`parse_world_spec` 用 `model_resolver` / `texture_resolver` 按 world 节点父目录解析相对路径，节点路径加相对路径后从 root 解析。
- 贴图：最多 64 张、合计最多 16 MiB，逐张 `validate_texture`；同名模型/贴图路径按小写比较不得冲突，且不能一个路径是另一个的前缀。
- 每个 world 实例若声明 `structure`（节点路径相对机器人 root），下载到 `instances/<id>/<name>`；同时下载该结构 `INCLUDE` 引用的同目录脚本/文件夹，并用操作者的 `modules` 组把所需驱动（同样选择性+闭包，支持 `Daemon`/未知驱动整组回退）写入 `instances/<id>/modules/`。
- 所有校验失败都在安装缓存之前发生，坏 world/bindings 不会进入缓存。

## 7. 编写映射与刷新的操作流程

```sh
python skills/pymybot-dnfs/scripts/dnfs_inspect.py robots        # 校验清单并列出 robots
python skills/pymybot-dnfs/scripts/dnfs_inspect.py groups --pid 0
python skills/pymybot-dnfs/scripts/dnfs_inspect.py groups --pid <root-pid>
python skills/pymybot-dnfs/scripts/dnfs_prepare.py --robot <name>          # 首次拉取
python skills/pymybot-dnfs/scripts/dnfs_prepare.py --robot <name> --refresh
pymybot check --source dnfs --robot <name>                                  # 程序只读缓存
```
