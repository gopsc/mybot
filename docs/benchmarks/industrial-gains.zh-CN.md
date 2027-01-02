# 两个工业工作站中的增益图反馈

[English](industrial-gains.md) · [运行工作站](../../demos/industrial_mt/README.zh-CN.md) · [图中采样值](industrial-gains-traces.csv) · [全部 40 个程序的原始计时与指标](industrial-gains.json)

四柱升降台在一根导轨出现阻力时完成了 120 mm 行程。检测相机在扰动消退后才允许曝光。
两个工作站的动作都取决于增益图输出。将六个新增程序各自的耗时中位数相加，
解释执行共用 **491 ms**，预热后的 LLVM JIT 用 **384 ms**，从保存的 LLVM IR
编译出的独立程序用 **244 ms**。

## 反馈如何改变结果

![复数一致性对顶杆高度差的影响及四元数融合对光轴偏差的影响](../figures/industrial-gains.zh-CN.svg)

阴影区表示计划施加扰动的时段。虚线分别表示顶杆高度差上限和光学标记半径。
每组对照都运行同一个 `recovery.mt`，保留增益图计算，只改变脚本使用图输出的方式。
这些额外的对照运行不计入基准耗时。

- **[四柱升降台](../../demos/industrial_mt/lift/README.zh-CN.md)** 在 1.00 s 时，
  A 顶杆受到 110 N 阻力。采用复数一致性控制时，最大高度差为 1.926 mm，台面上升
  120.063 mm。将[升降循环](../../demos/industrial_mt/lift/_cycle.mt)中的 `syncGain`
  设为零后，1.04 s 时高度差达到 2.526 mm，触发联锁。橙线到此结束，台面最终仅上升
  35.121 mm。另一个机械卡阻用例在反馈开启时也按预期停机，行程为 60.121 mm。
- **[检测相机](../../demos/industrial_mt/gimbal/README.zh-CN.md)** 受到持续 40 ms 的力矩
  脉冲后，光轴距标记中心最远达 30.242 mm。四元数加权融合与角速度反馈使相机重新对准。
  连续 12 次采样合格后，相机在 1.30 s 时曝光，比无扰动时推迟 390 ms。
  10 ms 曝光期间的最大拖影为 0.0085 mm。若将[检测循环](../../demos/industrial_mt/gimbal/_inspect.mt)
  中控制器的输入由 `$(drive.q)` 改为 `$(sample.obs[0])`，最终偏差为 20.946 mm，
  没有拍摄图像。使用融合结果时最终偏差为 2.032 mm。在持续振动用例中，光轴虽落在
  标记内，快门仍保持关闭。

[CSV 文件](industrial-gains-traces.csv)记录了图示时段的 JIT 采样值。升降时每 20 ms
记录一次高度差，触发停机后的数据留空。相机每 10 ms 记录一次径向偏差。使用和绕过反馈
时，解释器、JIT 与独立 C11 程序的恢复轨迹均一致。绕过反馈后，升降台的 68 项及云台的
67 项 Z3 检查仍全部通过。工作站断言通过核对实际控制指令识别了两处绕过操作。[回归测试](../../tests/test_industrial_mt.py)还分别绕过
车队的图目标和精整工具的姿态融合。各工作站的反馈检查必须能识别相应的绕过操作。

## 耗时和精度

每行均为组内各程序耗时中位数之和，单位为毫秒。加速比为解释执行耗时之和除以对应编译
方式的耗时之和。下列三组用例有重叠。

| 用例范围 | 解释器 | LLVM JIT | IR + C11 | JIT 更快 | IR + C11 更快 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 新增升降台和云台 | 491.180 | 383.530 (1.281×) | 244.390 (2.010×) | 6/6 | 6/6 |
| 全部增益图用例 | 3,160.274 | 2,719.086 (1.162×) | 1,978.206 (1.598×) | 13/13 | 13/13 |
| 全部工业用例 | 5,583.061 | 4,947.722 (1.128×) | 3,743.287 (1.491×) | 35/40 | 29/40 |

六个新增程序共有 **2,730 条回执**，包含 718 次增益图调用。两种编译方式的回执和物理指标
都与解释执行完全一致，每种方式监测 12,410 个积分步。完整的 40 个程序共对比 17,625 条
回执和 20 条回显，每种方式监测 167,760 个积分步，无求解器警告。唯一的数值差异来自
独立程序 `fleet/stage` 的一条回执，绝对差为 5.55 × 10⁻¹⁷，低于 1 × 10⁻¹⁰ 的容差。
所有物理指标一致。[原有的 34 个程序](industrial-mt.zh-CN.md)保留了之前的 CIR 和 LLVM
哈希、回执数及物理指标。

