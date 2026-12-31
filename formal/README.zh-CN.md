# 矩阵动作程序的形式化验证（Z3）

[English](README.md) · [形式化规范](../docs/mt-formal-spec.zh-CN.md) · [原生运行时 ABI](../docs/mt-runtime-abi.zh-CN.md)

`formal/` 模块基于 **Z3**（`z3-solver`）提供两层机器可检验的正确性保障：
1. **54 条语言级安全证明义务**：覆盖 `.mt` 语义规则与编译器优化不变量；
2. **逐程序翻译验证**（`pymybot compile --verify-z3`）：对具体机器人脚本产出的 **MT-CIR** 以及 **经 `-O2` 优化后的实际 LLVM IR** 进行 SMT 校验。

---

## 快速开始

```sh
python -m pip install -e ".[compiler,formal]"

# 运行全部 54 条语言级 Z3 证明
python -m formal.run_proofs

# 运行正向证明与反向变异测试（验证破坏语义时必出反例）
python -m pytest -q tests/test_formal_z3.py

# 编译并对具体脚本执行 Z3 全链路验证（语言 + CIR + 优化后 LLVM IR）
pymybot compile --robot robot.sql --input action.mt --emit ll --opt 2 --verify-z3 -o action.ll
```

### 证明执行机制（[`model.py`](model.py)）

每条验证条件均执行**两阶段反证检查**（单次求解超时 30 秒）：
1. **前提一致性检查（要求 `sat`）：** 单独求解假设前提，确认前提不自相矛盾，杜绝“空洞证明（vacuous proof）”。
2. **结论反证检查（要求 `unsat`）：** 加入 `Not(conclusion)` 并要求返回 `unsat`，证明在建模域内不存在任何反例。若返回 `sat`（附具体反例模型）或 `unknown`，均以 `VerificationError` 失败关闭。

---

## 1. 语言级证明义务（共 `54` 条）

实现位于 [`theorems.py`](theorems.py)、[`strict_expressions.py`](strict_expressions.py)、[`scheduler.py`](scheduler.py) 和 [`graph_theorems.py`](graph_theorems.py)。

