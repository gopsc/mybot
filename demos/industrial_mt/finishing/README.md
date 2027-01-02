# Force-controlled finishing

Run from the repository root. Change `deburr.mt` to select another recipe.

```sh
cell=demos/industrial_mt/finishing
.venv/bin/python -m pymybot run --no-agent --robot "$cell/robot.sql" --module-path "$cell/modules" --world "$cell/world.toml" --input "$cell/deburr.mt" --backend llvm
```

| Recipe | Operation | Acceptance criterion |
|---|---|---|
| `deburr.mt` | Three passes with aligned quaternions, half retention and rate prediction | At least 330 of 350 finishing samples within 1 N of 12 N |
| `buff.mt` | Four passes with Markley readout, four-link weights and rate prediction | Same force band, attitude RMS below 3° |
| `delayed_hold.mt` | Repeat the three-pass experiment using only the last delivered measurement | Reproduce at least one lost contact and saturation |
| `overload.mt` | Command a deeper cut and interrupt at 16 N | Start retracting on the first high reading and stay clear for the rest of the 30-tick retract |

The held and predicted three-pass recipes differ only in the control law. Their 64 N trip threshold permits the simulated contact losses and large transients under test. This experiment uses an uncalibrated contact pad and a plane. It measures force and orientation during a programmed sweep. There is no material removal model or hardware safety claim.

`_cycle.mt` selects the approach, contact and retract segments at 50 Hz. It sets stroke depth, duration and progress, fuses all three IMUs, delivers a delayed sample and commands the ZYX motors. The force integrator in `_controllers.mt` can trim height by up to 2 mm during finishing. The driver converts segment progress into a smooth elliptical setpoint, emulates delays and burst drops, and writes each requested pose and torque vector over the simulator bus. The fourth, noise-free IMU is for verification only.

The 12-slot graph deadline covers the three IMUs' fusion network. The separate delayed link from the fusion output to the wrist controller retains the freshest delivered frame. Its age can exceed the graph's four-slot edge latency. This setup follows the seeded link model in [the polishing demo](../../sim_polishing/).
