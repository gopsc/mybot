# 原生 MT 动作运行时 ABI

[English](mt-runtime-abi.md) · [形式化规范](mt-formal-spec.zh-CN.md) · [形式化验证说明](../formal/README.zh-CN.md) · [性能基准报告](benchmarks/mt-compiler.zh-CN.md) · [ARM 部署草案](mt-edge/README.zh-CN.md)

编译产出的 `.mt` 动作目标文件是由 LLVM 生成的自包含原生模块。它在架构上清晰划分了**控制流与受检数学运算**（由编译后的原生代码负责）与**变量存储、回执、预算和硬件 I/O**（由宿主运行时负责）：

```mermaid
flowchart LR
    HOST["宿主运行时<br/>（Python JIT 或 C11 边缘宿主）"] -->|"mt_run(mt_rt*)"| OBJ["编译后的动作目标<br/>（LLVM IR → .o / .so / JIT）"]
    OBJ -->|"mt_vtable 回调 +<br/>内联原子停止/步数检查"| HOST
    HOST -->|"play(device, params, &receipt)"| HAL["硬件 HAL<br/>（I2C · SPI · UART · 仿真）"]
```

每个通过验证的模块都导出以下五个 C 符号（声明见 [`pymybot/compiler/c_runtime/mybot_rt.h`](../pymybot/compiler/c_runtime/mybot_rt.h)）：

| 导出符号 | 作用 |
| --- | --- |
| `int32_t mt_run(mt_rt *)` | 主入口；校验 `abi_version == MT_ABI_VERSION`，并驱动根协程运行至结束。 |
| `int32_t mt_eval_vars(mt_rt *, mt_frame *, int32_t id)` | 使用调用方的操作数栈、数值解析器与步数预算，求值编译后的惰性 `@Vars` 表达式。 |
| `const char *mt_program_json(void)` | 完整 UTF-8 JSON 程序描述符（符号表、寄存器图、声明块、Reflex ID、CIR 与轨迹表）。 |
| `const char *mt_edge_schema(void)` | 面向独立 C 宿主的紧凑 UTF-8 模式描述符（SQL 标量默认值、受保护设备名、Reflex 入口、覆盖绑定）。 |
| `mt_string_table` | 以 `NULL` 结尾的模块常量字符串指针表，便于宿主在加载时一次性解码缓存。 |

> 宿主运行时与编译后的动作目标必须使用**相同的目标三元组（target triple）和 C ABI** 编译链接。

---

## 1. 快速开始：独立 C11 边缘控制器（`mt_run_edge`）

`mt_run_edge` 可在**完全不依赖 Python** 的纯 C11 环境中运行**完整的 `.mt` 语言**——支持块级 `@Vars`（含十进制 `ROUND_HALF_UP` 舍入与 `precision` 格式）、`@Alias`、写时复制 `@Struct` JSON、回执捕获（`$var=field.path`）、`@while`/`@if`、`@Reflex` 递归调用以及 `@Parallel` 协作并行。

### 编译与链接

```sh
# 1. 编译目标文件（同时在同目录生成配套 C 运行时源码与头文件）
pymybot compile --robot robot.sql --input action.mt --emit obj --verify-z3 -o action.o

# 2. 将控制器代码与三个运行时源文件一起链接
cc -std=c11 -O2 -Wall -Wextra -Werror \
  controller.c mybot_rt.c mybot_edge.c mt_json.c action.o -lm -o controller
```

### 示例：JSON 回执 HAL

```c
#include "mybot_rt.h"
#include <stdio.h>

static int32_t play(void *user, const char *device, size_t count,
                    const mt_edge_param *params, mt_receipt *r) {
    (void)user; (void)device; (void)count; (void)params;
    static const char measured[] = "{\"result\":\"OK\",\"sensor\":{\"position\":42}}";
    r->json = measured;
    r->size = sizeof(measured) - 1;
    return 0;
}

static void observe(void *user, const char *json, size_t size, int echo) {
    (void)user;
    if (echo) {
        fwrite(json, 1, size, stdout);
        putchar('\n');
    }
}

int main(void) {
    mt_edge_host host = {.play = play, .output = observe};
    int status = mt_run_edge(&host);
    if (status) fprintf(stderr, "%s\n", host.error);
    return status;
}
```

