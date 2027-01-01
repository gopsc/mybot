# 34 个工业 MT 用例的 LLVM 执行结果

[English](industrial-mt.md) · [工业仿真](../../demos/industrial_mt/README.zh-CN.md) · [本次复测](industrial-mt.json) · [初次测量](industrial-mt-initial.json) · [基准程序](../../tools/bench_industrial_mt.py)

复现这 34 个用例时请使用版本 `61b0ed3`。新增两个增益图工作站的测试结果见[40 个用例的复测报告](industrial-gains.zh-CN.md)。

按每个用例的耗时中位数计算，执行 34 个用例需要 **5.047 秒**（解释器）、**4.526 秒**（预热后的 LLVM JIT）
和 **3.459 秒**（从 LLVM IR 生成并链接 C11 运行时的独立程序）。码垛和精加工两组用例贡献了独立程序总节省时间的 85%。
抓取和滑槽两组的六个程序均由解释器更快完成。

## 耗时和精度

每行统计 34 个用例各自中位耗时之和，单位为毫秒。加速比为解释器总耗时除以相应编译方式的总耗时。
最后两列统计比解释器更快的用例数。

| 测量 | 解释器 | LLVM JIT | IR + C11 | JIT 较快 | 独立程序较快 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 本次复测 | 5,046.538 | 4,525.921 (1.115×) | 3,459.100 (1.459×) | 29/34 | 26/34 |
| 初次测量 | 5,047.494 | 4,629.619 (1.090×) | 3,465.991 (1.456×) | 32/34 | 24/34 |

本次复测中，逐个计算用例加速比后再取中位数，JIT 为 1.089×，独立程序为 1.179×。
运行较久的用例对总耗时的影响更大。接近 1× 的差异可能来自计时波动。
两份 JSON 均保留各后端每个用例的五次原始耗时、数值差异、物理指标与编译产物哈希。

两次测量都覆盖十个工作单元，包括 14 个故障或恢复用例。每轮对比 **14,895 条有序回执和 20 条回显**。
JIT 与解释器完全一致。独立程序最大绝对差为 5.55 × 10⁻¹⁷，出现在 `fleet/stage` 的回执中，低于 1e-10 的绝对容差。
所有物理指标一致。例如，车队受扰偏移 214.4 mm 后恢复编队，最大半径误差小于 1.29 mm。
数控机床门卡滞后重试一次才开始加工。

[五项验证](../../demos/industrial_mt/README.zh-CN.md)覆盖静态检查、Z3 证明、重复性与 JIT 一致性、仿真物理约束和全仓库回归。
每个程序通过 64–66 项检查，其中包含全部 54 项语言级证明。基准程序另用同一个 MuJoCo 监视器分别回放解释器和独立程序，
每种方式检查 155,350 个积分步的状态及力值，全部为有限数，求解器警告为零。
物理检查仅适用于这些轨迹，不能据此认定真机安全或满足实时期限。

## 分项结果

下表为本次复测的中位耗时，单位为毫秒，括号内为加速比。† 表示故障或恢复用例。点击名称可查看 MT 源码。

