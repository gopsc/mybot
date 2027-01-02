# 光学检测稳像云台

[English](README.md)

相机通过球关节悬挂在定位标记上方一米，标记半径为 3 mm。三个电机驱动相机，
让光轴对准标记中心。每个控制周期内，MuJoCo 以 1 ms 为步长积分十次。
曝光期间每毫秒记录一次光轴与检测平面的交点，通过交点轨迹计算几何拖影，
无需渲染像素。

| 程序 | 世界坐标系 Y 轴扰动力矩 | 预期快门行为 |
| --- | --- | --- |
| `nominal.mt` | 无 | 第 91 拍曝光一次 |
| `recovery.mt` | 第 84 至 87 拍施加 0.12 N·m | 偏离约 30 mm 后重新计时，第 130 拍曝光 |
| `blur.mt` | 50 Hz 方波，幅值 ±0.007 N·m | 尽管指向准确，角速度仍超限，快门始终关闭 |

`_inspect.mt` 负责 100 Hz 控制循环、扰动力矩、稳像和快门时序。
主惯性测量单元（IMU）有 1.2° 的俯仰偏差，另外两个 IMU 分别绕 X 轴和 Z 轴
旋转 −90° 安装。设安装四元数为 `M`，驱动先将传感器姿态右乘 `M⁻¹`
消除安装旋转，再加入确定性的俯仰误差，最后左乘 `M⁻¹` 得到局部参考系下的读数。
三个传感器各自周期性地翻转四元数符号。增益图对齐读数后，以 0.1、0.6、0.3
为权重进行 Markley 融合。`attitude_force` 控制器在 `so3_body` 模式下使用
融合姿态和机体角速度计算力矩，各电机限幅为 ±0.15 N·m。

从第 80 拍起，连续 12 次采样均需满足三个 IMU 全部参与、姿态误差 ≤0.1°、
光轴偏差 ≤3 mm、角速度 ≤0.004 rad/s。随后快门打开一个周期（10 ms）。
`assertions.py` 独立计算主特征向量对应的四元数及前两大特征值之差，
核对采样、融合、力矩控制与仿真推进的回执顺序，并验证曝光期间所有交点都在
标记内，最大拖影小于 0.04 mm。

安装工业仿真套件依赖后，从仓库根目录运行。基准测试还需要 Linux 和 C11 编译器。

```sh
cell=demos/industrial_mt/gimbal
python -m pymybot run --no-agent --robot "$cell/robot.sql" --module-path "$cell/modules" --input "$cell/recovery.mt" --backend llvm
python -m demos.industrial_mt.verify_industrial_suite --cell gimbal --jobs 3 --output .tmp/gimbal-verification
python -m tools.bench_industrial_mt --cell gimbal --repeat 1 --jobs 2
```