### 示例：零格式化类型化 HAL（推荐用于高频控制环）

在高频传感器/执行器回路中，`play()` 可以直接返回原生类型化字段，跳过 `snprintf` 与 JSON 扫描：

```c
typedef struct {
    mt_edge_param fields[2];
} sensor_hal;

static int32_t sample(void *context, const char *device, size_t argc,
                      const mt_edge_param *args, mt_receipt *r) {
    sensor_hal *sensor = context;
    (void)device; (void)argc; (void)args;
    sensor->fields[0] = (mt_edge_param){
        .name = "position", .name_size = 8,
        .value = {.tag = MT_EDGE_NUM, .number = 27.5}
    };
    sensor->fields[1] = (mt_edge_param){
        .name = "count", .name_size = 5,
        .value = {.tag = MT_EDGE_INT, .signed_integer = 3}
    };
    r->fields = sensor->fields;
    r->count = 2;
    return 0;
}
```

### `mt_run_edge` 核心契约

- **参数借用：** 按表头顺序为每个已解析设备调用一次 `play()`。每个参数包含 `name`、`name_size`，以及 `MT_EDGE_NUM`（binary64）或 `MT_EDGE_TEXT`（UTF-8 指针与字节长度，允许内嵌 NUL）。参数缓冲区仅在回调期间有效。
- **回执（二选一）：**
  - **JSON 字节（`r->json`、`r->size`）：** 必须为非空 UTF-8 JSON 对象，生命周期持续至下一次宿主回调。无捕获行时通过单趟零 DOM 流式扫描校验；非规范格式（如 `{ "x": 1e2 }`）会在送往 `host.output` 前规范化（`{"x":100.0}`）。
  - **类型化字段（`r->fields`、`r->count`）：** 支持 `MT_EDGE_INT`/`MT_EDGE_UINT`（精确 64 位十进制）、`MT_EDGE_NUM`、`MT_EDGE_BOOL`、`MT_EDGE_NULL`、`MT_EDGE_TEXT` 及嵌套 `MT_EDGE_OBJECT`/`MT_EDGE_ARRAY`。设置 `host.output_fields` 可直接接收类型化回执；否则 `host.output` 接收其紧凑 JSON 序列化。
- **状态与上限：** 若含 `"result"` 键，其值须为去空白后等于 `"OK"` 的字符串。无论是否注册观察者，宿主始终强制执行 **10,000 条回执**、**8 MiB 紧凑 UTF-8 总输出**、深度 **32** 与有限数值限制。
- **从 C 读取回执字段（`mt_receipt_get`）：** `mt_receipt_get(r, "sensor.position", &value)` 按点分路径读取大小写敏感对象键（空路径返回整张回执）。独立持有的回执须零初始化并在使用后调用 `mt_receipt_clear` 释放。
- **运行期绑定（`host.bindings`）：** 在 SQL 默认值、顶层脚本声明和编译期覆盖之后生效；数值保留原 `@Vars` 的 `precision` 与 `round` 设置。
- **不可变 `@Struct`：** 采用引用计数 JSON 节点与路径写时复制，小数点与系统 locale 无关，且十进制 `ROUND_HALF_UP`（28 位精度）与 Python 保持一致。

### 边缘内存调优（树莓派 Zero 与低内存目标）

[`mt_json.c`](../pymybot/compiler/c_runtime/mt_json.c) 中的流式扫描器将每个打开对象的前 **8** 个键保存在栈上；对更宽的对象，默认在静态零初始化 `.bss` 段预留 **16 MiB** 哈希索引（`MT_RECEIPT_KEY_SLOTS = 1 << 21`）。在按需分页的 Linux 上，未触碰的 `.bss` 不占物理内存；但若在实时守护进程中使用 `mlockall()` 或部署到内存受限设备，建议按以下开关编译 `mt_json.c`：

| 编译开关（作用于 `mt_json.c`） | 效果 |
| --- | --- |
| `-DMT_RECEIPT_KEY_SLOTS=1024` | 将静态索引缩减至 **8 KiB**（超过 1,024 键时自动退化为无分配线性比对，不降低校验强度）。 |
| `-DMT_RECEIPT_LAZY_KEYS` | 彻底移除静态 `.bss` 表，仅在扫描宽对象时按报文大小按需分配。 |