| 类别 | 证明名称 | 证明内容 |
| --- | --- | --- |
| **后端选择（1）** | `execution.strict_backend` | 检查 `Robot.run` 的默认参数和实际后端选择函数。若 LLVM 不可用，默认调用和显式 `llvm` 都报错，只有 `auto` 会回退到解释器。测试还在实际入口记录编译器和解释器调用，重复验证该规则，并检查编译器收到 `compat=False`。 |
| **布尔字面量和优先级（2）** | `expression.boolean_literals`、`expression.comparator_hierarchy` | 检查两个字面量、CIR 的 `BOOL` 标签，以及以布尔字面量为左操作数的全部短路读取路径。对任意四个有限 binary64 输入，符号求值解析后的全部 32 种“大小比较、相等判断、大小比较”组合，覆盖有空格和无空格两种写法。 |
| **十六进制转换（1）** | `expression.hex_binary64` | 用独立给出的二进制有理数和 Z3 舍入结果核对矩阵和表达式解析。33 个带不同符号的样例涵盖舍入中点、次正规数、负零、最大有限值和溢出。编译时还会逐一检查程序中的十六进制表达式字面量。 |
| **加法与拼接（2）** | `expression.plus_conversion`、`resource.concat_bytes` | 检查覆盖六种标签的 100 对有序操作数，包含数值溢出、`.15g`、小写布尔文本以及应拒绝的组合。证明对于任意非负 UTF-8 字节长度，实际拼接检查等价于 8 MiB 上限。 |
| **严格一元运算（2）** | `expression.strict_unary`、`resource.strict_unary` | 检查表达式和引用的严格模式默认值、所有单前缀和双前缀的从右向左指令顺序及标签约束。在已用运算符数为 0 到 512 的每个状态下检查解析器处理各前缀的一步转换。 |
| **表达式类型系统（2）** | `expression.preservation`、`expression.frontend_table` | 在全部 6 种值标签（`N/T/B/O/A/Z`）与接收端上下文上，受检求值派发与类型判定一致；直接导入并穷举验证生产代码 [`operator_type()`](../pymybot/compiler/types.py) 的每条运算签名。 |
| **IEEE-754 双精度与 `fmod`（6）** | `float64.guard`、`float64.divisor`、`float64.division`、`float64.dispatch_sink`、`float64.struct_sink`、`fmod.truncating_remainder` | 基于 Z3 `FPSort(11, 53)`（就近舍入偶）：有序区间检查 `[-DBL_MAX, +DBL_MAX]` 精确等价于有限编码；除数守卫同时拦截 `+0.0` 与 `-0.0`；受检写入在派发缓冲和 `@Struct` 叶节点上保持有限性不变式；在实数域精化截断取余 `fmod`。 |
| **注册表、作用域与 `@Reflex`（4）** | `registry.protected_write`、`registry.protected_absorb`、`scope.exact_restoration`、`reflex.confinement` | 受保护的 `flow_refs` 与非标量硬件/守护不可被覆盖或遮蔽；词法块退出精确恢复声明名同时保留外部捕获；`@Reflex` 退出回滚整个调用方存储（含 `@Struct` 替换），仅调用处显式捕获可写入 `sink.last`。 |
| **`@Parallel` 协作并发（6）** | `parallel.active_noninterference`、`parallel.completion_visibility`、`parallel.pc_refinement`、`parallel.unique_next`、`parallel.hole_scan`、`parallel.error_unwind_confinement` | 活动分支间私有写入彼此隔离；已完成分支立即向父层发布且未遮蔽读可见；可恢复 PC 状态机与参考轮转器等价（有界 2 分支 × 0..2 行）且下一个可运行分支唯一、空槽扫描受分支数秩函数约束；任一分支失败时丢弃全部未提交覆盖而保留已提交父层状态。 |
| **`@Merge` 与纵向继承（7）** | `merge.device_disjointness`、`merge.negative_phase_seed`、`inheritance.desugaring`、`merge.output_bounds`、`merge.negative_phase_induction`、`inheritance.desugaring_induction`、`merge.negative_phase_seed_scan` | 源码表头设备不相交；在 `MAX_MERGED_ROWS` / `MAX_MERGED_CELLS` 守卫下所有展平索引不越界；同时给出具体与**无界归纳证明**（最高 20,000 行）覆盖负相位向前播种与 `-` 继承（跳过 vs. 补 `0.0`）。 |
| **资源与预算上限（4）** | `resource.depth`、`resource.output_budget`、`resource.fold_debit_induction`、`resource.fold_debit_threshold` | 活动与挂起守卫总深度始终 $\le 32$；输出收集器保持 10,000 条与 8 MiB 上限；O(1) 常量折叠批量扣步与逐次扣 1 步等价且在完全相同的阈值触发耗尽。 |
| **编译快路径与回执记账（8）** | `lowering.fold_identity`、`lowering.capture_aware_load`、`lowering.literal_cache_key`、`lowering.static_header_cache`、`lowering.inplace_slot_update`、`resource.compact_json_size`、`edge.streaming_receipt_status_dfa`, `edge.streaming_receipt_equiv` | 位级精确的 `x * +1.0`；无别名捕获的加载前递；`ScalarLoads` 键安全；静态表头缓存失效条件；带代次（含回绕与舍入）的原地 binary64 槽更新；UTF-8 紧凑 JSON 字节数精确记账；流式回执状态机与去空白 `"OK"` 及规范化紧凑字节准入等价。 |
| **增益图和控制器（9）** | `graph.*` | 第 4 节列出了每条证明的范围及对应的 Lean 定理。 |

---

## 2. 逐程序编译验证（`pymybot compile --verify-z3`）

### 阶段 A：源码 → MT-CIR（[`verify_cir.py`](verify_cir.py)）

