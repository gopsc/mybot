# 游侠主角演示（纯视觉动作 + 模拟器专用驱动行走）

本分支已移除物理引擎：动作脚本只写关节动作、只驱动 3D 视觉与快照，不会推动、
倾斜或撞倒机身。游侠使用与真机同构的 **UART + SCSCL 总线舵机** 结构变量
（`UART.py` / `SCSCL.lua` / `Timer.lua`），同时用仅模拟器可用的
`motion` 器件 + `Motion.py` / `Steer.py` 驱动实际位移与转向，不需要
`--allow-hardware`。所有仿真总线路径均为 `sim://hero`。

## 行为

- **动作脚本（SCSCL）**：`left_hip/left_knee/left_foot/right_hip/right_knee/right_foot`
  六路位置只改变 3D 关节角度；`attack.mt` 的双腿下蹲信号会触发纯视觉的
  长矛突刺时间线（`attack_yaw` / `attack_pitch` 大幅后摆蓄力再向前刺出、`waist_pitch` 大幅前倾
  形成突刺弓步；`attack_stance` / `attack_side` 保持 0，长袍、腰带和上身共用胸腔
  枢轴一起前倾，避免肩袖、手臂与躯干脱节或长矛穿模），不产生任何物理效果。
- **视觉内部关节**：`waist_roll` 随左右髋目标差摆动，`waist_pitch` 在突刺时前倾，
  均由 `SimWorld` 的表现层计算并写入 `snapshot().joints`，供
  `[view.articulated_parts]` 分层绘制；`internal = true` 使结构合并时不要求
  对应舵机行。
- **行走/侧移/转向（模拟器专用驱动）**：结构 SQL 声明 `Motion` / `Steer` 表，绑定
  `demos/sim_spider/modules/Motion.py` 与 `Steer.py`，向 `hero.toml` 的
  `motion` 器件（`sim://hero` 上的 I2C 地址 `0x30`）写速度保持量：
  - `motion.forward`：前进速度（m/s）；`hero.toml` 的 `motion` 器件配置
    `step_distance = 0.1`，单次非零写入只移动固定 0.1 米并自动停下；`walk.mt`
    是按住 `w`（`mode = "keep"`）时循环执行的 `@while(1==1)` 持续步态（14 行 × 120 ms
    左右腿交替），每行写 `motion.forward = 0.6` 持续刷新运动，因此按住期间人物
    持续行走；`backward.mt` 使用同一 14 行循环但每行写 `motion.forward = -0.6`
    （绑定到 `s` 的 keep 事件），按住时人物持续向背后方向后退。松开 `w`/`s` 时 keep 事件立即取消循环并调用 `final = "hero/stand.mt"`
    清除 motion / steer 保持，人物马上停下并回到站姿；
  - **方向对齐**：游侠模型以 +Z 为正面，而仿真器运动坐标以 +X 为前进；`hero.toml`
    的 `motion` 器件设置 `heading_offset = 90` 与 `yaw_invert = true`，使
    `motion.forward/right` 与人物视觉前后左右一致，`steer.left` 真正让角色左转；
  - `motion.right`：侧向速度（m/s，正值向人物右侧、负值向左侧，同样受固定
    `step_distance` 限制）；`left-move.mt` / `right-move.mt` 是按住 `a`/`d`
    （`mode = "keep"`、`final = "hero/stand.mt"`）时循环执行的 `@while(1==1)`
    侧移动作（20 行 × 60 ms 左右腿交替抬膝，左移抬左腿、右移抬右腿），每行刷新
    `motion.right = -0.3` / `0.3` 持续刷新运动，因此按住期间人物持续向对应侧移动；
    松开后 keep 事件立即取消循环并由 `stand.mt` 清零侧向保持；
  - `motion.height`：离地高度；
  - `steer.yaw_rate`（或 `steer.left` / `steer.right`）：偏航角速度（deg/s，正值左转）；
    `left-turn.mt` / `right-turn.mt` 仍保留为 `@while(1==1)` 持续转向循环（20 行 × 60 ms
    左右腿交替抬膝，每行刷新 `±100°/s`，`max_yaw_rate = 120`），但 `a`/`d` 已改绑侧移；
  - `motion.stop` / `steer.stop` 可分别一键清零速度/偏航保持；`stand.mt` 会把
    前进、侧向和偏航全部归零。
