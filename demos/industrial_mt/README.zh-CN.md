# 工业矩阵动作工作站

[English](README.md) · [基准测试结果](../../docs/benchmarks/industrial-gains.zh-CN.md) · [验证程序](verify_industrial_suite.py)

12 个 MuJoCo 工作站共运行 **40 个程序**，其中 18 个覆盖故障或恢复场景。各 `.mt` 程序定义工序顺序和联锁条件，以 `_` 开头的文件是共享片段。前五个工作站使用 `world.toml` 和模拟 I²C，其余七个由受信任的本地 Python 驱动构建无界面的 MJCF 模型。

| 工作站 | 常规场景 | 故障或恢复场景 | 物理检查 |
| --- | --- | --- | --- |
| [表面精整](finishing/) | [buff](finishing/buff.mt)、[deburr](finishing/deburr.mt) | [delayed_hold](finishing/delayed_hold.mt)、[overload](finishing/overload.mt) | 法向力、姿态、失去接触次数及退刀间隙 |
| [检测](inspection/) | [routine](inspection/routine.mt) | [reject](inspection/reject.mt)、[reprobe](inspection/reprobe.mt) | 六个测点的位置、尝试次数及判级 |
| [夹爪](claw/) | [far](claw/far.mt)、[near](claw/near.mt) | [retry](claw/retry.mt) | 双指支撑、旋转后各顶点、落点及漂移 |
| [分拣滑道](chute/) | [paired](chute/paired.mt)、[staggered](chute/staggered.mt) | [occlusion](chute/occlusion.mt) | 接触顺序、入位边界及低照度停机 |
| [车队](fleet/) | [dock](fleet/dock.mt)、[stage](fleet/stage.mt) | [recover](fleet/recover.mt) | 三辆 AGV 的半径、间距及航向误差 |
| [码垛机械臂](arm/) | [spread](arm/spread.mt)、[stack](arm/stack.mt) | [bad_slot](arm/bad_slot.mt)、[miss](arm/miss.mt) | 指垫接触、关节限位及稳定支撑 |
| [起重机](crane/) | [crosswind](crane/crosswind.mt)、[deliver](crane/deliver.mt) | [overload](crane/overload.mt)、[sway_trip](crane/sway_trip.mt) | 残余摆动、落点及联锁 |
| [输送线](conveyor/) | [commission](conveyor/commission.mt)、[express](conveyor/express.mt)、[standard](conveyor/standard.mt) | [overweight](conveyor/overweight.mt) | 载荷、推杆接触、托盘支撑及计数 |
| [点焊机](weld/) | [reverse](weld/reverse.mt)、[standard](weld/standard.mt) | [short_stroke](weld/short_stroke.mt) | 试片选择、电极压力及脉冲时长 |
| [数控机床](cnc/) | [finish](cnc/finish.mt)、[stock](cnc/stock.mt) | [jam](cnc/jam.mt) | 滑台行程、防护门闭合、主轴转速及切削力 |
| [四柱升降台](lift/README.zh-CN.md) | [nominal](lift/nominal.mt) | [recovery](lift/recovery.mt)、[jam](lift/jam.mt) | 顶杆高度差、台面倾角、阻力解除后的恢复及提前停机 |
| [检测相机云台](gimbal/README.zh-CN.md) | [nominal](gimbal/nominal.mt) | [recovery](gimbal/recovery.mt)、[blur](gimbal/blur.mt) | 光轴偏差、连续稳定时间、曝光期间的位移及快门闭锁 |

## 复现数控机床精加工循环

