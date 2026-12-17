# GUI guide

The PySide6 (Qt 6) GUI is the default entry point:

```sh
pymybot            # opens the window
pymybot --no-gui   # terminal interface
```

![pymybot GUI](screenshots/gui.png)

## Entry screen

The default launch shows a frameless entry screen while loading happens in the
background: the hidden main window, its 3D scene, the `serve` child and the
selected structure/world are prepared during playback, but the game itself —
drivers, Daemons, simulator clock and gameplay — is **not started** until the
operator enters. The main window is only shown after entry.

- When `<runtime home>/mv/百妖行.mp4` exists (runtime home defaults to
  `~/.mybot`; the older `bgm/百妖行.mp4` folder is accepted as a fallback), the
  opening movie plays in a rounded, aspect-fitted window with its audio, loops
  until entry, and keeps the status line, progress bar and `按 Enter 进入游戏`
  hint on a dark bottom gradient; pure-black bars baked into the movie frames
  are cropped so no letterbox remains. `MYBOT_GUI_SPLASH_VIDEO=FILE` picks
  another movie, `0` disables video; a missing or unplayable movie silently
  falls back to the retro screen. The movie stops when the operator enters or
  cancels.
- Otherwise the retro screen shows the SVG robot logo, monospace wordmark,
  moving scan line and an indeterminate progress bar (Qt animations, no
  timer-only fake stages);
- before entry the status shows the real `serve` loading lifecycle
  (`启动中…`, `就绪（协议 1）`, `启动失败…`, then `加载完成`) rather than a
  scripted percentage; `gui.load` runs with `preload=true`, so the structure is
  validated/constructed without activating devices, Daemons or the simulator
  clock;
- Entry is blocked until startup loading finishes: while loading, `Enter` is
  ignored and the button is disabled showing `加载中…`; once loading completes
  the button enables and the hint reads `加载完成；按 Enter 进入游戏`. `Enter`
  (main `Return` and keypad `Enter`) then enters the game; the **进入游戏**
  button is the mouse equivalent and `Escape` cancels. On entry a `gui.start`
  request activates the preloaded structure (builds devices, starts Daemons and
  the simulator clock) while the splash fades out and the already-loaded main
  window fades in with a 280 ms `windowOpacity` animation;
- `pymybot --no-splash` or `MYBOT_GUI_SPLASH=0` creates and shows the window
  immediately (used by automated GUI tests).

The main window's logo is the same SVG; it is also the window icon and the
About dialog mark.

## What the window contains

The left settings pane and right conversation pane start collapsed so the 3D
scene has most of the window. Use **展开设置** or **展开对话** to open either pane.

- **Menu bar** — 文件 (workspace, structure, refresh, settings, quit),
  工具 (MCP editor, sessions, diagnostics, resources, session folder, clear/copy
  chat) and 帮助 (docs, about). Most entries have a shortcut; MCP 配置, 会话管理,
  环境诊断, 资源预览, 打开会话目录, 清空/复制对话 and 关于 are menu-only.
- **Toolbar** — workspace picker, Agent role selector/create, structure SQL
  selector, refresh, a 管理 menu, new conversation, stop and settings.
- **Robot context** — scripts root, skills directory, module path, image source
  directory and MCP configuration, plus the content source (`filesystem`/`dnfs`)
  with its dnfs.toml, robot name and prompt node fields.
- **3D robot scene** — a QtQuick3D middle pane (four-legged spider with a
  pan/tilt gimbal) driven by the `serve` child's `sim.subscribe`/`sim.state`
  stream. Legs and the gimbal both follow that one snapshot: a world that
  declares `gimbal_yaw`/`gimbal_pitch` joints moves the camera head, and a
  snapshot without them leaves it where it was. The body, sensor pod and
  gimbal geometry (position and scale) comes from the world's
  `[view.body]`/`[view.sensor_pod]`/`[view.gimbal]` tables, so moving a part in
  the spec moves it in the view; the QML defaults only apply when a world
  declares no view parts. `MYBOT_GUI_3D=0` or a headless/offscreen Qt platform
  degrades it to a placeholder. Joint-driven geometry (including layered
  `[view.articulated_parts]` nodes) is the only rendering path; the MuJoCo
  solver-capsule branch and `robot_geometry`/`claws` snapshot fields are gone
  in the game branch. The first-person camera always uses the lightweight
  Pillow renderer.
