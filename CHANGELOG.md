# Changelog

All notable changes to the Python reference implementation are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
the project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **GUI 背景音乐。** 进入游戏后循环播放运行时根目录 `bgm/` 下的背景音乐（优先 `百妖行.mp3`，缺失时使用该目录中首个支持的音频文件）；`MYBOT_GUI_BGM` 可指向其他音频文件或设为 `0`/`off` 关闭。开场视频播放期间不叠加，退出游戏时停止并释放播放器；缺少 QtMultimedia 或音频文件无效时静默降级，不影响模拟器运行。
- **柳树道具模型与伏羲数值调整。** 新增 `demos/sim_willow/willow.toml`：约 2.9 m 高的柳树（约为人物 1.6 倍），5 段重叠树干连续衔接、收拢枝条与叶簇、4 组 `sway` 随风微动（周期约 4.6 s），场景中按 `scale = 0.5` 摆放在队伍右侧。`demos/sim_fuxi/fuxi.toml` 的 `[aura]` 调整为 `delay = 5.0`、`radius = 1.6`、`intensity = 4.4`、`heal = 40.0`，`[stats]` 调整为 `max_hp = 225.0`、`attack = 7.0`；配套场景（伏羲居中、两名战士在两侧前排、16 只蜘蛛四排四列并整体前移）位于运行时 `.mybot` 缓存。
- **Opening movie on the GUI entry screen.** If
  `<runtime home>/mv/百妖行.mp4` exists (older `bgm/百妖行.mp4` accepted as a
  fallback; `MYBOT_GUI_SPLASH_VIDEO` overrides, `0` disables), the splash loops
  the movie with audio in an aspect-fitted rounded window and overlays the live
  serve status, progress bar and a `按 Enter 进入游戏` hint. `Enter` (main or
  keypad) is required to enter the game (`进入游戏` button is the mouse
  equivalent); the movie stops on entry or cancel and falls back to the retro
  splash when missing or unplayable. Loading runs behind the entry screen:
  the hidden main window, `serve` child, world and structure are prepared
  (`gui.load` with `preload=true`), but devices, Daemons and the simulator
  clock stay off until entry sends `gui.start`; only then is the game shown.
  Entry is blocked until startup loading finishes: `Enter` is ignored and the
  enter button is disabled (`加载中…`) while loading, then enabled with the
  `加载完成；按 Enter 进入游戏` hint.
  Pure-black bars baked into movie frames are cropped and the window is sized
  to the content aspect; the movie frame is masked to transparent rounded
  corners.

### Changed (game branch: presentation-only simulator)

- **全体角色攻击力与恢复力减半。** 主角、伏羲、弓手、Queen、战士与机关蛛模型的 `[stats].attack`、`[attack].damage` 以及伏羲光环的 `heal` / `damage` 全部减半；同步更新演示场景、运行时 `.mybot` 缓存场景与旧版缓存回退默认值，生命上限、射程、扇形角度与命中率保持不变。
- **大量怪物场景性能优化。** 有腿怪物的 AI 步态改由 `SimWorld` 表现层直接驱动，不再为每只怪物创建独立 MT 脚本线程和 Lua 驱动调用；`SimWorld.scene()` 缓存静态场景描述，`serve` 高频快照不再重复构建整棵实例树；GUI 分层部件变换改用编译后的纯 Python 矩阵求解（`_ArticulatedPlan`），并停用了蜘蛛怪物实例里无用的每 100 ms 仿真相机/视频推流 Daemon。32 只蜘蛛 + 全队伍场景下 serve 进程 CPU 由约 1.2 个核心降到约 0.1 个核心，`set_scene` 变换计算耗时约降到原来的 2/5。
- **尸体可被推动与地面边界约束。** 已死亡的怪物/NPC/主角世界保持冻结（不再自己移动、转向或出招），但其碰撞体仍保留可移动性，可被其他物体推动并传递连锁推动。所有可移动体（主实例、结构化子世界、被推动的尸体及 `motion` 驱动）都受视图地面范围约束：地面为以原点为中心的正方形，半边长取 `[view.floor].extent / 2`，未声明时按 3D 地面网格 `(grid_lines - 1) × grid_step`（默认 21 × 0.2 m，即 4 m 见方）计算；物体按各自碰撞半径内缩，无法走出或被推出地图。碰撞求解迭代上限提高到 64–128 轮，使贴边推动时另一方可移动体充分吸收剩余分离量；同步更新规格文档与回归测试。
- **碰撞质量、伏羲可被推动与连锁推动。** 模型/实例新增可选 `pushable`（默认 `false`，允许无 `motion` 的结构化实例被碰撞推动）与 `collision_mass`（默认取碰撞半径平方），`[[instances]]` 均可覆盖。`sim_fuxi/fuxi.toml` 设置 `pushable = true`、`collision_mass = 0.08`：伏羲可被持续推动但位移远小于普通角色。`SimWorld._resolve_collisions` 改为按 `1 / collision_mass` 分担重叠并迭代求解至接触收敛（不再固定 4 轮），被推动的物体可继续推动其接触的其他可推动物体，形成质量加权的连锁推动；静态实例与道具仍不可移动。同步更新规格文档与碰撞回归测试（伏羲推动、连锁推动、质量继承/覆盖及非法值校验）。
- **定时视觉光环与身体光晕。** 模型/独立世界/实例新增可选 `[aura]` 配置：`delay`（默认 `10.0` 秒）、`duration`（默认 `4.0` 秒）、`radius`（默认 `0.8` 米）、`color`（默认 `amber`，支持 `#rrggbb`）、`intensity`（默认 `2.0`，`0` 关闭）；`[[instances]]` 用行内 `aura = { ... }` 局部覆盖模型值。`delay <= t < delay + duration` 且 `intensity > 0` 期间，`SimWorld.snapshot()` 顶层追加 `auras` 列表（`id`、`primary`、世界坐标、`radius`、`color`、`r/g/b`、`intensity`、`progress`），位置跟随主实例、结构化子世界或静态实例；`fuxi.toml` 默认配置 10 秒延迟、4 秒持续、1.4 米半径、amber、强度 3.2。3D GUI 按 `progress` 分阶段渲染：伏羲身体先被点亮、地面 16 段光圈快速增长并渐隐，随后身体发光升到全强度、局部 `PointLight` 渐亮（按毫米场景单位与 `radius` 校正反平方衰减、满亮度为 `intensity × 3.0`，身体发光系数上限 4.0）向四周物体投射漫反射散射光，并出现半透明发光球成为光源（地面光池保留），最后整体淡出并在结束时清空；`serve.py` 的 `sim.state` 变更 key 纳入 `auras`。光环为纯视觉，不参与碰撞、运动或 AI，Pillow 抓图不渲染。
- **Monster movement plays its walk animation.** For AI-controlled structured
  monsters (`role = "monster"`), the child `Robot` now runs the model's
  forward-key `keep` event script (`key = "w"`, positive `move.forward`) as a
  cancellable visual loop while the monster is moving or turning, then runs the
  rule's `final` script (or restores neutral joint targets if it is missing) on
  stop. Scenes whose structure already declares an `.mt` `Daemon` keep their
  existing animation worker. This fixes spiders sliding in translation without
  leg motion.
- **Horizontal object collisions.** `SimWorld.step` now separates overlapping
  scene actors and static props on the XZ plane with deterministic circle
  colliders. Automatic radii come from visible model primitives times instance
  `scale`; model/instance/prop `collision_radius` overrides them (`0`
  disables), tall camera pillars default to `0.15 m`, and floor markers are
  ignored unless they opt in. Movable primary/structured instances with a
  `motion` device share inverse-square-radius separation and slide along static
  obstacles; static instances are never pushed. This remains presentation-only
  (no height collision, momentum transfer or rigid-body dynamics).
- **Monster pursuit AI and actor roles.** Models/instances accept
  `role = "prop" | "human" | "npc" | "monster"` (hero defaults to `human`,
  Fuxi to `npc`, spider to `monster`) plus optional monster tuning
  `{ speed, turn_rate, stop_distance }` (defaults `0.4`, `90`, `0.45`).
  During `SimWorld.step`, every active structured monster turns toward the
  nearest human/NPC (primary, structured child-world or static instance) using
  its `motion` device orientation frame and approaches until `stop_distance`,
  then stops facing it. Player-controlled scenes can set `role = "prop"`;
  `monster_world.toml` demonstrates the pursuit.
- **Spider character event bindings and diagonal actions.** The spider demo
  `spider_world.toml` now declares `w`/`s`/`a`/`d` system `move` events
  (0.4 m/s forward/backward, 0.2 m/s sideways), `Space` stand, and four
  `combo` diagonal events with dedicated 16-row visual scripts
  (`walk-diag-fl/fr/bl/br.mt`, 0.24 / 0.12 m/s diagonal vector). New
  `backward.mt`, `left-move.mt`, `right-move.mt`, `stand.mt` actions keep
  motion registers out of scripts; `walk-drive.mt` and the Daemon demo remain
  for script-driven compatibility.
- **Diagonal combo bindings and dedicated gait actions.** `[[events]]` adds
  `event = "combo"` with `keys = [..]` for two or more held keys. A matching
  combo overrides its member key rules and owns their `move` vector plus its
  own animation script; releasing one key hands control back to the remaining
  key rule, and only an empty transition runs the combo's `final`. Hero
  `w+a` / `w+d` / `s+a` / `s+d` now trigger dedicated 16-row diagonal scripts
  `walk-fl.mt` / `walk-fr.mt` / `walk-bl.mt` / `walk-br.mt` with combined
  `move` vectors.
