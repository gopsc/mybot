# MT Compiler & Edge Runtime Benchmarks

[简体中文](mt-compiler.zh-CN.md) · [Native Runtime ABI](../mt-runtime-abi.md) · [Formal Specification](../mt-formal-spec.md) · [Raw Data (JSON)](mt-compiler.json)

This report compares execution latency and throughput across four execution modes of the `.mt` Matrix Action DSL:

1. **Python Interpreter** (`ActionRunner` in `pymybot/actions.py`)
2. **In-Process LLVM JIT** (`Robot.run(..., backend="llvm")`, with optional `_native_fastpaths`)
3. **Standalone C11 Edge — JSON HAL** (`mt_run_edge()` with JSON receipt callbacks, zero Python)
4. **Standalone C11 Edge — Typed HAL** (`mt_run_edge()` with structured `mt_edge_param` callbacks, zero Python)

---

## Median Latency (ms) & Speedup vs. Python Interpreter

Measured across **9 runs** pinned to a single core (`taskset -c 7`, `x86_64` Linux, Python 3.12.3, `llvmlite 0.50.0`, GCC 13.3.0, `-O2`). Both in-process backends share the same output collector and alternate timing order; all C edge runs validate exact dispatch traces and output receipts against the Python interpreter.

| Workload | Driver Calls | Python Interp | LLVM JIT (in-process) | C11 Edge (JSON HAL) | C11 Edge (Typed HAL) |
| --- | ---: | ---: | ---: | ---: | ---: |
| **Trajectory** (`5,000` rows) | 5,000 | 6.364 ms | **1.698 ms** (`3.75×`) | **0.551 ms** (`11.5×`) | **0.272 ms** (`23.4×`) |
| **`@while` with capture** | 500 | 15.618 ms | **2.106 ms** (`7.42×`) | **0.224 ms** (`69.9×`) | **0.246 ms** (`63.6×`) |
| **`@Parallel` 2-branch gait** | 500 | 0.751 ms | **0.471 ms** (`1.60×`) | **0.053 ms** (`14.2×`) | **0.031 ms** (`24.5×`) |
| **Recursive `@Reflex`** | 416 | 18.572 ms | **3.300 ms** (`5.63×`) | **0.377 ms** (`49.3×`) | **0.336 ms** (`55.3×`) |

## Throughput, Compile Latency & Host Call Counts

| Workload | Cold Compile | Warm Cache Hit | JIT Host Calls | JSON Edge Throughput | Typed Edge Throughput |
| --- | ---: | ---: | ---: | ---: | ---: |
| **Trajectory** | 45.09 ms | 0.035 ms | 3 | 9.07M calls/s | **18.39M calls/s** |
| **`@while` with capture** | 68.12 ms | 0.026 ms | 1,002 | 2.24M calls/s | 2.04M calls/s |
| **`@Parallel` 2-branch gait** | 50.17 ms | 0.027 ms | 507 | 9.47M calls/s | **16.31M calls/s** |
| **Recursive `@Reflex`** | 100.43 ms | 0.026 ms | 1,680 | 1.10M calls/s | 1.24M calls/s |

> **JSON HAL floor:** Replaying the recording JSON trajectory driver (`snprintf` + output copy) alone—without any action runtime—takes **0.381 ms** across 5,000 calls. The remaining **0.170 ms** covers the entire compiled loop, budget checks, and streaming receipt validation. Using typed fields removes `snprintf` and cuts total trajectory latency to **0.272 ms** (~54 ns/call).

---

## ARM Edge Object Sizes (Cross-Compiled via `pymybot compile`)

| Target Triple | `while` `.o` | `parallel` `.o` | `reflex` `.o` | 5,000-row `trajectory` `.o` |
| --- | ---: | ---: | ---: | ---: |
| `armv6-unknown-linux-gnueabihf` (Pi Zero W) | 13.9 KiB | 15.9 KiB | 20.6 KiB | 80.7 KiB |
| `armv7-unknown-linux-gnueabihf` (Pi Zero 2 W, 32-bit) | 13.1 KiB | 15.5 KiB | 19.5 KiB | 80.6 KiB |
| `aarch64-unknown-linux-gnu` (Pi Zero 2 W, 64-bit) | 13.1 KiB | 15.6 KiB | 19.0 KiB | 80.8 KiB |

The standalone C11 runtime (`mybot_edge.c` + `mt_json.c` + `mybot_rt.c`) compiles to ~62 KiB of executable `.text`. For memory-locked or low-RAM edge controllers, see the `mt_json.c` tuning flags in [mt-runtime-abi.md](../mt-runtime-abi.md#edge-memory-tuning-raspberry-pi-zero--tight-ram-targets).

---

## Reproducing

```sh
python -m pip install -e ".[compiler]"
taskset -c 7 python tools/bench_dsl_compiler.py --repeat 9 --opt 2 --hal-floor
```

- Timings include per-run host setup, registry/frame initialization, driver calls, receipt validation, output budget accounting, and teardown.
- Timings exclude compilation, ELF loading, and printing final trace output.
- Installs without a C compiler fall back cleanly to the pure-Python receipt size counter and `ctypes` ABI callbacks.

Sources: [Raw samples (JSON)](mt-compiler.json) · [Benchmark harness](../../tools/bench_dsl_compiler.py) · [C recording HAL](../../tools/bench_dsl_edge.c)
