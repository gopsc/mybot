# MT 编译器与边缘运行时性能基准报告

[English](mt-compiler.md) · [原生运行时 ABI](../mt-runtime-abi.zh-CN.md) · [形式化规范](../mt-formal-spec.zh-CN.md) · [原始数据（JSON）](mt-compiler.json)

本报告对比 `.mt` 矩阵动作 DSL 在四种执行模式下的延迟与吞吐表现：

1. **Python 解释器**（`pymybot/actions.py` 中的 `ActionRunner`）
2. **进程内 LLVM JIT**（`Robot.run(..., backend="llvm")`，含可选 `_native_fastpaths` 扩展）
3. **独立 C11 边缘运行时 — JSON HAL**（`mt_run_edge()` + JSON 字符串回执回调，无 Python）
4. **独立 C11 边缘运行时 — 类型化 HAL**（`mt_run_edge()` + 结构化 `mt_edge_param` 回调，无 Python）

---

## 中位延迟（ms）与相对 Python 解释器的加速比

测试在单核绑核下重复 **9 次** 取中位数（`taskset -c 7`，`x86_64` Linux，Python 3.12.3，`llvmlite 0.50.0`，GCC 13.3.0，`-O2`）。两个进程内后端共用同一输出收集器并交替先后顺序计时；全部 C 边缘测试均校验派发轨迹与输出回执与 Python 解释器完全一致。

| 基准负载 | 驱动调用次数 | Python 解释器 | 进程内 LLVM JIT | C11 边缘（JSON HAL） | C11 边缘（类型化 HAL） |
| --- | ---: | ---: | ---: | ---: | ---: |
| **轨迹矩阵**（`5,000` 行） | 5,000 | 6.364 ms | **1.698 ms**（`3.75×`） | **0.551 ms**（`11.5×`） | **0.272 ms**（`23.4×`） |
| **带捕获 `@while` 循环** | 500 | 15.618 ms | **2.106 ms**（`7.42×`） | **0.224 ms**（`69.9×`） | **0.246 ms**（`63.6×`） |
| **`@Parallel` 双分支步态** | 500 | 0.751 ms | **0.471 ms**（`1.60×`） | **0.053 ms**（`14.2×`） | **0.031 ms**（`24.5×`） |
| **递归 `@Reflex` 调用** | 416 | 18.572 ms | **3.300 ms**（`5.63×`） | **0.377 ms**（`49.3×`） | **0.336 ms**（`55.3×`） |

## 吞吐量、编译耗时与宿主回调次数

| 基准负载 | 冷编译耗时 | 热缓存命中 | JIT 宿主回调次数 | JSON 边缘吞吐 | 类型化边缘吞吐 |
| --- | ---: | ---: | ---: | ---: | ---: |
| **轨迹矩阵** | 45.09 ms | 0.035 ms | 3 | 907 万次/秒 | **1,839 万次/秒** |
| **带捕获 `@while` 循环** | 68.12 ms | 0.026 ms | 1,002 | 224 万次/秒 | 204 万次/秒 |
| **`@Parallel` 双分支步态** | 50.17 ms | 0.027 ms | 507 | 947 万次/秒 | **1,631 万次/秒** |
| **递归 `@Reflex` 调用** | 100.43 ms | 0.026 ms | 1,680 | 110 万次/秒 | 124 万次/秒 |

> **JSON HAL 基线：** 仅执行 5,000 次轨迹 JSON 模拟驱动的 `snprintf` 格式化与输出拷贝（不含任何动作运行时）本身就耗时 **0.381 ms**；其余 **0.170 ms** 即涵盖完整编译循环、预算检查与流式回执校验。换用类型化 HAL 跳过 `snprintf` 后，总轨迹耗时降至 **0.272 ms**（约 **54 ns/次**）。

---

## ARM 边缘目标体积（通过 `pymybot compile` 交叉编译）

| 目标三元组 | `while` `.o` | `parallel` `.o` | `reflex` `.o` | 5,000 行 `trajectory` `.o` |
| --- | ---: | ---: | ---: | ---: |
| `armv6-unknown-linux-gnueabihf`（树莓派 Zero W） | 13.9 KiB | 15.9 KiB | 20.6 KiB | 80.7 KiB |
| `armv7-unknown-linux-gnueabihf`（树莓派 Zero 2 W，32 位） | 13.1 KiB | 15.5 KiB | 19.5 KiB | 80.6 KiB |
| `aarch64-unknown-linux-gnu`（树莓派 Zero 2 W，64 位） | 13.1 KiB | 15.6 KiB | 19.0 KiB | 80.8 KiB |

独立 C11 运行时（`mybot_edge.c` + `mt_json.c` + `mybot_rt.c`）的可执行代码段（`.text`）总计约 62 KiB。针对锁页或低内存边缘设备的 `mt_json.c` 内存开关见 [原生运行时 ABI](../mt-runtime-abi.zh-CN.md#边缘内存调优树莓派-zero-与低内存目标)。

---

## 复现方式

```sh
python -m pip install -e ".[compiler]"
taskset -c 7 python tools/bench_dsl_compiler.py --repeat 9 --opt 2 --hal-floor
```

- 计时涵盖单次运行的宿主初始化、注册表/帧建立、驱动调用、回执校验、输出预算记账与清理回收。
- 计时不含编译、ELF 进程加载与打印最终结果。
- 未编译 C 扩展的纯源码安装会自动回退至纯 Python 回执字节计数与 `ctypes` 回调。

相关文件：[原始采样（JSON）](mt-compiler.json) · [基准脚本](../../tools/bench_dsl_compiler.py) · [C 录制 HAL](../../tools/bench_dsl_edge.c)
