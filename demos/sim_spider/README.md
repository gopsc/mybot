# 四足蜘蛛仿真演示（sim://）

一条**不碰硬件**的端到端链路，且结构与真实蜘蛛一致：

```
真实动作脚本（std / walk-fl / clawd-r / head-mv …）
  →  Servo.lua（角度 + offset → 限位 → 反向）
  →  PCA9685.lua（写 PCA9685 寄存器帧）
  →  HAL sim backend（sim://spider）
  →  PCA9685Sim 解码成关节目标  →  SimWorld.step
  →  serve sim.state  →  GUI set_spider
```

`spider_sim.sql` 与 dnfs `874/A2/spider1.sql` **同构**：14 路 `Servo(s1..s14)` +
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

本 demo **不再自带 Python 舵机驱动**：dnfs 运行时全部驱动直接来自 `basic`：

- `Servo.lua`（角度 + offset、限位、`max<0` 反向，返回 `{channel, angle}`）
- `PCA9685.lua`（把 channel/angle 写成 12 位 PWM 帧）
- `Timer.lua`（`spk.delay` 节拍）
- `I2C.py`（打开 `sim://spider`，HAL 路由到 sim 后端）
- `Camera.py`（仿真相机，`sim://spider` 直接渲染）

仓库里的 `demos/sim_spider/modules/Camera.py` 只是给**离线文件系统测试**用的副本；
dnfs 运行时不会加载 `sim_spider/modules`（旧 Python 驱动节点保留但不引用）。

因此**不需要修改 `PCA9685.lua`**：`sim` 是 HAL 按 `sim://` 选择的后端，与 `proto='virt'`
（驱动内嵌 `*_VIRT` 模型）是不同层次、可并存。

## 文件

| 文件 | 作用 |
| --- | --- |
| `spider_sim.sql` | `sim://spider` 总线 + PCA9685 + 14 路舵机 + Timer + 相机，与 `spider1.sql` 同构 |
| `modules/Camera.py` | 离线测试用的仿真相机（dnfs 运行时改用 `basic/Camera.py`） |
| `scripts/snap.mt` | 从仿真相机取一帧，把 `b64` 返回在动作结果里 |

动作脚本直接用真实蜘蛛的脚本（dnfs `spider` 组 + `PTU_2` 云台组）：`std.mt`、`walk-fl.mt`、
`left-turn.mt`、`clawd-r.mt`、`head-mv.mt` 等，列名是 `s1.A … s14.A`、`spk.F spk.delay`。

## 运行

### dnfs（推荐，GUI / CLI）

`~/.mybot/dnfs.toml` 的 `[robots.sim-spider]` 让所有驱动都来自 `basic`：

```toml
[robots.sim-spider]
root      = 869
structure = "sim_spider/spider_sim.sql"
modules   = ["basic"]
scripts   = ["spider", { group = "PTU_2", subdir = "spider" }, { group = "sim_spider/scripts", subdir = "sim" }]
```

```sh
# 标准站姿 / 前进 / 抬爪 / 云台（脚本落在 scripts/spider/ 与 scripts/sim/）
python -m pymybot run --source dnfs --robot sim-spider --input spider/std.mt
python -m pymybot run --source dnfs --robot sim-spider --input spider/walk-fl.mt
python -m pymybot run --source dnfs --robot sim-spider --input spider/clawd-r.mt
python -m pymybot run --source dnfs --robot sim-spider --input spider/head-mv.mt --var H=30 --var V=-15
```

> 命令行 `run` 与 GUI 现在共用同一个 rig，且每个设备都绑定到自己的总线：`sim://spider` 的 0x40 是 `PCA9685Sim`，`sim://imu` 的 0x40 是通用姿态传感器，`sim://servo` 的 0x20 是通用舵机库。
> 所以 `run` 也会真的驱动关节，不再只是验证 MT/驱动语法；访问未声明的总线会直接报出总线与地址（见 `tests/test_sim_demo.py`）。

### 本地文件系统（离线测试）

模块根需要 demo 的 `Camera.py` + 一份 basic 驱动。仓库里的 `tests/fixtures/basic` 是精简离线副本：

```sh
python -m pymybot check --source filesystem \
  --robot demos/sim_spider/spider_sim.sql \
  --module-path demos/sim_spider/modules --module-path tests/fixtures/basic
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

## 在 GUI 里看

1. 左侧把来源切到 `dnfs`，dnfs 机器人选 `sim-spider`；
2. 结构/模块/脚本目录由 `dnfs.toml` 自动映射（`sim_spider/spider_sim.sql` + `basic` + `spider` 组）；
3. 在右侧对 agent 说“运行 std”或“运行 walk-fl”。

GUI 的 serve 会用自己的 `build_rig("spider")`（0x40 处的 `PCA9685Sim`），动作写入后 `sim.state`
推送，三维场景的 4 条腿与云台随角度平滑移动。