- **Event bindings own movement; scripts only animate.** `mode = "keep"`
  key/mouse rules accept `move = { forward, right, yaw_rate }`; the GUI sends
  `gui.move` so the simulator world holds the summed logical velocity while
  held and clears it on release, focus loss, reload or animation script
  failure. `script` may be omitted for movement-only rules. Hero `w`/`s`/`a`/`d`
  bindings use `move`; `walk.mt` / `backward.mt` / `left-move.mt` /
  `right-move.mt` / `left-turn.mt` / `right-turn.mt` / `stand.mt` only drive
  SCSCL servos and no longer write motion/steer registers (`Motion.py` /
  `Steer.py` and register-driven scripts remain available for Daemons).
- **Spider legs and structured instances rest on the floor.** Procedural legs
  fit `dropLength`/`splay` from the world so neutral claws meet Y=0, and
  structured legged instances treat `position.y` as body height clamped at
  least to `stand_height` (both legacy `0` and `0.12` placements stay grounded).
- **Removed the physics engine.** The MuJoCo backend/camera, optional
  `.[mujoco]` extra, `[physics].biped` / `[physics].claw` /
  `[physics.rigid_body]` / `[[instances]].rigid_body` / `chassis_*` / servo
  gain & torque fields, `robot_geometry` / `claws` / `instance_poses` snapshot
  fields, MuJoCo Qt rendering branches and MuJoCo-only demos/tests are gone.
  World specs using those fields fail validation explicitly.
- **Action scripts are visual-only.** Joint targets interpolate and drive the
  snapshot/3D view; they no longer move, tilt, drop or turn the body, and there
  is no gravity, support, friction, contact or collision response.
- **Walking is driven by simulator-only drivers.** The `motion` device
  registers (`forward`, `right`, `yaw_rate`, `height`) are the only source of
  body motion. `Motion.py` / `Steer.py` gained `stop` / `halt` shortcuts and the
  hero (`hero_sim.sql`, `hero_world.toml`) now declares `Motion` / `Steer`
  tables on `sim://hero`; `walk.mt` / `backward.mt` / `left-move.mt` /
  `right-move.mt` carry motion columns, the turn scripts carry steering columns
  and `stand.mt` clears all holds. Visual waist sway and the
  spear-attack internal joints moved into the presentation layer.
- Spider scene demos now use `scripts/walk-drive.mt` (wave gait + motion
  driver); `spider_scene.sql` includes `Motion` / `Steer` tables.
- **Fixed-distance `motion` steps.** The `motion` device has a new
  `step_distance` parameter (default `0.1` m; `0` keeps the old continuous
  hold). Each nonzero forward/right write moves exactly that distance and then
  clears the linear hold automatically, so one key/action press moves only a
  small fixed amount instead of holding the velocity forever. Speed values now
  only control how quickly the fixed step completes. Hero `walk.mt` and spider
  `walk-drive.mt` write `motion.forward` only on the first row (`?` on later
  rows) and clear it on the last row.
- **Hero walks continuously while `w` is held.** `demos/sim_hero/scripts/walk.mt`
  is an `@while(1==1)` loop of the alternating 14-row gait cycle; each row
  refreshes `motion.forward = 0.6 m/s` so the hero moves continuously for the
  whole key hold. `keep` bindings now cancel the in-flight repetition
  immediately on key release and then run the configured `final` finish script
  (`hero/stand.mt`), which clears motion/steer holds and stops the hero at once.
  Window focus loss cancels the keep run without running `final`; switching
  targets also cancels in-flight keep main runs.
- **Hero strafes while `a`/`d` is held.** New `left-move.mt` / `right-move.mt`
  are continuous `@while(1==1)` loops of the alternating 20-row knee-lift
  animation (left leg leads leftward, right leg leads rightward) with per-row
  `motion.right = -0.3` / `0.3 m/s`. The actual sideways movement comes only
  from the simulator `motion` device; the scripts just animate the legs and
  refresh the hold. The `a`/`d` events use `mode = "keep"` and
  `final = "hero/stand.mt"`, so releasing the key cancels the loop immediately
  and clears the lateral hold. The earlier `left-turn.mt` / `right-turn.mt`
  loops remain available as scripts but are no longer bound to `a`/`d`.
- **Hero backward walk.** New `demos/sim_hero/scripts/backward.mt` mirrors the
  continuous 14-row walk loop with `motion.forward = -0.6 m/s` (0.6 m/s
  backward); bound to `s` with `mode = "keep"` and `final = "hero/stand.mt"`.
- **Mouse-button bindings.** `[[events]]` and legacy `[[binding]]` rules now accept
  `event = "mouse"` with `button = "left"`, `"middle"` or `"right"`. Mouse
  rules share `script`, `vars`, `mode` and `final` with key rules, but fire only
  over the 3D scene and consume the matching press/release there so the orbit
  controller stays out of the way; clicks in editors and dialogs keep their
  context menus. The bindings panel lists mouse rules separately and the parser
  rejects duplicate buttons, mixed `key`/`button` fields and camera fields on
  mouse rules.
- **Hero camera-follow binding.** `hero.toml` now declares a `camera_orbit`
  rule with `follow = true` (`throttle_ms = 40`, `deadzone_deg = 0.5`): dragging
  the 3D view aligns the hero with the camera view direction by updating the
  world yaw directly (`pi - orbit_yaw`), so the camera stays behind the body
  and sees its back. `hero_world.toml` starts the hero at `yaw_deg = 180` (and
  the model state matches), so the default +Z orbit camera begins behind the
  hero at launch. Camera `follow = true` rules are native world updates rather
  than one-shot MT runs, so they keep rotating the body while walk/attack/turn
  scripts or editor/agent actions are running. Added the `gui.camera` RPC and
  the `follow` binding field; a `camera_orbit` rule now takes either `script`
  or `follow = true`.
- **Model-direction alignment for `motion`.** New optional `motion` device
  parameters `heading_offset` (degrees, default `0`) and `yaw_invert` (default
  `false`). The hero model (+Z forward) sets `heading_offset = 90` and
  `yaw_invert = true`, so `motion.forward` follows the character's visual
  facing, `steer.left`/`right` match its visual left/right, and register reads
  use the same logical frame.

### Fixed

- **3D 场景 GPU 实例化合批。** `scene3d.py` 与 `robot_scene.qml`：普通实例
  部件改由 `QQuick3DInstancing` 实例表绘制，按「图元/颜色/贴图（含平铺宽度与
  实例缩放后的尺寸）/是否投射阴影」分组，每组共享一个 `geometry`、材质和
  一个 `Model`（`instanceBatch-*`）；实例外壳不再为其创建每部件 QML 节点。
  每帧只对位置、关节或 `sway` 发生变化的实例重算 `world` 矩阵，并仅重写
  受影响的实例缓冲（内容未变时保留原缓冲对象）；带 `aura` 的实例与死亡后
  需要播放倒地/蜷缩动画的实例仍回退到 QML 每部件节点。当前 16 只蜘蛛与
  全队伍场景中，104 个批次 `Model` 替代约 687 个部件节点，QObject 总数由
  4475 降到 2741，离屏 `set_scene` 约 5.4 ms/帧；补充矩阵打包、跨实例合批
  与静止帧不重传缓冲等回归测试。
- **3D 场景每帧刷新优化（多物体卡顿）。** `scene3d.py` 与
  `robot_scene.qml`：`_set()` 缓存上次写入值，未变化的快照属性不再反复
  触碰 QML；实例部件变换改为每实例独立通道（`instanceTransformStore`，
  按 `revision` 订阅并只传递单部件变换），移动的实例只通知自己的部件，
  静态且无 `sway`、关节未变的实例跳过重算；铭牌层从每帧重建 `Repeater`
  委托改为 64 个固定槽位复用 Item，仅更新槽位数据。离屏基准下当前
  16 只蜘蛛与全队伍场景 `set_scene` 从约 46 ms/帧降到约 4–6 ms/帧。
  同步更新光环测试中的伏羲新数值与周期，并补充属性去重、单实例通道与
  铭牌复用回归测试。
- **3D 场景显卡侧负载优化。** `scene3d.py` 与 `robot_scene.qml`：非光环
  实例的部件按「颜色+贴图」共享缓存的 `PrincipledMaterial`（带 `aura`
  的实例仍保留每部件发光材质），减少独立材质与状态切换；按部件尺寸
  （≥ 0.04 m）裁剪阴影投射与接收，眼睛、饰件等小部件不再进入阴影通道；
  主光阴影质量 High→Medium、闪电 Low；场景抗锯齿从 MSAA 改为 FXAA。
  当前 16 只蜘蛛与全队伍场景中，投射阴影的实例部件由 747 个降到 331 个，
  747 个实例部件共用 97 个共享材质（伏羲保留 60 个发光材质）；补充材质
  共享与阴影裁剪回归测试。
- **Portable `.mybot/dnfs.toml` discovery.** `dnfs.toml` is now also found in
  the `.mybot` runtime root beside the executable/script/checkout (not only as
  a bare file beside them or under `~/.mybot`). A configured `dnfs_config` path
  left stale after moving a portable `.mybot` falls back to that discovery,
  and relative `dnfs_config` values resolve against the config root. The GUI,
  CLI, `serve`, prompt loader and dnfs skill scripts share the lookup.

### Added

- Dynamic MuJoCo biped (`[physics.biped]`) for the wayfarer hero: a free-joint
  two-legged body with waist pitch/roll, hip yaw/roll/pitch, knee, ankle and
  wide hidden contact soles, driven by the existing six SCSCL bus servos. The
  backend interpolates SCSCL row targets with velocity feed-forward, sways the
  waist with the hip reference difference, keeps the initial heading with
  internal hip-yaw feedback, and scales fixture masses/gains/contact parameters
  for quarter-scale instances. `[[joints]] internal = true` lets structure
  merging preserve model-only balance joints without adding servo rows.