| 证明名称 | 对当前编译程序的校验内容 |
| --- | --- |
| `cir.graph_contracts` | 核对源声明、CIR、边缘描述符和控制器配置，重建混合矩阵、通信根、周期和截止约束。仅用于含图或控制器声明的程序。 |
| `cir.budget_cycles` | 从 CIR 控制流图（含 `@while`、轨迹表循环、`@Parallel` 与全 Reflex 过近似调用边）移除预算检查节点后，证明剩余图严格无环。 |
| `cir.row_atomicity` | 证明每一行中所有 `EVAL_*` / `PARAM_SET` / 捕获下标冻结均严格先于该行任何 `DISPATCH_DEVICE` / `CAPTURE_APPLY`。 |
| `cir.row_and_branch_refinement` | 从展开源码树独立重建控制结构、表头激活位、继承源、精确 binary64 轨迹常量（含 `-0.0` 符号位）、捕获计划与分支/Reflex 顺序并逐点比对。 |
| `cir.expression_graphs` | 逐一核对生成的寄存器图与源 AST，检查字面量的精确类型和位模式，禁止布尔有效载荷和数值有效载荷相互替代。 |
| `cir.hex_literals` | 根据表达式中各十六进制字面量的源码区间独立还原绝对值，不依赖 `float.fromhex`。用 Z3 就近舍入到偶数并核对 binary64 位模式，覆盖动态表头、捕获下标和惰性初值。前缀正负号由单独的 CIR 指令处理。 |
| `cir.constant_folds` | 对生产 `fold_constants()` 折叠的每棵子树在 Z3 binary64 中独立重算，验证精确 IEEE-754 位、有限性与解释器步数一致。 |

### 阶段 B：`-O2` 优化后的实际 LLVM IR（[`verify_llvm.py`](verify_llvm.py)、[`llvm_ssa.py`](llvm_ssa.py)）

直接解析 LLVM 优化管线之后的最终模块（通过目标数据布局与实际加载的虚表槽位识别副作用，而不轻信元数据注释）：

| 证明名称 | 对优化后 LLVM 模块的校验内容 |
| --- | --- |
| `llvm.graph_descriptor_integrity` | 含图或控制器声明时，沿优化后函数的真实返回指针核对两个描述符的字节内容。 |
| `llvm.budget_cycles` | 验证 `-O2` 优化未消除任何 CFG 循环、`@Parallel` 取模游标回绕或可恢复入口/挂起 PC 上的预算或原子停止检查。 |
| `llvm.fp_guards` | 验证每条存活的 `fdiv`/`frem` 指令均由 `±0.0` 除数守卫支配，且其结果在流入任何汇点或分支前必经 `[-DBL_MAX, +DBL_MAX]` 有限性检查。 |
| `llvm.effect_order` | 按 boxed、native 与 planned 三种 ABI 能力特化 CFG，校验内联 `row_values` 清零的精确地址与字节宽、行内先求值后派发顺序、融合 `row_dispatch`/`reflex_return` 捕获 PC、预绑定 Reflex 标记，以及 `numeric_table` 资格、常量表位与回退路径。 |
| `llvm.unwind_balance` | 追踪步进、表达式、捕获及特化函数中的每条负数错误返回路径，确认必须经过 `unwind` 清理调用，禁止漏清理直接返回。 |
| `llvm.ssa_refinement` | 将每个类型特化 `mt_ssa_*` 辅助函数的结果存储与 CIR 数值/布尔寄存器图做符号等价比对，涵盖短路 phi、IEEE-754 舍入、负零符号位、精确二次幂乘除改写与有限交换律。 |

---

## 3. 信任边界（TCB）与反向变异测试

表达式验证使用实际的词法与语法分析器。有限样例的结论限于所列输入。语法识别、源码区间、十进制格式化，以及独立将十六进制数字转换成有界有效数的过程仍属信任边界。验证器保留前 15 个十六进制有效数字，并用一位记录余下数字中是否有非零位，足以区分 binary64 舍入中点与略高于中点的值。

