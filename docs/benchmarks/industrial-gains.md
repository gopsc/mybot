# Gain graph feedback in two industrial workcells

[简体中文](industrial-gains.zh-CN.md) · [Run the workcells](../../demos/industrial_mt/README.md) · [Plotted samples](industrial-gains-traces.csv) · [Raw times and metrics for all 40 programs](industrial-gains.json)

A four-jack lift finished a 120 mm stroke despite a sticking guide. An inspection
camera waited for vibration to settle before exposing a frame. Both decisions
depended on the graph output. Together the six new programs took **491 ms** in
the interpreter, **384 ms** with warm LLVM JIT and **244 ms** with standalone
code compiled from saved LLVM IR, summing the median time of each program.

## How feedback changed the outcome

![Lift skew with and without complex consensus and optical miss with and without quaternion fusion](../figures/industrial-gains.svg)

The shaded intervals show the scheduled disturbances. The dashed lines mark the
skew limit and the radius of the optical target. Each comparison reruns the same
`recovery.mt` recipe with the graph still executing. The bypass changes only
how the script uses its result. These additional runs are outside the timing sample.

- **[Four-jack lift](../../demos/industrial_mt/lift/README.md).** A 110 N drag on jack A
  began at 1.00 s. Complex consensus kept the largest height difference at
  1.926 mm. The deck rose 120.063 mm. Setting `syncGain` to zero in
  [the lifting cycle](../../demos/industrial_mt/lift/_cycle.mt) let skew reach
  2.526 mm at 1.04 s. The interlock ended the ramp and the deck settled at
  35.121 mm of travel. The orange line ends at that trip. In the separate
  mechanical jam case, the active controller also stopped, at 60.121 mm of travel.
- **[Inspection camera](../../demos/industrial_mt/gimbal/README.md).** A 40 ms torque
  pulse displaced the optical axis by up to 30.242 mm from the mark. Weighted
  quaternion fusion and rate feedback restored pointing. After 12 consecutive
  qualifying samples the camera exposed at 1.30 s, 390 ms later than in the
  undisturbed case. Smear over the 10 ms exposure was 0.0085 mm. Feeding
  `$(sample.obs[0])` into the controller in place of `$(drive.q)` in
  [the inspection cycle](../../demos/industrial_mt/gimbal/_inspect.mt) left a
  20.946 mm final miss and no frame. With fusion the final miss was 2.032 mm.
  Under sustained vibration the shutter stayed closed even inside the target.

The [CSV](industrial-gains-traces.csv) records JIT samples from the plotted windows.
The lift reports skew every 20 ms during the ramp. Blank values follow the trip.
The camera reports radial miss every 10 ms. Interpreter, JIT and standalone C11
agreed on the recovery runs with and without feedback. The bypassed versions
still passed all 68 lift and 67 camera Z3 checks. The workcell assertions caught
both bypasses by checking the actual commands. [Regression tests](../../tests/test_industrial_mt.py)
also bypass the fleet targets and the finishing tool's fusion link. Each bypass
must fail the corresponding workcell's feedback checks.

## Execution time and precision

Each row sums per-program medians in milliseconds. Speedup divides the interpreter
sum by the corresponding compiled sum. The three groups overlap.

| Programs | Interpreter | LLVM JIT | IR + C11 | JIT faster | IR + C11 faster |
| --- | ---: | ---: | ---: | ---: | ---: |
| New lift and gimbal | 491.180 | 383.530 (1.281×) | 244.390 (2.010×) | 6/6 | 6/6 |
| All gain graphs | 3,160.274 | 2,719.086 (1.162×) | 1,978.206 (1.598×) | 13/13 | 13/13 |
| Full industrial suite | 5,583.061 | 4,947.722 (1.128×) | 3,743.287 (1.491×) | 35/40 | 29/40 |

Both compiled paths reproduced all **2,730 receipts**, 718 graph calls and
physical metrics of the six new programs exactly. A monitored sweep covered
12,410 integration steps per mode. Across all 40 programs, the runner compared
17,625 receipts and 20 echoes, with 167,760 monitored steps per mode and zero
solver warnings. The sole numerical difference was 5.55 × 10⁻¹⁷ in a standalone
`fleet/stage` receipt, below the absolute tolerance of 1 × 10⁻¹⁰. All physical
metrics matched. The [prior 34 programs](industrial-mt.md) retained their CIR and
LLVM hashes, receipt counts and physical metrics.

All 40 programs passed the [five verification gates](../../demos/industrial_mt/README.md#five-verification-gates).
The full test run recorded 3,366 passes and the same 173 skips as the previous
run. The 34 original replay hashes were unchanged. All 40 verified IR hashes
matched the modules used by the standalone benchmark.

### The 13 programs that use gain graphs

Calls count live `@GainGraph` evaluations. Each Z3 count includes 54 language
checks, the CIR checks and the optimized LLVM checks. All returned `unsat`,
including `cir.graph_contracts` and `llvm.graph_descriptor_integrity`. The
physical and feedback checks cover specific simulated trajectories. They do
not establish safety on real machinery.

| Program | Calls | Z3 | Interpreter (ms) | JIT (ms) | IR + C11 (ms) | JIT speedup | IR + C11 speedup |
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

## Reproduce the measurements

Run at revision `2a0279c927749bd36498c39105abfd9834c8fddc` with Python assertions
enabled. The Linux host used an AMD Ryzen 9 9950X3D, Python 3.12.3, MuJoCo 4.2.0,
NumPy 2.5.5, llvmlite 0.50.0 (LLVM 22.1.0), Z3 5.5.0 and GCC 13.3. The measurement
used six workers on CPUs 24–29 while verification used CPUs 0–7. Adapt the CPU
sets to the host or omit `taskset`.

```sh
python -m pip install -e '.[test,compiler,formal,mujoco]'
export OPENBLAS_NUM_THREADS=1 MUJOCO_GL=egl QT_QPA_PLATFORM=offscreen
out=$(mktemp -d)
taskset -c 0-7 python -m demos.industrial_mt.verify_industrial_suite --jobs 6 --output "$out/gates"
taskset -c 24-29 python -m tools.bench_industrial_mt --jobs 6 --repeat 5 > "$out/results.json"
```

The [benchmark](../../tools/bench_industrial_mt.py) warms each backend once,
then rotates their order over five timed runs with a fresh plant each time.
It times foreground execution including physics, standalone process startup
and JSON communication. It excludes compilation, linking, activation, shutdown
and assertions. The JIT compiles independently. Standalone execution reparses
the verified `-O2` IR and links the resulting object with the C11 runtime.
Timings depend on host load and hardware. The graph checks and trajectory
comparisons have no performance threshold.
