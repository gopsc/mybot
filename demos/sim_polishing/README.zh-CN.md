# 50 Hz 四元数抛光实验

[English](README.md) · [图控制规范](../../docs/mt-formal-spec.zh-CN.md)

安装 `pymybot[mujoco]`，在代码库根目录运行。使用 LLVM 后端时还需安装 `compiler` 可选依赖。命令行只输出一行 JSON，包含各次传感器、图、控制器和电机回执。建议重定向到文件以便分析。

```sh
pymybot run --robot demos/sim_polishing/polishing.sql \
  --module-path demos/sim_polishing/modules \
  --world demos/sim_polishing/polishing_world.toml \
  --input demos/sim_polishing/polishing_run.mt --backend llvm \
  --var METHOD=aligned --var PRESET=retained_half --var PREDICT=1 > polishing.json
```

`METHOD` 可选 `aligned` 或 `markley`，`PRESET` 可选 `retained_half` 或 `maximin_4link`。`PREDICT=1` 使用速率预测，`PREDICT=0` 保持延迟观测值。这些选项从 [_quat_control.mt](_quat_control.mt) 中选择已静态检查的声明。每次实验均应启动新的机器人实例。

## 闭环测量

MuJoCo 模型采用 Z 轴向上的坐标系，包含三个笛卡尔位置伺服轴和三个按偏航、俯仰、滚转顺序排列的力矩电机。质量为 0.45 kg 的椭球形抛光垫沿椭圆轨迹运行三圈。每个 20 ms 的控制周期包含 20 次 1 ms 的求解器步进。声明 `sim_clock` 设备后，仿真时钟由脚本驱动。所有指令设置完成后写入单字节 `[1]`，仿真前进一个周期。

[Polisher.py](modules/Polisher.py) 提供规划轨迹、读取总线并模拟网络传输。[polishing_run.mt](polishing_run.mt) 运行一致性算法和控制律。控制器使用测得的关节速率、法向力和延迟融合姿态。`truth` 四元数仅用于评估。每帧包含 12 个时隙，各链路延迟为 1 至 4 个时隙，最多连续丢失两个数据包。从根节点到腕部的链路另有突发丢包，传输延迟为 2 至 6 个控制周期。接收端用根节点首次读数初始化。第 k 个周期采集的帧在第 k+1 个周期完成融合。

仿真 I²C 总线 `sim://wrist` 以大端序双精度数传输数据。读取前先写入一个字节指定偏移量，每次最多读取 16 字节。

| 地址 | 设备 | 数据 |
| --- | --- | --- |
| 0x10–0x12 | `quat_imu` | 坐标系分别为 1、i、j 的带符号局部四元数，实部在前。世界种子、试验编号、传感器索引、角噪声与翻转概率共同决定扰动。 |
| 0x13 | `quat_imu` | 单位标定，无噪声和符号翻转。 |
| 0x14 | `force_sensor` | 法向力，单位为牛顿。 |
| 0x15 | `wrist_torque` | 读取三个关节速率，单位为 rad/s。一次写入六个双精度数，依次为 XYZ 位置设定值（米）和 ZYX 力矩（N·m）。非有限值、超过 ±1 m 的位移和超过配置上限的力矩均会被拒绝。 |
| 0x16 | `sim_clock` | 每次写入前进一个周期。 |

## 复现实验

`pytest -q tests/test_quat_polishing_parity.py` 校验 QSBG 的第 0 次试验，传感器调度采用 `burst_cap2`，传输路径为 `cascade`。每次启用预测的运行应有 500 帧全部传感器参与，记录 501 次采样，且 350 次抛光采样的法向力均高于 0.1 N。测试还对比开启和关闭符号翻转的结果。若 Linux 环境已安装 C 编译器与 LLVM，测试还会分别为解释器、JIT 与独立 C11 程序启动新仿真实例，以 1e-10 的绝对容差比较回执。C 测试宿主通过 HAL 回调访问相同的 Python 仿真器，图算法与控制器在 C 中执行。

如需对比本地研究材料中全部 32 次带符号翻转的试验，可在代码库根目录运行以下命令。测试覆盖两种估计器和两组权重，均启用预测。参数为包含 `retained-series.npz` 和 `weighted-series.npz` 的目录。

```sh
PYTHONPATH=. python demos/sim_polishing/replay_trials.py /path/to/QuaternionConsensus-Artifact --backend llvm
```

这些结果仅适用于指定网络条件下的采样仿真，不能保证真实硬件的安全性或实时性。
