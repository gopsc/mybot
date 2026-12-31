# 工业增益图仿真

[English](README.md) · [图控制规范](../../docs/mt-formal-spec.zh-CN.md)

请在仓库根目录安装 `compiler` 和 `formal` 扩展依赖。两个模型都使用仿真时钟和 Python 标准库。控制循环、印刷和钻孔的联锁条件均写在 MT 程序中。

```sh
python -m demos.gain_workcells
python -m demos.gain_workcells --backend interpreter
python -m pytest -q tests/test_compiler_gain_workcells.py
```

调用 `demos.gain_workcells.run_case("register", backend="llvm")` 可获取按执行顺序排列的回执和测量结果。将参数改为 `"wrist"` 即可运行钻孔示例。每次调用都会重建仿真模型。下面的命令可以导出经过验证的 LLVM IR，也可以替换输入文件来验证另一示例。

```sh
dir=demos/gain_workcells
python -m pymybot compile --robot "$dir/robot.sql" --module-path "$dir/modules" \
  --input "$dir/wrist.mt" --emit ll --opt 2 --verify-z3 -o "$(mktemp -d)/wrist.ll"
```

## 四色印刷套准

[register.mt](register.mt) 在与纸带线速度同步旋转的坐标系内控制[四个印刷滚筒](modules/WebPress.py)。相邻滚筒的标称相位相差 90°。复数图正向增益为 +i，反向增益为 −i，权重比为 3 比 1。控制器每 20 毫秒执行十轮一致性计算，仅用偏航通道微调转速，修正量上限为 0.5 弧度/秒。

滚筒半径为 50 毫米，初始最大套印误差为 7.5 毫米。只有四路输入均参与计算且误差低于 0.05 毫米时，才允许印刷。第 45 个时钟周期黑色滚筒发生 2.25 毫米滑移，0.36 秒后恢复印刷。48 次印刷的最大误差约为 0.04144 毫米。

## 斜孔钻削

[wrist.mt](wrist.mt) 将[长 100 毫米的主轴](modules/DrillWrist.py) 对准绕世界 Y 轴旋转 30° 的目标姿态。三个传感器坐标系分别为基准坐标系、绕 X 轴和绕 Y 轴各旋转 90° 的坐标系。四元数增益采用左乘。从 X 到 Y 的增益若颠倒乘法顺序，Z 分量就会改变。加权 Markley 估计器用六轮同步计算融合带微小噪声、正负号交替的观测值。

控制器每 10 毫秒根据机体角速度更新一次指令，各轴的力矩上限为 0.25 牛·米。只有所有传感器都参与计算、估计姿态误差低于 0.05° 且角速度低于 2⁻¹⁰ 弧度/秒时，才允许钻孔。第 79 个时钟周期触发钻孔时，根据仿真模型的真实姿态独立计算出的钻尖位置误差约为 0.00643 毫米。

测试逐项核对解释器和 LLVM JIT 的全部回执，要求完全相等。在装有 C 编译器的 Linux 环境下，还通过 C11 运行时回放目标文件，绝对容差为 1e-10。Z3 验证覆盖增益图声明和编译转换。测量结果只适用于这些仿真轨迹，不能据此认定真实机械设备的安全性。