| 层级 | 保障方式 |
| --- | --- |
| 语言类型规则、binary64 守卫、作用域/Reflex/Parallel 模型、合并/继承归纳、缓存与回执记账 | **Z3 机器证明（`unsat`）** |
| 源码 → MT-CIR 降级与常量折叠 | **逐次编译 Z3 翻译验证（`verify_cir.py`）** |
| 优化后 LLVM IR 控制流、浮点守卫、副作用顺序、错误清理、SSA 算术 | **逐次编译 Z3 翻译验证（`verify_llvm.py`、`llvm_ssa.py`）** |
| 词法/语法树、C 运行时（`mybot_edge.c`、`mt_json.c`）、`_native_fastpaths.c`、LLVM 目标机器码生成、C 编译器与硬件驱动 | **信任边界 / 工程测试保障**：差分回放（`tests/test_compiler_diff.py`、`tests/compiler_oracle.py`）、800 组 JSON 回执模糊测试（`tests/test_compiler_edge_receipts.py`）、C11 `-Werror` + ASan/UBSan（`tests/test_compiler_edge_runtime.py`） |

**反向变异测试（[`tests/test_formal_z3.py`](../tests/test_formal_z3.py)）：** 故意注入缺陷——放宽 `operator_type`、删除循环检查点（CIR 与优化后 LLVM）、将捕获前移到求值之前、反转 `@Parallel` 顺序、将轨迹 `0.0` 翻转为 `-0.0`、篡改折叠位或步数、交换操作数、缩短行清零字节数、破坏除数/有限守卫、删去 unwind 清理、少计 UTF-8 回执字节——并断言每项变异都必须让 Z3 返回 `sat` 并给出反例。

## 4. 增益图的 Lean 4 证明来源与 Z3 对应关系

[graph_theorems.py](graph_theorems.py) 提供九条证明义务。数学依据为吴等人的 *Structural Balance of Complex Weighted Graphs and Multi-partite Consensus* 以及 *Consensus on Quaternion Gain Graphs: Strict Steps and the Aperiodicity Boundary*。在离散步长取到上界时，即使图满足结构平衡且有根，仍须检查非周期性。

下表中的 Lean 名称相对于所提供的 `QuaternionConsensus-Artifact/lean` 目录内的 `QSBG` 命名空间。Lean 证明涉及一般有限网络以及指定的抛光网络。Z3 检查局部恒等式与具体编译实例的约束。两套验证分别运行。

| 参考证明或实验 | Z3 证明或可执行检查 | 覆盖范围 |
| --- | --- | --- |
| `ComplexTransfer.lean` · `ComplexTransfer.embed_mul` | `graph.complex_embed_homomorphism` | 任意纯虚单位轴上的实多项式恒等式 |
| `ComplexTransfer.right_multiples`、`ComplexTransfer.left_not_kernel` | `graph.quat_noncommutativity_right_kernel` | 任意一条边对右乘向量的传递，以及左乘反例的 2k 残差 |
| `QuaternionHolonomy.lean` · `Holonomy.flat_iff_factorization`、`flat_iff_fundamental_tests` | `graph.gain_balance_holonomy` | 单位元基例及单位路径前缀传递的双向归纳步骤。分析器用 1e-9 容差检查实际生成森林及闭环边。 |
| `CorrectedCorollary.lean` · `Corollary.rooted_endpoint_iff_consecutive`、`SaturatedExample.signed_swap_failure`、`ConsensusLimit.limiting_weights` | `cir.graph_contracts` 与内核测试 | 重建有理数行和，比较 binary64 矩阵行，检查根可达性，排除 2 到分量大小之间的公共返回长度因子。测试覆盖平稳权重与有限轮读出。 |
| `DeadlineParticipation.lean` · `Deadline.coefficient_pos_iff`、`DeadlineExample.no_drops_at_twelve` | 内核测试与[归档回放](../tools/replay_qsbg_sensors.py) | 反向可达性给出精确支撑集，含无丢包、两时隙延迟的反例。 |
| `Retained.along_path`、`RetainedSharp.twelve_slots_iff` | `graph.deadline_hop_budget`、`cir.graph_contracts` | 假设每跳在 B+L 个时隙内完成，证明归纳步骤，并检查每张图的截止约束。 |
| `WeightDesign.half_sharp`、`WeightDesign.implemented_sharp`、`WeightSupremum.exact_supremum`、`WeightEndpoint.closed_maximum` | 有理数求值与 `cir.graph_contracts` | 将已证下界与要求的份额比较。Lean 给出紧下界与实数上确界。端点预设使用舍入后的坐标。 |
| 第 VII–XII 节的姿态和抛光实验 | `graph.sign_invariance_error`、`graph.sign_invariance_markley`、`graph.timestamp_monotonicity` | 翻转符号后规范化输入相同、十个矩阵分量不变以及最新数据包的更新规则 |
| 控制器守卫与命令限幅 | `graph.finiteness_and_norm_guard`、`graph.actuator_saturation` | 带显式输出有限性检查的 binary64 写入、实数标量限幅和速度向量模长约束 |

