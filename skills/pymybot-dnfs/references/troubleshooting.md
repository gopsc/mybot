# dnfs 排错与验证

Source: 程序侧错误来自 `pymybot/source.py`、`pymybot/prompt_dnfs.py`、`pymybot/cli.py`；技能侧错误来自 `skills/pymybot-dnfs/scripts/_dnfs_client.py`、`_dnfs_remote.py`、`_dnfs_prompt_cache.py`、`dnfs_prepare.py`、`dnfs_inspect.py`；操作员文档见 [`docs/faq.md`](../../../docs/faq.md)、[`docs/cli.md`](../../../docs/cli.md#dnfs-content-source)；回归测试见 `tests/test_dnfs_source.py`、`tests/test_qsont_notes.py`、`tests/test_prompt_dnfs.py`、`tests/test_dnfs_skill_scripts.py`。

## 1. 常见错误对照

### 配置与缓存（程序侧，只读）

| 错误信息（关键字） | 原因 | 处理 |
| --- | --- | --- |
| `dnfs config not found: ...` | 清单路径不存在 | 检查 `--dnfs-config` / `MYBOT_DNFS_CONFIG` / `$MYBOT_HOME/dnfs.toml`；可用技能 `dnfs_inspect.py robots` 验证 |
| `cannot read dnfs config ...` / `dnfs config must be a TOML table` | TOML 语法错误或非 UTF-8 | 修正 TOML（UTF-8 BOM 可接受） |
| `dnfs config requires a non-empty [robots.*] section` | 没有机器人表 | 至少添加一个 `[robots.<name>]` |
| `robot 'x' is not in dnfs config; known: ...` | `--robot`/`--dnfs-robot` 名字不在清单 | 用技能 `dnfs_inspect.py robots` 查看名字；`--dnfs-robot` 可覆盖 `--robot` |
| `robot 'x' requires a 'root' pid (int) or title (str)` / `requires a non-empty 'structure'` | 清单字段缺失/类型错 | 补全 `root`/`structure` 等字段 |
| `dnfs cache for robot 'x' is missing at ...; run the pymybot-dnfs skill script scripts/dnfs_prepare.py --robot x` | 程序只读缓存，本地无该机器人缓存 | 运行技能脚本拉取：`python skills/pymybot-dnfs/scripts/dnfs_prepare.py --robot x` |
| `dnfs cache for robot 'x' is incomplete at ...: cached ... missing` | 缓存缺结构/驱动/world/实例/INCLUDE/bindings | 用技能脚本 `dnfs_prepare.py --robot x --refresh` 重建缓存 |
| `cached structure missing: ...` / `cached world spec missing: ...` / `cached bindings missing: ...` / `cached structure for instance '...' is missing` | 缓存不完整/被删 | 同上，重新运行技能准备脚本 |
| `cached drivers for robot '...' are incomplete: ...` / `cached included script '...' for instance '...' is missing` | 缓存 `modules/` 空/缺 INCLUDE | 同上；并检查 dnfs 上对应模块组是否有驱动节点 |
| `cached bindings for robot '...' are invalid: ...` | bindings TOML 非法或脚本路径越界/不存在于缓存脚本 | 修正绑定文件；`script` 必须落在缓存 `scripts/` 允许路径内 |
| `cached world spec for robot '...' is invalid: ...` | 缓存 world TOML 非法 | 修正 world 节点后用技能脚本重新拉取 |
| `world spec for robot '...' is invalid: ...` | 技能拉取时 world 非法 | 修正 world 及其模型/贴图节点；坏 world 不会进入缓存 |
| `instance '...' in robot '...': ...` | 技能拉取某实例结构/INCLUDE/驱动失败 | 看内层原因，核对实例 `structure` 节点路径与其同目录 INCLUDE 文件 |
| `action script not found in dnfs scripts: '...'` | `--input` 相对路径不在缓存 `scripts/` 下 | 核对 `scripts` 组与 `subdir`；或传显式绝对路径本地脚本 |
| `--refresh` / `--cached-only` unrecognized arguments | pymybot CLI 已移除这两个刷新选项（只读缓存） | 把 `--refresh`/`--cached-only` 用在技能脚本 `dnfs_prepare.py` 上；pymybot 命令直接读缓存 |
| `pymybot dnfs ...` unknown command | CLI dnfs 子命令已移除，托管给技能 | 用 `scripts/dnfs_inspect.py`、`scripts/dnfs_prepare.py` 等 |
| `dnfs source: ...`（serve RPC `INVALID_PARAMS`） | `_resolve_dnfs` 包装的只读 `SourceError` | 按内层错误处理；常用技能脚本刷新缓存 |

### 技能脚本：配置、网络与登录

| 错误信息（关键字） | 原因 | 处理 |
| --- | --- | --- |
| `dnfs config has a username but MYBOT_DNFS_PASSWORD is not set` / `dnfs login needs MYBOT_DNFS_PASSWORD...` | 配置/传入了 `username` 但没设环境变量 | 设置 `$env:MYBOT_DNFS_PASSWORD` / `export MYBOT_DNFS_PASSWORD=...` |
| `dnfs login failed: ...` / `login failed` | 用户名/密码错误或需要验证码 | 检查凭据；需要验证码时使用客户端 `get_captcha` + `login(..., captcha_token=, captcha_answer=)` |
| `HTTP 401: ...`（`QsontAuthError`） | 未登录或 token 过期 | 调用 `login`/`refresh_token`；检查 `[server].username` 与密码环境变量 |
| `HTTP 307/3xx` | 服务端重定向，客户端拒绝跟随 | 检查 `base_url` 与站点配置 |
| `request to ... failed: ...` | 网络不可达/DNS/超时/代理被绕过 | 检查网络；已有缓存时 `dnfs_prepare.py` 会警告并回退 |
| `response exceeds the size ceiling` / `request body exceeds the 10MB limit` | 响应 > 32 MiB 或请求体 > 10 MiB | 拆小文件/节点；检查是否取错节点 |
| `file node '...' has invalid base64 data` | `_sp="file"` 的 `data` 非法 base64 | 修正远端文件节点内容 |
| `response is not valid JSON` / `special node content is not valid JSON` | 接口或节点内容损坏 | 检查站点/节点内容格式 |
| `writing needs [server].username (or --username) in dnfs.toml and MYBOT_DNFS_PASSWORD` | `dnfs_push.py --apply` 没有可用登录 | 配置 `username` 并设置 `MYBOT_DNFS_PASSWORD`；写中继 `target_url` 需可用 |
| `dnfs root title '...' not found under pid 0` | 清单 `root` 标题在顶层不存在 | 用 `dnfs_inspect.py groups --pid 0` 核对标题或改用 pid |
| `dnfs path '...' not found (segment '...')` | `structure`/`world`/`bindings`/脚本组/模块组节点路径某段不存在 | 用 `dnfs_inspect.py groups --pid <parent>` 逐层核对大小写与路径 |
| `module title '...' is not a safe path component` / `script title ...` | 远端标题含 `..`、`/`（脚本禁 `/`）、盘符、反斜杠、控制字符或尾部点/空格 | 重命名远端节点标题；这是防路径穿越校验 |
| `dnfs download failed and no cache exists: ...` | 技能脚本下载失败且无 `.fingerprint` 缓存 | 恢复网络/站点后重试；确保曾经成功 prepare 过 |
| `dnfs unreachable (...); using cached copy at ...` | 警告：技能脚本网络失败但已有旧缓存 | 正常回退；需要最新内容时恢复网络后 `--refresh` |
| `drivers not available in the configured modules: ...` | 结构实例化的表在配置的模块组索引中找不到对应 `.py/.lua` | 核对 `modules` 组列表和节点标题；补节点或改清单 |
| `driver '...' required by '...' is not available` | Lua `require` 的依赖在模块组中缺失 | 把被 require 的模块发布到同一 `modules` 组；运行时内置模块不需要提供 |
| `configured modules groups provide no drivers for this structure` | `modules` 组为空但结构声明了驱动 | 配置正确的驱动组或修复远端节点 |
| `world textures exceed 16 MiB` / `world references more than 64 textures` / `world has conflicting model and texture paths` | 贴图超限或相对路径冲突 | 修正 world 及其模型/贴图节点 |
| `--refresh and --cached-only are mutually exclusive`（`dnfs_prepare.py`） | 同时传了两个互斥开关 | 二选一 |
| `--pid cannot be combined with --robot` / `one of --pid, --path or --robot is required` | 技能脚本节点选择参数冲突或缺失 | 按提示二选一 |

### 提示词缓存

| 错误信息（关键字） | 原因 | 处理 |
| --- | --- | --- |
| `dnfs prompt cache not found at ...; pull it with ... scripts/dnfs_prompts.py --pull` | 程序无对应提示词本地缓存 | 运行 `dnfs_prompts.py --robot NAME --pull`（或 `--node SPEC --root ROOT --pull`），或 `dnfs_prepare.py --robot NAME` |
| `dnfs prompt node is empty` / `dnfs prompt path '...': segment '...' not found` | 拉取时节点配置空或路径解析失败 | 核对 `--dnfs-prompts`/`prompts` 的节点路径/ID；保留 `root` 与节点列表一致 |
| `dnfs prompt node <id> has no numbered layer children` | 节点下没有以数字开头的子节点 | 按 `010_name.md` 命名子节点；确认列的是直接子节点 |
| `duplicate prompt layer id ...` | 同一节点内两个标题归一化后编号相同，或缓存数据重复 | 改标题，保证每节点每编号唯一；重新 `--pull` 重建缓存 |
| `prompt node '...' must be plain text or a code envelope` | 子节点用了 `style/theme/file` 等信封 | 改为纯文本或 `{"_sp":"code"}` |
| `prompt node '...' exceeds 65536 bytes` | 单层 > 64 KiB | 拆分/精简内容 |
| `invalid dnfs prompt cache payload` / `has invalid node_ids/layers` | 缓存 JSON 损坏/版本不对 | 重新运行 `dnfs_prompts.py --pull` 或 `dnfs_prepare.py --refresh` |
| `dnfs prompt cache refresh failed (...); using cached copy at ...` | 刷新提示词缓存失败但旧缓存存在（warning） | 检查网络/登录后重跑 `dnfs_prepare.py`；旧缓存继续可用 |
| `dnfs prompt cache download failed and no cache exists: ...` | 拉取提示词失败且无旧缓存 | 恢复网络/核对节点与登录后重跑 |

## 2. 诊断清单

1. **配置**：技能 `dnfs_inspect.py robots` 是否报错；`base_url`、`root`、`structure`、`modules`、`scripts` 是否符合远端实际树。
2. **远端路径**：技能 `dnfs_inspect.py groups --pid <parent>` 逐层核对节点标题；组内模块标题可带 `/`、脚本标题必须单段。
3. **缓存**：技能 `dnfs_inspect.py status --robot <name>` 查看 `complete_cache` 与 `.fingerprint`；缓存损坏/过期用 `dnfs_prepare.py --robot <name> --refresh` 重建。
4. **谁联网**：pymybot 主程序（CLI/GUI/serve/MCP/Agent）**永远不联网拉 dnfs**；只有技能脚本 `dnfs_prepare.py`/`dnfs_prompts.py`/`dnfs_inspect.py groups`/`dnfs_pull.py`/`dnfs_push.py` 访问站点。
5. **驱动闭包**：报缺失驱动时确认结构声明的表名与模块组节点标题匹配，以及 Lua `require` 依赖在模块组中；`Daemon`/未知驱动会整组回退。
6. **静态验证**：先技能 `dnfs_prepare.py --robot <name>`，再 `pymybot check --source dnfs --robot <name>`；再跑脚本 `pymybot run --source dnfs --robot <name> --input <script>`。
7. **写操作**：确认 `[server].username`、`MYBOT_DNFS_PASSWORD`、`Target-Url` 写中继（默认 `http://127.0.0.1:8006`）可用；`dnfs_push.py` 默认 dry-run，需要 `--apply`。
8. **提示词**：确认缓存文件存在（`dnfs_prompts.py --robot NAME --pull` 或 `dnfs_prepare.py`）；提示词内存更新不回写；注意无哈希校验且无本地 prompt 根目录。

## 3. 回归与技能校验

```sh
python -m pytest tests/test_dnfs_source.py tests/test_qsont_notes.py tests/test_prompt_dnfs.py tests/test_agent_dnfs.py tests/test_dnfs_skill_scripts.py
python tools/check_docs_skill_sync.py
```

## 4. 安全边界速记

- 映射（哪些节点是结构/驱动/脚本）只在操作者 `dnfs.toml`，远端标题不能改变驱动选择；所有标题仍做路径分量校验。
- 主程序只读本地缓存：没有 HTTP 客户端、下载、刷新、登录或回写代码；远端内容由技能脚本在写入缓存前校验（路径、world/贴图限制、绑定校验、选择性驱动闭包）。
- 技能脚本传输绕过代理、拒绝重定向、有请求/响应大小上限；写请求必须带 token + `Target-Url` 并经过服务端审核。
- Agent 没有内建 dnfs 工具；dnfs 操作通过技能脚本完成（默认 dry-run，`--apply` 才写，写入需登录与 `Target-Url`，由 shell/workspace 审批约束）；`--dnfs-prompts` 是无哈希校验、无本地 prompt 根、只读缓存的明文信任例外。
