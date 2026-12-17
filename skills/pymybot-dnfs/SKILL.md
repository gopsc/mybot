---
name: pymybot-dnfs
description: pymybot 的 dnfs（qsont.me 树状笔记）完整操作参考——dnfs.toml 映射、pymybot 只读本地 .mybot 缓存、--source dnfs 缓存加载、可执行 Python 脚本（dnfs_inspect/pull/push/prepare/prompts，所有 dnfs 网络操作都在技能脚本里）、提示词本地缓存、Agent 通过技能脚本操作、排错。拉取/刷新 dnfs、配置缓存、修改 dnfs 内容或排查 dnfs 报错前先读。
---

# pymybot dnfs 完整操作

> 供 mybot 智能体按需查阅（read_skill）；命令供操作者参考执行。**pymybot 程序本身不访问 dnfs 网络**：它只读取 `$MYBOT_HOME/cache/dnfs` 下的本地缓存；拉取、刷新、推送和提示词缓存都由本技能的 `scripts/` 脚本完成。

## 先记住的硬纪律

1. **`--source dnfs` 时 `--robot` 是机器人名**（`dnfs.toml` 里的 `[robots.<name>]`），不是 SQL 路径；`--dnfs-robot` 优先于 `--robot`。`--input` 相对缓存 `scripts/` 解析，显式绝对路径本地脚本仍可用。
2. **程序只读缓存，不联网**：`DnfsSource.prepare()` 只校验并返回 `$MYBOT_HOME/cache/dnfs/<domain>/<robot>/` 下的缓存；缓存缺失/不完整会报错并提示运行技能脚本 `scripts/dnfs_prepare.py --robot <name>`。pymybot CLI/GUI/serve/MCP 已无 `--refresh`/`--cached-only`、无 `pymybot dnfs` 子命令、无 GUI “同步 dnfs”按钮、无 Agent `dnfs_*` 工具。
3. **映射由操作者维护**：哪些节点是结构/驱动/脚本/提示词只写在 `dnfs.toml`，远端节点标题不能改变驱动选择；标题仍逐段做路径校验（拒绝 `..`、绝对路径、盘符、反斜杠、控制字符、尾部点/空格）。
4. **密码只放环境变量 `MYBOT_DNFS_PASSWORD`**，绝不写进 `dnfs.toml`、命令参数或提交到仓库。只读公开节点不需要凭据；配置了 `[server].username` 时技能脚本会自动登录。
5. **缓存路径** `$MYBOT_HOME/cache/dnfs/<domain>/<robot>/`（或 `[server].cache_dir` 下），指纹 = 子树全部节点 `(id, updated_at)` 排序哈希（world/bindings 路径也混入）。刷新由技能脚本 `dnfs_prepare.py` 执行：默认指纹一致复用；`--refresh` 强制重下；`--cached-only` 仅当本地缓存完整时不联网；站点不可达但有缓存时警告并回退旧缓存。
6. **驱动是选择性预取**：技能脚本只下载结构 SQL 实际实例化的驱动 + `lib/`、`bitcompat.lua`、`dummy.lua`、所有 `.py` + Lua `require` 闭包；遇到 `Daemon` 表、未知驱动或结构解析失败则安全回退整组下载；缺失的 Lua 依赖在下载阶段直接报错。
7. **模块标题可含 `/`（落成嵌套模块路径），脚本标题必须是单段文件名**；`scripts = ["group"]` 等价 `{group="group", subdir="group"}`；`modules`/`scripts`/`prompts` 都可以配置多个。
8. **传输安全**：技能客户端绕过系统代理、拒绝跟随 3xx、请求体 ≤ 10 MiB、响应 ≤ 32 MiB；写请求必须带登录 token + `Target-Url` 头（默认 `http://127.0.0.1:8006` 中继）并通过服务端审核。
9. **内容信封**：普通 Markdown 原样落盘；代码类节点应为 `{"_sp":"code","code":"..."}`（`pull_tree` 还支持 `js/style/theme/file`）；提示词层只接受纯文本或 `code` 信封。
10. **两种“拉取”别混用**：`scripts/dnfs_pull.py` 是整个远端子树到本地目录的通用镜像（`pull_tree`）；机器人运行时缓存用 `scripts/dnfs_prepare.py`（`RemoteDnfsSource`，支持 world/模型/贴图/实例/INCLUDE/bindings/提示词缓存）。
11. **不完整缓存不会自动联网修复**：程序只读，遇到不完整缓存报错；运行技能 `dnfs_prepare.py` 会校验并在重新下载时修复（并发 prepare 使用独立临时目录，Windows 删除挂起会重试）。
12. **dnfs 提示词层只读本地缓存**：`DnfsPromptLibrary` 从 `$MYBOT_HOME/cache/dnfs/<domain>/prompts/<key>.json` 读取（由 `dnfs_prompts.py --pull` 或 `dnfs_prepare.py` 生成）；无哈希校验、安全层 0/100 不再比对内置哈希；内存 `update` 只影响当前进程，**不会回写 dnfs 或缓存**。
13. **提示词缓存键包含节点列表与机器人 root**：程序与技能脚本使用同一 `prompt_cache_path` 规则；节点路径先相对机器人 `root` 解析再回退 pid 0；多节点层 ID 单节点为纯数字（`"10"`）、多节点为 `"<slot>:<number>"`；同名编号层按节点顺序拼接。