代数检查由 Z3 按单位模长等式化简多项式。[graph_contracts.py](graph_contracts.py) 使用精确十进制有理数重建声明的混合规则。其可信部分包括源码解析器、三角函数、静态图分析和有理数下界算法。Python 与 C 数值内核、特征值求解、HAL 和 MuJoCo 均通过回放测试。证明不涉及实体硬件的安全性，也不保证用户提供的任意 LTI 矩阵构成稳定闭环。反向测试分别破坏环增益、返回周期、混合矩阵行、截止约束、符号选择、限幅和两个 LLVM 描述符常量。

### 独立复现

在仓库根目录运行。Lean 检查需要安装 Elan 和 Lean 4.36.0。脚本核对指定验证记录和 40 份源码的哈希值，在全新的临时目录重建，执行原始公理审计，并用 `leanchecker` 逐一重放所有模块。审计记录共 2,560 个声明、1,926 条定理，依赖 `propext`、`Classical.choice` 和 `Quot.sound`。归档工具需要 NumPy，闭环回放还需要 MuJoCo。

```sh
artifact=/path/to/QSBG_AI/QuaternionConsensus-Artifact
python tools/replay_qsbg_lean.py "$artifact"
python -m tools.replay_qsbg_sensors "$artifact"
PYTHONPATH=. python demos/sim_polishing/replay_trials.py "$artifact"
```

传感器检查覆盖四份归档的 352,000 个调度。闭环回放在开启符号翻转和预测的 `burst_cap2` 级联传输条件下，覆盖 32 次试验 × 2 种估计器 × 2 种保留自权重的设计。[抛光测试](../tests/test_quat_polishing_parity.py)和[编队测试](../tests/test_complex_formation_sim.py)还会分别在新建的仿真环境中比较解释器、LLVM JIT 与独立 C11 运行结果。测试用 HAL 与 Python 仿真器通信，独立目标文件和 C 宿主执行增益图与控制律。

### 参考数据回放结果

本次回放采用所提供的归档、Python 3.12、NumPy 2.5.5 和 MuJoCo 4.2.0。闭环对照实验每次都新建仿真环境并使用解释器执行。另行开展的三后端对照测试使用第 0 号试验，绝对容差为 1e-10。

| 检查项目 | 观测结果 |
| --- | --- |
| 四份归档的发送时隙选择与来源参与情况 | 352,000 个调度全部一致。混合系数最大绝对差不超过 7.78 × 10⁻¹⁶。 |
| D=12、L=4 时，半自权重、四链路和端点设计各自的全员参与帧数 | B=2 时均为 16,000/16,000 帧。B=3 超出保证范围，均为 15,997/16,000 帧。 |
| 有界连续丢包且开启预测的抛光实验 | 128 次运行共 64,000 帧，每帧均有三个来源参与。44,800 个计划抛光采样点的接触力均超过 0.1 N。采集时刻下标全部一致。姿态误差与法向力的最大绝对差分别小于 1.73 × 10⁻¹³ 度和 1.66 × 10⁻¹² N。 |
| 三机器人平面编队 | 100 个时步后，测得半径与目标值 0.6 m 的最大绝对差不超过 2.20 mm。 |