在仓库根目录运行以下命令。使用 Python 3.11 或更新版本，保持断言开启，并确保系统允许 LLVM 即时编译执行。此例将主轴目标转速设为 1,250 转/分。编译命令将优化后的 IR 写入 `finish.ll`，运行命令则用 LLVM 对同一份源码即时编译并执行。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[compiler,formal,mujoco,test]"
out=$(mktemp -d)
cell=demos/industrial_mt/cnc
set -- --robot "$cell/robot.sql" --module-path "$cell/modules" --input "$cell/finish.mt" --var targetRPM=1250
.venv/bin/python -m pymybot check "$@"
.venv/bin/python -m pymybot compile "$@" --emit ll --opt 2 --verify-z3 --stats -o "$out/finish.ll"
.venv/bin/python -m pymybot run --no-agent "$@" --backend llvm
```

手动运行前五个工作站时，需加上 `--world "$cell/world.toml"`。夹爪和分拣滑道还需加上 `--module-path tests/fixtures/basic` 以加载 Lua 舵机和 PWM 模块。运行分拣滑道时，另给 `run` 传入 `--parallel-depth=path --parallel-yield=action`。验证程序会自动选用这些参数。

## 五项验证

1. **静态检查。** 每个入口都必须在不激活机器人的情况下通过 `pymybot check`。
2. **翻译验证。** 验证程序要求 54 项不同的语言级证明通过，并以 `--opt 2 --verify-z3` 编译每个程序。所有语言、CIR 和优化后 LLVM 验证条件均须返回 `unsat`，使用图控制的程序还须通过对应的图验证。
3. **回放对比。** 每个场景启动三次全新仿真。两次解释执行的数值差必须为零，LLVM 即时编译执行与解释执行参考值的数值绝对差不得超过 `1e-10`。对比涵盖回执、回显、指标与步数。列表顺序、对象键、字符串及布尔值均须完全一致。
4. **物理检查。** 三次运行均须通过工作站的 `assertions.py`，包括预期故障响应。监视器在每次积分步和前向计算后检查警告，以及状态、力和传感器读数是否有限。
5. **回归测试。** 完整验证要求仓库的 pytest 测试通过，且受检源码的指纹保持不变。结果写入 `verified.json` 和 `pytest.log`。指定一个或多个工作站时跳过此项，改写入 `diagnostic.json`。

可运行完整验证，或选定工作站进行诊断。资源有限时可调低 `--jobs`。

```sh
export QT_QPA_PLATFORM=offscreen
out=$(mktemp -d)
.venv/bin/python -m demos.industrial_mt.verify_industrial_suite --jobs 8 --output "$out/full"
.venv/bin/python -m demos.industrial_mt.verify_industrial_suite --cell lift --cell gimbal --jobs 2 --output "$out/subset"
# 在装有 C11 编译器的 Linux 上对比六个程序在三种后端的执行结果。
.venv/bin/python -m tools.bench_industrial_mt --cell lift --cell gimbal --jobs 2 --repeat 5 > "$out/timing.json"
.venv/bin/python -m pytest -q tests/test_industrial_mt.py tests/test_sim_motion.py
```

## 如何核对增益图反馈

13 个程序使用增益图。验证程序与独立执行基准均记录各程序的增益图调用次数（`graph_frames`）和根节点的最小权重（`min_weight`）。各工作站的断言会追踪图输出，直到控制指令写入仿真设备。[四项回归测试](../../tests/test_industrial_mt.py)保留图计算，分别用固定目标、单个惯性测量单元的读数或关闭同步修正来绕过图输出。每次回放都必须触发对应的反馈断言。

## DSL 覆盖范围

| 功能 | 源码 |
| --- | --- |
| 静态与动态表头、别名、舍入、显示精度及遥测 | [`inspection/_survey.mt`](inspection/_survey.mt) |
| 十进制和十六进制字面量、文本拼接、一元正负号、逻辑非、短路、表达式继承及前导短横线 | [`conveyor/commission.mt`](conveyor/commission.mt) |
| 四则运算、余数、比较、结构化数组、嵌套条件及循环 | [`arm/_palletize.mt`](arm/_palletize.mt)、[`inspection/_survey.mt`](inspection/_survey.mt)、[`cnc/_tend.mt`](cnc/_tend.mt) |
| 全短横线列的零值、文件局部遮蔽与恢复、带声明和无声明的回放 | [`claw/near.mt`](claw/near.mt)、[`claw/_grasp.mt`](claw/_grasp.mt)、[`claw/_release.mt`](claw/_release.mt) |
| 顶层合并的负相位初值及局部延迟合并 | [`claw/near.mt`](claw/near.mt)、[`claw/_transfer.mt`](claw/_transfer.mt) |
| Reflex 默认值、标量实参、私有写入及调用方捕获 | [`conveyor/commission.mt`](conveyor/commission.mt)、[`inspection/_survey.mt`](inspection/_survey.mt) |
| 整行求值、按首次出现顺序派发、并行分支局部写入、完成顺序及出错时的作用域恢复 | [`conveyor/commission.mt`](conveyor/commission.mt)、[`tests/test_industrial_mt.py`](../../tests/test_industrial_mt.py) |
| 按路径计深、按动作让出执行权、环境轮询及 SQL 触发器 | [`chute/occlusion.mt`](chute/occlusion.mt) |
| SQL 导入、触发器、控制器、守护任务、工艺文件引入及并行定位 | [`weld/robot.sql`](weld/robot.sql)、[`weld/_recipe.mt`](weld/_recipe.mt) |
| 会话参数覆盖、主轴轮询及重试 | [`cnc/finish.mt`](cnc/finish.mt)、[`cnc/jam.mt`](cnc/jam.mt) |
| 四元数融合、数据包、截止时间、预测及保持 | [`finishing/_controllers.mt`](finishing/_controllers.mt)、[`finishing/_cycle.mt`](finishing/_cycle.mt) |
| 复数加权一致性和各顶杆的同步修正 | [`lift/_cycle.mt`](lift/_cycle.mt) |
| Markley 姿态融合、机体系力矩及快门联锁 | [`gimbal/_inspect.mt`](gimbal/_inspect.mt) |
| 复数相位和线性读出、平面控制及线性时不变控制 | [`fleet/dock.mt`](fleet/dock.mt)、[`fleet/stage.mt`](fleet/stage.mt)、[`fleet/recover.mt`](fleet/recover.mt) |

质量、摩擦和伺服增益均为示例参数。Z3 验证语言及翻译属性。物理断言只覆盖特定仿真轨迹，无法证明实际设备的安全性。
