# LLVM simulation results

[简体中文](gain-simulations.zh-CN.md) · [Raw times, hashes and metrics](gain-simulations.json) · [Runner](../../tools/bench_gain_simulations.py) · [34 industrial simulations](industrial-mt.md)

The four closed-loop simulations produced identical numerical results across the interpreter,
LLVM JIT and native code built from serialized LLVM IR. Warm JIT reduced the median time
in every case. Each first JIT run took longer than one interpreted run.

## Closed-loop times

Times are milliseconds. Each speedup divides the interpreter median by the corresponding
compiled median. The first JIT call includes compilation and execution and is shown separately.

| Plant | Receipts | Interpreter | First JIT | Warm JIT | IR + C11 |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Formation](../../demos/sim_formation/) | 601 | 71.733 | 328.921 | 60.905 (1.18×) | 52.120 (1.38×) |
| [Polishing](../../demos/sim_polishing/) | 2,504 | 656.270 | 976.382 | 597.584 (1.10×) | 422.390 (1.55×) |
| [Print register](../../demos/gain_workcells/register.mt) | 679 | 50.409 | 333.372 | 41.836 (1.20×) | 34.593 (1.46×) |
| [Drill wrist](../../demos/gain_workcells/wrist.mt) | 482 | 55.447 | 291.381 | 44.147 (1.26×) | 38.929 (1.42×) |

Each sample starts with a fresh robot. Timing starts after construction and includes activation,
all physical steps, receipt handling and shutdown. After one warm-up per backend, the runner
rotates execution order over nine repetitions. Every run must match the reference receipt
sequence, keys, nonnumeric values and types, with a finite absolute numerical tolerance of
1e-10. The maximum observed numerical difference was zero across 4,266 receipts per sweep.

For the standalone column the runner emits a verified `.ll` file at `-O2`, reads it back,
runs LLVM verification, emits an object and links the C11 runtime. Timing includes launching
the process and exchanging live device commands and receipts with the Python plant.
It excludes compilation and linking. The interpreter and JIT use Python graph kernels and
the standalone binary uses C kernels. These are whole-system measurements. They include
the graph implementation, simulator and transport costs.

Small actions can reverse the result. A separate fixed-clock replay of 12 Spider, Fuxi, Hero
and collision cases matched 2,484 receipts and 41,926 foreground state values exactly.
The sum of per-case medians over five warm trials was 223.109 ms interpreted, 218.463 ms
JIT (1.02×) and 272.225 ms standalone (0.82×). This comparison timed foreground execution
on CPU 27, including standalone process launch and pipes. Timer waits advanced cumulative
model ticks. The comparison excludes activation, shutdown and asynchronous daemon state.

## Precision and process checks

- The formation finished within 2.196 mm of the target radius. The default polishing trial
  had RMS errors of 1.801° in attitude and 0.314 N in contact force.
- The [industrial workcells](../../demos/gain_workcells/) held the printed colour gap to
  0.04144 mm or less and resumed printing 0.36 s after a slip. The drill fired once at
  tick 79 with a simulated tip error of 0.00643 mm.
- The LLVM replay of the two external polishing archives checked 32 trials for each of
  two estimators and two presets. All 64,000 control frames had full participation and
  all 44,800 polishing samples maintained contact. Over 128 runs, worst absolute differences
  from the archive were 1.726e-13° in attitude error, 1.654e-12 N in load, zero in acquisition
  index and 5.552e-16 in root weights. The threshold was 1e-8 with no relative tolerance.

The [Z3 checks](../../formal/README.md) cover the specified language properties, graph
contracts and translation checks. Each compilation returned 66 `unsat` results, or 67 for
the wrist with its additional hexadecimal literal check. Physical tolerances and timings
are observations for these simulations. They cannot certify machine safety or deadlines.

## Reproduction

Measured at `48ef13cd028f7ac8a7f59d812f64545c8708dfb2` on Linux x86-64, AMD Ryzen 9 9950X3D,
Python 3.12.3 with native fast paths, llvmlite 0.50.0 (LLVM 22.1.0), Z3 5.5.0, MuJoCo 4.2.0
and GCC 13.3. Other tests ran on separate CPUs. From the repository root, choose an available
CPU in place of 7 if needed. The last command requires a local QuaternionConsensus-Artifact
directory supplied as `ARCHIVE`.

```sh
python -m pip install -e '.[test,compiler,formal,mujoco]'
OPENBLAS_NUM_THREADS=1 taskset -c 7 python -m tools.bench_gain_simulations --repeat 9
OPENBLAS_NUM_THREADS=1 python -m demos.sim_polishing.replay_trials "$ARCHIVE" --backend llvm --jobs 4
```

| Input archive | SHA-256 |
| --- | --- |
| retained-series.npz | `91b350bbe7e83cdf14c3d13a34aedea591e47a4a5846dc0e9d54a7e3886be9ff` |
| weighted-series.npz | `19878406859e296c036faf0258b87efad1a8c9f2fb9a27c94c4554e0abc4b140` |
