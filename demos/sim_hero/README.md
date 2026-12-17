# 游侠主角演示（纯视觉动作 + 模拟器专用驱动行走）

本分支已移除物理引擎：动作脚本只写关节动作、只驱动 3D 视觉与快照，不会推动、
倾斜或撞倒机身。游侠使用与真机同构的 **UART + SCSCL 总线舵机** 结构变量
（`UART.py` / `SCSCL.lua` / `Timer.lua`）；位移与转向由模拟器系统事件绑定
（`hero.toml` 中 `move = { forward / right / yaw_rate }` → `gui.move`）直接
保持 `motion` 器件速度，脚本只做视觉动作，不需要 `--allow-hardware`。
所有仿真总线路径均为 `sim://hero`。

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
- **行走/侧移/转向（系统事件位移 + 纯视觉脚本）**：`hero.toml` 的 `[[events]]` 在
  `mode = "keep"` 规则上声明 `move`，由模拟器系统通过 `gui.move` 直接保持/释放
  `motion` 器件（`sim://hero` 上的 I2C 地址 `0x30`）的逻辑速度；事件脚本只驱动
  6 路 SCSCL 舵机做视觉动画，不再写 `motion.*` / `steer.*` 列：
  - `w`：`move = { forward = 0.6 }` + `walk.mt`（14 行 × 120 ms 交替步态循环）；
    `s`：`move = { forward = -0.2 }` + `backward.mt`；松开/失焦/重载/脚本失败时
    系统立即清零速度保持，keep 规则还会取消循环并运行 `final = "hero/stand.mt"`
    回到站姿；
  - `a` / `d`：`move = { right = -0.1 }` / `{ right = 0.1 }` + `left-move.mt` /
    `right-move.mt`（20 行 × 60 ms，左右腿交替）。侧移速度与抬膝幅度共同控制视觉髋部侧摆，领步腿向移动方向迈出，踝部反向补偿侧倾；
  - **斜向组合事件**：同时按住一个上下键和一个左右键触发 `event = "combo"`
    独立事件，优先接管成员键的位移与专属动画：
    - `w + a` → `walk-fl.mt`、`move = { forward = 0.2, right = -0.1 }`
    - `w + d` → `walk-fr.mt`、`move = { forward = 0.2, right = 0.1 }`
    - `s + a` → `walk-bl.mt`、`move = { forward = -0.2, right = -0.1 }`
    - `s + d` → `walk-br.mt`、`move = { forward = -0.2, right = 0.1 }`
    斜向脚本为 16 行 × 90 ms 的交替斜步，领步腿先抬膝，支撑脚沿前后轴每帧反向补偿约 18 mm；
    松开其中一个键立即切回仍按住的单键动作，松开组合内最后一个键才回站姿；
  - `left-turn.mt` / `right-turn.mt` 保留为 20 行 × 60 ms 纯视觉循环；绑定转向时在
    事件里配 `move = { yaw_rate = 100 }` / `{ yaw_rate = -100 }`（正值左转，受
    `max_yaw_rate = 120` 限制），当前 `a`/`d` 已改绑侧移；
  - **方向对齐**：游侠模型以 +Z 为正面，而仿真器运动坐标以 +X 为前进；`hero.toml`
    的 `motion` 器件设置 `heading_offset = 90` 与 `yaw_invert = true`，系统
    `gui.move` 与旧 `Motion.py` / `Steer.py` 寄存器路径共用同一套逻辑坐标换算；
  - `Motion.py` / `Steer.py` 仍保留给脚本/自主 Daemon 写寄存器使用；
    `motion.height` 仍通过寄存器控制离地高度。
- **镜头跟随绑定**：`hero.toml` 声明一条 `event = "camera_orbit"`、
  `follow = true` 的绑定（`throttle_ms = 40`、`deadzone_deg = 0.5`）。拖动 GUI 的
  3D 视角时，人物会自动对齐镜头观察方向（世界 `yaw = 180° - CAM_YAW`），镜头始终
  位于人物身后、看到人物背面；`hero_world.toml` 的游侠初始 `yaw_deg = 180`，因此
  默认 +Z 镜头一开始就在主角身后。该转向由模拟世界直接应用，不占动作脚本运行槽，
  因此无论正在行走、后退、侧移、转向还是持矛突刺，人物都会继续随镜头旋转。