---

## 2. 轻量纯数值控制器（`mt_run_numeric`）

如果脚本仅包含纯数值轨迹、常量表达式、`@if`/`@while` 与 `@Parallel`（不涉及 `@Vars`/`@Struct`/捕获），只需链接 `mybot_rt.c`（代码段仅约 6.6 KiB）：

```sh
cc -std=c11 -O2 controller.c mybot_rt.c gait.o -lm -o controller
```

```c
#include "mybot_rt.h"
#include <stdio.h>

static int32_t play(void *user, const char *device, size_t n, const mt_param *params) {
    (void)user;
    for (size_t i = 0; i < n; ++i)
        printf("%s.%s = %.17g\n", device, params[i].name, params[i].value);
    return 0;
}

int main(void) {
    return mt_run_numeric(NULL, NULL, play);
}
```

- 自动应用编译期嵌入的 SQL `Alias` / 字面 `Vars` / 绑定参数名提示。
- `play()` 返回 0 视为隐式 `{"result":"OK"}`；遇到超出数值子集的特性立即以状态码 `1` 拒绝，绝不静默误派发。

---

## 3. 返回值与错误码

所有虚表（vtable）回调共享同一 C 签名：

```c
typedef int32_t (*mt_callback)(mt_rt *rt, mt_frame *frame,
                               int32_t a, int32_t b,
                               const char *s, const char *t,
                               double x, double *out);
```

- 模块字符串 `s`/`t` 以 NUL 结尾，且在指针前 4 字节带有小端 UTF-8 长度，可通过 `mt_string_size(s)` 读取（支持内嵌 NUL）。
- 回调禁止跨越 ABI 边界 `longjmp` 或抛出 C++ 异常；请将诊断信息存入宿主状态并返回负数错误码，让 LLVM 执行 `unwind` 清理路径。

| 回调返回值 | `mt_run()` 返回值 | 含义 |
| :---: | :---: | --- |
| `0` | `0` | 成功（正数 `1` / `2` 用于约定的布尔结果或回退请求） |
| `-1` | `1` | 脚本 / 回执 / 校验错误 |
| `-2` | `2` | 硬件驱动 / HAL 错误 |
| `-3` | `3` | 预算耗尽 / 超时 / 停止信号取消 |
| `-4` | `4` | 宿主 / ABI 版本 / 内存分配错误 |

---

## 4. 运行时结构体、能力标志与快速路径

使用 `mt_rt_init()` 初始化 `mt_rt`（设置 `abi_version = MT_ABI_VERSION`、`custom_budget = 1`、`native_values = 0`、`planned_rows = 0`，并将未填回调设为 fail-closed）。高性能宿主（如进程内 Python JIT 宿主）可通过能力标志启用原生快速路径：

| 字段 / 标志 | 作用 |
| --- | --- |
| `abi_version` | 必须等于 `MT_ABI_VERSION`，`mt_run` 入口在调用任何回调前先做校验。 |
| `stop_flag`、`deadline_ns`、`countdown`、`custom_budget` | 当 `custom_budget == 0` 时，LLVM 在原生检查点直接原子读取 `*stop_flag`，并最多每 32 个纯检查点（以及每次驱动边界）轮询截止时间；`custom_budget == 1` 则逐点调用 `budget_check` / `eval_step`。 |
| `eval_steps`、`eval_limit` | 原生表达式步数计数器（进入表达式设为 `100000`，外部为 `-1`）；常量折叠在 O(1) 内一次性扣除对应步数。 |
| `exec_depth`、`reflex_depth` | 跨活动与挂起 `@Parallel` 分支共享的全局嵌套深度计数器（上限 32）。 |
| `native_values`、`operand_stack`、`top` | 当 `native_values == 1` 时，LLVM 使用 514 槽原生 `mt_val` 栈（`tag = 1` 为 Float64，`tag = 2` 为 Bool）及帧局部 `slots`/`row_values` 缓冲，直接在 LLVM `double`/`i1` 寄存器中执行类型特化的 `mt_ssa_*` 求值器。 |
| `generation`、`frame->slots` | 面向 `scalar_slots` 的代次（epoch）标量缓存。代次不匹配时调用无副作用的 `slot_probe(a)`；普通数值捕获原地更新槽位，作用域/会话/分支合并/非数值变更推进 `generation`（溢出回绕前清空所有帧槽位）。 |
| `frame->row_values` | 帧级数值参数暂存缓冲，每行入口由 LLVM 内联清零精确字节宽（`width * sizeof(mt_val)`）。 |
| `planned_rows`、`frame->prebound`、`frame->header_ready` | 搭配 `native_values == 1` 与 `custom_budget == 0` 启用静态表头缓存（`static_header`）、融合派发捕获（`row_dispatch`）与无声明 `@Reflex` 预绑定快速路径（`prebound=1`、`header_ready=block_id+1`）。 |