- `hero.toml` visual rig now pivots the upper body around a waist joint, adds
  ankle pivots matching the foot servo, and poses both hands on a front-held
  spear so the spear and both arms ride the swaying waist as one articulated
  pose during walking.
- New hero `walk.mt` (8 alternating quasi-static steps plus a closing step and
  final stand settle) and `hero_world.toml` now selects the MuJoCo backend.
- Faster hero walk: `walk.mt` uses a 0.84 s step (7 rows, 64 rows total,
  ±13° hip swing with a 60° knee lift over the first 70% of swing) and the
  default biped fixture uses a longer/wider hidden sole (0.80 × 0.50 m) with a
  heavier pelvis and lighter torso/head. The script now walks ~2.53 m at full
  scale (~0.64 m at 0.25 scale) in ~10.1 s, over five times faster than before,
  while keeping the path, heading, waist sway and stand recovery.
- Hero small/fast in-place turns: `left-turn.mt` / `right-turn.mt` (retained
  as scripts; `a` / `d` now drive lateral movement) rotate about ±15° in
  ~1.85 s using only the same six SCSCL servos. The biped backend treats a
  common-mode hip offset above
  `turn_deadband` as a yaw request, cancels it from the physical leg targets
  and turns through the internal hip-yaw joints; the following alternating
  knee lifts re-place each unloaded foot with a torque-limited hip-yaw unwind
  and latch the new heading, so straight walking works immediately afterwards.
- Hero spear attack: `attack.mt` (bound to the right mouse button in `hero.toml`)
  is a ~1.25 s two-handed thrust with a larger visual swing: the presentation
  timeline drives the arms/spear carrier (`strike_aim` / `strike_pivot`,
  shared by both arms and the spear) through a deep backward wind-up
  (`attack_pitch` -14°, `attack_yaw` +10°, `waist_pitch` -8°), a clear forward
  jab (`attack_pitch` 4°, `attack_yaw` -13°) and a strong forward torso lunge
  (`waist_pitch` peak 40°) before recovery. The script squats both knees and the
  presentation layer detects the bilateral crouch to play the timeline. The robe,
  belt and waist wrap now hang from the chest pivot with the upper body, so
  the `waist_pitch` forward lunge leans the whole torso coherently;
  `attack_stance` and `attack_side` stay neutral (no separate torso twist or
  carrier slide). Shirt, sleeves, arms and spear therefore keep their attached
  placement and the shaft clears the torso, robe and legs throughout; both
  hands remain on the spear shaft and walk/turn scripts never trigger the
  attack. (Earlier builds twisted the torso and slid the carrier aside, which
  let sleeves and arms separate from the body and the shaft cross the robe.)
  The hero spear is also thicker (shaft diameter 7.5 -> 20 mm, thicker
  grip/neck/head) with a longer spearhead (tip ~0.29 m higher) while the shaft
  center is raised to keep the same butt ground clearance.

- Simulator UART `sim://` backend and `SCSCL` bus-servo endpoint (`[[devices]] type = "scscl"`):
  structure SQL `UART` + `SCSCL` tables derive the device and station-id bindings, HAL routes
  UART bytes to the simulated FT-SCS protocol endpoint, and the unmodified `UART.py` /
  `SCSCL.lua` drivers build and move joints without `--allow-hardware`. The wayfarer hero model
  gains two kinematic legs (three joints per leg), animated pivots in 3D/MuJoCo visuals, a
  `hero_sim.sql` structure and walk/stand action scripts.
- `[[joints]]` accepts an optional `max_rate` (deg/s) to override
  `[physics].max_rate` for that joint. It applies to leg, gimbal and `aux`
  joints on both the kinematic and MuJoCo backends, survives structure merging
  and instance scaling, and leaves joints without the field on the world
  default.
- Scene primary instances (`primary = "..."`) accept `scale` just like passive
  instances. Scaling a primary scales its 3D geometry, articulated parts, camera
  mount and physics lengths on both kinematic and MuJoCo backends, so the
  default controlled object can be resized without a placeholder body.
- Structure `INCLUDE 'file.sql';` merges another structure declaration in place,
  so a scene wrapper can reuse an existing structure (such as
  `demos/sim_spider/spider_sim.sql`) without copying its tables. A `Daemon`
  target may name a relative `.mt` action script (for example
  `scripts/walk-fl.mt`) and runs it once per tick; structured scene instances
  render with their standing-height offset removed so legged models rest on
  the floor.
- Simulator-only `motion` device (`[[devices]] type = "motion"`, `sim://` bus
  only) lets a structure SQL write the simulated body's forward/lateral speed,
  yaw rate and clearance through ordinary I²C registers. The velocity is held
  across ticks on both the kinematic and MuJoCo backends; `demos/sim_spider/modules/Motion.py`
  and `tests/test_sim_motion.py` show the driver and MT usage. A companion
  `demos/sim_spider/modules/Steer.py` writes only the yaw-rate register
  (`turn` / `yaw_rate`, or `left` / `right` convenience columns) so movement
  and steering can hold independent axes in the same action; `Motion.py` now
  writes only the axes named by the action instead of clearing the others.
- Portable runtime root: when `MYBOT_HOME` is unset and a `.mybot` directory
  exists beside the executable (frozen builds) or the checkout/script, config,
  prompts, roles, sessions and the dnfs cache resolve there instead of
  `~/.mybot`; `MYBOT_HOME` and `MYBOT_CONFIG` still override it.
- `--cached-only` on dnfs-aware CLI commands (including `pymybot mcp`) reuses a
  complete dnfs cache without contacting the server and is mutually exclusive
  with `--refresh`. An incomplete cache still requires a download.
- Event bindings delivered by dnfs per robot: keyboard shortcuts and a
  throttled 3D camera-orbit trigger run local `.mt` scripts through `gui.run`,
  with the live camera yaw/pitch injected as one-shot script variables.
- The GUI lists a robot's event bindings in the settings column: trigger,
  script, injected variables and the camera throttle/dead zone, plus every rule
  dropped at load time with its reason. The rule list was previously invisible —
  the log only counted how many had loaded.
- `mode = "keep"` for key bindings: holding the key repeats the script, but
  only after the previous run ended, so a slow action never queues runs. The
  optional `final` script runs once when the key is released, after whatever
  is in flight ends.

### Changed

- **Cache-only dnfs runtime.** The application no longer contacts dnfs or
  downloads/refreshes content. `pymybot/source.py` (`DnfsSource`) only validates
  and reads the local `$MYBOT_HOME/cache/dnfs/<domain>/<robot>/` snapshot;
  `prompt_dnfs.py` (`DnfsPromptLibrary`) reads a local prompt cache and no longer
  writes edits back. The HTTP client, remote pull/fingerprint/install code and
  prompt fetch moved into the `pymybot-dnfs` skill scripts (`scripts/`). CLI
  `--refresh`/`--cached-only` flags, `pymybot dnfs` subcommands, the GUI
  sync-dnfs menu/button, GUI/editor/command cached-only flags, serve
  `refresh`/`cachedOnly` handling and `tools/publish_sim_spider_dnfs.py` were
  removed; refresh/pull/push/prompt-cache operations run through the skill.
- The GUI reuses a complete dnfs cache as-is at launch instead of syncing:
  activation, chat turns, the editor's 检查 and the command panel read the cache
  without walking the remote tree. Only the **同步 dnfs** menu in the hardware
  panel contacts the server (fingerprint check or forced re-download); a first
  launch with no cache still syncs once.

### Fixed

- Camera-orbit bindings inject the view angles in the orbit frame the 3D
  gimbal already uses, so a head PTU turns the way the view turns; previously
  only the yaw was mirrored and it came out reversed.
- Holding a bound `press` key runs its script once: auto-repeat presses are
  consumed instead of starting runs the busy gate would drop one by one.
- Rules dropped at load time (invalid key, key owned by a menu action or a
  widget shortcut, duplicate camera binding) are logged, and clearing a
  robot's bindings releases the old rules instead of keeping them installed.
- The source distribution includes the operator config, dnfs mapping and
  simulation world templates linked from the documentation index.
- `config.toml` keys that previously reached only one entry point now behave
  the same everywhere: `agent.enable_file_tools`/`agent.enable_shell` turn
  `paths.workspace` into the file-tools directory for the CLI (a config that
  names no directory is a usage error instead of a silently ignored switch),
  `agent.dnfs_prompts` seeds `--dnfs-prompts`, and `agent.debug_tool_errors`
  is settable and persisted by the GUI.

### Removed

- **Agent built-in dnfs tools removed.** The Agent no longer exposes `dnfs_list`/`dnfs_read`/`dnfs_add`/`dnfs_update`/`dnfs_delete`; `--enable-dnfs`, `[agent].enable_dnfs`, the `enableDnfs` serve/GUI switch and the GUI dnfs-tools checkbox are gone. dnfs operations now go through the `pymybot-dnfs` skill and its executable `scripts/` helpers (run via shell/workspace or by the operator). dnfs prompt layers (`--dnfs-prompts`) and `--source dnfs` content loading are unchanged.


## [0.11.2] – 2026-12-13

### Added

- The 3D simulator shows script loading and execution status, as well as
  structure activation progress and errors, without blocking camera controls.
- MT `Parallel` supports opt-in per-path depth, fewer redundant Reflex yields,
  and cooperative waits for software Lua Timers in the CLI, GUI, and Agent.
  Existing defaults remain unchanged.

### Fixed

- The GUI editor runs actions on the active virtual robot and switches to the
  3D scene. Static checks still use the CLI and do not activate devices.
- The Settings dialog opens at a shorter height and scrolls each tab without
  moving the Save and Cancel buttons.
- Loops that otherwise would not yield now let sibling `Parallel` branches run,
  and completed branches release their scheduling state.