- **Hardware tree** — variables, driver type, configured metadata and activation status.
  Selecting a trusted SQL structure or restoring the configured selection activates
  it in the GUI backend, without a model or chat. F5 reloads it. Switching structures
  closes the previous robot first. Physical hardware still requires explicit approval.
  Discovery alone does not select a file. Only load trusted drivers: activation runs code.
  With the `dnfs` content source the window only reads the local cache under
  `$MYBOT_HOME/cache/dnfs` and never contacts a dnfs server. Activation, chat
  turns, the editor's run button and the command panel read that cache; a
  missing or incomplete cache reports an error pointing at the `pymybot-dnfs`
  skill script `scripts/dnfs_prepare.py`. There is no GUI sync button.
- **Permissions and budgets** — allow hardware, auto-approve actions, read
  variables, camera variables, timeout/model-request/tool-call/history budgets.
  设置 → 模型与预算 caps the model context window (64000 tokens by default)
  and compresses over-budget history into a summary (target tokens, retained
  recent turns); oversized tool receipts in the current turn are replaced with
  short markers, with full receipts kept in the session transcript.
- **Advanced tool permissions** — workspace file tools, file writes, shell and
  MCP auto-approval, each separately gated.
- **Model summary** — current provider/model/endpoint/key-variable state.
- **Chat, logs, editor and resources** — streaming transcript, tool receipts,
  diagnostics, a script/structure editor (line numbers, MT/SQL highlighting,
  save/dirty state, check and run), and a lazy resource browser for scripts,
  skills and docs.
- **Status bar** — serve/MCP availability, busy state with an indeterminate
  progress indicator, active grants and notices.

## UDP camera preview

The middle workspace has **3D 场景** and **图传** tabs. On **图传**, select
**开始接收** to bind to `127.0.0.1:9000` by default. Then start a camera sender;
for a local simulation smoke test:

```sh
python -m pymybot.udp_camera send --device sim://camera
```

