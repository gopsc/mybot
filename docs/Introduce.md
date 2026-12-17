# pymybot 使用指南

从安装到跑通第一个动作，再到 Agent、MCP 和自定义驱动。项目背景见 [README](../README.md)。

![pymybot GUI](screenshots/gui.png)

> 截图来自 PySide6 窗口和本地回环模型：Agent 列出硬件，经审批执行虚拟动作，再把结果带回来。

## 我们为什么做 pymybot

做硬件项目时，最耗神的往往不是写业务逻辑，而是那些反复出现的琐事：这个传感器接在哪条总线、初始化要发哪几个字节、换一块板子之后脚本要不要重写、出错之后到底发没发出去。等你想让 AI 帮忙，又发现模型再聪明，也没有一层能解释“它到底动了什么”的控制面。

pymybot 想解决的就是这一段。我们用一张结构 SQL 描述机器人身上有什么，用 Python 或 Lua 写器件怎么工作，再用 MT 动作脚本说明这一刻要做什么。总线、权限、审批、回执、日志，以及 GUI、CLI、Agent、MCP 这些入口，由同一套执行器负责。

它不是要替代你的业务代码，而是把“软件怎么安全地碰硬件”这件事收拢到一处。

## 四种入口

同一套后端，四种用法。选一个顺手的就行，不必为桌面、CI 和模型各维护一套逻辑。

| 入口 | 适合谁 | 命令 |
| --- | --- | --- |
| **GUI** | 桌面调试、演示、人工审批每一步 | `pymybot` |
| **CLI 控制器** | CI/CD、脚本、无模型环境 | `pymybot check / run / sample / ...` |
| **AI Agent** | 自然语言控制机器人 | `pymybot --no-gui --robot ... --task "..."` |
| **MCP** | Claude Desktop、Cursor、其他 MCP 客户端 | `pymybot mcp --robot ...` |

另外还有一个长驻的 `serve` 入口，用 stdio JSON-RPC 2.0 给 IDE 或自研前端复用同一套会话。
`mcp` 和 `serve` 共用同一个执行器：工具回执、故障锁存和串行化规则保持一致。

## 我们不想做又一个“聊天壳”

- **三层各管各的**：结构、驱动、动作分开写。换传感器不用改剧本，换剧本也不用碰驱动。
- **没有硬件也能跑**：虚拟总线、寄存器模型、`loop://` 串口回环和逐驱动夹具，让 CI 不用插板子。
- **默认是关着的**：物理总线、非回环 HTTP/TCP 和 Shell 都要显式打开。HAL 管得住这些入口，但驱动本身不是沙箱。
- **动作可回看**：动作脚本是矩阵数据，不是任意代码；每次派发、捕获和结果都有 JSON 回执。
- **失败就说清楚**：动作已经派发后出异常，会锁存成“结果未知”。我们不假装回滚，也不把非零退出码说成“没执行”。

## 快速开始

要求 Python 3.11+。先装基础依赖，不接硬件也能把链路跑通。

```sh
git clone https://github.com/gopsc/mybot.git
cd mybot
python -m venv .venv
.venv/bin/pip install -e ".[test]"

.venv/bin/python -m pymybot --version
.venv/bin/python -m pymybot doctor
```

Windows 使用 `.venv\Scripts\pip` 和 `.venv\Scripts\python`。