## [0.11.1] – 2026-12-13

### Fixed

- The GUI backend activates the selected structure without waiting for an Agent
  turn or a photo. Conversations reuse the running robot, so resetting a chat
  does not interrupt video; switching structures or quitting releases devices.
- `Camera.open_on_build=1` opens the camera before the capture daemon runs.
  Physical devices still require hardware permission; ordinary photos retain
  lazy device opening. Matching loopback video starts reception automatically.

## [0.11.0] – 2026-12-13

### Added

- Structure SQL `INCLUDE 'file.mt';` imports named Reflex definitions without
  running top-level actions. Local script definitions shadow public ones.
- `Daemon(name, target, interval)` schedules a Python/Lua device variable or a
  public Reflex. Existing Lua chunk declarations continue to work unchanged.
- UDP datagram HAL, a Python driver example, a standalone JPEG sender/receiver
  and a Qt preview tab with explicit listening, stale-frame indication and recovery.
- A regular Daemon can capture once and send shared camera frames with VideoStream.
  MT passes only `frame_ref`; ordinary captures still return Base64.

### Changed

- The simulator camera copies only the pose and joint scalars a frame needs
  while it holds the world lock, instead of building the full snapshot there.
  Projection, GL setup and PNG encoding already ran outside the lock; the
  object and scene descriptions no longer run inside it, so a slow frame no
  longer stalls the simulation clock. The rendered result is unchanged.

## [0.10.1] – 2026-12-13

### Changed

- Use white floor tiles with dark seams in the simulator and its camera views.
- A scene entry may choose the physics solver for the whole scene (`[physics]` at
  the top level, `backend` only), so switching between `kinematic` and `mujoco`
  no longer means editing every shared model file. Explicit scene fields override
  the primary model; mass, joints and wiring still belong to the models.

### Added

- Reusable rigid-body models: a model can declare `[physics.rigid_body]` with
  `motion = "static" | "dynamic"`, a shape (`box` / `cylinder` / `sphere`),
  size, centre, mass and friction. Passive instances share the scene's solver and
  may move under contact. Models that declare no rigid body remain visual only.

### Fixed

- Show the first simulator frame without requiring a model switch, including on
  Windows when the selected world uses MuJoCo. The server preloads NumPy before
  blocking on stdin, so the preview no longer arrives before the canvas opens.
- Refresh the simulator when passive objects move even if the robot stays still.
- Keep the orbit camera in place when a new snapshot carries an unchanged scene
  revision, instead of snapping back to the default view.
- Initialize the optional MuJoCo claw tendon and equality sections explicitly, so
  a claw-free model never references unbuildable sections.

## [0.10.0] – 2026-12-13

### Added

- Optional `pymybot[mujoco]` physics backend with scene-level solver selection,
  reusable rigid body models and shared contacts. The default remains `kinematic`.
- Qt renders solved chassis, link and finger transforms. The MuJoCo first-person
  camera renders instances with depth occlusion and requires offscreen OpenGL.
- Paired physical fingers use existing servo channels. Claw snapshots identify
  shared contacts. A regression exercises lifting, moving and releasing a block
  initially placed between the fingers; it does not perform autonomous targeting.

### Note

- Masses, servo gains, torque limits and contact parameters are demonstration
  assumptions. They are not calibrated against a physical robot.

## [0.9.1] – 2026-12-13

### Added

- The simulator's settings and conversation panels can be collapsed independently.
  The 3D view gains the freed width without losing the conversation or draft.

## [0.9.0] – 2026-12-13

### Added

- Simulation scenes can reference existing robot and static model TOML files
  with independent positions and headings. A `primary` instance supplies the
  simulated robot without duplicating its joints or physics in the scene.
  Static instances retain device declarations but do not register devices,
  participate in collisions, or appear in first-person captures.
- DNFS resolves model paths relative to the scene node and downloads and
  validates dependencies before caching them. The spider-and-planters demo
  reuses the existing spider and planter specs.
- Context compression now also trims oversized tool receipts inside a single
  tool loop, preferring to keep the two most recent large text receipts.
  If still over budget, details from recent large receipts and then smaller
  receipts can be omitted while preserving execution status. Full receipts
  remain in the session transcript when logging is enabled. When over budget, camera
  attachments can also be omitted regardless of recency, oldest first. This
  includes attachments PydanticAI puts in a separate prompt part, without
  replacing the corresponding structured tool receipt. New GUI profiles enable
  compression by default with a 64000-token context cap.

### Fixed

- Count active instructions once per outgoing request instead of counting every
  saved instruction snapshot in a multi-step tool loop.
- Estimate recognizable binary image attachments from their dimensions and frame
  count, not their Base64 transport size. The original image still goes to the
  model if the request fits; other binary payloads retain byte-based accounting.
- The 3D scene's gimbal follows the `sim.state` snapshot again. The window uses
  the world-snapshot path and returns before the legacy four-leg path that fed
  the gimbal, so a declared `gimbal_yaw`/`gimbal_pitch` pair stayed at its
  neutral angle while the servos did move. The snapshot now drives both.
- Body, sensor-pod and gimbal placement in the 3D view now comes from the
  world's `[view.body]`/`[view.sensor_pod]`/`[view.gimbal]` position and scale,
  instead of QML constants that only happened to match the spider's spec.
  Moving a part in the spec moves it in the view; the built-in defaults still
  apply to a world that declares no view parts.

## [0.8.0] – 2026-12-12

### Added

- One operator-owned configuration file, `$MYBOT_HOME/config.toml`, shared by
  the CLI, GUI, `serve` and `mcp`, so moving to a new machine no longer means
  repeating flags or re-exporting variables per entry point. It holds the model,
  endpoint, key *variable name*, workspace/module/script paths, per-robot
  presets (`[robots.<name>]`) and per-machine device bindings (`[devices]`,
  overridable with `MYBOT_DEVICE_<NAME>`). Resolution is always CLI flag >
  environment variable > file > built-in default.
- `pymybot config init/show/set/export/import`: annotated template, redacted
  view with warnings, in-place edits that keep comments, a portable export with
  secrets stripped and home paths shortened, and a merge import. Writes that
  would not load are rolled back.
- `--config FILE` and `MYBOT_CONFIG` select another file; `--robot`/`--input`
  may now come from the file, and `doctor` reports its path, warnings and
  plaintext-key status.
- `AgentConfig.api_key` as an explicit opt-in: the environment still wins, the
  file is created `0600`, `config show` redacts it and `config export` strips it.
- An optional `round` column (0..15) on `@Vars` and structure `Vars` rows rounds
  the variable's value itself to that many decimals (0 rounds to a whole number),
  so expressions, Reflex arguments and driver arguments all see the rounded
  number. It is independent of `precision`, which still only affects rendering,
  and an invalid value is rejected at declaration time like `precision`.
- A declarative simulation world spec. `pymybot/world_spec.py` parses and
  validates a TOML world (`spec_version = 1`) that describes the joints, the
  legs, the physics, the HAL devices, the channel bindings, the scene props,
  the camera and the 3D view data. Validation is strict: an unknown key, a
  dangling reference, an out-of-range number, a duplicated id or a repeated bus
  slot is an error, never a warning. The spec carries no code -- component
  behaviour stays in `pymybot.sim` behind a registry, so a remote world cannot
  introduce new behaviour, and a spec may only name a `sim://` bus.
- The simulator reads its geometry from a body shape instead of hard-coded
  four-leg constants. `sim.build_rig()` builds the built-in profiles through the
  same path a loaded world takes, and `sim.build_rig_from_spec()` builds one
  from a spec. The built-in spider world and
  `docs/sim-world-spec.example.toml` are asserted to describe the same world.
- `snapshot()` carries `schema_version` and an `objects` list -- body, legs,
  gimbal and scene props, each with a stable id and a type -- so a consumer
  reads named objects instead of guessing a layout. The `gimbal` field now
  reports the real gimbal joints instead of a value nothing ever wrote.
- A structure SQL is now the authority for a robot's topology.
  `world_spec.py` reads a structure's servos, controllers and buses
  (`parse_structure_topology()`) and merges them into a world spec
  (`apply_structure()`): the joints, the channel bindings and the controller
  addresses come from the structure, the spec supplies the space and the
  physics, and a contradiction between them is an error rather than a guess.
  A physical bus path cannot be simulated, so it needs an explicit `bus_map`
  entry; there is no implicit fallback. A spec may still stand on its own --
  merging is a cross-check, not a requirement.
- A world spec can now reach the runtime. `dnfs.toml` accepts a `world` node
  per robot; it is downloaded with the rest of the subtree, validated before
  it reaches the cache, and used to build the simulated body. The CLI takes
  `--world FILE`, and `session.activate` and `agent.ask` accept a `world`
  path. Without one, the built-in profile still applies.
- The physics reads the body's layout instead of assuming a quadruped. Tilt is
  now a plane fitted through where each leg mounts and how high it supports the
  body, so a three-, five-, six- or eight-legged body, or one whose legs are
  not on the axes, leans correctly. An explicit `support_groups` still wins,
  and the built-in spider declares one, so its behaviour is unchanged. A new
  `physics.model` value `static_support` keeps the chassis on its highest
  support (a body standing on all its legs) alongside the default
  `quadruped_kinematic`, which averages them and lowers the frame as a leg
  lifts.
- The camera and the 3D view read the world instead of hard-coding it. The
  simulated camera draws the props a world declares (a named palette resolves
  the colours) and takes its grid, focal length and pitch limits from the camera
  spec, so the operator decides what the camera sees. The scene receives
  `snapshot()["scene"]` -- the legs, their mounting geometry, their neutral
  angles and the props -- and draws exactly those, so a world with six legs or
  none renders without editing the QML; `schema_version` is now 2.