## 按任务先读参考文件

| 任务 | 先读 |
| --- | --- |
| 写/改 `dnfs.toml`、理解字段与远端树形状、缓存布局与验证、提示词缓存、技能脚本拉取流程 | `references/config-cache.md` |
| 用 CLI 跑缓存 dnfs 机器人、`config.toml` 集成、serve/GUI/MCP 接线 | `references/cli-ops.md` |
| 写脚本调用技能客户端 / `pymybot.source` / `pymybot.prompt_dnfs`、`pull_tree`/`push_tree`、信封格式、异常 | `references/client-api.md` |
| Agent 如何通过技能脚本操作 dnfs、提示词本地缓存与安全例外 | `references/agent-tools.md` |
| 遇到报错、缓存损坏、驱动缺失、提示词失败、验收与回归命令 | `references/troubleshooting.md` |
| 运行 `scripts/` 下的可执行 Python 脚本（参数、输出 JSON、退出码、示例） | `references/scripts.md` |

references 内的相对路径均以仓库根 `mybot/` 为基准；实现存疑时以各 reference 开头的 `Source:` 指向的源码为准。`scripts/` 下的脚本可直接执行（纯标准库 + pymybot）：所有 dnfs 网络访问都在这里；`dnfs_push.py` 默认 dry-run，只有 `--apply` 写远端；`dnfs_prompts.py` 默认只读远端，`--pull` 才写本地提示词缓存；密码只读 `MYBOT_DNFS_PASSWORD`，没有 `--password` 参数。

## 快速开始（操作者命令）

```sh
# 1. 配置 dnfs.toml 后用技能脚本查看（程序本身不联网）
python skills/pymybot-dnfs/scripts/dnfs_inspect.py robots
python skills/pymybot-dnfs/scripts/dnfs_inspect.py groups --pid 1044
python skills/pymybot-dnfs/scripts/dnfs_inspect.py status --robot sim-spider

# 2. 拉取/刷新机器人缓存与提示词缓存（唯一的 dnfs 拉取入口）
python skills/pymybot-dnfs/scripts/dnfs_prepare.py --robot sim-spider
python skills/pymybot-dnfs/scripts/dnfs_prepare.py --robot sim-spider --refresh

# 3. pymybot 只读缓存运行（不再有 --refresh / --cached-only）
pymybot check --source dnfs --robot sim-spider
pymybot run   --source dnfs --robot sim-spider --input spider/jump.mt

# 4. 单独拉取/查看未知节点的提示词缓存
python skills/pymybot-dnfs/scripts/dnfs_prompts.py --robot sim-spider --pull
python skills/pymybot-dnfs/scripts/dnfs_prompts.py --node "mybot -> prompts" --root 1044 --pull

# 5. 通用目录镜像/推送（默认 dry-run）
python skills/pymybot-dnfs/scripts/dnfs_pull.py --robot sim-spider --dest ./pulled --dry-run
python skills/pymybot-dnfs/scripts/dnfs_push.py --pid 1044 --src ./local-dir

# 6. Agent：提示词必须先从本地缓存读取；操作 dnfs 用技能脚本
pymybot agent --source dnfs --robot <name> --task "..." --dnfs-prompts <node-path-or-id>
```

