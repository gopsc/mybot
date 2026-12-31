# Industrial gain graph simulations

[简体中文](README.zh-CN.md) · [Graph control specification](../../docs/mt-formal-spec.md#7-gain-graphs-and-sampled-control)

From the checkout root, install the `compiler` and `formal` extras. Both plants use simulated time and Python's standard library. The MT programs own the control loops and decide when to print or drill.

```sh
python -m demos.gain_workcells
python -m demos.gain_workcells --backend interpreter
python -m pytest -q tests/test_compiler_gain_workcells.py
```

For ordered receipts and measured results, call `demos.gain_workcells.run_case("register", backend="llvm")` or substitute `"wrist"`. Each call starts a fresh plant. To inspect verified LLVM IR, run the following command for either program.

```sh
dir=demos/gain_workcells
python -m pymybot compile --robot "$dir/robot.sql" --module-path "$dir/modules" \
  --input "$dir/wrist.mt" --emit ll --opt 2 --verify-z3 -o "$(mktemp -d)/wrist.ll"
```

## Four-colour print register

[register.mt](register.mt) controls [four print cylinders](modules/WebPress.py) in a frame rotating at web speed. Their nominal phases differ by quarter turns. A complex graph uses gains +i in the forward direction and −i in reverse, weighted 3 to 1. Every 20 ms the controller runs ten consensus rounds and uses only the yaw channel to trim each cylinder by at most 0.5 rad/s.

At a 50 mm radius the initial worst colour separation is 7.5 mm. Printing requires all four inputs and a gap below 0.05 mm. At tick 45 the black cylinder slips by 2.25 mm. Printing resumes 0.36 s later. The largest gap on the 48 printed samples is about 0.04144 mm.

## Angled drilling

[wrist.mt](wrist.mt) aligns a [100 mm spindle](modules/DrillWrist.py) at 30° about world Y. The three sensor frames are identity and 90° rotations about X and Y. Their quaternion gains multiply on the left. Reversing the X-to-Y product would change its Z component. The weighted Markley estimate combines noisy observations with alternating signs in six synchronous rounds.

The 10 ms body-rate controller limits each torque to 0.25 N·m. The drill command requires all sensors, an estimated angular error below 0.05° and speed below 2⁻¹⁰ rad/s. At tick 79 the simulated tip misses the target by about 0.00643 mm, measured from the plant orientation independently of the estimate.

Tests compare complete interpreter and LLVM JIT receipts exactly. On Linux with a C compiler they also replay the compiled object with the C11 runtime at absolute tolerance 1e-10. Z3 checks graph declarations and compiler translation. The measured tolerances apply to these simulated trajectories only. They do not certify physical machinery.