- A world can now carry the 3D scene a non-robot device needs. `ViewSpec` gained
  `camera_distance`, `camera_height` and `camera_pitch`, so a 14 cm planter and a
  2 m quadruped can each be framed by its own world instead of sharing one
  hard-wired camera.
- Simulated `BME280` and `BH1750` components, plus the `bme280` and `bh1750`
  device types a world spec may declare. Readings are fixed values from the
  spec, because a reading that changes every call can neither be asserted on
  nor reasoned about in a control loop.
- `demos/sim_planter/planter.toml`: a smart planter standing on its own, with
  BME280 (0x76) and BH1750 (0x23) on one simulated bus.
- `demos/sim_spider/spider_world.toml`: the spider's scene as a declaration
  rather than Python. Built with `spider_sim.sql` it reproduces the built-in
  world byte for byte, so a device's structure, its 3D and its `dnfs` entry can
  all live in one place.

### Changed

- Simulation devices are bound to one bus. `sim.build_rig()` attaches the pose
  sensor to `sim://imu`, the servo bank to `sim://servo` and the PCA9685 to
  `sim://spider`, so the same address may serve two buses and a structure that
  reaches for a device it did not declare fails with `sim I2C device is not
  attached: address 0x40 on sim://...` instead of quietly talking to the wrong
  chip. A rig assembled by hand with `SimRig.attach()` still answers on every
  bus.
- The simulation world is shared instead of split. The HAL builds one rig that
  holds the generic devices plus the `sim://spider` PCA9685, and the bus path
  selects the device: `sim://spider` reaches the PCA9685, any other bus
  reaches the generic pose sensor. A command-line run against a `sim://spider`
  structure now moves the joints instead of reporting OK while a read-only
  pose sensor silently swallowed the writes. `SimRig.device("i2c", 0x40)`
  without a path still returns the generic pose sensor; the spider's PCA9685
  is `rig.device("i2c", 0x40, path="sim://spider")`.
- The simulation backend now has one assembly entry point: `sim.build_rig(profile)`
  builds a rig with the `default` (pose sensor plus servo bank) or `spider`
  (PCA9685) device set, and `hal.py` and `serve.py` both build through it
  instead of attaching devices by hand. `default_rig()` and
  `default_spider_rig()` remain as compatibility aliases.
- A simulation device can be addressed by its bus path: `SimRig.attach()` takes
  an optional `path`, and the HAL looks a `sim://` device up by
  `(kind, path, address)` before falling back to the address-only key. Two
  buses may therefore share an address, which is what a loaded world spec
  needs. Existing rigs resolve exactly as before.
- An `@Alias` no longer retargets an `@Action` device or Reflex call written as a
  bare name: `out.test` now fails at header parsing with the required rewrite in
  the message, and the indirection must be written `$(out).test`. A scalar that
  happens to share a device's name can no longer redirect that column silently.
  The device position accepts a literal hardware/Reflex name or a `$(...)`
  expression, and an expression that resolves to a scalar is refused as a second
  hop. Scripts that used the bare form must add the parentheses; aliases in
  expressions, captures and parameter names are unchanged.


- Agent script inventories (`list_action_scripts` and the project context) now
  omit `.mt` files whose name starts with `_`. Such files are Include/Merge
  fragments rather than entry points; they remain readable, runnable by path
  and includable, so a helper script can stay out of the model's menu without
  changing how scripts reference each other.

- A dnfs prompt node keeps its own numbering. Every numbered note is a layer
  and they compose in numeric order, so a node written as `001`..`006` supplies
  all six; a number the built-in order does not name is placed among the named
  slots by its value instead of being ignored. A bundled manifest, which has a
  fixed set of layers with checksums, is unaffected.
- A robot's `prompts` paths resolve from the robot's own dnfs `root`, as its
  structure and scripts already do. A node path no longer depends on there
  being nothing of that name above the root, and a path that only exists from
  the top of the tree still loads.
- A robot's `prompts` entry in `dnfs.toml` may name several nodes, and the
  layers of all of them are used. Two nodes holding a `10-identity` both
  contribute: they are read in the order the nodes are listed, so a shared set
  of layers can come first and a deployment's own after it. Layer ids carry the
  node's position (`1:10`), which is what keeps the second copy from being
  dropped and tells a write-back which node it came from. One node is unchanged:
  its ids stay the plain numbers.
- The GUI no longer has a "dnfs 提示词节点" field. Prompts are named in
  `dnfs.toml` only; the field was a second source for the same fact and it
  silently won over the file.
- A world spec may declare no joints at all, and a structure's `BME280` and
  `BH1750` tables now become simulation devices. The structure stays the
  authority for what hardware exists and where it sits; the world supplies what
  it reads. A sensor the spec also names keeps the spec's bus, so a structure
  saying `/dev/i2c-0` still reaches the `sim://` bus the world opened.
- `pymybot hardware --source dnfs` reports the `world` and `prompts` of each
  configured robot, which it previously dropped.

### Fixed

- Two concurrent dnfs prepares of the same robot could fail with
  `ENOTEMPTY`: one process renamed its build between the other's `rmtree` and
  `replace`, and the loser could also delete the winner's already installed
  identical cache. The fingerprint now travels inside the build, an identical
  snapshot is adopted instead of overwritten, and a replace race is retried.
- The GUI failed to start `pymybot serve` with `[Errno 2] ... '~/mybot-work'`
  when a path in `config.toml` (typically `paths.workspace`) used `~`: the raw
  value was passed to the child process as its working directory. Config paths
  are now expanded when the file is loaded, a quoted `~` from the CLI is
  expanded too, and a missing workspace is reported with the setting to fix
  instead of an interpreter hint.
- A `@Reflex` body that referenced a parameter under a different case than the
  call site failed with a bare `Hardware variable 'ST' is not defined`, which
  read like a missing SQL declaration. Reflex parameters bind by the name
  written at the call site (`Move.st` does not define `$(ST)`), so the error now
  names the reflex, the parameters that call actually bound, and both fixes;
  the grammar reference documents the case-sensitive contract. The shipped
  dnfs `_up-hand.mt` still calls `MoveServo.st` while `_MoveServo.mt` reads
  `$(ST)`; change those two call sites to `MoveServo.ST`.
- The GUI's 上下文摘要压缩 settings never took effect: `serve`'s `agent.ask`
  parameter whitelist omitted `summarizeContext`, `summaryTargetTokens` and
  `summaryKeepRecentTurns`, so every GUI conversation ran with summarization
  off. Over-budget history was then pruned turn by turn (and the pruned list
  saved back to role history) instead of being compressed, silently losing the
  goals, constraints and action receipts the summary exists to preserve. The
  three parameters are now forwarded, validated and part of the conversation
  identity, so changing them reopens the agent like other settings.
- dnfs robots failed to prepare when the GUI hardware refresh and the `serve`
  agent asked for the same robot at once: both staged into one fixed `.tmp`
  directory and one process could delete the other's in-progress build
  (Windows `WinError 5` on the delete-pending name). Each prepare now stages in
  a per-process unique directory, retries the cache replacement briefly, and
  sweeps staging directories older than a day.
- A custom `--base-url` endpoint no longer inherits pydantic-ai's name-based
  Chat Completions profile: a relay serving a `gpt-6.2-*` label had tools
  rejected client-side because the profile described OpenAI's own API. On a
  custom endpoint the model name is now treated as a label.
- `@Parallel` branches that call a Reflex no longer leak the reflex nesting
  counter: the guard restored the depth it saw on entry, but a branch suspended
  inside a Reflex call is not LIFO with a sibling entering its own, so every
  interleaved round left one level behind. Two independent 40-iteration Reflex
  loops then failed at round ~32 with "Circular reflex reference or nesting
  exceeds 32 levels" although the script contains no recursion, and the leak
  survived across runs on the same thread (for example the `serve` worker). The
  guard now counts the layers that are still open: sibling branches count
  toward the same 32-level budget, but the count returns to zero.
- Reactivating a `Robot` after `deactivate()` dropped the injected simulation
  rig: the replacement `HALManager` was built without `sim=`, so every
  `sim://` bus fell back to a fresh `default_rig()` whose 0x40 device is a
  read-only `PoseSensor`. Servo writes were then swallowed as success while the
  shared world and the GUI view never moved. Agent/MCP sessions that deactivate
  and execute again were affected (`serve` recreates the `Robot` instead).
- Agent `web_search` buffered the whole response before extraction, so the
  512 KiB ceiling that `web_fetch` enforces did not apply; a misbehaving
  SearXNG endpoint could exhaust memory. The body is now streamed under the
  same ceiling, and a non-object JSON payload is reported as a search error
  instead of an `AttributeError`.
- `serve` ended its stdin reader on a single non-UTF-8 byte, shutting the
  backend down without any JSON-RPC reply. The line now answers `-32700` and
  reading continues, matching the parse-error path the receive handler already
  documented.
- dnfs `raw` reads (`get_captcha`) skipped the `MAX_RESPONSE_BYTES` check and
  returned a truncated body without an error; the ceiling now applies to that
  branch too.
- `pymybot config export` shortened home paths with native separators, so a
  Windows export emitted escaped backslashes (`~\\robot-work\\spider.sql`) and
  could not be reused on another OS. Home paths now become `~/...` with forward
  slashes on every platform, and the export test builds its TOML input with
  proper string escaping instead of interpolating a raw Windows path.

- The 3D view stays blank until the selected robot's own world has loaded. It
  used to open on the built-in profile and swap a moment later, which on a slow
  source meant a flash of a two-metre quadruped before the planter appeared.
- Picking a robot in the GUI now shows its world at once, through a new
  `sim.preview` call. The only other path that built a world was `agent.ask`, so
  a drop-down choice cost a model call and a tool loop before anything moved.