## 典型配置骨架

```toml
[server]
base_url   = "https://qsont.me"        # 仅技能脚本联网时使用；程序用它推导缓存域名
target_url = "http://127.0.0.1:8006"   # 仅写请求使用（技能脚本）
# username = "operator"                # 技能脚本读私有节点/写入时才需要
# cache_dir = "D:/mybot/cache/dnfs"    # 可选，覆盖默认缓存根

[robots.sim-spider]
root      = 1044                       # 整数 pid 或 pid 0 下的标题
structure = "qing/H1/hero.sql"         # 相对 root 的节点路径
world     = "multi_model_world.toml"   # 可选
modules   = ["qing/basic", "qing/simulator"]
scripts   = [
  { group = "qing/ipGeo", subdir = "ipGeo" },
  { group = "qing/H1/scripts", subdir = "hero" },
]
prompts   = "qing/H1/prompts"          # 可选；也可写列表按顺序组合
# bindings = "controls.toml"           # 可选
```

## 可执行脚本（Anthropic Skill `scripts/`）

脚本位于 `skills/pymybot-dnfs/scripts/`，可直接 `python <script> ...` 运行（打包后位于 `asset_path("skills")` 返回目录下的 `pymybot-dnfs/scripts/`）：

| 脚本 | 用途 |
| --- | --- |
| `scripts/dnfs_inspect.py` | 只读：`robots`（列配置）、`status`（缓存完整性，不联网）、`groups`（远端子节点）、`read`（读取/解码节点） |
| `scripts/dnfs_pull.py` | 远端子树镜像到本地目录（`pull_tree`；`--dry-run` 预演） |
| `scripts/dnfs_push.py` | 本地目录同步到远端（默认 `plan_push` dry-run；`--apply` 才写，需登录与写中继） |
| `scripts/dnfs_prepare.py` | 拉取机器人运行时缓存 + 提示词缓存（唯一机器人拉取入口；`--refresh`/`--cached-only`） |
| `scripts/dnfs_prompts.py` | 查看/组合远端提示词层，`--pull` 写本地提示词缓存（`--list`/`--read`/`--compose`/`--pull`） |

所有脚本接收 `--dnfs-config/--base-url/--target-url/--username/--timeout`，成功在 stdout 输出 `{"ok": true, ...}` JSON；失败 stderr 输出 `{"ok": false, "error": "..."}` 且退出码 1。完整参数与示例见 `references/scripts.md`。

Agent 不再暴露内建 `dnfs_*` 工具；需要让 Agent 操作 dnfs 时，开启 workspace 与 shell 工具（或由操作者直接执行），让 Agent 先 `read_skill("pymybot-dnfs", "references/scripts.md")` 了解参数，再用经审批的 `shell` 运行上述脚本。脚本写入默认 dry-run，只有 `--apply` 才写远端。

## 验证闭环

```sh
python tools/check_docs_skill_sync.py
python -m pytest tests/test_dnfs_source.py tests/test_qsont_notes.py tests/test_prompt_dnfs.py tests/test_agent_dnfs.py tests/test_dnfs_skill_scripts.py
```

- 本地无真实站点时，测试用进程内假 `dnfs` HTTP 服务（只供技能客户端/拉取脚本测试）覆盖拉取、缓存、离线回退、路径穿越、world/实例/INCLUDE/驱动闭包、绑定校验与缓存只读加载。
- 远程修改后先跑 `python skills/pymybot-dnfs/scripts/dnfs_prepare.py --robot <name> --refresh`，再跑 `pymybot check --source dnfs --robot <name>` 验证缓存与结构。
