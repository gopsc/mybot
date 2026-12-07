# 四足蜘蛛仿真演示（sim://）

一条**不碰硬件**的端到端链路：

```
wave.mt  →  Servo.py（PCA9685 真帧）  →  HAL sim backend
         →  PCA9685Sim 解码成关节目标  →  SimWorld.step
         →  serve sim.state  →  GUI set_spider
```

## 文件

| 文件 | 作用 |
| --- | --- |
| `spider_sim.sql` | `sim://spider` 总线 + 舵机表 + Timer 表 |
| `modules/I2C.py` | 打开仿真总线，把 HAL 句柄交给舵机行 |
| `modules/Servo.py` | 角度 → PCA9685 寄存器帧（14 通道） |
| `modules/Timer.py` | `t0.ms` 停顿，用作动作节拍 |
| `scripts/wave.mt` | 6 个姿态的摆腿/云台动作 |
| `scripts/head.mt` | 只动云台：注入 H/V（±45 差值，可为负） |
| `scripts/walk.mt` | 交替爬行步态前进（一圈约 10 cm，收尾站好） |
| `scripts/turn.mt` | 交替步态原地转向（一圈约 23°，`spin` 选方向） |

## 腿

每条腿 3 个舵机：`hip`（髋，水平摆）、`thigh`（大腿，抬落）、`claw`（脚端**爪夹**，开合 0..90）。
第三个关节不是膝，它驱动脚上的爪夹；动作脚本列名是 `spider.claw`（旧列名 `spider.knee` 仍兼容）。

## 转向

`scripts/turn.mt` 与 `walk.mt` 用同一套交替步态，只是左右两侧反向扫腿：左侧的腿像前进那样
后蹬、右侧的腿反过来，脚-地摩擦的刚体解算就会把机身转过一个角度。`spider.spin` 选方向：
`1` 左转、`-1` 右转。一圈 12 行约 23°，横向漂移约 2 cm，末尾同样会落回中立站姿。

```sh
python -m pymybot run --robot demos/sim_spider/spider_sim.sql \
  --module-path demos/sim_spider/modules --input demos/sim_spider/scripts/turn.mt
```

## 云台

云台只有 2 个自由度（yaw/pitch），**不会自己动**：三维场景里的角度完全来自
`sim.state` 推送的 `joints[12]/[13]`。要让它转，用 `scripts/head.mt` 注入水平/垂直差值：

| 变量 | 含义 | 范围 |
| --- | --- | --- |
| `H` | 水平差异（相对中位 90） | -45 ~ 45 |
| `V` | 垂直差异（相对中位 90） | -45 ~ 45 |

```sh
python -m pymybot run --robot demos/sim_spider/spider_sim.sql \
  --module-path demos/sim_spider/modules \
  --input demos/sim_spider/scripts/head.mt --var H=30 --var V=-15
```

不注入时 `H`/`V` 默认为 0（回到中位）。约定与真实机器人的 `PTU_2/head-mv.mt` 一致。

## 仿真相机

`Camera` 表里的 `spider_cam` 指向 `sim://spider`。HAL 的 sim 相机后端
从云台虚拟相机的位置和朝向（机身 yaw + 云台 yaw、云台 pitch）用 Pillow
渲染一帧第一人称 PNG：透视地面网格、地平线和四角彩色立柱都会随转动变化。
不需要 Qt、真实摄像头或 `--allow-hardware`。

- agent：把 `spider_cam` 加进 GUI 的「相机变量」允许列表，然后调用 `capture_image`；
- 动作脚本：`scripts/snap.mt` 会把一帧 PNG 的 `b64` 返回在动作结果里。

## 轻量物理

`SimWorld.step` 在关节运动之外做 120 Hz 子步的轻量物理：

- 重力拉低机身，四条腿的伸展量决定支撑高度；
- 左右/前后支撑差产生阻尼横滚、俯仰；
- **脚着地即锁地（静摩擦）**：腿在脚下扫出的位移反向推动机身；离地的腿不参与；
- 水平速度按摩擦衰减；
- `snapshot()` 带 `pose.x/z`、`pose.roll/pitch`、`velocity`、`contact`。

`scripts/walk.mt` 是**交替爬行步态**（wave gait）：四条腿相位错开 90°，同一时刻只有一条腿
抬起前摆，其余三条钉在地面缓慢后蹬；一圈 12 行（约 1.1 s）机身沿 -Z 直线前进约 10 cm，
横向漂移不到 1 cm。步态循环里任意相位都有一条腿在空中，所以脚本末尾单独有一个
「落回中立站姿」的 `@Action` 块，跑完四脚都着地、机身回正。
单腿离地会让机身带上约 ±1.5° 的横滚/俯仰，属于这个模型的正常现象。
GUI 把 `pose.x/z/roll/pitch/y` 全部接到三维场景，相机跟随机身，所以看到的是地面从脚下划过。

## 在 GUI 里看

1. 左侧把来源切到 `filesystem`；
2. 结构脚本选 `demos/sim_spider/spider_sim.sql`；
3. 模块目录填 `demos/sim_spider/modules`；
4. 脚本目录填 `demos/sim_spider/scripts`；
5. 在右侧对 agent 说“运行 wave”。

GUI 的 serve 会用自己的 `default_spider_rig()`（0x40 处的 `PCA9685Sim`），
动作写入后 `sim.state` 推送，三维场景的 4 条腿与云台随角度平滑移动。

## 命令行验证

```sh
BOT4CJ_MODULE_PATH=demos/sim_spider/modules \
python -m pymybot --no-gui --no-agent \
  --robot demos/sim_spider/spider_sim.sql \
  --input demos/sim_spider/scripts/wave.mt
```

命令行这条路径使用 HAL 的默认 rig（0x40 是姿态传感器，不是 PCA9685），
所以只验证 MT/驱动语法；要看关节运动请走 GUI 或 `tests/test_sim_demo.py`。