- The floor grid follows the world's `grid_step`. It was fixed at 200 mm for
  every world, which made a 14 cm planter a speck against grid squares four
  times its width.
- The quadruped's floor markers and camera pillars were hard-coded at its own
  scale and drew over every world; they now come from the world's props, so a
  world that declares none gets none.
- The camera re-frames when the world changes. The orbit controller kept the
  angle and distance the user last dragged to, which belong to the previous
  world's scale and made a planter look like scattered fragments.
- The 3D view no longer undoes the servo mount a second time. The servo driver
  has already applied the calibration and flipped the backwards-wired servos, so the
  angle a joint reports is the physical angle; the view subtracted the offset and
  mirrored the result again, which cancelled the driver out and swung the leg the
  wrong way. A joint is now drawn at the reading minus its neutral.
- The hips turn about a vertical shaft, not a horizontal one, so a hip swings its
  leg across the floor instead of lifting it.
- The scene draws only the legs a world declares. A world with none -- a planter
  -- shows its own parts and no quadruped body, and a part is drawn once rather
  than being wrapped in a second, never-rendered repeater.

## [0.7.0] – 2026-12-11

### Added

- A formalized `.mt` action-DSL compiler that lowers to LLVM IR (in-process JIT and AOT cross-compilation), with a fine-grained front end, static semantic checking, canonical MT-CIR, a standalone C11 edge runtime (JSON and typed HAL receipts) and optional native fast-path helpers.
- Z3-based formal verification of 36 language-level obligations plus CIR and post-O2 LLVM translation checks, with bilingual specifications and benchmark reports.

### Fixed

- CI: native-compiler tests skip when the optional `llvmlite` extra is absent instead of failing, and the Docker image copies the `formal` package so `pip install .` succeeds.

## [0.6.1] – 2026-12-08

### Added

- `@Parallel` runs several action branches in lockstep: each round advances
  every unfinished branch by one matrix row, in source order, so two loops can
  step together instead of one finishing first. Reflex calls interleave the
  same way, each branch runs in its own registry fork (writes merge back when
  the branch finishes), and the whole thing stays single-threaded with a fixed
  rotation, so receipts remain reproducible.
- An unparsable `@Include` file now reports the line number, and
  `MYBOT_INCLUDE_DETAIL=1` appends the parser message for the file's author;
  the default keeps the detail opaque so included files cannot echo content.
- The CLI/GUI agent can read a trusted `.mt` script's source with
  `read_action_script` (static, no approval, available under every intent),
  matching the MCP server. Previously it could run scripts it could not read,
  so it had to ask the operator which gait was symmetric or complete.
- `@Include` / `@Merge` `path` cells now accept `$(...)` text expressions,
  resolved once at expansion time. Only top-level `@Alias` literals (the
  declaring file's own for `@Include`; the spliced main script and included
  files for `@Merge`) and session bindings (`--var`, `--var-env`, agent
  `vars`, which override aliases) are visible; `@Vars`, `@Struct`, block
  locals and fragment-owned aliases are rejected. Resolved paths still pass
  the existing relative-path/symlink sandbox, and the agent freeze snapshot
  contains the literal paths.

### Security

- Agent `web_fetch`/`web_search`: the validated DNS answer is now the
  connection target. Previously the HTTP client resolved the hostname again
  after validation, so a rebinding DNS answer could reach loopback or private
  services. Host header, TLS SNI and certificate verification still use the
  original hostname.

### Fixed

- The agent's project inventory listed only top-level `scripts/*.mt`
  basenames, so subdirectory scripts such as `spider/std.mt` looked absent
  and the model declined to run them even though `list_scripts` could see
  them. The inventory now walks the scripts root recursively and shows
  relative paths; the entry cap rose from 24 to 96 and the byte budget still
  bounds the section.
- The CLI agent ended the whole session, reporting success, when a console
  line was not valid text: `TextIOWrapper.readline` raised
  `UnicodeDecodeError` (a `ValueError`), which was treated as EOF. A backspace
  over a CJK character in a terminal without `iutf8` leaves half a UTF-8
  sequence, so the next instruction was silently dropped. Console input is
  now read as bytes and decoded per line; undecodable input prints a notice
  and asks again (including approval prompts), and only real EOF ends the
  session.
- CLI agent approvals rendered on the wrong line: the turn watchdog kept
  draining stream events while the confirmation waited on stdin, so the
  `→ run_action_script(...)` line was appended to the `Approve ... [y/N]`
  prompt and the answer looked shifted. Stream events are now buffered while
  an approval prompt is open and replayed after the answer; a partially
  streamed text line is closed before the prompt, and a `⇦` result no longer
  joins an open text line.
- Camera capture on a freshly opened device returned the very first frame,
  which webcams usually deliver before auto exposure settles, so one-shot
  captures (every `run`/agent `run_action_script`) were often black. Frames
  are now discarded for `HALManager.CAMERA_WARMUP` (1 s) after opening, bounded by
  the capture timeout and cancellable; an already open stream is unaffected.
- Agent receipts for requests that provably did not run now carry the reason
  (SQL syntax, argument validation, path or permission refusal) instead of a
  generic "not executed" line, so the model can correct itself rather than
  retrying blind. Dispatched failures stay deliberately vague.
- `pymybot mcp` crashed at startup (`Server` has no `list_tools`) once the
  agent extra was installed: `pydantic-ai-slim[mcp]` pulled fastmcp-slim 4,
  which requires mcp>=2.3, while the server targets the 1.x contract. The
  agent extra now pins `fastmcp-slim[client]>=3.3,<4`.
- Asset resolution: a source-tree `assets/<kind>` directory that holds only
  bytecode caches (for example a leftover `assets/modules/__pycache__`) no
  longer shadows the checkout's `modules/`, `robots/` or `scripts/`. It made
  every bundled driver unresolvable. `/assets/` is now git-ignored.
- `test_splash_can_be_disabled` skips without PySide6 instead of failing on
  base installs.
- `test_camera_fresh_open_discards_warmup_frames` asserted the exact packet
  count of a live frame. Windows ticks `time.monotonic()` at ~15.6 ms, so the
  fake stream's 0.5 ms live wait is unobservable and the capture read a few
  extra frames. The assertion is now a bound that still proves an open stream
  does not repeat the warmup.

### Changed

- The ruff gate in `pyproject.toml` (used by CI and `make lint`) also checks
  unused imports/variables, exception chaining and side-effect-only
  expressions.

## [0.6.0] – 2026-12-06

### Added

- dnfs tree-notes client (`pymybot.qsont_notes`): the `ca` auth API and the
  `dnfs2` notes API, plus a two-way file mirror (`pull_tree`, `plan_push`,
  `push_tree`). Transport bypasses system proxies and refuses redirects.
- Pluggable content sources (`pymybot.source`): `--source dnfs` loads a robot's
  structure SQL, drivers and action scripts from a `dnfs.toml` manifest instead
  of the filesystem. Only the drivers the structure instantiates (plus shared
  `lib/` modules, their Lua `require` closure and all Python drivers) are
  downloaded; an `(id, updated_at)` fingerprint caches the tree and an
  unreachable site falls back to the last cache.
- `pymybot dnfs list/init/groups`: inspect or scaffold `dnfs.toml` and read the
  remote tree.
- Agent dnfs tools `dnfs_list`/`dnfs_read`/`dnfs_add`/`dnfs_update`/`dnfs_delete`
  (`--enable-dnfs`); every add/update/delete requires host approval.
- Agent prompt layers can load from a dnfs node (`--dnfs-prompts`, or the
  per-robot `prompts` key in `dnfs.toml`): numbered children compose in order
  with no hash verification; the cloud stays read-only during a run and
  in-memory edits (prompts and automatic STATS) flush back on a clean exit.
- `--debug-tool-errors`: opt-in, bounded, sanitized driver-error reason on
  stderr and in the executed tool's receipt.
- `serve`/`gui`/`mcp` accept the same dnfs source, prompts and debug options.

### Changed

- The bundled `prompts/` assets were removed from the repository; prompt layers
  are served from dnfs. A `tests/fixtures/prompts` bundle plus the
  `PYMB_PROMPTS_BUNDLE` override keep the test suite runnable.
- Tests that need the migrated `modules/`, `robots/` and `scripts/` assets are
  skipped when those directories are absent (`tests/known_missing_assets.txt`).
- Version bumped to `0.6.0` (plain SemVer; earlier releases carried a `+plus`
  local-version suffix).

### Security

- When prompts load from dnfs, the safety prefix/suffix layers are no longer
  hash-verified; tamper detection is intentionally disabled by operator choice.

## [0.5.0+plus] – 2026-11-26

### Added

- Block-level lexical scope for MT scripts: `Alias`/`Vars`/`Struct` may be
  declared at the top level or inside any Action/control/Reflex body.
  Declarations are hoisted and registered atomically per body, shadow outer
  names (including Structs), and are restored on exit, including errors and
  cancellation; driver/daemon/flow references cannot be shadowed.
- Double-quoted MT cells: whitespace, `;` and `#` inside quotes no longer
  delimit cells. Quotes must close on the same line (`\n` for newlines);
  unterminated strings fail at parse time.
- `pymybot discover`: read-only host UART/FTDI/I2C/SPI enumeration with
  ready-to-use structure SQL hints. Nothing is opened unless `--probe` is
  set, and probing only opens and closes serial ports without writing.
  Ships with `Dev_enum`/`I2C_scan` drivers, `dev-enum`/`i2c-scan` examples
  and virtual fixtures.
- `pymybot assets list/read`: read-only browsing of bundled
  robots/modules/scripts assets with traversal/suffix guards.
- `--robot`/`--input` fall back to the bundled asset roots when a relative
  name does not exist relative to the current directory.

### Fixed

