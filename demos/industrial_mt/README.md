# Industrial Matrix Action workcells

[简体中文](README.zh-CN.md) · [Benchmark results](../../docs/benchmarks/industrial-gains.md) · [Verifier](verify_industrial_suite.py)

Twelve MuJoCo workcells run **40 programs**, including 18 fault or recovery cases. Each `.mt` program defines the sequence and interlocks. Files starting with `_` are shared fragments. The first five cells use `world.toml` and simulated I²C. The other seven build headless MJCF models in trusted local Python drivers.

| Cell | Regular cases | Fault or recovery cases | Physical checks |
| --- | --- | --- | --- |
| [Finishing](finishing/) | [buff](finishing/buff.mt), [deburr](finishing/deburr.mt) | [delayed_hold](finishing/delayed_hold.mt), [overload](finishing/overload.mt) | Normal force, attitude, contact loss and clearance |
| [Inspection](inspection/) | [routine](inspection/routine.mt) | [reject](inspection/reject.mt), [reprobe](inspection/reprobe.mt) | Six probe locations, attempts and grades |
| [Claw](claw/) | [far](claw/far.mt), [near](claw/near.mt) | [retry](claw/retry.mt) | Two-finger support, rotated corners, landing and drift |
| [Chute](chute/) | [paired](chute/paired.mt), [staggered](chute/staggered.mt) | [occlusion](chute/occlusion.mt) | Contact order, bay containment and low-light stop |
| [Fleet](fleet/) | [dock](fleet/dock.mt), [stage](fleet/stage.mt) | [recover](fleet/recover.mt) | Three AGVs, radius, spacing and heading errors |
| [Palletizer](arm/) | [spread](arm/spread.mt), [stack](arm/stack.mt) | [bad_slot](arm/bad_slot.mt), [miss](arm/miss.mt) | Pad contacts, joint limits and stable support |
| [Crane](crane/) | [crosswind](crane/crosswind.mt), [deliver](crane/deliver.mt) | [overload](crane/overload.mt), [sway_trip](crane/sway_trip.mt) | Residual swing, landing and interlocks |
| [Conveyor](conveyor/) | [commission](conveyor/commission.mt), [express](conveyor/express.mt), [standard](conveyor/standard.mt) | [overweight](conveyor/overweight.mt) | Measured load, ram contact, tray support and counter |
| [Spot welder](weld/) | [reverse](weld/reverse.mt), [standard](weld/standard.mt) | [short_stroke](weld/short_stroke.mt) | Coupon selection, electrode pressure and pulse duration |
| [CNC](cnc/) | [finish](cnc/finish.mt), [stock](cnc/stock.mt) | [jam](cnc/jam.mt) | Shuttle travel, door closure, spindle RPM and cutting force |
| [Four-jack lift](lift/) | [nominal](lift/nominal.mt) | [recovery](lift/recovery.mt), [jam](lift/jam.mt) | Jack skew, deck tilt, drag recovery and early stop |
| [Camera gimbal](gimbal/) | [nominal](gimbal/nominal.mt) | [recovery](gimbal/recovery.mt), [blur](gimbal/blur.mt) | Optical miss, settled dwell, exposure motion and shutter inhibition |

## Reproduce a CNC finishing cycle

Run from the repository root with Python 3.11 or newer, assertions enabled and LLVM JIT execution permitted. This example sets the spindle target to 1,250 RPM. The compiler writes optimized IR to `finish.ll`. The run command independently compiles and executes the same source with LLVM.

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

For the first five cells, add `--world "$cell/world.toml"`. Claw and chute also need `--module-path tests/fixtures/basic` for the Lua servo and PWM modules. For chute, pass `--parallel-depth=path --parallel-yield=action` to `run`. The verifier selects these options automatically.

## Five verification gates

1. **Static checks.** Every entry point must pass `pymybot check` without activating a robot.
2. **Translation.** The verifier requires 54 distinct language proofs and compiles each program with `--opt 2 --verify-z3`. All language, CIR and optimized LLVM checks, including graph checks when applicable, must return `unsat`.
3. **Replay.** Each case starts three fresh simulations. Two interpreter runs must match at zero tolerance. The LLVM JIT run must match the reference within an absolute tolerance of `1e-10` for numbers. The comparison covers receipts, echoes, metrics and step counters. List order, object keys, strings and Booleans must match exactly.
4. **Physics.** All three runs must pass the cell's `assertions.py`, including expected fault behavior. The monitor checks each integration step and forward calculation for warnings and nonfinite state, forces and sensor readings.
5. **Regression.** The full run requires a successful repository-wide pytest run and unchanged source fingerprints. It writes `verified.json` and `pytest.log`. Selecting one or more cells skips this gate and writes `diagnostic.json`.