## 文件

| 文件 | 作用 |
| --- | --- |
| `hero.toml` | 游侠模型：6 路 SCSCL 腿关节 + 8 个视觉内部关节、`motion` 器件、镜头跟随事件绑定、分层服饰与长矛视觉；无物理求解参数 |
| `hero_sim.sql` | 仿真结构：`sim://hero` UART + 6 路 SCSCL、同一总线上的 `I2C` + `Motion` + `Steer` 表、`Timer beat` |
| `scripts/walk.mt` | `@while(1==1)` 持续行走纯视觉循环（14 行 × 120 ms 左右腿交替步态）；配合 `w` 事件的 `move = { forward = 0.6 }`，按住持续前进，松开由系统清零速度并执行 `stand.mt` |
| `scripts/backward.mt` | 与 `walk.mt` 类似的后退纯视觉循环；配合 `s` 事件的 `move = { forward = -0.2 }` |
| `scripts/left-move.mt` | `@while(1==1)` 左移纯视觉循环：20 行 × 60 ms 左右腿交替抬膝（左腿先抬）；配合 `a` 事件的 `move = { right = -0.1 }` |
| `scripts/right-move.mt` | `@while(1==1)` 右移纯视觉循环（右腿先抬）；配合 `d` 事件的 `move = { right = 0.1 }` |
| `scripts/walk-fl.mt` | 斜向前左独立视觉循环（`w+a` combo，16 行 × 90 ms，左腿领步） |
| `scripts/walk-fr.mt` | 斜向前右独立视觉循环（`w+d` combo，16 行 × 90 ms，右腿领步） |
| `scripts/walk-bl.mt` | 斜向后左独立视觉循环（`s+a` combo，16 行 × 90 ms，左腿领步） |
| `scripts/walk-br.mt` | 斜向后右独立视觉循环（`s+d` combo，16 行 × 90 ms，右腿领步） |
| `scripts/left-turn.mt` | 保留的左转纯视觉循环：20 行 × 60 ms 交替抬膝；绑定转向时配 `move = { yaw_rate = 100 }`（当前未绑定按键） |
| `scripts/right-turn.mt` | 保留的右转纯视觉循环：20 行 × 60 ms 交替抬膝；绑定转向时配 `move = { yaw_rate = -100 }`（当前未绑定按键） |
| `scripts/attack.mt` | 持矛突刺纯视觉动作（3D 场景内点击鼠标右键），不改机身位姿 |
| `scripts/stand.mt` | 回中立站姿（按键 `Space`）；速度保持由系统在松开移动键时清零 |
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

`walk.mt` 是 `@while(1==1)` 持续循环脚本，配合 GUI 中 `w` 的 `mode = "keep"` 事件使用：按住时系统通过 `move = { forward = 0.6 }` 保持位移、脚本只播放步态，松开立即清零速度并执行 `final = "hero/stand.mt"` 停步。

GUI：

```sh
python -m pymybot gui --source filesystem \
  --robot demos/sim_hero/hero_sim.sql \
  --world demos/hero_world.toml \
  --module-path demos/sim_spider/modules \
  --module-path tests/fixtures/basic
```

模型默认 `role = "human"`，因此怪物 AI 会把英雄当作最近的“人类”目标追击。

事件绑定为：`w` 前进、`s` 后退、`a`/`d` 左右侧移、`w+a`/`w+d`/`s+a`/`s+d` 四向斜走组合事件、3D 场景内点击鼠标右键持矛攻击、`Space` 回中站立；拖动 3D 视角会通过 `camera_orbit` 的 `follow = true` 绑定让游侠对齐镜头观察方向（镜头保持在身后）。
旧版含 `[physics.biped]` / `backend = "mujoco"` 的模型或场景会被世界校验器
明确拒绝；请使用本目录更新后的文件。