- Include/Merge resolution: a `Merge` inside an included fragment now
  resolves relative paths against that fragment's own directory instead of
  the entry file's directory.
- HTTP loopback gate: `localhost` must resolve to loopback addresses only,
  the resolved addresses are pinned for the actual connection (DNS rebinding
  and TOCTOU resistant, Host/TLS identity preserved), and environment proxies
  are bypassed so they cannot forward loopback-allowed requests elsewhere.
- `security.read_file` rejects files swapped or modified mid-read using
  `O_NOFOLLOW` plus identity/size/timestamp comparisons before open, after
  open and after reading.
- Abort lifecycle: `safe()` gets a bounded window per candidate driver
  instead of one fixed total; stops during activation or hot SQL now run
  `abort()` with `safe()` hooks and latch the robot; metadata collection for
  `read`/`safe`/`destroy` observes the operation budget; hot-deleted daemons
  retain device ownership until their workers exit.
- Driver sources are read with the 8 MiB ceiling enforced; SQL scripts with
  more than 10,000 separators are rejected.
- `pymybot new` refuses to generate into package/skill directories (including
  symlink aliases), paths escaping the workspace, non-file targets and
  hard-linked files; printed follow-up commands include `--module-path`.
- HAL `shell_run` no longer kills an already-cleaned process tree twice.

## [0.5.0] – 2026-11-02

### Added

- GUI script/structure editor tab: opens and saves `.mt` actions and
  `robots/*.sql` structures with line numbers, MT/SQL highlighting and
  unsaved-change tracking. **检查** runs the static check without activation
  (`check --robot` for a structure, `check --robot --input` for an action);
  **运行** executes through the same one-shot CLI child, stays virtual-only
  unless **允许硬件** is confirmed, renders the JSON receipt and can be stopped.
  With a structure open, choose an action script to run against it. It does not
  touch the agent's long-lived `serve` session, and it follows toolbar structure
  and workspace context changes.
- First-class best-effort abort: `Robot.abort()`, optional driver `safe(data)`
  hooks (Python and Lua), and `abort` / `session.abort` / `agent.abort` serve
  methods. The GUI adds a red **急停** button without a confirmation dialog.
  Abort sets the stop flag before waiting, calls `safe()` in reverse activation
  order with a fresh bounded budget, then destroys drivers and latches the
  robot. It is not a hardware emergency stop.
- `pymybot new NAME` generates a runnable structure SQL, MT action and Python
  driver skeleton without touching hardware.
- Struct, object and array values can be used directly as text parameters and
  captured into Alias variables as compact JSON; field selection still returns
  text/number/bool, while arithmetic, logical operators and Reflex arguments
  continue to reject containers.

### Fixed

- The Lua runtime now falls back to standard Lua when the `lupa` wheel has no
  `luajit21` module (notably macOS arm64). Python drivers keep working; Lua
  drivers that depend on LuaJIT FFI/HAL report a clear error, and `doctor`
  warns instead of marking the base install unhealthy. The macOS CI smoke uses
  the pure-Python `Time` driver for the same reason.

## [0.4.1] – 2026-10-31

### Changed

- Modernized the desktop GUI theme and splash screen; refreshed the robot
  branding assets and startup animation.

## [0.4.0] – 2026-10-31

### Fixed

- The headless Docker image copies `prompts/`, so the packaged defaults are
  present and validate; the Docker CI job now fails when `doctor` is unhealthy
  or the prompt bundle is incomplete.
- Keep legal 32-level `if`/`while` nesting executable through Agent/serve/MCP
  snapshots: freezing a control body no longer adds an extra `@Action` wrapper
  around its sole nonempty matrix. Empty blocks and adjacent matrix boundaries
  remain intact, and the original nesting limit is unchanged.

### Added

- Runtime prompt layers with bundled Markdown/JSON defaults for source, wheel,
  PyInstaller and Nuitka: `pymybot prompts list`, missing-only refill and confirmed,
  backed-up full restore, including recovery from corrupt runtime safety/manifest
  files. `doctor` validates bundled manifest/safety hashes without creating a home.
- Safety layers 0/100 pinned to trusted hashes, operator-only core, and dedicated
  per-call approvals for agent SOUL/USER/STATS updates with CAS, backups and audit
  hashes. Automatic sanitized host-only STATS can be disabled with
  `--no-prompt-stats`, GUI settings or serve `autoStats: false` (default true).
  GUI prompt management shows layer state and the composed prompt's short hash.
- Named, top-level `@Reflex(name)` blocks called through `reflexName.parameter`
  headers, including aliases and dynamic headers. Reflex and Action bodies can
  mix matrices with nested Action/if/while blocks. Reflex-root Alias/Vars defaults,
  typed arguments and all inner captures (including global Struct writes) are
  isolated per call; outer captures explicitly read the final device result.
  Recursive calls share execution, cancellation and output budgets with a
  32-level limit. See the MT scripting reference, section 7.
- Standard MCP over stdio (`pip install pymybot[mcp]`): `pymybot mcp` exposes
  the controller to Claude Desktop, Cursor and other MCP clients. It is
  read-only by default, reuses `RobotExecutor` receipts and fault latching, and
  publishes trusted `.mt` scripts and skills as resources. Physical hardware
  still requires `--allow-hardware` plus `--allow-execution`.
- The agent can call operator-configured external MCP servers via
  `--mcp-config` (Claude Desktop/Cursor `mcpServers` shape), with per-call
  approval, bounded results and `unknown` receipts on transport failures;
  `--allow-mcp-tools` pre-approves a session. `agent.ask` accepts `mcpConfig`,
  `allowMcpTools` and `historyTurns`, and the GUI stores an MCP config path.
- `--history-turns` exposes the retained-turn budget (1–20) instead of the
  previously fixed 6.
- The GUI now exposes the full backend surface: tabbed settings (model/budgets,
  permissions, MCP), workspace file tools, file writes, shell and MCP
  auto-approval, history-turn/byte budgets, a command panel for the one-shot
  CLI commands, an MCP JSON editor that reuses the agent validator, a session
  manager (filter/view/delete/prune), environment diagnostics, and a lazy
  resource browser with Markdown preview, syntax
  highlighting and mtime-based caching. Streaming only auto-scrolls when the
  transcript is at the bottom; retry, clear and copy actions were added.
- The GUI opens with a retro entry screen (`pymybot/gui/splash.py`): SVG robot
  logo, animated scanline and grid, live `serve` boot status, indeterminate
  progress and an `进入控制台` button (Enter/Escape shortcuts, fade-out into
  the main window). Set `--no-splash` or `MYBOT_GUI_SPLASH=0` to skip it; the
  main window and About dialog share the same branding asset.
- Agent prompt composition combines manifest-ordered runtime layers with an
  optional operator `--prompt-file`, explicitly untrusted project inventory and
  runtime guidance, bounded to 128 KiB. The inventory
  (`pymybot/agent_context.py`) lists workspace entries, structures, scripts,
  drivers and skills, is mtime-cached and bounded by `--context-bytes`
  (default 4096, 0 disables). `serve.agent.ask` accepts `promptFile` and
  `contextBytes`, and the GUI exposes both under 设置.
- Intent routing (`pymybot/agent_intent.py`) classifies Chinese/English requests
  as chat, inspect, control, author or diagnose before each model request. It
  narrows the tool allowlist and request/tool budgets, unions tools for mixed
  requests, leaves keyword-free messages unrestricted, and rejects out-of-intent
  tool calls with a structured not-executed receipt. `--intent`, the GUI
  dropdown and `serve.agent.ask` expose the mode; results carry intent metadata.
- Shell sandbox (`pymybot/sandbox.py`): `--sandbox auto` probes bubblewrap.
  Agent prompt protection requires it and refuses unisolated fallback, including
  on Windows or with `off`. The profile mounts the host read-only, keeps prompt
  roots read-only inside the writable workspace, clears the environment, and
  unshares network, PID, IPC and UTS namespaces. `doctor` reports availability,
  shell receipts include `sandbox`, and GUI/serve/CLI expose the mode. Standalone
  workspace APIs without protected roots retain the legacy workspace fallback.
- Opt-in web tools (`pymybot/agent_web.py`, `pip install pymybot[web]`):
  `--web` adds `web_fetch` (HTTPS, SSRF private/loopback/link-local checks,
  three re-validated redirects, text-only content, 512 KiB/16k-char caps) and
  `web_search` when `--search-endpoint` names a SearXNG instance. Approval is
  per call unless `--allow-web`; `serve.agent.ask` accepts `enableWeb`,
  `allowWeb` and `searchEndpoint`; the GUI exposes all three. No provider means
  no search tool, and results are never fabricated.
- Harness reliability: a turn blocks the fourth identical tool call with a
  structured `not_executed` receipt and a `loop_guard` transcript event instead
  of replaying a stuck loop. `tests/test_agent_harness_eval.py` is an offline
  matrix covering intent gating, the loop guard, prompt/context injection and
  the web/sandbox surfaces.
- The resource browser indexes structures (`robots/*.sql`) and Python/Lua drivers
  (`modules/**/*.py`, `modules/**/*.lua`) alongside scripts, skills and docs, watches roots with
  `QFileSystemWatcher` and reloads after a 400 ms debounce.
- `pymybot sessions --delete ID --yes|--dry-run` deletes named transcripts
  safely (repeatable; never follows links or removes an active session).
- Structure `Alias`/`Vars` rows can be overridden with `--var`/`--var-env`
  before activation, so drivers that authenticate during `build()` receive
  values supplied at run time. `--var` now applies to every command that loads
  a structure and to agent mode (operator bindings also reach every
  `run_action_script` call). `serve` accepts `vars` in `session.activate` and
  `agent.ask`, and the GUI exposes a runtime-only “变量覆盖” settings field.