40 个程序全部通过[五项验证](../../demos/industrial_mt/README.zh-CN.md#五项验证)。
全仓库测试通过 3,366 项，跳过的 173 项与上次相同。原有 34 个程序的回放哈希均未改变。
40 个程序经验证的 IR 哈希与独立执行基准实际使用的模块全部一致。

### 使用增益图的 13 个程序

调用次数只统计运行时求值的 `@GainGraph`。Z3 项数包括 54 项语言检查，以及 CIR 和优化后
LLVM 的检查。所有检查均返回 `unsat`，其中包括 `cir.graph_contracts` 和
`llvm.graph_descriptor_integrity`。物理和反馈检查覆盖特定仿真轨迹，无法证明真实设备的安全性。

| 程序 | 调用次数 | Z3 | 解释器 (ms) | JIT (ms) | IR + C11 (ms) | JIT 加速比 | IR + C11 加速比 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| [`finishing/buff`](../../demos/industrial_mt/finishing/buff.mt) | 500 | 66 | 717.917 | 618.326 | 452.999 | 1.161× | 1.585× |
| [`finishing/deburr`](../../demos/industrial_mt/finishing/deburr.mt) | 500 | 66 | 672.991 | 583.968 | 431.772 | 1.152× | 1.559× |
| [`finishing/delayed_hold`](../../demos/industrial_mt/finishing/delayed_hold.mt) | 500 | 66 | 677.210 | 580.992 | 410.011 | 1.166× | 1.652× |
| [`finishing/overload`](../../demos/industrial_mt/finishing/overload.mt) | 76 | 66 | 104.153 | 95.537 | 66.467 | 1.090× | 1.567× |
| [`fleet/dock`](../../demos/industrial_mt/fleet/dock.mt) | 100 | 66 | 117.990 | 108.443 | 87.726 | 1.088× | 1.345× |
| [`fleet/recover`](../../demos/industrial_mt/fleet/recover.mt) | 160 | 66 | 236.107 | 216.185 | 180.363 | 1.092× | 1.309× |
| [`fleet/stage`](../../demos/industrial_mt/fleet/stage.mt) | 120 | 66 | 142.725 | 132.106 | 104.479 | 1.080× | 1.366× |
| [`gimbal/blur`](../../demos/industrial_mt/gimbal/blur.mt) | 155 | 67 | 104.463 | 74.874 | 56.348 | 1.395× | 1.854× |
| [`gimbal/nominal`](../../demos/industrial_mt/gimbal/nominal.mt) | 155 | 67 | 103.156 | 73.071 | 54.205 | 1.412× | 1.903× |
| [`gimbal/recovery`](../../demos/industrial_mt/gimbal/recovery.mt) | 155 | 67 | 102.769 | 73.569 | 54.664 | 1.397× | 1.880× |
| [`lift/jam`](../../demos/industrial_mt/lift/jam.mt) | 53 | 68 | 39.467 | 35.057 | 18.047 | 1.126× | 2.187× |
| [`lift/nominal`](../../demos/industrial_mt/lift/nominal.mt) | 100 | 68 | 70.751 | 62.979 | 30.090 | 1.123× | 2.351× |
| [`lift/recovery`](../../demos/industrial_mt/lift/recovery.mt) | 100 | 68 | 70.573 | 63.979 | 31.036 | 1.103× | 2.274× |

## 复现测量

使用版本 `2a0279c927749bd36498c39105abfd9834c8fddc`，保持 Python 断言开启。
Linux 测试主机使用 AMD Ryzen 9 9950X3D、Python 3.12.3、MuJoCo 4.2.0、
NumPy 2.5.5、llvmlite 0.50.0（LLVM 22.1.0）、Z3 5.5.0 和 GCC 13.3。
计时使用固定在 CPU 24–29 上的六个进程，验证同时使用 CPU 0–7。
请按主机调整 CPU 编号或省略 `taskset`。

```sh
python -m pip install -e '.[test,compiler,formal,mujoco]'
export OPENBLAS_NUM_THREADS=1 MUJOCO_GL=egl QT_QPA_PLATFORM=offscreen
out=$(mktemp -d)
taskset -c 0-7 python -m demos.industrial_mt.verify_industrial_suite --jobs 6 --output "$out/gates"
taskset -c 24-29 python -m tools.bench_industrial_mt --jobs 6 --repeat 5 > "$out/results.json"
```

[基准程序](../../tools/bench_industrial_mt.py)先对每种后端预热一次，再轮换顺序计时五次。
每次运行都新建仿真环境。计时范围包括前台执行、物理步进、独立进程启动和 JSON 通信。
编译、链接、激活、关闭及断言均在计时区间之外。JIT 单独编译。独立程序重新解析经验证的
`-O2` IR，将生成的目标文件与 C11 运行时链接。耗时受硬件与主机负载影响，增益图检查和轨迹
对比均未设耗时门槛。
