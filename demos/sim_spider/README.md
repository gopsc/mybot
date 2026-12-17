# 四足蜘蛛仿真演示（sim://）

不碰硬件的端到端链路，结构与真机一致：

```
动作脚本（舵机列名）
  -> 舵机驱动（角度 + offset + 限位 + 反向）
  -> PCA9685 驱动（写寄存器帧）
  -> HAL sim backend（sim://spider）
  -> PCA9685Sim 解码成关节目标
  -> SimWorld.step（纯表现层：关节插值，不产生物理效果）
  -> serve sim.state -> GUI 3D / 快照
```

`spider_sim.sql` 与真机结构同构：14 路 `Servo(s1..s14)` + 一个 `PCA9685`
控制器 + `Timer(spk)` + `Camera`。唯一区别是 `I2C` 的 `path` 为
`sim://spider`、`proto=sim`，HAL 把该总线路由到进程内 `SimWorld`，不需要
`--allow-hardware`。

## 动作与位移分工（本分支）

- 舵机动作脚本只写动作：腕/腿/云台角度只改变关节值与 3D 视觉，不推动机身、
  不产生倾斜/重力/碰撞。
- 机身位移、转向与离地高度只由模拟器专用 `motion` 器件驱动；该器件只在
  `sim://` 总线上存在，真实硬件没有这套寄存器。
- **事件绑定（与游侠相同机制）**：`spider_world.toml` 的 `[[events]]` 用
  `move` 声明系统位移：`w` 前进 0.4 m/s、`s` 后退 0.12 m/s，`a`/`d` 左右侧移 0.06 m/s，
  `Space` 回中立站姿；脚本只播放腿部视觉动作，不写 `motion.*` / `steer.*`。
  同时按住一个上下键和一个左右键会触发独立 `combo` 事件接管成员键：
  `w+a` / `w+d` / `s+a` / `s+d` 各有独立斜向视觉动作与斜向速度
  （`forward = ±0.12`、`right = ±0.06` m/s，合速度约为普通前进的 1/3）。
  松开其中一个键立即回到仍按住的单键动作，全部松开后回站姿。
- **怪物追击**：`spider_world.toml` 默认 `role = "monster"`，并配置
  `monster = { speed = 0.4, turn_rate = 120.0, stop_distance = 0.45 }`。
  在包含 `role = "human"` / `role = "npc"` 目标的场景（如
  [`monster_world.toml`](../monster_world.toml) 或 `hero_world.toml`）里，
  活动蜘蛛实例每个 `SimWorld` tick 会自动转向最近的人类/NPC 并靠近到
  `stop_distance`；需挂载 `structure` 才能移动。AI 移动期间子 Robot 会自动
  循环执行 `w` 事件绑定的 `scripts/walk-fl.mt` 行走动画，停下后执行
  `final = "scripts/stand.mt"` 回到站姿；带 `.mt` Daemon 的旧场景
  （`spider_scene.sql`）继续由原 Daemon 驱动动画。玩家手动控制的场景可在实例上写
  `role = "prop"` 关闭自动追击（`multi_model_world.toml` /
  `autonomous_fuxi_world.toml` 已如此设置）。

