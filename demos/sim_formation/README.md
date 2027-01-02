# Target surrounding with a complex gain graph

[简体中文](README.zh-CN.md) · [Graph control specification](../../docs/mt-formal-spec.md)

Run from the checkout root. This kinematic experiment needs no MuJoCo installation. Install `pymybot[compiler]` for the default LLVM JIT or pass `--backend interpreter` for the base install.

```sh
pymybot run --robot demos/sim_formation/formation.sql \
  --module-path demos/sim_formation/modules \
  --world demos/sim_formation/formation_world.toml \
  --input demos/sim_formation/formation_run.mt --backend llvm > formation.json
```

Three independent mobile bodies share `sim://formation`. In the Y-up world their planar coordinates are X and Z in metres. Each pair of `pose_sensor` and `motion` devices selects one named `instance`. After the driver writes all three velocity commands, one write to the `sim_clock` device advances all bodies by 50 ms. This replaces wall-clock stepping.

[formation_run.mt](formation_run.mt) computes consensus on current positions relative to the origin over a balanced directed cycle. The three signatures are 0°, 120° and 240°. Each node retains half its state for 24 rounds. The resulting unit phases determine locations on a circle of radius 0.6 m and outward headings. The controller bounds speed at 0.4 m/s and yaw rate at 1.5 rad/s. [Fleet.py](modules/Fleet.py) converts world velocities to body forward and right and converts yaw rate to degrees per second for the Motion registers.

The last receipt in `formation.json` contains the final `sample.poses`, each in the order X, Z, heading in radians. In 100 ticks each robot should approach the prescribed radius within 4 mm. The controls include `formation_err` and `phase_err_rad`. Pose and velocity registers quantize the result.

Run `pytest -q tests/test_complex_formation_sim.py` to test convergence, compare the interpreter, JIT and standalone C11 host on fresh simulated worlds, and check rejection before activation. The tests change a single gain to break cycle balance and set every step to one to expose the period-three boundary. They also exercise the [SQL driver adapters](../graph_drivers/README.md).