- **镜头跟随绑定**：`hero.toml` 声明一条 `event = "camera_orbit"`、
  `follow = true` 的绑定（`throttle_ms = 40`、`deadzone_deg = 0.5`）。拖动 GUI 的
  3D 视角时，人物会自动对齐镜头观察方向（世界 `yaw = 180° - CAM_YAW`），镜头始终
  位于人物身后、看到人物背面；`hero_world.toml` 的游侠初始 `yaw_deg = 180`，因此
  默认 +Z 镜头一开始就在主角身后。该转向由模拟世界直接应用，不占动作脚本运行槽，
  因此无论正在行走、后退、侧移、转向还是持矛突刺，人物都会继续随镜头旋转。

## 文件

| 文件 | 作用 |
| --- | --- |
| `hero.toml` | 游侠模型：6 路 SCSCL 腿关节 + 6 个视觉内部关节、`motion` 器件、镜头跟随事件绑定、分层服饰与长矛视觉；无物理求解参数 |
| `hero_sim.sql` | 仿真结构：`sim://hero` UART + 6 路 SCSCL、同一总线上的 `I2C` + `Motion` + `Steer` 表、`Timer beat` |
| `scripts/walk.mt` | `@while(1==1)` 持续行走循环（14 行 × 120 ms 左右腿交替步态，每行 `motion.forward = 0.6`）；按住 `w` 持续向前移动，松开由 keep 事件取消并执行 `stand.mt` 立即停止 |
| `scripts/backward.mt` | 与 `walk.mt` 类似的后退循环：每行 `motion.forward = -0.6`；按住 `s` 持续后退，松开由 keep 事件取消并执行 `stand.mt` 立即停止 |
| `scripts/left-move.mt` | `@while(1==1)` 持续左移循环：20 行 × 60 ms 左右腿交替抬膝（左腿先抬，无同时抬双脚预备动作）+ 每行 `motion.right = -0.3`（按键 `a`，keep 松开停止；实际位移由模拟器 motion 器件提供） |
| `scripts/right-move.mt` | `@while(1==1)` 持续右移循环：20 行 × 60 ms 左右腿交替抬膝（右腿先抬，无同时抬双脚预备动作）+ 每行 `motion.right = 0.3`（按键 `d`，keep 松开停止；实际位移由模拟器 motion 器件提供） |
| `scripts/left-turn.mt` | 保留的持续左转循环：20 行 × 60 ms 交替抬膝 + 每行 `steer.yaw_rate = 100°/s`（当前未绑定按键） |
| `scripts/right-turn.mt` | 保留的持续右转循环：20 行 × 60 ms 交替抬膝 + 每行 `steer.yaw_rate = -100°/s`（当前未绑定按键） |
| `scripts/attack.mt` | 持矛突刺纯视觉动作（3D 场景内点击鼠标右键），不改机身位姿 |
| `scripts/stand.mt` | 回中立站姿并清除 motion / steer 保持（按键 `Space`） |
| `../hero_world.toml` | 场景入口：游侠主实例（`yaw_deg = 180`，默认镜头位于身后）+ 蜘蛛挂载实例（`stand_height = 0.88`） |

## 运行（本地文件系统）

模块路径需同时提供 `tests/fixtures/basic`（`UART.py`、`SCSCL.lua`、`Timer.lua`）
和 `demos/sim_spider/modules`（`Motion.py`、`Steer.py`、`Camera.py` 等）：

```sh
python -m pymybot run --source filesystem \
  --robot demos/sim_hero/hero_sim.sql \
  --world demos/hero_world.toml \
  --input demos/sim_hero/scripts/stand.mt \
  --module-path demos/sim_spider/modules \
  --module-path tests/fixtures/basic
```

`walk.mt` 是 `@while(1==1)` 持续循环脚本，配合 GUI 中 `w` 的 `mode = "keep"` 事件使用：按住持续行走，松开立即取消并执行 `final = "hero/stand.mt"` 停步。

GUI：

```sh
python -m pymybot gui --source filesystem \
  --robot demos/sim_hero/hero_sim.sql \
  --world demos/hero_world.toml \
  --module-path demos/sim_spider/modules \
  --module-path tests/fixtures/basic
```

事件绑定为：`w` 前进、`s` 后退、`a`/`d` 左右侧移、3D 场景内点击鼠标右键持矛攻击、`Space` 回中站立；拖动 3D 视角会通过 `camera_orbit` 的 `follow = true` 绑定让游侠对齐镜头观察方向（镜头保持在身后）。
旧版含 `[physics.biped]` / `backend = "mujoco"` 的模型或场景会被世界校验器
明确拒绝；请使用本目录更新后的文件。
