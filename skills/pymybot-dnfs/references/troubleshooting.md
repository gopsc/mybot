# dnfs 排错与验证

Source: 错误字符串来自 `pymybot/source.py`、`pymybot/qsont_notes.py`、`pymybot/prompt_dnfs.py`、`pymybot/cli.py`、`pymybot/world_spec.py`、`pymybot/bindings.py`；操作员文档见 [`docs/faq.md`](../../../docs/faq.md)、[`docs/cli.md`](../../../docs/cli.md#dnfs-content-source)；回归测试见 `tests/test_dnfs_source.py`、`tests/test_qsont_notes.py`、`tests/test_prompt_dnfs.py`、`tests/test_agent_dnfs.py`。

## 1. 常见错误对照

### 配置与路径

| 错误信息（关键字） | 原因 | 处理 |
| --- | --- | --- |
| `dnfs config not found: ...` | 清单路径不存在 | 检查 `--dnfs-config` / `MYBOT_DNFS_CONFIG` / `$MYBOT_HOME/dnfs.toml`；`pymybot dnfs init` 生成模板 |
| `cannot read dnfs config ...` / `dnfs config must be a TOML table` | TOML 语法错误或非 UTF-8 | 修正 TOML（UTF-8 BOM 可接受） |
| `dnfs config requires a non-empty [robots.*] section` | 没有机器人表 | 至少添加一个 `[robots.<name>]` |
| `robot 'x' is not in dnfs config; known: ...` | `--robot`/`--dnfs-robot` 名字不在清单 | 用 `pymybot dnfs list` 查看名字；`--dnfs-robot` 可覆盖 `--robot` |
| `robot 'x' requires a 'root' pid (int) or title (str)` / `requires a non-empty 'structure'` | 清单字段缺失/类型错 | 补全 `root`/`structure` 等字段 |
| `dnfs root title '...' not found under pid 0` | `root` 是标题但在顶层不存在 | 用 `pymybot dnfs groups --pid 0` 核对标题或改用 pid |
| `dnfs path '...' not found (segment '...')` | `structure`/`world`/`bindings`/脚本组/模块组节点路径某段不存在 | 用 `dnfs groups --pid <parent>` 逐层核对大小写与路径 |
| `dnfs path '...' is empty` | 路径为空字符串 | 修正清单 |
| `module title '...' is not a safe path component` / `script title ...` | 远端标题含 `..`、`/`（脚本禁 `/`）、盘符、反斜杠、控制字符或尾部点/空格 | 重命名远端节点标题；这是防路径穿越校验，不是配置项 |
| `action script not found in dnfs scripts: '...'` | `--input` 相对路径不在缓存 `scripts/` 下 | 核对 `scripts` 组与 `subdir`；或传显式绝对路径本地脚本 |

### 登录、网络与传输

| 错误信息（关键字） | 原因 | 处理 |
| --- | --- | --- |
| `dnfs config has a username but MYBOT_DNFS_PASSWORD is not set` | 配置了 `username` 但没设环境变量 | 设置 `$env:MYBOT_DNFS_PASSWORD` / `export MYBOT_DNFS_PASSWORD=...` |
| `dnfs login failed: ...` | 用户名/密码错误或需要验证码（`get_captcha` 流程） | 检查凭据；需要验证码时使用 `login(..., captcha_token=, captcha_answer=)` |
| `HTTP 401: ...`（`QsontAuthError`） | 未登录或 token 过期 | 调用 `login`/`refresh_token`；检查 `[server].username` 与密码环境变量 |
| `HTTP 307/3xx` | 服务端返回重定向，客户端拒绝跟随 | 检查 `base_url` 与站点配置；不要期待自动跳转 |
| `request to ... failed: ...` | 网络不可达/DNS/超时/代理被绕过 | 检查网络；无缓存时无法离线启动；有缓存时 prepare 会警告并回退 |
| `response exceeds the size ceiling` / `request body exceeds the 10MB limit` | 响应 > 32 MiB 或请求体 > 10 MiB | 拆小文件/节点；检查是否取错节点 |
| `file node '...' has invalid base64 data` | `_sp="file"` 的 `data` 非法 base64 | 修正远端文件节点内容 |
| `response is not valid JSON` / `special node content is not valid JSON` | 接口或节点内容损坏 | 检查站点/节点内容格式 |

### 缓存与驱动

| 错误信息（关键字） | 原因 | 处理 |
| --- | --- | --- |
| `dnfs download failed and no cache exists: ...` | 下载失败且无 `.fingerprint` 缓存 | 恢复网络/站点后重试；确保曾经成功 prepare 过 |
| `dnfs unreachable (...); using cached copy at ...` | 警告：网络失败但有旧缓存 | 正常回退；需要最新内容时恢复网络后 `--refresh` |
| `cached structure missing: ...` / `cached world spec missing: ...` / `cached bindings missing: ...` / `cached structure for instance '...' is missing` | 缓存不完整/被删 | 重新运行准备（正常路径或 `--refresh`）自动重建；`--cached-only` 会因不完整而回退联网 |
| `cached drivers for robot '...' are incomplete: ...` / `cached included script '...' for instance '...' is missing` | 结构声明了驱动但 `modules/` 空/缺 INCLUDE | 同上，自动修复；检查 DNFS 上对应模块组是否有驱动节点 |
| `drivers not available in the configured modules: ...` | 结构实例化的表在配置的模块组索引中找不到对应 `.py/.lua` | 核对 `modules` 组列表和节点标题（表名匹配 `<表名>.py`/`.lua`）；补节点或改清单 |
| `driver '...' required by '...' is not available` | Lua `require` 的依赖在模块组中缺失 | 把被 require 的模块发布到同一 `modules` 组；注意运行时内置模块不需要提供 |
| `configured modules groups provide no drivers for this structure` | `modules` 组为空但结构声明了驱动 | 配置正确的驱动组或修复远端节点 |
| `bindings for robot '...' are invalid: ...` | bindings TOML 非法或脚本路径越界/不存在于下载脚本 | 修正绑定文件；`script` 必须落在 `scripts/` 允许路径内 |
| `world spec for robot '...' is invalid: ...` / `world textures exceed 16 MiB` / `world references more than 64 textures` / `world has conflicting model and texture paths` | world TOML 非法、贴图超限或相对路径冲突（大小写不敏感/前缀冲突） | 修正 world 及其模型/贴图节点；坏 world 不会进缓存 |
| `instance '...' in robot '...': ...` | 某个场景实例的结构/INCLUDE/驱动拉取或解析失败 | 看内层具体原因，核对实例 `structure` 节点路径与其同目录 INCLUDE 文件 |
| `--refresh and --cached-only are mutually exclusive` | 同时传了两个互斥开关 | 二选一 |
| `dnfs source: ...`（serve RPC `INVALID_PARAMS`） | `_resolve_dnfs` 包装的 `SourceError` | 按内层错误处理 |

### 提示词层（dnfs prompts）

| 错误信息（关键字） | 原因 | 处理 |
| --- | --- | --- |
| `dnfs prompt node is empty` / `dnfs prompt path '...': segment '...' not found` | 节点配置空或路径解析失败（先机器人 root 再 pid 0） | 核对 `--dnfs-prompts` 或 `[robots.<name>].prompts` 的节点路径/ID |
| `dnfs prompt node <id> has no numbered layer children` | 节点下没有以数字开头的子节点 | 按 `010_name.md` 命名子节点；确认列的是直接子节点 |
| `duplicate prompt layer id ... in dnfs node ...` | 同一节点内两个标题归一化后编号相同（如 `10_a` 和 `010_b`） | 改标题，保证每节点每编号唯一 |
| `prompt node '...' must be plain text or a code envelope` | 子节点用了 `style/theme/file` 等信封 | 改为纯文本或 `{"_sp":"code"}` |
| `prompt node '...' exceeds 65536 bytes` | 单层 > 64 KiB | 拆分/精简内容 |
| `dnfs prompt write-back requires login ...` / `dnfs prompt write-back ... MYBOT_DNFS_PASSWORD ...` | flush 回写未登录 | 配置 `[server].username` 并设置 `MYBOT_DNFS_PASSWORD`；或注入已登录 `client` |
| `unsupported node type '...'` | 回写层原本是 `style/theme/file` 等不支持的类型 | 该层只支持 plain/code；改为 code 或纯文本节点 |

## 2. 诊断清单

1. **配置**：`pymybot dnfs list` 是否报错；`base_url`、`root`、`structure`、`modules`、`scripts` 是否符合远端实际树。
2. **远端路径**：`pymybot dnfs groups --pid <parent>` 逐层核对节点标题；记住组内模块标题可带 `/`、脚本标题必须单段。
3. **缓存**：查看 `$MYBOT_HOME/cache/dnfs/<domain>/<robot>/` 是否有 `.fingerprint` 与预期文件；核对 `.fingerprint` 是否碎片；怀疑缓存损坏时用 `--refresh` 或删缓存后重新准备。
4. **是否联网**：需要秒开/离线演示用 `--cached-only`；需要获取最新内容用 `--refresh`；正常路径会先做指纹检查（登录+遍历树）。
5. **驱动闭包**：如果报缺失驱动，确认结构声明的表名与模块组节点标题匹配，以及 Lua `require` 依赖在模块组中；`Daemon`/未知驱动会整组回退。
6. **静态验证**：`pymybot check --source dnfs --robot <name>`；再跑脚本 `pymybot run --source dnfs --robot <name> --input <script>`。
7. **写操作**：确认 `[server].username`、`MYBOT_DNFS_PASSWORD`、`Target-Url` 写中继（默认 `http://127.0.0.1:8006`）可用；Agent 写工具还需宿主审批。
8. **提示词**：确认节点下编号子节点齐全且每层 ≤64 KiB；回写问题先确认登录配置；注意 dnfs 提示词模式不做哈希校验且无本地 prompt 根目录。

## 3. 回归与技能校验

```sh
python -m pytest tests/test_dnfs_source.py tests/test_qsont_notes.py tests/test_prompt_dnfs.py tests/test_agent_dnfs.py
python tools/check_docs_skill_sync.py
```

## 4. 安全边界速记

- 映射（哪些节点是结构/驱动/脚本）只在操作者 `dnfs.toml`，远端标题不能改变驱动选择；所有标题仍做路径分量校验。
- 远端内容是未信任数据：驱动仍经过编译/校验与 `--allow-hardware` 门；超限/非法内容在校验前拒绝。
- 传输绕过代理、拒绝重定向、有请求/响应大小上限；写请求必须带 token + `Target-Url` 并经过服务端审核。
- Agent 没有内建 dnfs 工具；dnfs 操作通过技能脚本完成（默认 dry-run，`--apply` 才写，写入需登录与 `Target-Url`，由 shell/workspace 审批约束）；`--dnfs-prompts` 是无哈希校验、无本地 prompt 根的明文信任例外，按操作者自有内容审查。