Run the full suite or select specific cells for diagnostics. Reduce `--jobs` on smaller hosts.

```sh
export QT_QPA_PLATFORM=offscreen
out=$(mktemp -d)
.venv/bin/python -m demos.industrial_mt.verify_industrial_suite --jobs 8 --output "$out/full"
.venv/bin/python -m demos.industrial_mt.verify_industrial_suite --cell lift --cell gimbal --jobs 2 --output "$out/subset"
# Linux with a C11 compiler. Compare the same six programs on three backends.
.venv/bin/python -m tools.bench_industrial_mt --cell lift --cell gimbal --jobs 2 --repeat 5 > "$out/timing.json"
.venv/bin/python -m pytest -q tests/test_industrial_mt.py tests/test_sim_motion.py
```

## How to check graph feedback

Thirteen programs use gain graphs. The verifier and standalone benchmark record `graph_frames` and the smallest root coefficient (`min_weight`) for each. The cell assertions follow the graph output into the commands sent to the plant. In [four regression tests](../../tests/test_industrial_mt.py), the graph still runs while a fixed target, a single IMU or a disabled correction bypasses its output. Each replay must fail its corresponding feedback check.

## DSL coverage

| Feature | Source |
| --- | --- |
| Static and dynamic headers, aliases, rounding, display precision and telemetry | [`inspection/_survey.mt`](inspection/_survey.mt) |
| Decimal and hexadecimal literals, text concatenation, unary signs, negation, short-circuiting, inherited expressions and leading dashes | [`conveyor/commission.mt`](conveyor/commission.mt) |
| Arithmetic, remainder, comparisons, structured arrays, nested guards and loops | [`arm/_palletize.mt`](arm/_palletize.mt), [`inspection/_survey.mt`](inspection/_survey.mt), [`cnc/_tend.mt`](cnc/_tend.mt) |
| All-dash zero, local shadowing and restoration, replay with and without declarations | [`claw/near.mt`](claw/near.mt), [`claw/_grasp.mt`](claw/_grasp.mt), [`claw/_release.mt`](claw/_release.mt) |
| Negative-phase seeding in a top-level merge and delayed local merge | [`claw/near.mt`](claw/near.mt), [`claw/_transfer.mt`](claw/_transfer.mt) |
| Reflex defaults, scalar arguments, private writes and caller captures | [`conveyor/commission.mt`](conveyor/commission.mt), [`inspection/_survey.mt`](inspection/_survey.mt) |
| Atomic row planning, first-appearance dispatch, parallel overlays, completion order and failure unwind | [`conveyor/commission.mt`](conveyor/commission.mt), [`tests/test_industrial_mt.py`](../../tests/test_industrial_mt.py) |
| Path depth, action yielding, environment polling and SQL triggers | [`chute/occlusion.mt`](chute/occlusion.mt) |
| SQL import, trigger, controller, daemon, recipe include and parallel positioning | [`weld/robot.sql`](weld/robot.sql), [`weld/_recipe.mt`](weld/_recipe.mt) |
| Session override, spindle polling and retry | [`cnc/finish.mt`](cnc/finish.mt), [`cnc/jam.mt`](cnc/jam.mt) |
| Quaternion fusion, packets, deadlines, prediction and hold | [`finishing/_controllers.mt`](finishing/_controllers.mt), [`finishing/_cycle.mt`](finishing/_cycle.mt) |
| Weighted complex consensus and individual jack corrections | [`lift/_cycle.mt`](lift/_cycle.mt) |
| Markley attitude fusion, body torque and shutter interlocks | [`gimbal/_inspect.mt`](gimbal/_inspect.mt) |
| Complex phase and linear readouts, planar and LTI control | [`fleet/dock.mt`](fleet/dock.mt), [`fleet/stage.mt`](fleet/stage.mt), [`fleet/recover.mt`](fleet/recover.mt) |

The masses, friction and servo gains are illustrative. Z3 checks language and translation properties. The physical assertions cover specific simulated trajectories and cannot establish safety on real machinery.