Alternatively, activate the `demos/udp/stream.sql` example with module roots
`demos/udp/modules` and `demos/sim_spider/modules`. Its ordinary `video_task`
Daemon invokes the imported `Stream` Reflex. On GUI load the backend activates the
whole structure and starts its Daemons. A matching loopback VideoStream starts
local reception automatically; LAN reception remains manual. No Agent, model,
photo command or separate sender is needed. For the current robot's view,
install those declarations in its own structure and use its camera variable;
a separate sender process would create a separate simulation. The GUI's
receive button does not start or stop a robot. See [the example](Introduce.md#udp-回环与摄像头图传).

The picture is scaled to fit without cropping. The view shows the sender,
resolution, frames received in the last second, and time since the latest
complete frame. After two seconds without a new frame, the last frame is marked
as stale; reception and display resume automatically when frames return.
Switching back to 3D does not stop reception. **停止接收** or exiting the app
releases the port. No CLI receiver or intermediate image file is needed.

For a device on a trusted LAN, use **接收设置** while stopped: select the
computer's local listening IP and port, enter the device's IP (and optionally
its source port), and explicitly enable LAN reception. UDP video is not
encrypted or authenticated. LAN reception must be started manually, and these
settings apply only to the current app session.

## Event bindings

Add `[[events]]` to a complete simulation model TOML, not the scene that
places it. **事件目标实例** above the 3D scene selects which instance receives
keys, mouse buttons and camera-orbit events. The primary starts selected. Other instances
need a `structure` to run actions; passive models never fall back to the primary.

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

- `script` and `final` are relative to the local model directory, or to the
  robot's downloaded `scripts` root for dnfs models. Absolute paths, `..`, URLs,
  and executable fields are rejected. Missing scripts are shown as skipped.
- `event = "mouse"` binds `button = "left"`, `"middle"` or `"right"` with the
  same `script`, `vars`, `mode` and `final` fields as a key rule; each button
  may be bound only once. `key` is rejected on mouse rules and `button` is
  rejected on key or camera rules. Mouse rules fire only while the pointer is
  over the 3D scene, and the matching press/release is consumed there so the
  orbit controller does not also react; clicks in editors, panels and dialogs
  keep their normal context menus.
- At most one `camera_orbit` binding is allowed. It fires when the angle changes
  by at least `deadzone_deg` from the initial angle or last dispatched angle,
  no more often than `throttle_ms`. Throttled or busy polls do not queue runs;
  the next dispatch uses only the current yaw/pitch. These one-shot variables
  are in degrees, in the orbit frame the 3D view's gimbal uses.
- A `camera_orbit` rule either names `script` or sets `follow = true` (not both).
  With `follow = true` the live simulator aligns the selected instance's body
  with the camera view direction directly: the world yaw is `pi - orbit_yaw`,
  so the camera stays behind the body as it orbits. The update does not use
  the action script slot and therefore keeps rotating the body while
  walk/attack/turn scripts ? including editor or agent actions ? are running. Follow rules
  accept only `throttle_ms` and `deadzone_deg`; `script`, `vars`, `yaw_var`
  and `pitch_var` are rejected. Example: `event = "camera_orbit"`,
  `follow = true`, `throttle_ms = 40`, `deadzone_deg = 0.5`.
- A key press is ignored while an input/editor control has focus, and any key
  already used by a menu action, a widget shortcut or the composer is skipped.
- `mode = "press"` (the default) runs the script once per press: key
  auto-repeat presses are consumed without starting another run. While a press
  action is running, a press that arrives during its first half is ignored; a
  press that arrives once the action has reached its second half is buffered
  (newest wins) and starts automatically when the current action completes
  normally. The action duration comes from the sum of literal timer delay cells
  in the script, or from the last completed run when the script loops/branches;
  without either, buffering is allowed immediately. Failed or cancelled actions
  clear the buffer.
- `mode = "keep"` repeats the script for as long as the key/button is held, but the
  next run only starts once the previous one finished, so a slow action never
  accumulates a backlog. The script may also be a continuous loop such as the
  hero's `@while(1==1)` walk. **Releasing the key/button immediately cancels the
  in-flight repetition**; the optional `final` finish script then runs as soon
  as the cancelled run returns (or immediately when idle). `final` requires
  `mode = "keep"`.
- A `mode = "keep"` rule may add a `move` table with `forward` / `right` (m/s)
  and/or `yaw_rate` (deg/s, positive turns left). The simulator applies the
  summed movement from all held bindings directly to the selected instance
  through `gui.move` — without taking the action script slot — and clears it
  immediately on release, focus loss, reload, or if the animation script fails.
  The script then only plays the visual action (for example a gait loop) and
  never writes motion registers itself; `script` may be omitted for a
  movement-only rule. `move` requires `mode = "keep"` and is rejected on
  camera rules.
- `event = "combo"` binds `keys = ["w", "a"]` (2–5 distinct unmodified keys)
  that must be held together; `mode = "keep"` is required. While a combo
  matches it overrides the individual key rules for its member keys and owns
  their movement vector and dedicated script (the most recently completed
  combo wins when several match). Releasing one key cancels the combo script
  and hands control back to the remaining key rule immediately; the combo's
  `final` only runs when no individual key rule remains. `script`/`vars`/
  `final`/`move` behave as on key rules.
- A hold that outlives the window's focus is dropped and its in-flight keep run
  is cancelled without running `final`: Qt never delivers the release for a key
  held across an alt-tab, and starting a motion script behind the operator's
  back is worse than stopping in place.
- Script triggers are skipped unless the simulator robot is active and hardware
  access is off. They never run concurrently with an agent turn or an editor
  script; a skipped camera event is not queued, and the first skipped run of a
  script is reported in the log. A `follow = true` camera rule is applied
  directly to the active simulator world instead, so it also works while an
  action script, editor run or agent turn owns the robot.
- Switching targets drops held keys/buttons and pending final actions, cancels in-flight
  keep-mode main runs, and resets the orbit baseline. A dispatched `final` or
  press-mode run stays on its original instance.
- Open **工具 → 事件绑定…** to see the selected instance's rules and skipped
  entries. **复制路径** copies the model/configuration path. Reload (F5) after
  editing a local model; for dnfs, edit the source and refresh the cache with the `pymybot-dnfs` skill (`scripts/dnfs_prepare.py --refresh`) first.
- Legacy dnfs `bindings.toml` (`[[binding]]`) is a fallback only when the
  primary model declares no rules and the primary is selected. To migrate,
  copy each rule into the model as `[[events]]`, keeping its fields unchanged.

## Management console

The GUI exposes the backend surface described in [cli.md](cli.md) and
[mcp.md](mcp.md); it does not duplicate robot logic.

| Entry | What it does |
| --- | --- |
| 设置 | Five tabs — 通用, 模型与预算, 权限, 高级 / MCP, 提示词 (the MCP file field lives in the 高级 / MCP tab): interpreter, structure paths, model endpoint/key variable, timeout, request/tool/history budgets, project-context budget, intent routing, Shell sandbox backend, transcript switch, tool permissions (files, Shell, web, MCP), MCP file, SearXNG endpoint, the driver-error receipt switch (`agent.debug_tool_errors`) and the operator prompt file. The 意图路由 dropdown mirrors `--intent`; the status bar shows the active intent and confidence after each turn. |
| 工具 → 命令面板 | Exposes `check`, `hardware`, `scripts`, `query`, `run`, `sample`, `apply-sql`, `doctor` and `sessions` with dynamic fields, an argv preview, hardware confirmation and the JSON result. It builds argv with the same helper as the GUI's hardware call. |
| 编辑器 tab | Opens and saves `.mt` actions and structure SQL (`*.sql`) files with line numbers, MT/SQL highlighting and unsaved-change tracking. **检查** runs a static CLI check without activation. **运行** sends the saved action to the active virtual robot in `serve` and switches the center pane to **3D 场景**. It needs no model and does not start a second robot. With a structure open, select an action script; the edited SQL must be the active structure, and any saved changes require F5 to reload it. Disable physical hardware before running. **停止** cancels the current script without rolling back completed actions or unloading the simulator. |
| 工具 → MCP 配置 | JSON editor with syntax highlighting, the same `mcpServers` validator as the agent, a server table (environment values hidden), template insertion, formatting and atomic save. |
| 工具 → 会话管理 | Newest-first transcript table with filtering, transcript preview, per-session delete, dry-run/execute pruning, and a folder shortcut. |
| 工具 → 环境诊断 | Renders `pymybot doctor`: interpreter, assets and optional dependencies, colour-coded by status, with copy-JSON. |
| 资源 tab | Structures (`*.sql`), Python/Lua drivers, scripts, skills and source-tree docs in a filterable tree; Markdown is rendered with Qt's Markdown engine, code uses a keyword/comment highlighter. Content is cached by mtime, a `QFileSystemWatcher` debounces reloads, and previews fade in with `QPropertyAnimation`. |
| 停止对话 / 急停 | **停止对话** cancels the running Agent turn. **急停** has no confirmation dialog: it sends `abort`, cancels the turn, calls driver `safe()` hooks and releases hardware. It is best-effort, not a hardware emergency stop. |
| 重试 | Re-sends the last task after an error, cancellation or timeout, disabled while a turn is running. |
| 清空 / 复制对话 | Clear the window transcript (after confirmation) or copy it to the clipboard. |
| 打开会话目录 | Opens `~/.mybot/sessions` in the file manager. |

Loading is incremental: the hardware tree, resource list and transcripts load on
demand or in background threads; stale results are discarded by generation
counters; resource reads are cached until the file changes. Streaming events are
appended only when the transcript is scrolled to the bottom, so reading history
is not interrupted by new tokens.

## First run

1. Install the GUI and agent dependencies (CLI-only environments can omit `gui`):

   ```sh
   python -m pip install -e ".[gui,agent]"
   ```

2. Open **设置** and choose:
   - the Python interpreter (leave empty to use the workspace `.venv` or the
     bundled interpreter);
   - the model, e.g. `openai:gpt-4o`, `openai-chat:my-model`,
     `anthropic:claude-sonnet-4-5` or `deepseek:deepseek-chat`;
   - the base URL only when using a self-hosted OpenAI-compatible endpoint;
   - the **name** of the environment variable holding the API key. The key
     itself is never stored in the settings file;
   - optional **变量覆盖** (`NAME=VALUE`, one per line) for structure
     `Alias`/`Vars` rows. They are applied before activation, passed to every
     agent action, kept in memory for this launch only, and never written to
     the settings file;
   - whether **保存会话转录** is enabled. It is on by default; turning it off
     starts `serve` with `--no-session-log`. `MYBOT_SESSION_LOG=0` in the
     environment still disables transcripts regardless of this checkbox. Use
     **工具 → 会话管理** or `pymybot sessions` to inspect or prune transcripts;
   - the retained history turns and history byte cap (`--history-turns`,
     `--max-history-bytes`);
   - the model context-window (64000 tokens by default), safety-reserve budget
     (`--max-context-tokens`, `--context-reserve-tokens`) and context
     compression, which is on by default and also caps in-flight tool receipts;
   - advanced tool permissions and the MCP configuration file. The JSON editor
     validates with the same loader as the agent and never displays environment
     variable values.

3. Pick the workspace and a structure: a local `*.sql` file, or a dnfs robot
   via the 内容源 fields. The hardware tree and model summary update immediately.

4. Type a task. Tool calls that can move hardware, write files or run shell
   commands show a confirmation dialog; closing the dialog means deny.

## Agent roles

The toolbar's **角色** selector chooses either the global default or a role from
`~/.mybot/roles`. **新建** copies a trusted local prompt baseline and imports the
currently configured Skills/MCP when present. Standard installs do not include
that bundle: set `PYMB_PROMPTS_BUNDLE` before launching the GUI (see
[role setup](roles.md#directory-format)). Role-owned paths replace the Skills/MCP
context fields; the MCP editor and Prompt settings operate on the selected role.
The role name is a saved preference, never a permission grant.

Each successful turn updates the role's resumable model history. Switching roles
preserves both roles' histories. **新对话** clears the selected role's saved
history but leaves the GUI robot and Daemons running; **清空对话** only clears the visible window. See
[roles.md](roles.md) for the format and CLI/JSON-RPC equivalents.

## Runtime prompt management

**设置 → 提示词** lazily opens the selected role's `prompts` library, or the
global runtime library in `$MYBOT_HOME/prompts` when no role is selected
(default `~/.mybot/prompts`). It follows the active prompt source: a local
defaults bundle (`assets/prompts`, overridable with `PYMB_PROMPTS_BUNDLE`) or
the dnfs prompt cache selected at launch (`--dnfs-prompts`, or the robot's
`prompts` reference in the dnfs config; refresh the cache with the
`pymybot-dnfs` skill scripts). There is no separate editable dnfs-node field
in this dialog: the nodes are derived read-only from that config entry.
With a local bundle present, first use copies missing files without overwriting
custom text; with neither bundle nor cached dnfs prompt source, prompt-backed
commands fail closed.

- The layer table shows filename, bytes/limit, modified flag, permissions, mtime
  and status. The role mapping below is the **local bundle** convention: layers
  0/10/100 are read-only in this editor, operators maintain core externally,
  safety 0/100 must match trusted bundled hashes, and only 97/98/99 can be
saved here with backup and a compare-and-swap hash check. A dnfs prompt cache
owns its numbering; the panel lists the cached layers without pinning them to
bundled hashes or assuming those roles, and edits stay in memory only (never
written back to dnfs or the cache).
- **仅补齐缺失** preserves existing text; **恢复全部默认…** requires confirmation,
  backs up the current library, and can recover a corrupt runtime manifest or
  safety layer. The backup location is displayed. These writes take effect
  immediately; cancelling the settings dialog does not undo them.
- Composition preview uses saved layers and the optional operator profile; the
  actual turn additionally includes dynamic project/tool context. USER text is
  hidden in the preview unless explicitly revealed for that preview.
- **自动更新 STATS** controls sanitized host-only statistics, without USER text,
  tool arguments or secrets. It defaults on; `pymybot gui --no-prompt-stats`
  disables it at launch. The preference maps to serve `autoStats`.
- The status bar shows the first 16 SHA-256 characters of the prompt snapshot
  actually used for the turn. A changed hash identifies a different composition,
  not permission to change policy.

Model-proposed updates always open a dedicated `prompt:update_prompt` approval
with the full diff and persistent-change warning. Action/file auto-approval does
not approve them; closing or cancelling means deny. Prompt contents are not copied
into ordinary chat/tool-receipt logs. A failed safety check blocks sending while
leaving the management/restore controls available. CLI equivalents are documented
in [cli.md](cli.md#runtime-prompts); diagnostics validates bundled defaults without
creating a runtime home.

## Approval model

| Toggle | Effect |
| --- | --- |
| 允许硬件 | Opens physical devices / non-loopback HTTP / Shell driver. Confirmed before every turn. |
| 自动批准动作 | Pre-approves action scripts, variable reads and captures for this session. |
| 文件工具 | Exposes `list_files`/`read_file`/`write_file`/`edit_file` inside the workspace. Off by default. |
| 允许文件写入 | Pre-approves file creation/edits; confirmed once per launch. |
| Shell 工具 | Exposes the shell tool; requires file tools. With a local prompt library, usable bubblewrap is required with prompt roots protected read-only: no unisolated fallback, and `off` refuses execution. With dnfs prompts no prompt root is registered, so the shell retains the workspace-cwd fallback (see [security.md](security.md)). |
| 自动批准 Shell | Pre-approves shell commands; confirmed once per launch. |
| 联网工具 | Exposes `web_fetch` and, with a SearXNG endpoint, `web_search`; off by default. |
| 自动批准联网 | Pre-approves web requests; confirmed once per launch. |
| 自动批准 MCP 工具 | Pre-approves external MCP calls; requires an MCP file and is confirmed once per launch. |

Tool availability preferences (文件工具 / Shell 工具 / 联网工具) and budgets are persisted;
approval grants (硬件 / 动作 / 写入 / Shell / 联网 / MCP) and the one-shot task are
**not**. Every launch starts closed, and a restart resets them. The agent still
asks for each tool call unless the matching auto-approval is on.

## Settings file

The GUI reads and writes the same operator configuration file as the CLI,
`serve` and `mcp`:

| OS | Location |
| --- | --- |
| All | `<runtime root>/config.toml` (`$MYBOT_HOME`, else `.mybot` beside the executable/script, else `~/.mybot`) |
| Override | `MYBOT_CONFIG` or `pymybot gui --config FILE` |

Model, endpoint, key-variable name, workspace, module/script roots, per-robot
presets, device bindings and every budget live in that one file (see
[cli.md](cli.md#operator-configuration) for the schema and precedence). The GUI
edits its own keys in place, so comments and `[robots.*]`/`[devices]` sections
written by hand survive a settings save.

A pre-0.6.1 `settings.json` under `%APPDATA%\pymybot-gui`,
`~/Library/Application Support/pymybot-gui` or `~/.config/pymybot-gui` is read
once when `config.toml` does not exist yet and rewritten into `config.toml` on
the next save.

Only preferences are stored. API keys, variable override values, approval
decisions and hardware permissions are never written by the GUI. A failed write
is reported in the log and status bar instead of failing silently.

## Architecture

The window owns no robot logic. It launches one long-lived
`python -m pymybot serve` child and speaks stdio JSON-RPC 2.0 to it. All reader
callbacks are dispatched to the Qt GUI thread. This keeps the UI responsive
during model streaming and hardware work.

Frozen Windows builds prefer the sibling `pymybot.exe` for the `serve` child;
the GUI executable itself has no console. See
[`development.md`](development.md#frozen-builds).

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| “智能体不可用” | Install `.[agent]`; check the interpreter selected in settings. |
| 工作区不存在或不是目录 | `config.toml` 的 `paths.workspace` 指向一个还没创建的目录。先 `mkdir -p`，或在设置 → 通用 → 工作区里选一个已存在的目录；`~` 会展开。 |
| Window opens but no model | Set `MYBOT_MODEL`/API key or configure them in settings. |
| Camera fails on Windows | Close other apps using the camera; some devices require running the app as administrator. |
| “启动中…” forever | Fixed in 0.2.0. On older builds, restart the window. |
| Missing PySide6 | Install `pymybot[gui]` (source checkout: `pip install -e '.[gui]'`). |
| No desktop display | Use `pymybot --no-gui` on headless Linux. |
| Qt xcb platform plugin cannot load | Install your distribution's Qt/X11 runtime libraries, including `libxcb-cursor0` on Debian/Ubuntu. |

## Limitations

- The resource browser is read-only: it previews scripts/docs but does not
  execute an action outside the agent or edit a driver.
- No sampling curves yet; use `pymybot sample` for repeated readings.
- One serve child per window; a restart briefly tears down the hardware session.
- The GUI is a front-end, not a sandbox. The same trust rules as the CLI apply.

## Screenshots

| View | Image |
| --- | --- |
| Entry screen | ![splash](screenshots/gui-splash.png) |
| Main window (streaming chat, permissions, hardware) | ![main](screenshots/gui.png) |
| Command panel (`query` example) | ![command](screenshots/gui-command.png) |
| Settings (model/budgets, permissions) | ![settings](screenshots/gui-settings.png) |
| Resource preview (scripts, skills, docs) | ![resources](screenshots/gui-resources.png) |
| MCP configuration editor | ![mcp](screenshots/gui-mcp.png) |
| Session manager | ![sessions](screenshots/gui-sessions.png) |
| Environment diagnostics | ![doctor](screenshots/gui-doctor.png) |
