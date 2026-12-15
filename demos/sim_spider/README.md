# 四足蜘蛛仿真演示（sim://）

一条**不碰硬件**的端到端链路，且结构与真机一致：

> 文中的 dnfs 节点 ID 与节点名称来自操作员的示例树，内容可变；请按自己的
> `dnfs.toml` 替换。pymybot 不依赖这些具体值。

```
真实动作脚本（std / walk-fl / clawd-r / head-mv …）
  →  舵机驱动（角度 + offset → 限位 → 反向）
  →  PCA9685 驱动（写 PCA9685 寄存器帧）
  →  HAL sim backend（sim://spider）
  →  PCA9685Sim 解码成关节目标  →  SimWorld.step
  →  serve sim.state  →  GUI set_spider
```

`spider_sim.sql` 与 dnfs 上的真机结构 **同构**：14 路 `Servo(s1..s14)` +
一个 `PCA9685` 控制器 + `Timer(spk)` + `Camera`。舵机与云台的通道映射和真机一致：

| 腿 | 髋 | 大腿 | 爪夹 | 云台 |
| --- | --- | --- | --- | --- |
| rb 右后 | s1 (ch11) | s2 (ch12) | s11 (ch13) | — |
| lb 左后 | s3 (ch8) | s4 (ch9) | s12 (ch10) | — |
| lf 左前 | s5 (ch6) | s6 (ch5) | s13 (ch4) | — |
| rf 右前 | s7 (ch14) | s8 (ch15) | s14 (ch7) | — |
| cam 云台 | — | — | — | s9 (ch3) 水平 / s10 (ch2) 垂直 |

与真机唯一的区别：`I2C` 的 `path` 是 `sim://spider`、`proto=sim`，HAL 把该总线路由到进程内
`SimWorld`，帧由 `PCA9685Sim` 解码，不需要 `--allow-hardware`。

## 驱动来源

本 demo **不再自带 Python 舵机驱动**：dnfs 运行时全部驱动由操作员在
`dnfs.toml` 中映射：

- 舵机驱动（角度 + offset、限位、`max<0` 反向，返回 `{channel, angle}`）
- PCA9685 驱动（把 channel/angle 写成 12 位 PWM 帧）
- 定时器驱动（`spk.delay` 节拍）
- I2C 驱动（打开 `sim://spider`，HAL 路由到 sim 后端）
- 相机驱动（`sim://spider` 直接渲染）

仓库里的 `demos/sim_spider/modules/Camera.py` 只是给**离线文件系统测试**用的副本；
dnfs 运行时不会加载 `sim_spider/modules`（旧 Python 驱动节点保留但不引用）。

因此**不需要修改 PCA9685 驱动**：`sim` 是 HAL 按 `sim://` 选择的后端，与 `proto='virt'`
（驱动内嵌 `*_VIRT` 模型）是不同层次、可并存。

## 文件

| 文件 | 作用 |
| --- | --- |
| `spider_sim.sql` | `sim://spider` 总线 + PCA9685 + 14 路舵机 + Timer + 相机，与真机结构同构 |
| `spider_scene.sql` | 场景附属实例用的薄包装：`INCLUDE 'spider_sim.sql';` 并追加 `Daemon` 周期执行 `walk-fl.mt` |
| `scripts/walk-fl.mt` | 标准舵机列名的前进爬行步态动作脚本，可由 Daemon 直接周期执行 |
| `scripts/left-turn.mt` | 原地左转动作：右侧腿反向推进，16 行 × 50 ms 为一个周期，5 个周期约 90° |
| `scripts/right-turn.mt` | 原地右转动作：左侧腿反向推进，16 行 × 50 ms 为一个周期，5 个周期约 90° |
| `scripts/left-turn-slight.mt` | 轻微原地左转：髋摆幅缩小到 `[70, 90]`，2 个周期约 15° |
| `scripts/right-turn-slight.mt` | 轻微原地右转：髋摆幅缩小到 `[70, 90]`，2 个周期约 15° |
| `modules/Camera.py` | 离线测试用的仿真相机（dnfs 运行时改用操作员映射的相机驱动） |
| `modules/Motion.py` | 仅模拟器可用的移动驱动：向 world 的 `motion` 器件写前进/侧向速度与离地高度（只写动作里出现的轴） |
| `modules/Steer.py` | 仅模拟器可用的转向驱动：向同一个 `motion` 器件写偏航角速度（`yaw_rate`/`turn` 有符号，正值左转；或用 `left`/`right` 无符号列） |
| `scripts/snap.mt` | 从仿真相机取一帧，把 `b64` 返回在动作结果里 |

