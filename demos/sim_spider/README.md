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

| 文件 | 作用 |
| --- | --- |
| `spider_sim.sql` | `sim://spider` 总线 + PCA9685 + 14 路舵机 + Timer + 相机 |
| `spider_world.toml` | 蜘蛛世界 spec：关节/腿/设备/呈现；声明 `motion` 器件（`sim://spider`，地址 `0x30`） |
| `spider_scene.sql` | 场景附属实例薄包装：`INCLUDE 'spider_sim.sql'`，追加 `Motion`/`Steer` 表与 Daemon（执行 `scripts/walk-drive.mt`） |
| `scripts/walk-fl.mt` | 纯腿部步态动作脚本（16 行 wave gait，只动 s1..s8） |
| `scripts/walk-drive.mt` | 在 `walk-fl.mt` 基础上首行写 `motion.forward = 0.40` 触发一次固定 0.1 m 步进（后续行 `?`），末行归零；Daemon 用它行走 |
| `scripts/left-turn.mt` / `right-turn.mt` | 腿部转向视觉动作 |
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
`spider_scene.sql` 的 Daemon 周期执行 `scripts/walk-drive.mt`，通过
`instance_joints` 与 `instance_world_poses` 输出姿态；父世界每 tick 推进子世界，
但子世界不推进父时钟。

## 仿真相机

`Camera` 表的 `spider_cam` 指向 `sim://spider`。HAL sim 相机始终使用 Pillow
轻量渲染：根据机身 yaw 与云台 yaw/pitch 绘制透视地面网格、地平线与场景
`[[props]]`（带高度的立柱），随云台转动变化，不需要 OpenGL 或真实摄像头。
MuJoCo 第一人称抓图路径已随物理引擎一起移除。