| 用例 | 回执数 | 解释器 | LLVM JIT | IR + C11 |
| --- | ---: | ---: | ---: | ---: |
| [`arm/bad_slot`](../../demos/industrial_mt/arm/bad_slot.mt)† | 262 | 224.553 | 206.131 (1.089×) | 121.209 (1.853×) |
| [`arm/miss`](../../demos/industrial_mt/arm/miss.mt)† | 99 | 78.423 | 72.080 (1.088×) | 41.389 (1.895×) |
| [`arm/spread`](../../demos/industrial_mt/arm/spread.mt) | 524 | 439.913 | 400.339 (1.099×) | 237.666 (1.851×) |
| [`arm/stack`](../../demos/industrial_mt/arm/stack.mt) | 521 | 431.921 | 403.473 (1.071×) | 233.478 (1.850×) |
| [`chute/occlusion`](../../demos/industrial_mt/chute/occlusion.mt)† | 37 | 46.046 | 46.582 (0.988×) | 51.373 (0.896×) |
| [`chute/paired`](../../demos/industrial_mt/chute/paired.mt) | 115 | 54.442 | 55.640 (0.978×) | 58.897 (0.924×) |
| [`chute/staggered`](../../demos/industrial_mt/chute/staggered.mt) | 99 | 57.988 | 57.954 (1.001×) | 62.875 (0.922×) |
| [`claw/far`](../../demos/industrial_mt/claw/far.mt) | 14 | 75.489 | 75.005 (1.006×) | 80.480 (0.938×) |
| [`claw/near`](../../demos/industrial_mt/claw/near.mt) | 13 | 75.893 | 76.624 (0.990×) | 80.518 (0.943×) |
| [`claw/retry`](../../demos/industrial_mt/claw/retry.mt)† | 15 | 80.563 | 81.639 (0.987×) | 86.782 (0.928×) |
| [`cnc/finish`](../../demos/industrial_mt/cnc/finish.mt) | 28 | 15.447 | 13.985 (1.105×) | 14.520 (1.064×) |
| [`cnc/jam`](../../demos/industrial_mt/cnc/jam.mt)† | 30 | 17.120 | 15.660 (1.093×) | 16.199 (1.057×) |
| [`cnc/stock`](../../demos/industrial_mt/cnc/stock.mt) | 28 | 15.098 | 13.665 (1.105×) | 14.244 (1.060×) |
| [`conveyor/commission`](../../demos/industrial_mt/conveyor/commission.mt) | 12 | 6.402 | 6.445 (0.993×) | 6.637 (0.965×) |
| [`conveyor/express`](../../demos/industrial_mt/conveyor/express.mt) | 388 | 135.376 | 115.735 (1.170×) | 125.436 (1.079×) |
| [`conveyor/overweight`](../../demos/industrial_mt/conveyor/overweight.mt)† | 53 | 21.567 | 19.282 (1.119×) | 21.261 (1.014×) |
| [`conveyor/standard`](../../demos/industrial_mt/conveyor/standard.mt) | 472 | 165.606 | 140.762 (1.176×) | 151.851 (1.091×) |
| [`crane/crosswind`](../../demos/industrial_mt/crane/crosswind.mt) | 222 | 73.063 | 67.350 (1.085×) | 45.955 (1.590×) |
| [`crane/deliver`](../../demos/industrial_mt/crane/deliver.mt) | 222 | 73.792 | 69.385 (1.064×) | 47.661 (1.548×) |
| [`crane/overload`](../../demos/industrial_mt/crane/overload.mt)† | 2 | 1.893 | 1.686 (1.123×) | 1.769 (1.070×) |
| [`crane/sway_trip`](../../demos/industrial_mt/crane/sway_trip.mt)† | 262 | 69.551 | 60.357 (1.152×) | 53.413 (1.302×) |
| [`finishing/buff`](../../demos/industrial_mt/finishing/buff.mt) | 2,500 | 709.653 | 610.431 (1.163×) | 431.254 (1.646×) |
| [`finishing/deburr`](../../demos/industrial_mt/finishing/deburr.mt) | 2,500 | 670.738 | 586.307 (1.144×) | 431.453 (1.555×) |
| [`finishing/delayed_hold`](../../demos/industrial_mt/finishing/delayed_hold.mt)† | 2,500 | 663.152 | 572.948 (1.157×) | 406.724 (1.630×) |
| [`finishing/overload`](../../demos/industrial_mt/finishing/overload.mt)† | 411 | 102.311 | 95.111 (1.076×) | 66.229 (1.545×) |
| [`fleet/dock`](../../demos/industrial_mt/fleet/dock.mt) | 602 | 116.675 | 108.533 (1.075×) | 87.070 (1.340×) |
| [`fleet/recover`](../../demos/industrial_mt/fleet/recover.mt)† | 1,214 | 232.259 | 214.476 (1.083×) | 178.593 (1.300×) |
| [`fleet/stage`](../../demos/industrial_mt/fleet/stage.mt) | 722 | 141.013 | 128.571 (1.097×) | 103.010 (1.369×) |
| [`inspection/reject`](../../demos/industrial_mt/inspection/reject.mt)† | 334 | 79.571 | 64.968 (1.225×) | 61.329 (1.297×) |
| [`inspection/reprobe`](../../demos/industrial_mt/inspection/reprobe.mt)† | 334 | 77.327 | 63.734 (1.213×) | 60.329 (1.282×) |
| [`inspection/routine`](../../demos/industrial_mt/inspection/routine.mt) | 301 | 68.759 | 56.922 (1.208×) | 54.222 (1.268×) |
| [`weld/reverse`](../../demos/industrial_mt/weld/reverse.mt) | 20 | 8.804 | 8.512 (1.034×) | 8.722 (1.009×) |
| [`weld/short_stroke`](../../demos/industrial_mt/weld/short_stroke.mt)† | 19 | 7.660 | 7.385 (1.037×) | 7.603 (1.007×) |
| [`weld/standard`](../../demos/industrial_mt/weld/standard.mt) | 20 | 8.470 | 8.241 (1.028×) | 8.948 (0.947×) |

## 复现方法

在安装了 C11 编译器的 Linux 主机上，从仓库根目录执行。选择六个可用的 CPU 编号，也可以省略 `taskset` 使用前几个可用的 CPU。
请保持 Python 断言开启。实测环境为 AMD Ryzen 9 9950X3D、Python 3.12.3、llvmlite 0.50.0（LLVM 22.1.0）、
Z3 5.5.0、MuJoCo 4.2.0、NumPy 2.5.5 和 GCC 13.3。

```sh
python -m pip install -e '.[test,compiler,formal,mujoco]'
export OPENBLAS_NUM_THREADS=1 MUJOCO_GL=egl QT_QPA_PLATFORM=offscreen
out=$(mktemp -d)
python -m demos.industrial_mt.verify_industrial_suite --jobs 6 --output "$out/gates"
taskset -c 24-29 python -m tools.bench_industrial_mt --jobs 6 --repeat 5 > "$out/results.json"
```

六个并发进程分别固定在 CPU 24–29。每个用例的每种方式预热一次，随后轮换执行顺序，计时五次。
每次均新建机器人和仿真环境。计时范围为前台执行，包括物理步进、回执处理及独立程序启动和 JSON 管道通信。
加载、激活、关闭、编译、链接与断言均在计时区间之外。[四个增益图仿真](gain-simulations.zh-CN.md)使用不同的工作负载，且计时包含激活和关闭。

独立程序用 `-O2` 和 `--verify-z3` 输出 `.ll`，由 LLVM 重新解析并验证模块，再生成目标文件并链接 C11 运行时。
它通过管道访问同一组仿真设备。JIT 由 `Robot.run` 单独编译。滑槽的三个用例在解释器和 JIT 中按路径计算深度并按动作让出执行权，
独立程序使用编译器默认调度。三种方式的 CNC 精加工用例均使用 `targetRPM=1250`。

本次复测使用版本 `61b0ed35b492983c5075efaa0264a41713eb18e5`。初测时，工作单元程序在本地运行，编译器版本为 `48ef13c`。
本次合入修正了车辆旋转后的速度寄存器读数，增加了对应的回归检查。全部 34 个程序的 CIR 和 LLVM IR 哈希、回执数与物理指标均与初测相同。
初测数据单独保留了原始样本与源码摘要。新版程序计算源码摘要时还包含基准程序和 C11 宿主。