---

## 5. 虚表（Vtable）操作参考

### 帧、作用域与并发调度

| 操作 | 契约说明 |
| --- | --- |
| `run_enter(s, b)` | 建立根会话；`s` 为顶层声明块 ID 的 JSON 数组，`b` 为 Reflex、GainGraph 和 GraphControl 本地目标的总数。 |
| `depth_enter` / `depth_leave` | 维护全局活动序列帧计数（根帧外最多 32 层嵌套/挂起）。 |
| `budget_check(a)` | 执行停止/取消/超时检查。`a == 0` 必检；`a > 0` 仅当列 `a - 1` 为所属设备首列时检查。 |
| `scope_push(s, t)` / `declare(a)` / `scope_pop` | 遍历体 `t` 校验并准备 `s` 中声明，仅快照声明名集合，安装块 `a`，退出时精确恢复声明名。 |
| `session_push(a, s)` / `reflex_bind` / `session_pop` / `reflex_return(a, b)` | 进入块 `a` 定义的 Reflex（校验深度与硬件/flow 保护），快照全量存储，安装默认值与大小写敏感实参，退出时恢复存储并向调用方返回 `sink.last`（空体为 `{"result":"OK"}`）。 |
| `fork_push(a, s)` / `fork_absorb(a)` / `fork_close` | 按函数 ID 列表 `s` 创建 `a` 个隔离分支覆盖层；分支 `a` 完成时立即合入父层并递减 `alive`；退出时释放子帧数组。 |
| `unwind` | 幂等异常清理：递归清理子帧/分支、关闭表达式守卫、弹栈作用域与会话、归还深度并丢弃未合并分支写入。 |

### 矩阵表头、数据行与捕获

| 操作 | 契约说明 |
| --- | --- |
| `header_begin(a)` / `resolve_device(a, b, s, t, x)` / `resolve_header(a, b, s, t)` | 开启块 `a` 表头，解析设备与参数名（静态符号索引或动态表达式），校验标量误用与重复目标，计算设备级 `active` 位。 |
| `static_header(a)` | 计划模式快速路径：校验并复用块 `a` 的字面表头缓存计划。 |
| `param_begin_row` / `param_set_f64(a, x)` / `param_set_value(a, s)` / `param_inherit(a)` | 清空行缓冲；写入数值或动态类型参数（拒绝 bool/null，普通驱动接收序列化 JSON 及按 `precision` 格式化的数字，图和控制器接收原类型的值）；处理 `-` 跳过或全 `-` 填 `0.0`。 |
| `capture_key(a, s)` / `capture_freeze(a, s, t)` / `mark_echo(a)` | 收集字段键（`a=0`）或已求值数组下标（`a=1`），冻结列 `a` 的捕获目标 `s` 与回执路径 `t`，或标记 `?` 回显。 |
| `dispatch_device(a)` / `capture_apply(a)` | 仅对各已解析设备的首列生效：校验目标、调用驱动、增益图、控制器或创建 Reflex 子帧，按序执行捕获、记录可见回执、按需回显并检查预算。 |
| `row_dispatch(a, b)` | 计划模式融合路径：在 CIR 派发 PC `b` 处一次性完成首列 `a` 的派发与静态捕获。 |
| `numeric_row(a, b, s, t, x)` | 可选单行纯数值轨迹快路径（`a`=表 ID，`b`=列宽，`s`=`double*`，`x`=首格值，`t!=NULL` 表示前缀预算已检）。返回 `0` 表示完成，副作用前返回 `+2` 回退逐格回调。 |
| `numeric_table(a, b, s, t, x)` | 可选整表批处理快路径，仅在根函数 `TABLE_BEGIN` 处尝试一次（`x`=总行数）。须保持逐行预算、回执与精确失败行号 `frame->row`；返回 `0` 完成或 `+2` 回退 `numeric_row`。 |