## 仅模拟器可用的速度变量（`motion`）

世界 TOML 声明一个 `type = "motion"` 的 `[[devices]]`（`path` 必须是 `sim://` 总线），
结构 SQL 用普通表打开该总线并绑定 `Motion.py`，动作脚本用 `motion.forward`、
`motion.right`、`motion.height` 控制模拟机身速度；转向用独立表 `Steer` 绑定 `Steer.py`，写同一个 `motion` 器件的 `base+5` 偏航角速度寄存器，不写 `forward`/`right`，因此两者可以同时保持各自的轴。速度写入后是**保持量**，
直到写 `0` 清除；`kinematic` 与 MuJoCo 后端都支持。真机没有这套寄存器，`--allow-hardware`
不需要也不会打开。完整寄存器与示例见 [`docs/sim-world-spec.md`](../../docs/sim-world-spec.md#45-devices--bindings)。

```sql
CREATE TABLE Steer (name String, I2C String, address String);
INSERT INTO Steer (name, I2C, address) VALUES ('steer', '$i2c-sim', '0x30');
```

```mt
@Action
motion.forward steer.left;
0.5            30;
@
```

`steer.left`/`steer.right` 接受无符号角速度（deg/s），`steer.yaw_rate` 或 `steer.turn`
接受有符号值；正值为左转（俯视逆时针，仿真的 +yaw），负值为右转。写 `0` 只清除偏航保持，不影响前进速度。

动作脚本可复用真机脚本（由 dnfs 映射提供）：`std.mt`、`walk-fl.mt`、
`left-turn.mt`、`right-turn.mt`、`clawd-r.mt`、`head-mv.mt` 等，列名是 `s1.A … s14.A`、`spk.F spk.delay`。

## 运行

### dnfs（推荐，GUI / CLI）

在 `~/.mybot/dnfs.toml` 里给 `[robots.sim-spider]` 映射到自己的结构、驱动组和脚本组：
下面节点名只是示例，请替换成 dnfs 树里实际存在的节点。

```toml
[robots.sim-spider]
root      = "<root-title-or-pid>"
structure = "<subdir>/<structure>.sql"
modules   = ["<module-group-title>"]
scripts   = ["<script-group-title>"]
```

```sh
# 标准站姿 / 前进 / 抬爪 / 云台；把 <script-subdir> 换成上面映射的脚本子目录
python -m pymybot run --source dnfs --robot sim-spider --input <script-subdir>/std.mt
python -m pymybot run --source dnfs --robot sim-spider --input <script-subdir>/walk-fl.mt
python -m pymybot run --source dnfs --robot sim-spider --input <script-subdir>/clawd-r.mt
python -m pymybot run --source dnfs --robot sim-spider --input <script-subdir>/head-mv.mt --var H=30 --var V=-15
```

> 命令行 `run` 与 GUI 使用相同的 rig 装配规则，但各执行会话拥有自己的实例。设备按总线和地址定位，未声明的设备不会被路由到别的总线。
> 运行时打开仿真设备后会以固定步长推进世界，不依赖 GUI 订阅；动作脚本写入的是关节目标，实际角由物理步进推进（见 `tests/test_sim_demo.py`）。

### 本地文件系统（离线测试）

模块根需要 demo 的 `Camera.py` + 一份 basic 驱动。仓库里的 `tests/fixtures/basic` 是精简离线副本：

```sh
python -m pymybot check --source filesystem \
  --robot demos/sim_spider/spider_sim.sql \
  --module-path demos/sim_spider/modules --module-path tests/fixtures/basic
```

## 场景中的结构化蜘蛛（复用结构 SQL 与动作脚本）

`spider_scene.sql` 只是场景附属实例的薄包装：原样 `INCLUDE 'spider_sim.sql';`（14 路舵机、
PCA9685、`sim://spider` 总线与相机），不复制任何设备或关节定义；随后只追加一条普通 Daemon：

```sql
INCLUDE 'spider_sim.sql';

CREATE TABLE Daemon (name String, target String, interval Number);
INSERT INTO Daemon (name, target, interval) VALUES ('walk', 'scripts/walk-fl.mt', 1);
```

`Daemon.target` 可以是已声明的驱动、公共 Reflex，或相对结构目录／脚本根解析的 `.mt` 动作脚本
路径。这里直接周期执行 `scripts/walk-fl.mt`：脚本使用真实舵机列名 `s1.A … s14.A` 与 `spk.delay`，
通过 `spider_sim.sql` 的舵机→PCA9685→仿真链路行走，不另造步态。结束后等待 `interval`
毫秒再次执行；脚本内 `spk.delay` 控制每个步态节拍。

[`demos/hero_world.toml`](../hero_world.toml) 把英雄作为主实例、蜘蛛放在地面 `y = 0`，并挂载
`spider_scene.sql` 附属实例。父世界每个 tick 会用蜘蛛自己的 `SimWorld` 推进关节、支撑、倾斜、
摩擦和舵机目标，快照通过 `instance_joints` 与 `instance_world_poses` 输出给 Qt 和 MuJoCo 图传；
腿部模型输出姿态时已扣掉机身站立基准高度，静止时脚爪落在地面，不会把机身高度再叠加一次。
GUI 启动示例：

```sh
python -m pymybot gui --source filesystem \
  --robot demos/sim_spider/spider_sim.sql \
  --world demos/hero_world.toml \
  --module-path demos/sim_spider/modules \
  --module-path tests/fixtures/basic
```

## 仿真相机

`Camera` 表的 `spider_cam` 指向 `sim://spider`。HAL 的 sim 相机后端从云台虚拟相机的位姿
（机身 yaw + 云台 yaw、云台 pitch）用 Pillow 渲染一帧第一人称 PNG：透视地面网格、地平线和四角
彩色立柱都会随转动变化。不需要 Qt、真实摄像头或 `--allow-hardware`。

- agent：把 `spider_cam` 加进 GUI 的「相机变量」允许列表，然后调用 `capture_image`；
- 动作脚本：`scripts/snap.mt` 会把一帧 PNG 的 `b64` 返回在动作结果里。

## 轻量物理

`SimWorld.step` 在关节运动之外做 120 Hz 子步的轻量物理：

- 重力拉低机身，四条腿的伸展量决定支撑高度；
- 左右/前后支撑差产生阻尼横滚、俯仰；
- **脚着地即锁地（静摩擦）**：腿在脚下扫出的位移反向推动机身，离地的腿不参与；
- 水平速度按摩擦衰减；
- `snapshot()` 带 `pose.x/z`、`pose.roll/pitch`、`velocity`、`contact`。

真实 `walk-fl.mt` 在 sim 里同样是交替爬行步态（wave gait）：四条腿相位错开 90°，同一时刻只有
一条腿抬起前摆，其余三条钉地缓慢后蹬，机身因此前进。单腿离地会带来约 ±1.5° 的横滚/俯仰，属于
该模型的正常现象。GUI 把 `pose.x/z/roll/pitch/y` 接到三维场景，相机跟随机身。

`left-turn.mt` / `right-turn.mt` 沿用同一波步结构实现原地转向：一侧的两条腿按正常方向后蹬，
另一侧两条腿反向推地，四腿相位仍错开 90°。每个周期 16 行 × 50 ms = 0.8 s，约转 18°；
脚本内含 5 个周期（约 4 s），在 kinematic 仿真中约转 ±90°，前后位移很小。与 `walk-fl.mt`
一样只驱动 `s1..s8`，云台和爪夹保持原位。

`left-turn-slight.mt` / `right-turn-slight.mt` 是同一思路的小摆幅版本：髋关节只在 `[70, 90]`
之间摆动、抬腿大腿角 24°，每个周期约转 8°，脚本内含 2 个周期（约 1.6 s），适合小幅修正朝向，
单次约转 ±15°，姿态与位移扰动更小。

## 在 GUI 里看

1. 左侧把来源切到 `dnfs`，dnfs 机器人选 `sim-spider`；
2. 结构/模块/脚本目录由 `dnfs.toml` 自动映射（按上面的占位符换成自己的节点）；
3. 在右侧对 agent 说“运行 std”或“运行 walk-fl”。

GUI 的预览和活动会话使用独立世界。会话运行时，`sim.state` 只读取并推送活动世界的快照，三维场景的腿和云台随实际关节角更新；切换预览不会改变正在执行的机器人。
