# LLVM execution across 34 industrial MT cases

[简体中文](industrial-mt.zh-CN.md) · [Workcells](../../demos/industrial_mt/README.md) · [PR run](industrial-mt.json) · [Initial run](industrial-mt-initial.json) · [Benchmark code](../../tools/bench_industrial_mt.py)

For this 34-case run use revision `61b0ed3`. See the [40-case follow-up](industrial-gains.md) for the two new gain-graph workcells.

Running all 34 cases once at their median times took **5.047 s** in the interpreter,
**4.526 s** with warm LLVM JIT and **3.459 s** from saved LLVM IR linked with the C11
runtime. The palletizer and finishing cells accounted for 85% of the standalone time
saved. The standalone process was slower on all six claw and chute programs.

## Timing and precision

Each row sums the 34 per-case medians in milliseconds. Speedup divides the interpreter
sum by the compiled sum. The last two columns count cases that beat the interpreter.

| Run | Interpreter | LLVM JIT | IR + C11 | JIT faster | Standalone faster |
| --- | ---: | ---: | ---: | ---: | ---: |
| PR rerun | 5,046.538 | 4,525.921 (1.115×) | 3,459.100 (1.459×) | 29/34 | 26/34 |
| Initial run | 5,047.494 | 4,629.619 (1.090×) | 3,465.991 (1.456×) | 32/34 | 24/34 |

The median of the individual case speedups was 1.089× for JIT and 1.179× for standalone
in the PR run. A long program contributes more to the summed times. Differences near
1× may reflect timing variation. Each JSON file contains all five raw times per
backend and case, numerical differences, physical measurements and compiler hashes.

Both runs compared **14,895 ordered receipts and 20 echoes per sweep** across ten
workcells, including 14 fault or recovery programs. JIT reproduced the interpreter
exactly. The largest standalone difference was 5.55 × 10⁻¹⁷ in a `fleet/stage` receipt,
well within the 1e-10 absolute tolerance. Every physical metric matched. For example,
after a 214.4 mm displacement the fleet recovered to within 1.29 mm of its target radius.
The jammed CNC door required one retry before machining.

The [five gates](../../demos/industrial_mt/README.md#five-verification-gates) check
static admission, Z3 obligations, repeatability and JIT parity, simulated physics and
the full test suite. Each program passed 64–66 checks including all 54 language
obligations. The standalone benchmark separately replayed the interpreter and C11
host under the same MuJoCo monitor. It checked 155,350 integration steps per mode
for finite state and force values with zero solver warnings. The physical checks
apply to these trajectories. They do not certify machine safety or timing deadlines.

## Per-program results

The PR rerun measured milliseconds. Parentheses show speedups. A dagger (†) marks a
fault or recovery case. Select a name to inspect its MT source.

| Program | Receipts | Interpreter | LLVM JIT | IR + C11 |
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

## Reproduce the measurement

Run from the checkout root on Linux with a C11 compiler. Choose six available CPU
IDs or omit `taskset` to use the first available CPUs. Keep Python assertions enabled.
The report uses Python 3.12.3, llvmlite 0.50.0 (LLVM 22.1.0), Z3 5.5.0, MuJoCo 4.2.0,
NumPy 2.5.5 and GCC 13.3 on an AMD Ryzen 9 9950X3D.

```sh
python -m pip install -e '.[test,compiler,formal,mujoco]'
export OPENBLAS_NUM_THREADS=1 MUJOCO_GL=egl QT_QPA_PLATFORM=offscreen
out=$(mktemp -d)
python -m demos.industrial_mt.verify_industrial_suite --jobs 6 --output "$out/gates"
taskset -c 24-29 python -m tools.bench_industrial_mt --jobs 6 --repeat 5 > "$out/results.json"
```

The runner uses six concurrent workers pinned individually to CPUs 24–29. It warms
each mode once per case and rotates the order across five trials. Every trial gets
a fresh robot and plant. Timing covers foreground execution including physics, receipt
processing, and standalone process startup and JSON pipes. Loading, activation,
shutdown, compilation, linking and assertions are outside the timed region.
[The four gain-graph timings](gain-simulations.md) include activation and shutdown
and use a different workload.

The standalone build emits `.ll` at `-O2` with `--verify-z3`, reparses it with LLVM,
verifies the module and links the resulting object to the C11 runtime. The native
process exchanges calls with the same simulated devices. The JIT compiles independently
through `Robot.run`. The three chute cases use path depth and action yielding for
the interpreter and JIT. The standalone compiler uses its default scheduler.
The CNC finish case uses `targetRPM=1250` throughout.

The PR run used revision `61b0ed35b492983c5075efaa0264a41713eb18e5`. The initial
measurement used the same workcell programs in a local checkout with compiler code
from `48ef13c`. The PR corrects velocity register readback for rotated vehicles and
adds a regression check. All 34 CIR and LLVM IR hashes, receipt counts and physical
metrics matched the initial measurement. The initial results retain their own samples
and source digest. The new runner also includes the benchmark and C11 host in its
source digest.