### 表达式与惰性 `@Vars`

| 操作 | 契约说明 |
| --- | --- |
| `expr_begin(a)` / `eval_step(a)` / `expr_end` | 开闭 100,000 步表达式守卫（`a=0` 入口检预算，`a=1` 用于捕获下标）；`eval_step` 扣除 `a or 1` 步。 |
| `push_f64(x)` / `push_bool(a)` / `push_text(a, s)` / `var_read(s)` / `slot_probe(a)` | 压入类型化操作数、读取绑定或无副作用探测标量缓存槽。 |
| `select_field(s)` / `select_index` | 读取 JSON 对象字段 `s` 或校验非负整数数组下标。 |
| `number_pair` / `binary_value(s)` / `negate_value(a)` / `logical_value(a, s)` / `drop_value` / `condition` / `set_error(s)` | 弹出双浮点对供 LLVM 原生运算（`+1`）或由宿主处理混合/文本/布尔运算；强制严格布尔条件并记录诊断。 |

读取惰性 `@Vars` 时，宿主在 `var_read` 中调用 `mt_eval_vars(rt, frame, id)`，沿用该声明创建时的数值解析器（仅限 `@Vars`/`@Struct`）、数值递归守卫与共享步数预算，随后校验有限性并应用十进制 `ROUND_HALF_UP`。

## 6. 本地增益图与控制器

[增益图和控制器声明](mt-formal-spec.zh-CN.md#7-增益图与采样控制)沿用 ABI 版本 1。六种表达式标签、16 字节的 `mt_val` 以及虚表布局均保持不变。复数使用 JSON 数组 [re, im]，四元数使用 [w, x, y, z]。增益图和控制器直接接收有类型的 JSON 实参，数字不按显示精度格式化，容器不转为文本。SQL 硬件驱动仍使用原有文本接口。

程序中包含任意一种新声明时，`mt_program_json()` 和 `mt_edge_schema()` 均包含三个以声明名为键的对象。

| 对象 | 内容 |
| --- | --- |
| `gain_graphs` | 增益图源配置，保留声明与节点顺序 |
| `graph_controls` | 控制器配置及其对已命名增益图的引用 |
| `graph_analysis` | 通过检查的节点 ID 与签名、读出节点下标、权重、按数据包顺序排列的边、分组、矩阵 P、同步矩阵幂、布尔支撑、方法、轮数和回执策略 |

这些字段均参与 `cir_sha256` 计算。没有新声明的程序省略这三个字段。启用 `--verify-z3` 后，生成目标文件前会沿两个导出的常量指针查找数据，逐项核对长度前缀、字节偏移、内容和结束符。

解释器和 JIT 使用 [Python 内核](../pymybot/gain_graph.py)。在 `mt_run_edge` 中，[mybot_edge.c](../pymybot/compiler/c_runtime/mybot_edge.c) 内部包含 [mt_gain_graph.c](../pymybot/compiler/c_runtime/mt_gain_graph.c) 及其头文件。请将这两个文件与生成的运行时放在同一目录。第 1 节的链接命令仍然适用。编译时使用标准 IEEE 浮点语义，关闭 fast-math。仅支持数字的适配器在运行入口拒绝含本地目标的程序。

完整宿主在调用 HAL 前解析增益图和控制器的名称。仍须为外部设备提供有效的 `play` 回调，回调无需实现图运算。图调用沿用行缓冲、捕获计划和预算。隐藏回执不发送给观察者，仍须保留最后结果供 Reflex 返回。读出失败时，在本次捕获及该行后续驱动调用之前停止。调度更新或预测期间取消运行也会触发清理。

每次调用 `mt_run_edge` 均拥有独立的图会话。各分支按写时复制规则持有状态，完成时仅移交本分支调用过的引擎。目标文件不保存会话状态。数据包历史最多覆盖 256 轮、64 个节点和 256 条边。每个腕部控制器最多保存 1,024 个速率样本。仿真世界的坐标约定须单独设置。抛光装置使用 Z 轴向上和 ZYX 转轴，平面编队示例使用 Y 轴向上。