| 文件 | 作用 |
| --- | --- |
| `spider_sim.sql` | `sim://spider` 总线 + PCA9685 + 14 路舵机 + Timer + 相机 |
| `spider_world.toml` | 蜘蛛世界 spec：关节/腿/设备/呈现；声明 `motion` 器件（`sim://spider`，地址 `0x30`，`heading_offset = -90` + `yaw_invert = true` 对齐 -Z 视觉正面）、事件绑定与默认 `role = "monster"` / `monster` 追击参数 |
| `spider_scene.sql` | 场景附属实例薄包装：`INCLUDE 'spider_sim.sql'`，追加 `Motion`/`Steer` 表与 Daemon（执行 `scripts/walk-drive.mt`） |
| `scripts/walk-fl.mt` | 前进 wave gait 纯视觉循环（16 行 × 50 ms，只驱动 s1..s8；绑定 `w`） |
| `scripts/backward.mt` | 后退纯视觉循环（反向 wave gait，16 行 × 50 ms；绑定 `s`） |
| `scripts/left-move.mt` / `right-move.mt` | 左右侧移纯视觉循环（对角腿交替抬步，16 行 × 50 ms；绑定 `a`/`d`） |
| `scripts/walk-diag-fl.mt` / `walk-diag-fr.mt` / `walk-diag-bl.mt` / `walk-diag-br.mt` | 四个斜向 combo 独立视觉循环（16 行 × 60 ms，移动方向一侧领步并带髋部偏置） |
| `scripts/stand.mt` | 回到中立站姿（`Space` keep 事件，只驱动 s1..s8） |
| `scripts/walk-drive.mt` | 兼容脚本驱动路径：在 `walk-fl.mt` 基础上首行写 `motion.forward = 0.40` 触发一次固定 0.1 m 步进（后续行 `?`），末行归零；Daemon 用它行走 |
| `scripts/left-turn.mt` / `right-turn.mt` | 腿部转向视觉动作（保留，可配转向 `move.yaw_rate` 事件） |
| `scripts/left-turn-slight.mt` / `right-turn-slight.mt` | 小幅转向视觉动作 |
| `scripts/snap.mt` | 从仿真相机取一帧 PNG（b64） |
| `modules/Camera.py` | 离线测试用的仿真相机 |
| `modules/Motion.py` | 模拟器专用移动驱动：写 `forward`/`speed`/`walk`、`right`、`height`，只写动作里出现的轴；`stop`/`halt` 一键清零速度轴 |
| `modules/Steer.py` | 模拟器专用转向驱动：写同一 `motion` 器件的 `base+5` 偏航角速度（`yaw_rate`/`turn` 有符号，正值左转；或 `left`/`right`）；`stop`/`halt` 只清零偏航 |

`motion` 器件寄存器（大端有符号 16 位，100/单位，相对 `base`）：`+1` 前进
速度（m/s）、`+3` 右向速度（m/s）、`+5` 偏航角速度（deg/s，内部换算 rad/s）、
`+7` 离地高度（m）。非零前进/侧向写入触发一次固定距离步进：`step_distance`
默认 `0.1` 米（本世界显式声明 `step_distance = 0.1`），走完自动清除线速度保持；
速度值只决定走这 0.1 米要多久。动作脚本后续行用 `?` 不重复写驱动，避免重复触发；
`steer` 偏航保持仍持续到写 `0` 或 `stop`；`step_distance = 0` 可恢复连续速度
保持。`Motion.py` 与 `Steer.py` 只写本动作出现的轴，因此可以同时保持前进和转向。

```sql
CREATE TABLE Motion (name String, I2C String, address String);
INSERT INTO Motion (name, I2C, address) VALUES ('motion', '$i2c-sim', '0x30');
CREATE TABLE Steer (name String, I2C String, address String);
INSERT INTO Steer (name, I2C, address) VALUES ('steer', '$i2c-sim', '0x30');
```

```mt
# 步态动画 + 驱动固定 0.1 m 步进（后续行用 ? 不重复触发驱动）
s1.A ... spk.delay motion.forward;
58 ... 50 0.40;
66 ... 50 ?;
# ...末行写 0
```

## 运行（本地文件系统）

模块路径需要 `demos/sim_spider/modules` 与 `tests/fixtures/basic`（精简离线驱动）：

```sh
python -m pymybot check --source filesystem \
  --robot demos/sim_spider/spider_sim.sql \
  --module-path demos/sim_spider/modules --module-path tests/fixtures/basic

python -m pymybot gui --source filesystem \
  --robot demos/sim_spider/spider_sim.sql \
  --world demos/sim_spider/spider_world.toml \
  --module-path demos/sim_spider/modules --module-path tests/fixtures/basic
```

场景中的结构化蜘蛛可挂载 `hero_world.toml` 等场景入口，由
`spider_scene.sql` 的 Daemon 周期执行 `scripts/walk-drive.mt`（脚本驱动兼容路径），
通过 `instance_joints` 与 `instance_world_poses` 输出姿态；父世界每 tick 推进子世界，
但子世界不推进父时钟。选中蜘蛛作为事件目标后，键盘/组合键按 `spider_world.toml`
的 `[[events]]` 绑定经系统 `gui.move` 控制移动，动作脚本只驱动腿部视觉动画。

## 仿真相机

`Camera` 表的 `spider_cam` 指向 `sim://spider`。HAL sim 相机始终使用 Pillow
轻量渲染：根据机身 yaw 与云台 yaw/pitch 绘制透视地面网格、地平线与场景
`[[props]]`（带高度的立柱），随云台转动变化，不需要 OpenGL 或真实摄像头。
MuJoCo 第一人称抓图路径已随物理引擎一起移除。