- Qsont supports `op=create` with `device=0`, and the register, create-device
  and push/pull samples now share `robots/qsont.sql`. First-time account
  registration stays manual because activation logs in before any action runs.

### Changed

- `smbus2` is now a base dependency on Linux, so `/dev/i2c-*` works after a
  normal install instead of requiring the `linux` extra. `spidev` stays opt-in
  because most Linux/Python combinations build it from source. `doctor` now
  reports both before a driver open fails, and treats a missing `smbus2` as
  unhealthy while `spidev` stays a warning.
- Pin the MCP SDK to `>=1.30,<2`. SDK 2 renamed the low-level `Server` callbacks
  and `McpError`, which breaks the `pymybot mcp` stdio server; Dependabot now
  ignores major MCP bumps until the adapter is ported. The agent-side client
  keeps working with either SDK version.
- Migrate the desktop GUI from Tkinter to PySide6 (Qt 6), retaining the serve
  protocol, streaming chat, settings and per-tool approvals. Install the `gui`
  extra for desktop use; CLI-only installations do not require Qt.
- GUI tests run offscreen; test and packaging extras include PySide6.
- GUI responsiveness: hardware refreshes are debounced (140 ms), command-panel
  runs use `QThreadPool` instead of a raw thread, resource reloads are debounced
  and previews fade in, and session timestamps parse with `datetime.fromisoformat`
  instead of manual slicing.
- `$alias` cells may now fill structure columns; previously only `$vars`
  scalars were accepted, which blocked Alias-based credential injection.

### Removed

- **BREAKING:** Duplicate top-level Lua drivers for I2C, SPI, UART, Camera and
  HTTP are removed; the corresponding `.py` drivers are now the only built-in
  implementations. Custom module roots that explicitly load these deleted
  `.lua` files must use the Python equivalents. Lua chip drivers, Lua HAL
  adapters, virtual device models and Lua daemons remain supported.
- **BREAKING:** MT `@Trigger` parsing/execution and the unnamed `@Reflex` table
  syntax with a `name` column are removed and rejected at parse time, without
  compatibility support. Migrate to `@Reflex(name)` and ordinary Action calls;
  SQL structure triggers and their reference protections remain unchanged.
- The unmaintained Cangjie and C++17 + Rust implementations, their CI jobs,
  Dependabot Cargo updates, issue/PR edition fields and edition-specific docs.
  The shared Lua drivers keep working; only their legacy framework header was
  renamed.

## [0.3.1] – 2026-10-26

### Added

- Session transcripts for `agent` and `serve`: `~/.mybot/sessions/<id>/` holds
  `meta.json`, `transcript.jsonl` and content-addressed images, with per-event
  and per-session size caps. Disable with `--no-session-log` or
  `MYBOT_SESSION_LOG=0`; `MYBOT_HOME` moves the root. Ported from the archived
  `release` prototype without its built-in endpoint.
- `pymybot sessions` lists transcripts newest-first and can prune them with
  `--keep N [--older-than DAYS]`; deletion requires `--yes`, and `--dry-run`
  previews it. The newest N sessions are always protected and symlinks are
  never followed.
- GUI settings toggle for session transcripts; turning it off starts `serve`
  with `--no-session-log`.
- Nuitka standalone builds are recognised as frozen (`paths.frozen()` checks
  `__compiled__`), so asset lookup, console hiding and the GUI's `serve` child
  behave as in PyInstaller builds.
- The Windows release bundle now installs `.[camera]` and collects PyAV, and the
  release workflow verifies that `doctor` reports `av` as importable before
  publishing.
- Reference for the generic `scripts/Camera.mt` action and `robots/camwin.sql`.

### Changed

- An “unknown outcome” receipt now names the failure class, and a failure after
  dispatch prints its exception type (never the message) to stderr.
- A missing agent dependency names the module that failed to import.
- Repository layout: community files moved to `.github/`, the English README to
  `docs/README.en.md`, the roadmap to `docs/roadmap.md`, and completed migration
  notes to `docs/history/`. Root-level files are now limited to build entry
  points, licensing and the main README.
- The CI helper moved from `scripts/ci_smoke.py` to `tools/ci_smoke.py`, so
  `scripts/` contains only MT action examples. Lint and packaging now include
  `tools/`.
- Packaging includes the moved docs and tools in the sdist; the Windows bundle
  and Docker image no longer carry community files they cannot display.
- Release tags must now match both `pyproject.toml` and `pymybot.__version__`;
  beta/RC tags are published as GitHub prereleases. This makes the manually
  built `v0.3.1beta` asset superseded by a reproducible `v0.3.1` release.

### Fixed

- `pymybot serve` no longer aborts at interpreter shutdown with
  `_enter_buffered_busy` when a client sends `shutdown` but keeps stdin open.
  The JSONL reader uses raw `os.read`, so a daemon thread never owns the
  BufferedReader lock during finalization. A final request without a trailing
  newline is still processed at EOF.
- `pymybot sessions --prune` skips the newest `--keep` sessions, sessions whose
  process is still alive on POSIX, symlinks and malformed directories.
- Saving GUI settings no longer restarts `serve` unless the workspace,
  interpreter or transcript preference actually changed.
- DirectShow cameras listed as `(none)` by some FFmpeg builds are recognised via
  the video-input category GUID.
- Windowed builds without console streams no longer fail on the first `print`.
- The README edition table reports the actual C++17 + Rust version (`0.1.0`)
  instead of `1.x`.
- Session-transcript wording no longer promises that tool output can never
  contain secrets; API keys in environment variables are not read, but
  operator-supplied content is logged.

## [0.3.0] – 2026-10-26

### Added

- `--max-history-bytes` for agent conversations (64 KiB–64 MiB, default 4 MiB).
  The byte budget is provider-independent and prunes complete turns only, so a
  context-length rejection no longer requires guessing a model’s window (closes
  #10).

### Changed

- Documentation now describes context handling and the explicit history budget.

## [0.2.0] – 2026-10-26

“Open-source ready” release. The Python reference edition, documentation,
packaging and automation were consolidated into a reproducible monorepo.

### Added

- Multi-language monorepo layout: Cangjie and C++17 + Rust editions now live
  under `implementations/` with their own build systems, tests and docs.
- Complete project documentation: architecture, CLI, GUI, development, testing,
  release, versioning, security and FAQ guides.
- Community health files: `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`,
  `SECURITY.md`, `SUPPORT.md`, issue forms and a pull-request template.
- `pymybot doctor` for environment/dependency/asset diagnostics and
  `pymybot --version`.
- Optional `precision` column for `@Vars` scalars (structure SQL and MT),
  controlling the rendered decimal places without changing expression math
  (closes #4).
- Reproducible release workflow for sdist, wheel and Windows GUI artifacts,
  with SHA-256 checksums.
- Windows `camwin.sql` and generic `Camera.mt` examples.
- Real GUI screenshot in the README.

### Changed

- Default branch remains `gui-mybot` for now; renaming it to `main` requires
  repository-owner/admin access and is tracked as maintenance.
- GUI is the default entry point; `--no-gui` keeps the terminal experience.
- Python, GUI and agent dependencies updated to current compatible releases.
- README rewritten around the three entry points, architecture and
  multi-language editions.
- CI now runs Python 3.11–3.14 on Linux, plus Windows, agent, wheel and
  quick-start gates; duplicate push/pull-request runs were removed.

### Fixed

- GUI could stay on “启动中…” forever when a restart was requested while the
  `serve` child was still starting; the stale client is now stopped and the
  replacement launch is deferred until cleanup completes.
- GUI restart during a running turn left `busy`/`turn_id` set and the composer
  permanently disabled.
- Frozen builds now resolve bundled assets and the sibling CLI launcher through
  `pymybot.paths` instead of assuming a source checkout.

### Security

- Withdrew the `gui-v1` binary release that contained an unpublished source
  tree and a shared built-in API key. Releases are now built from a tagged
  public commit and publish checksums.
- Documented the trust model: operator-approved tools, no sandbox claims, and
  explicit confirmation for hardware/file/shell actions.
- System prompts remain operator-owned; remote/model prompt replacement is
  rejected by design (closes #5).

### Removed

- Obsolete long-lived implementation branches (`pymybot`, `cangjie`,
  `cangjie_new`, `cpp_rust_agent`); their history is preserved under
  `archive/*` tags and their code is available in `implementations/`.
- The undocumented `session_log.py` behaviour from the `gui-v1` binary. The
  source tree does not persist conversation transcripts.

## [0.1.0] – 2026-10-18

Initial public Python edition.

### Added

- Three-layer script model: structure SQL, Lua drivers, MT action scripts.
- Lupa/LuaJIT runtime with a restricted bootstrap and instruction budget.
- 45 migrated chip drivers plus Qsont, Shell, Timer, Relay, Servo and H03ARR.
- Virtual bus, register maps and no-hardware end-to-end fixtures.
- PydanticAI agent with approval-gated tools, budgets and confirmation flow.
- `serve` stdio JSON-RPC 2.0 backend for IDE/front-end integration.
- HTTP bus, PyAV/Pillow camera pipeline, UART/I2C/SPI HAL.
- Tkinter GUI with agent chat, tool approval dialogs, settings and logs.
- Linux/Windows CI, wheel/sdist smoke tests and README quick-start checks.

[0.4.0]: https://github.com/gopsc/mybot/releases/tag/v0.4.0
[0.3.1]: https://github.com/gopsc/mybot/releases/tag/v0.3.1
[0.3.0]: https://github.com/gopsc/mybot/releases/tag/v0.3.0
[0.2.0]: https://github.com/gopsc/mybot/releases/tag/v0.2.0
[0.1.0]: https://github.com/gopsc/mybot/releases/tag/v0.1.0
