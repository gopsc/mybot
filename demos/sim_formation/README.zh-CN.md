# 使用复增益图实现目标包围

[English](README.md) · [图控制规范](../../docs/mt-formal-spec.zh-CN.md)

在代码库根目录运行。此运动学实验无需安装 MuJoCo。默认的 LLVM JIT 需要安装 `pymybot[compiler]`，仅安装基础包时请使用 `--backend interpreter`。

```sh
pymybot run --robot demos/sim_formation/formation.sql \
  --module-path demos/sim_formation/modules \
  --world demos/sim_formation/formation_world.toml \
  --input demos/sim_formation/formation_run.mt --backend llvm > formation.json
```

三个独立移动机器人共用 `sim://formation` 总线。世界坐标系采用 Y 轴向上，平面坐标为 X、Z，单位为米。每一对 `pose_sensor` 和 `motion` 设备通过 `instance` 指定一个机器人。驱动写入三个机器人的速度指令后，向 `sim_clock` 写入一次，所有机器人同步前进 50 ms。仿真时间由脚本控制。

[formation_run.mt](formation_run.mt) 在结构平衡的有向环上，对机器人相对原点的当前位置执行一致性算法。三个节点的相位签名为 0°、120° 和 240°，每轮保留一半自身状态，共执行 24 轮。所得单位相位确定半径 0.6 m 的圆上的目标位置和朝外的朝向。控制器将速度限制在 0.4 m/s 以内，将偏航角速度限制在 1.5 rad/s 以内。[Fleet.py](modules/Fleet.py) 将世界坐标速度转换为机体的前向和右向速度，并把偏航角速度转换为 Motion 寄存器使用的度每秒。

`formation.json` 的最后一条回执包含 `sample.poses`，每个姿态依次为 X、Z 和以弧度表示的航向角。经过 100 步后，每台机器人的半径误差应小于 4 mm。控制回执包含 `formation_err` 和 `phase_err_rad`。位姿与速度寄存器存在量化误差。

运行 `pytest -q tests/test_complex_formation_sim.py` 可测试收敛性、在各自独立的仿真场景中比较解释器、JIT 和独立 C11 宿主，并检查激活前的拒绝行为。测试通过修改一条边的增益破坏环路平衡，并将所有步长设为 1 以触发周期为 3 的边界情形。测试还覆盖 [SQL 驱动适配器](../graph_drivers/README.zh-CN.md)。