换一台机器只需要配一次：`pymybot config init` 在运行根目录的 `config.toml`（默认 `~/.mybot/config.toml`；可执行文件/脚本同目录存在 `.mybot` 时优先用它）生成带注释的模板，模型、端点、工作区、模块/脚本路径、每个机器人的默认机器人和设备绑定都写在这里，CLI、GUI、`serve`、MCP 四个入口共用。默认在文件里写密钥变量名（`api_key_env`）；也可以显式 opt-in 在 `0600` 的 `config.toml` 里写明文 `api_key`（`config show` 遮蔽、`config export` 剥离，环境变量优先，CLI 参数不收密钥）；设备路径可以用 `MYBOT_DEVICE_<NAME>` 按机器覆盖。详见 [CLI 的操作员配置](cli.md#operator-configuration)。

不想分组装、怕漏掉某部分的话，一条命令装齐全部可选依赖（GUI、测试、摄像头、web、MCP、Agent、Linux 硬件、打包）：

```sh
.venv/bin/pip install -e ".[all]"
```

### 1. 不接硬件，先跑通全链路

示例资产已迁到 dnfs，本地先用 `new` 生成一个纯软件骨架，再检查、运行：

```sh
.venv/bin/python -m pymybot new mybot-arm

.venv/bin/python -m pymybot check --module-path modules \
  --robot robots/mybot-arm.sql --input scripts/mybot-arm.mt

.venv/bin/python -m pymybot run --module-path modules \
  --robot robots/mybot-arm.sql --input scripts/mybot-arm.mt \
  --timeout 10
```

输出是一行 JSON：

```json
{"ok":true,"command":"run","outputs":[{"result":"OK","ping":1.0}]}
```

### 2. 打开 GUI

```sh
.venv/bin/pip install -e ".[gui]"
.venv/bin/python -m pymybot
```

GUI 用 PySide6（Qt 6）；只在命令行里用的话，不需要装 `gui` 可选依赖。

第一次打开，在 **设置** 里选 workspace、结构文件和模型。如果你只想控制硬件，不配模型也能用。

### 3. 启用 AI Agent

```sh
.venv/bin/pip install -e ".[agent,test]"
export MYBOT_MODEL="deepseek:deepseek-chat"
export DEEPSEEK_API_KEY="sk-..."
.venv/bin/python -m pymybot --no-gui \
  --robot robots/mybot-arm.sql \
  --task "列出硬件并解释每个变量的作用"
```

支持的模型提供商有 `openai`、`openai-chat`、`anthropic` 和 `deepseek`。密钥只从环境变量读；自托管端点用 `--base-url`，要求 HTTPS（回环地址除外）。

Agent 也能通过 `--mcp-config` 接外部 MCP 服务，把它们的工具放进同一套逐次审批里：

```sh
.venv/bin/pip install -e ".[agent,mcp]"
.venv/bin/python -m pymybot --no-gui \
  --robot robots/mybot-arm.sql \
  --task "列出硬件" \
  --mcp-config ./mcp.json
```

提示词和普通配置不太一样：它直接决定模型能做什么，所以不能随便改。本地库的六个提示词层按 `manifest.json` 排顺序；默认库已迁 dnfs，标准 wheel/sdist/冻结包**不再自带** `prompts/` 默认包。要么用 `PYMB_PROMPTS_BUNDLE` 指向一个本地目录（比如 `tests/fixtures/prompts`），要么用 `--dnfs-prompts` 或机器人 `dnfs.toml` 里的 `prompts` 加载云端层。0 和 100 是安全前后缀，本地库模式下校验的是打包时写死的哈希，改一个字节就会失败（dnfs 提示词模式不做哈希校验，信任操作者自己的远端树，见 [security.md](security.md)）；10 是 core，只有操作员能改；97/98/99 是 SOUL、USER、STATS。Agent 想改这三层，每次都要单独确认（GUI 弹窗、CLI 终端提示），动作和文件的自动批准管不到这里。上面这些编号和角色只是**本地库**的约定：dnfs 节点自己决定层编号，pymybot 只按节点里提供的编号列出层，不假设固定编号，也不对远端层做哈希钉扎。

有本地包可用时，第一次用到提示词会把默认文件复制到 `<运行根>/prompts`（默认 `$MYBOT_HOME/prompts`，否则见上文运行根顺序），你已经改过的文件不会被悄悄覆盖；没有本地包也没有 dnfs 源时，提示词相关命令会直接失败（fail closed），不会凭空生成默认层。整个组合上限 128 KiB。GUI 状态栏显示这一轮实际使用的提示词短哈希，设置里的「提示词」页可以查看、编辑 97/98/99，也能补齐缺失或整库恢复。

```sh
pymybot prompts list                         # 不需要机器人或模型，输出层状态和完整 SHA-256
pymybot prompts restore --missing-only       # 只补缺失文件，保留你的修改
pymybot prompts restore --all --yes          # 先备份，再恢复全部默认层
```

全量恢复不带 `--yes` 时只认终端确认，脚本里调用会直接拒绝，免得误清空。安全层或运行时 manifest 坏了，也用这条命令修。改 97/98/99 会先比对旧哈希，留备份；审计里记前后哈希和修改理由，不写提示词正文。自动 STATS 由宿主生成，只记脱敏后的统计，不含参数和密钥；`--no-prompt-stats`、设置里的开关或 serve 的 `autoStats: false` 都能关。`doctor` 只检查打包的 manifest 和安全哈希，不会创建你的运行目录。完整说明在 [CLI 提示词管理](cli.md#runtime-prompts)。

`--context-bytes` 控制工程上下文预算（0 关闭，默认 4096）。`--intent auto` 会先判断这次请求是查看、控制、编写还是诊断，只开放对应的工具并收紧预算；混合请求取工具并集，识别不出的闲聊保持原样。

联网工具默认关闭：`--web` 打开 HTTPS 抓取，配了 `--search-endpoint` 才有 SearXNG 搜索。私网/回环地址、超长正文会被拒绝；重定向每跳都重新校验目标地址，最多跟随 3 跳。每次请求仍然要审批（`--allow-web` 可以预先批准）。

`mcp.json` 用 Claude Desktop/Cursor 的 `mcpServers` 格式。外部服务是以宿主用户权限运行的可信进程，不是沙箱；结果按 64 KiB 限界，异常回执标成“结果未知”，不会自动重试。

### 4. 作为 MCP 服务端接入 Claude Desktop / Cursor

```sh
.venv/bin/pip install -e ".[mcp]"
.venv/bin/python -m pymybot mcp --module-path modules \
  --robot robots/mybot-arm.sql \
  --scripts-dir scripts
```

默认只读：`list_hardware`、`query_sql`、`read_action_script` 这些静态工具可以直接用；执行脚本、读变量和抓图要显式加 `--allow-execution`，要碰物理硬件再加 `--allow-hardware`。完整工具表、资源 URI 和客户端配置见 [docs/mcp.md](mcp.md)。

对话默认转录到运行根的 `sessions/`（默认 `~/.mybot/sessions`，或可执行文件/脚本旁 `.mybot/sessions`），包含工具参数、受限结果和图片；环境变量里的密钥不会被主动读取。转录只用于回看，不能恢复会话。用 `--no-session-log` 或 `MYBOT_SESSION_LOG=0` 关闭，用 `pymybot sessions` 查看，或用 `pymybot sessions --prune --keep 20 --yes` 清理，详见 [docs/cli.md](cli.md#session-transcripts)。

## 架构

可以把三层理解成三样东西：结构 SQL 是接线图，驱动是器件说明书，MT 动作是一轮操作清单。

```mermaid
flowchart LR
    SQL["结构 SQL<br/>robots/*.sql"] --> ROBOT["Robot<br/>变量 + 总线"]
    DRIVER["Python / Lua 驱动<br/>modules/*.py / *.lua"] --> ROBOT
    MT["动作脚本<br/>scripts/*.mt"] --> RUNNER["Action runner"]
    ROBOT --> RUNNER
    RUNNER --> HAL["HAL"]
    HAL --> DEV["I2C · SPI · UART · TCP · HTTP · Camera · Shell"]
```

- **结构 SQL** 说明机器人身上有哪些变量、接在哪条总线、谁引用谁。
- **Python / Lua 驱动** 只负责一个器件的 `build / call`，需要时加 `read / destroy`。
- **MT 动作** 用矩阵描述“第几行对哪个变量发什么参数”，支持捕获、条件、循环和结构 JSON；数据单元格填 `?` 时该列不带此参数调用，并立即回显该行调用结果（一行 JSON）。

完整分层、线程模型和包结构见 [docs/architecture.md](architecture.md)。

## CLI 一览

| 命令 | 作用 | 激活硬件 |
| --- | --- | --- |
| `new` | 生成可运行的 `robots/`、`scripts/`、`modules/` 骨架 | 否 |
| `check` | 静态检查 SQL、模块、引用和 MT/Include 语法 | 否 |
| `compile` | 把动作编译成 MT-CIR 或 LLVM 产物，不激活硬件 | 否 |
| `discover` | 只读枚举 UART/FTDI/I2C/SPI，并给出结构 SQL 建议 | 否 |
| `hardware` | 列出声明的硬件和元数据 | 否 |
| `scripts` | 列出动作脚本 | 否 |
| `query` | `SHOW TABLES` / `SELECT *` | 否 |
| `run` | 激活、执行一个动作、清理 | 是 |
| `sample` | 采样一个命名变量 | 是 |
| `apply-sql` | 对临时会话应用受限 SQL | 是 |
| `agent` | PydanticAI 任务/REPL | 经审批 |
| `gui` | 显式打开 GUI（不带子命令时默认就是 GUI） | 否 |
| `serve` | 长驻 stdio JSON-RPC 服务 | 经请求 |
| `mcp` | 标准 MCP stdio 服务端 | 经 `--allow-execution` |
| `doctor` | 环境、依赖、资产诊断 | 否 |
| `sessions` | 列出或清理 `~/.mybot/sessions` 转录 | 否 |
| `prompts` | 列出或恢复运行时提示词层 | 否 |
| `roles` | 管理角色提示词、技能、MCP 与可续接历史 | 否 |
| `config` | `show/init/set/export/import` 共享配置 | 否 |
| `assets` | 列出/读取随包资产，只读 | 否 |
| `dnfs` | 列出/初始化 dnfs 映射，只读检查远端树 | 否 |

退出码：`0` 成功，`1` 运行错误，`2` 用法错误，`130` 中断。完整参数、JSON 契约和 `serve` 协议见 [docs/cli.md](cli.md)。

### 配置与世界规格

四入口共用运行根的 `config.toml`（默认 `~/.mybot/config.toml`；可执行文件/脚本同目录有 `.mybot` 时优先用它）；`--config FILE` 或 `MYBOT_CONFIG` 可以换文件，永远是 **CLI 参数 > 环境变量 > 文件 > 内置默认值**。常用子命令：

```sh
pymybot config init                         # 生成带注释的模板（0600）
pymybot config show                         # 合并后视图，密钥遮蔽
pymybot config set agent.model openai:gpt-4o
pymybot config set devices.uart_arm /dev/ttyUSB2
pymybot config set agent.model --unset
pymybot config export --path portable.toml  # 导出可迁移副本，剥离密钥
pymybot config import portable.toml         # 合并另一个配置
```

`--world FILE` 传入声明式仿真世界（TOML）：关节、腿、物理、设备、场景和相机都由它描述；用 `--source dnfs` 时则读取机器人自己的 `world` 映射。`@Vars` 和结构 `Vars` 行还支持 `round` 列（0..15）：它改变**数值本身**（表达式、Reflex 实参和驱动参数都可见），与只影响显示精度的 `precision` 独立；非法值在声明时报错。详见 [世界规格](sim-world-spec.md) 与 [MT 形式化规范](mt-formal-spec.zh-CN.md)。

## GUI

GUI 是一个前端，不重复实现机器人逻辑：窗口只启动一个 `serve` 子进程，所有机器人和模型调用都走同一条链路。

- 启动先显示入口界面，并在播放/等待期间后台完成加载（隐藏的主窗口、3D 场景、serve 子进程、结构与世界校验/构造），但游戏本身（设备驱动、Daemon 和模拟器时钟）尚未启动：若 `<运行根目录>/mv/百妖行.mp4` 存在（默认运行根目录 `~/.mybot`，也兼容旧的 `bgm/百妖行.mp4`）则循环播放开场视频（带声音、圆角裁掉视频自带黑边），底部叠加加载状态、进度条和“按 Enter 进入游戏”提示；否则显示复古风界面（SVG 机器人 logo、扫描线）。加载完成前不能进入：`Enter` 无效、“进入游戏”按钮禁用并显示“加载中…”；加载完成后提示“加载完成；按 Enter 进入游戏”并启用按钮。此时按 `Enter`（或点击“进入游戏”）才发送 `gui.start` 激活已加载的结构、启动 Daemon 和模拟时钟，同时入口界面淡出、已准备好的主窗口淡入；`Escape` 取消，`--no-splash` 跳过入口界面直接启动。
- 左侧是 workspace、脚本/技能/模块/MCP 配置、硬件树、权限与预算，以及模型摘要。
- 右侧是对话、日志、编辑器、资源四个标签页。资源页能预览结构 SQL、Python/Lua 驱动、脚本、技能和文档，支持 Markdown 渲染、语法高亮、按 mtime 缓存和文件变化自动刷新。
- 编辑器页可打开、编辑和保存 `.mt` 动作脚本与 `robots/*.sql` 结构文件，带行号、MT/SQL 高亮和未保存标记；**检查**只做静态校验（结构用 `check --robot`，动作用 `check --robot --input`），不激活硬件。**运行**通过一次性 CLI 子进程执行，默认虚拟硬件，勾选 `允许硬件` 并确认后才会碰真实设备；编辑结构时可在“运行脚本”里选择一个 `.mt`，对当前结构运行。快捷键：`Ctrl+S` 保存、`Ctrl+Shift+S` 另存、`Ctrl+Enter` 运行、`F6` 检查。
- 菜单和工具栏里有命令面板（check/hardware/scripts/query/run/sample/apply-sql/doctor/sessions）、脚本编辑器（`Ctrl+E`）、MCP 配置编辑器、会话管理、环境诊断、文档和关于。
- 对话支持流式输出、忙碌指示、重试、清空和复制；危险工具会逐次弹窗确认。
- **停止对话**只取消当前 Agent 回合；**急停**不带确认弹窗，会发送 `abort`、调用驱动 `safe()` 并释放硬件，是尽力而为的软件停止，不是硬件急停。
- `允许硬件`、`自动批准动作`、文件写入、Shell 和 MCP 自动批准都在每次启动时重新确认，不落盘；文件/Shell 工具默认关闭。
- 重启、取消和崩溃恢复都有测试覆盖。

### 事件绑定（按键、鼠标与相机）

把 `[[events]]` 加到物品或机器人的完整模型 TOML（`spec_version = 1`）中，不要写在声明 `primary` 的场景入口。GUI「3D 场景」上方的「事件目标实例」决定按键、鼠标和视角事件发给谁；同一模型放多份时也只执行选中的一份。非主实例必须在场景中挂载 `structure` 才能运行。下面是可加到模型中的规则片段（脚本路径仅作示例）：

```toml
[[events]]
event = "key"
key = "Ctrl+1"
script = "spider/std.mt"
vars = { SPEED = "30" }

[[events]]
event = "key"
key = "Ctrl+2"
script = "spider/walk.mt"
mode = "keep"
final = "spider/stand.mt"
move = { forward = 0.6 }
vars = { SPEED = "30" }

[[events]]
event = "combo"
keys = ["w", "a"]
script = "hero/walk-fl.mt"
mode = "keep"
final = "hero/stand.mt"
move = { forward = 0.4, right = -0.2 }

[[events]]
event = "mouse"
button = "right"
script = "hero/attack.mt"

[[events]]
event = "camera_orbit"
script = "PTU_2/head-mv.mt"
throttle_ms = 100
deadzone_deg = 1.0
yaw_var = "H"
pitch_var = "V"
```

- 配置是纯数据，每个模型最多 32 条。`script` 和 `final` 都是相对 `.mt` 路径：本地相对于模型文件目录，dnfs 相对于该机器人下载的 `scripts` 根目录。拒绝绝对路径、`..`、反斜杠、URL 和可执行字段。找不到脚本时跳过该规则并显示原因。
- 按键写法是 `Ctrl+1`、`F6`、`Ctrl+Shift+S`，最多 5 段。焦点在输入框或编辑器里时按键不会被抢；已被菜单项、控件快捷键（例如编辑器的 `F6`）或对话框占用的组合会被跳过。
- 鼠标规则写 `event = "mouse"` 与 `button = "left"` / `"middle"` / `"right"`，`script`、`vars`、`mode`、`final` 字段与按键规则相同；每个鼠标按钮只能绑定一条。鼠标规则只在指针位于 3D 场景上方时触发，并吞掉对应的按下/松开事件以免同时拖动镜头；编辑器、面板和对话框里的点击与右键菜单不受影响。`key` 不能与鼠标规则混用，`button` 也不能写在按键或视角规则上。
- 相机绑定只允许一条：视角相对初始角度或上次成功派发的角度，变化达到 `deadzone_deg` 才触发，且不快于 `throttle_ms`（20–2000 毫秒）。节流或忙时不会排队；条件允许后只派发当前角度。注入的 yaw/pitch 与 3D 视图的云台同一坐标系（度，`.3f` 文本），可以直接喂给头部 PTU 脚本，不需要再取反。
- `camera_orbit` 规则要么写 `script`，要么设 `follow = true`（两者不能同时用）。`follow = true` 时不运行脚本，而由模拟世界直接把所选实例机身对齐到镜头观察方向（世界 `yaw = π - 轨道 yaw`）：人物面向镜头看的方向、镜头始终位于人物身后。该更新不占动作脚本运行槽，所以行走、攻击、转向等脚本以及编辑器或 Agent 动作运行期间也会继续旋转。follow 规则只接受 `throttle_ms` 和 `deadzone_deg`，拒绝 `script`、`vars`、`yaw_var`、`pitch_var`。示例：`event = "camera_orbit"`、`follow = true`、`throttle_ms = 40`、`deadzone_deg = 0.5`。
- 按住一个按键或鼠标按钮只触发一次：系统的自动重复按键会被吞掉，不会每次重复都起一次运行。这是默认的 `mode = "press"`。
- 需要连续动作时写 `mode = "keep"`：按住按键或鼠标按钮不放会反复执行 `script`，但**只有上一次动作结束后**才会起下一次，慢动作不会堆积；`script` 也可以是像游侠 `walk.mt` 那样 `@while(1==1)` 的持续循环脚本。**松开按键/按钮会立即取消当前正在运行的 `script`**，取消返回后立刻执行一次 `final`（若松开时本来空闲则立即执行）。`final` 必须和 `mode = "keep"` 一起用（配置字段名是 `final`，即松开后的 finish 脚本）。
- `mode = "keep"` 规则可以再写 `move = { forward = 0.6 }`（可选 `right`、`yaw_rate`，单位 m/s、deg/s，正值 `yaw_rate` 左转）。位移由模拟器系统直接通过 `gui.move` 保持，同时按下的多个绑定会把向量相加；松开、窗口失焦、重新加载或动画脚本失败时立即清零。此时 `script` 只负责视觉动作，不需要再写 `motion.*` / `steer.*` 寄存器；仅移动不播放动作的规则可以省略 `script`。`move` 只允许配合 `mode = "keep"`，不可用于 `camera_orbit` 规则。
- `event = "combo"` 规则用 `keys = ["w", "a"]` 声明 2–5 个不重复的单键组合，必须写 `mode = "keep"`。组合键全部按住时优先于成员键各自的普通规则，统一接管它们的 `move` 向量和专属 `script`（多个组合同时满足时由最近按下的键形成的组合优先）；松开其中一个键会立即取消组合脚本并把控制权交还给仍按住的普通键规则，只有没有普通键规则可接管时才执行组合的 `final`。`script`/`vars`/`final`/`move` 字段含义与普通按键规则相同。
- 按住期间窗口失去焦点（例如 Alt+Tab 切走）会清除按住状态并取消正在运行的 `keep` 主脚本，但不执行 `final`——Qt 不会补发跨焦点的松开事件，避免在操作者背后启动动作。
- 脚本触发前提是模拟机器人已激活且未开启实体硬件；它不会与 Agent 回合或编辑器脚本并发。忙时不排队，按键触发直接丢弃，同一个脚本只记一行日志。`follow = true` 的视角跟随直接更新当前模拟机身，不占脚本运行槽，因此其他动作运行期间也生效。
- 切换实例会清除旧实例的长按状态和待执行的 `final`，并取消旧实例上由 `keep` 触发的在途主脚本；已经派发的 `final` 或普通 `press` 动作仍在原实例完成，视角事件从切换时的角度重新计算。选中没有结构的物品不会回退到主实例。
- 打开「工具 → 事件绑定…」可查看选中实例的规则和跳过原因，**复制路径**可定位配置。修改本地模型后按 F5 重载；dnfs 模型请修改源文件、同步后重载。模型规则格式错误时，模型加载会明确报错。
- 旧 dnfs `bindings.toml`（`[[binding]]`）仍可用，但仅在主模型未声明规则且选中主实例时生效。已有规则迁移时可把 `[[binding]]` 改为 `[[events]]` 复制到模型，保留原有规则字段；不要再复制旧文件的 `name` 或 `spec_version`。

脚本触发走的是 `gui.run`：`vars` 以一次性覆盖层注入脚本变量（能解析成数字就是数字，否则按文本处理），脚本结束即回滚，不影响下一次运行。`follow = true` 的视角跟随直接走 `gui.camera` 更新模拟机身朝向；`move` 规则的位移保持走 `gui.move` 写入/释放模拟世界运动器件；两者都不占用脚本运行槽。

可以直接试[双伏羲演示](../demos/instance_events_world.toml)：在仓库根目录执行下面的命令，选择左或右实例，点击 3D 画面后按 `Ctrl+1` 抬手、`Ctrl+2` 复位。

```sh
python -m pymybot gui --source filesystem --robot demos/sim_fuxi/fuxi.sql --world demos/instance_events_world.toml --module-path tests/fixtures/basic
```

详见 [docs/gui.md](gui.md)，里面有设置、资源预览、MCP 编辑器、会话管理和诊断截图。

## 写一个驱动

SQL 普通表名会选择 `modules/<表名>.py` 或 `.lua`（`Alias` / `Vars` / `Daemon` 除外）。模块按根目录顺序查找，**每个根内先 `.py` 后 `.lua`**；较早根目录里的 Lua 仍优先于较晚根目录里的 Python。可以用 `--module-path DIR` 重复指定根目录。激活时，每一行独立执行 Python 模块并创建一个 `Driver(context)`。

- 必需方法：`build(data)`、`call(data)`；可选 `read(data)`（缺省回退到 `call`）和 `destroy(data)`。
- `data` 是结构元数据、动作参数和触发结果组成的字典；返回非空字典。`result` 可以省略，或用 `"OK"` 表示成功、用 `"ERR"` + `message` 报错。
- `context.call(operation, *args)` 调用已有的 HAL 操作，权限检查、句柄归属和取消检查都还在；`context.check()` 检查协作预算。`check` 只编译 Python 源码，不执行模块、构造器或驱动方法。
- 内置的 I2C/SPI/UART/TCP/HTTP/Camera/Shell 普通表已经迁到 Python；HAL 总线句柄仍然可以给 Lua 器件驱动用。Python I2C/SPI/UART 会把显式 `proto=virt` 或 `virt-*` 路径的总线打开为纯内存 HAL 句柄，禁止物理访问；既有的 `proto=virt` 搭配 `/dev/...` 路径写法仍保持虚拟语义，不会悄悄回落到真实硬件。Lua 器件驱动继续复用现有 `virtbus` 模型与实例隔离。既有 Daemon chunk 仍只支持 Lua；如果选中 Python 驱动，静态检查会直接拒绝。

仓库不再自带顶层示例资产，我们用 `new` 生成一个纯软件骨架走一遍，不需要物理硬件、模型或凭据：

```sh
.venv/bin/python -m pymybot new mybot-arm
```

它生成三个文件：结构 `robots/mybot-arm.sql`、动作 `scripts/mybot-arm.mt` 和驱动 `modules/MybotArm.py`。结构只声明一张普通表：

```sql
CREATE TABLE MybotArm (name String);
INSERT INTO MybotArm (name) VALUES ('mybotArm0');
```

动作对 `mybotArm0` 调一次 `ping`：

```mt
@Action
mybotArm0.ping;
1;
@
```

生成的驱动 `modules/MybotArm.py` 就是可以直接改的最小模板，把示例 ping 换成真实 I/O 即可：

```python
"""Generated by ``pymybot new``. Replace the sample ping with real I/O."""


class Driver:
    def __init__(self, context):
        self.context = context

    def build(self, data):
        self.context.check()
        return {"result": "OK"}

    def call(self, data):
        self.context.check()
        return {"result": "OK", "ping": data.get("ping", 1)}

    def safe(self, data):
        # Optional best-effort stop hook, called before destroy on abort.
        self.context.check()
        return {"result": "OK"}

    def destroy(self, data):
        return {"result": "OK"}
```

在骨架目录里检查并运行（`--module-path` 指向生成的模块根目录）：

```sh
.venv/bin/python -m pymybot check --module-path modules \
  --robot robots/mybot-arm.sql --input scripts/mybot-arm.mt
.venv/bin/python -m pymybot run --module-path modules \
  --robot robots/mybot-arm.sql --input scripts/mybot-arm.mt --timeout 10
```

实跑输出依次是两行 JSON：

```json
{"ok":true,"command":"check","valid":true,"activated":false,"tables":["MybotArm"],"action_blocks":["Action"]}
{"ok":true,"command":"run","outputs":[{"result":"OK","ping":1.0}]}
```

想看更完整的驱动链路，读 `demos/sim_spider`：它的结构和驱动来自操作员配置的 dnfs 内容源，
复用真实机器人的驱动链路（角度 → 限位/反向 → 寄存器帧），整条链路跑在 `sim://` 仿真总线上，
同样不碰硬件，动作脚本可与真实机器人共用。具体节点名称由 dnfs 侧维护，这里不写死。

TCP 可直接由 MT 控制：结构只配置 `name`、`host`、`port`，动作用 `connect`、`close`、
`timeout`、`num_recv`、`send_hex`、`send_str`、`recv_hex`、`recv_str`（操作表见
[驱动参考的 TCP MT 接口](../skills/pymybot-scripting/references/driver-lua.md)）。TCP 驱动和
示例已随内置驱动迁到 dnfs（`--source dnfs`）。激活不自动连接；需要先启动本地 TCP 回显服务，
再显式执行 `net.connect`。发送文本用 MT 字符串表达式，如 `$("你好")`。

完整规则见 [驱动参考](../skills/pymybot-scripting/references/driver-lua.md)。

### 结构 SQL 导入公共 Reflex 和后台调度

结构里写 `INCLUDE '_behavior.mt';`，只导入该文件里的命名 `@Reflex`，不执行顶层动作。普通 MT 可以按名调用，普通 Daemon 也可以定期无参调用。`Daemon.target` 还接受相对结构目录／脚本根解析的 `.mt` 动作脚本路径（如 `scripts/walk-fl.mt`），每轮直接执行一次该脚本，无需改写成 Reflex。`INCLUDE 'file.sql';` 则会把另一份结构声明原样合并进来，可用于薄包装复用已有结构，例如 `demos/sim_spider/spider_scene.sql` 直接 `INCLUDE 'spider_sim.sql';` 后追加一条执行 `walk-fl.mt` 的 Daemon。下面是 `demos/daemon_reflex/robot.sql` 的核心写法：

```sql
INCLUDE '_behavior.mt';
CREATE TABLE Counter (name String);
INSERT INTO Counter (name) VALUES ('counter');
CREATE TABLE Daemon (name String, target String, interval Number);
INSERT INTO Daemon (name, target, interval) VALUES ('heartbeat', 'Tick', 100);
```

在仓库根目录运行以下命令，观察 `heartbeat` 连续三次发布的 `count` 和 `v0`。示例只使用内存计数器，不需要硬件或网络。

```sh
python -m pymybot sample --source filesystem --module-path demos/daemon_reflex/modules --robot demos/daemon_reflex/robot.sql --name heartbeat --count 3
```

将 `target` 改为 `counter` 即可直接调度驱动。`interval` 为每轮完成后的等待毫秒数；任务在机器人激活后运行，停用时停止。原有 Lua `chunk` 用法不变。[参数与快照说明](../skills/pymybot-scripting/references/daemon.md)。

### UDP 回环与摄像头图传

`demos/udp/modules/Udp.py` 是通用数据报驱动：结构 SQL 声明本地绑定和可选默认发送对端，MT 显式 `open` / `close`，用 `send_hex` / `recv_hex` 收发；一次接收最多一个数据报，`read` 只查状态。回环示例会收到 `00 FF 80`：

```sh
python -m pymybot run --source filesystem --module-path demos/udp/modules --robot demos/udp/loopback.sql --input demos/udp/loopback.mt
```

**普通 Daemon 推流**：在 GUI 中间的「图传」页点击「开始接收」，默认回环端口 9000。在仓库根目录运行以下命令，单独启动一个演示机器人并接收 100 次调度回执：

```sh
python -m pymybot sample --source filesystem --robot demos/udp/stream.sql --module-path demos/udp/modules --module-path demos/sim_spider/modules --name video_task --count 100 --timeout 60
```

要让图传跟随正在控制的机器人，把 `demos/udp/stream.sql` 的 `INCLUDE`、`VideoStream` 和 `Daemon` 声明合入它自己的结构，把 `_stream.mt` 放在结构旁边，改用已有的摄像头变量名，**不要再起一个 sample 进程**。如有同名表，合并表头并按列插入。模块根需包含支持 `frame=1` 和 `open_on_build` 的 `Camera.py`，以及 `VideoStream.py`。为图传使用的 `Camera` 行设置 `open_on_build=1`：激活时先打开仿真或实体相机，再启动图传 Daemon；打开失败会中止激活。实体相机仍需显式允许硬件访问；普通拍照脚本不设置该列时仍按需打开设备。仅打开 GUI 图传接收页或预览 World 不会激活设备。

`Stream` 每轮只采集一次：`spider_cam.frame` 传入 `1`，捕获 `$shot=frame_ref`，再将 `$(shot)` 传给 `preview.frame_ref`。可以将同一个引用传给多路发送驱动，各用不同端口。引用仅在当前机器人内有效，在此相机下次共享采集或关闭后失效；普通抓图仍返回原有 Base64。`VideoStream` 由自己的 UDP 句柄发送，读状态不采集、不发包；`last.status=sent` 只表示本机发送成功，不表示对方收到了。默认仅回环，局域网须显式配置本机 `bind_host`、接收端 `peer_host` / `peer_port` 并授权。

**独立命令行联调**：也可以不用 MT，使用两个终端（先接收后发送）把模拟摄像头的首个完整 JPEG 保存到当前目录，详见 [GUI 图传](gui.md#udp-camera-preview)：

```sh
python -m pymybot.udp_camera receive --output received.jpg --frames 1
python -m pymybot.udp_camera send --device sim://camera --frames 1
```

去掉 `--frames` 可持续收发，接收端反复覆盖指定输出；发送默认 `640×480`、目标 `10 fps`、JPEG 质量 `75`。真机用 `--device 0`（Linux 可用 `/dev/video0`，需 `camera` 可选依赖）和 `--allow-hardware`；仿真可另传 `--world` 和可选 `--structure`。两台机器联调时，两端都需显式 `--allow-hardware`、通过 `--bind-host` 绑定各自的局域网 IP，并通过 `--peer-host` 指定对方 IP。接收端可选 `--peer-port` 进一步限制来源（发送端需固定 `--bind-port`）。协议不加密、不认证，只用于可信网络；缺片超时丢弃，不重传。

## 安全边界

默认关掉，需要时再打开。这不是为了显得谨慎，而是因为硬件动作很难撤回。

| 能力 | 默认 | 打开方式 |
| --- | --- | --- |
| 物理 I2C/SPI/UART | 关闭 | `--allow-hardware` |
| 非回环 HTTP/TCP | 关闭 | `--allow-hardware` |
| Shell 驱动 | 关闭 | `--allow-hardware` |
| Agent 动作/读取/拍照 | 逐次确认 | `--allow-actions` 或弹窗 |
| Agent 文件写入 | 关闭 | `--workspace-dir` + `--allow-file-writes` |
| Agent Shell | 关闭 | `--enable-shell` + `--allow-shell` |
| MCP 服务端执行 | 关闭 | `--allow-execution`（物理硬件另需 `--allow-hardware`） |
| Agent 外部 MCP 工具 | 逐次确认 | `--allow-mcp-tools`（外部服务不是沙箱） |

**Agent Shell 必须显式启用和审批，并使用可用的 bubblewrap 以只读方式保护运行时和打包提示词目录；不可用或 `--sandbox off` 时拒绝执行，不回退到无隔离 shell。** 通用工作区工具不能读写提示词根目录，须走专用提示词工具。只读挂载保护完整性，不代表宿主文件或提示词内容无法被 shell 读取。
Python / Lua 驱动是可信的进程内代码，**不是沙箱**。Python 的 import 和直接原生 I/O 不受限制，上表的 HAL 权限也管不到这类直接访问。Python 的预算/取消是协作式的：长循环应该调用 `context.check()`；阻塞的原生调用或不合作的 Python 循环没法被硬中断。只运行你审阅过的驱动；动作派发后不保证物理回滚。完整威胁模型见 [docs/security.md](security.md)。

## 兼容性

| 平台 | UART | I2C/SPI | Camera | GUI |
| --- | --- | --- | --- | --- |
| Linux | pyserial | pyftdi MPSSE / `smbus2` / `spidev` | PyAV V4L2 | PySide6 |
| Windows | pyserial `COMn` | pyftdi MPSSE | PyAV DirectShow | PySide6 |
| macOS | pyserial | pyftdi MPSSE | PyAV AVFoundation（14+） | PySide6 |

macOS arm64 的 `lupa` wheel 可能不包含 LuaJIT；此时 `pymybot` 会回退到标准 Lua，
Python 驱动仍可用，但依赖 LuaJIT FFI 的 Lua 驱动不可用。`doctor` 会报告
`LuaJIT FFI` 警告；需要这些驱动时请安装带 LuaJIT 的 `lupa` 构建。

不提供 GPIO/PWM/Speaker 原生后端；这类外设请通过受支持的总线写协议实现。没有硬件时，用 `tests/fixtures/virt` 下的 `*_virt.sql`、`loop://` 或 `demos/sim_spider` 仿真。

## 目录结构

```text
pymybot/                  Python 包：CLI、SQL、动作执行、HAL、Daemon、Agent、GUI、MCP
skills/                   Agent 参考技能
demos/                    不碰硬件的本地演示（sim_spider 四足仿真等）
docs/                     架构、CLI、GUI、开发、测试、发布、安全文档
docs/history/             已完成的迁移与调试记录
tests/                    pytest 与逐驱动虚拟夹具（tests/fixtures/prompts 是本地提示词库）
tools/                    打包与 CI 辅助（PyInstaller spec、smoke 脚本、Nuitka 实验命令）
.github/                  CI、发布工作流、Issue/PR 模板、社区规范
```

原先顶层的 `modules/`、`robots/`、`scripts/`、`prompts/` 已迁到 dnfs（`--source dnfs`，
映射写法见 [dnfs.toml.example](dnfs.toml.example)）。本地示例用 `demos/sim_spider` 和
`tests/fixtures`，或者 `pymybot new NAME` 生成自己的骨架。

## 更多文档

| 想了解 | 从这里开始 |
| --- | --- |
| 全部文档 | [docs/README.md](README.md) |
| 架构与数据流 | [docs/architecture.md](architecture.md) |
| CLI / JSON / serve | [docs/cli.md](cli.md) |
| MCP 服务端与客户端 | [docs/mcp.md](mcp.md) |
| GUI | [docs/gui.md](gui.md) |
| 开发与打包 | [docs/development.md](development.md) |
| 测试与 CI 通道 | [docs/testing.md](testing.md) |
| 版本与发布 | [docs/release.md](release.md) · [docs/versioning.md](versioning.md) |
| 安全模型 | [docs/security.md](security.md) · [.github/SECURITY.md](../.github/SECURITY.md) |
| 常见问题 | [docs/faq.md](faq.md) |
| 分支迁移历史 | [docs/history/README.md](history/README.md) |
| 路线图 | [docs/roadmap.md](roadmap.md) |

## 开发与 CI

```sh
python -m pytest -q
python -I tools/ci_smoke.py base
python -I tools/ci_smoke.py wheel
```

CI 覆盖 Python 3.11–3.14、Windows、Agent（离线模型）、wheel/sdist 干净安装和上文快速开始。发布由 tag 触发，产出 sdist、wheel、Windows GUI zip 和 `SHA256SUMS`。

## 贡献

欢迎驱动、文档、测试和前端贡献。动手前先读 [.github/CONTRIBUTING.md](../.github/CONTRIBUTING.md)：

- Bug 或功能建议先开 Issue；小修可以直接提 PR。
- 用 Conventional Commits；默认分支（`main`）是唯一长驻分支。
- 不要提交密钥、生成物或无关格式化。
- 安全漏洞请走私密渠道：[.github/SECURITY.md](../.github/SECURITY.md)。

## 许可证

[MIT](../LICENSE)。
