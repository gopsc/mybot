# Bridge crane

Run from the repository root with the simulation dependencies installed.

```sh
cell=demos/industrial_mt/crane
.venv/bin/python -m pymybot run --robot "$cell/robot.sql" --module-path "$cell/modules" --input "$cell/crosswind.mt" --backend llvm
```

| Entry | Expected result |
|---|---|
| `deliver.mt` | Deliver to (420, 210) mm |
| `crosswind.mt` | Deliver to (−270, 340) mm despite a 5 N, 120 ms lateral pulse |
| `overload.mt` | A 22 N downward force pushes the stationary load over the 30 N threshold. Inhibit lifting and travel (alarm 1) |
| `sway_trip.mt` | A 14 N pulse exceeds the 0.23 rad sway threshold. Cancel travel and damp the payload at clearance (alarm 2) |

The bridge and trolley have velocity servos. A telescoping position drive hangs below a passive two-axis pivot. The model uses a 1.4 kg box and an idealized rigid suspension that stays in tension in these trials. Each tick contains twenty 2 ms MuJoCo steps. The optional `wind` and `down` inputs are external forces on the load for the duration of the call. `alarm` echoes the script's fault code.

The controller in `_transfer.mt` samples every 40 ms during travel. It commands each horizontal velocity as 1.4 times the destination error plus 3.2 times the payload displacement relative to the trolley. The latter term moves the trolley toward the swinging load. After a sway trip the controller commands a stop for one tick and uses that measured trolley position as the new target. The payload can continue swinging after this threshold crossing. The hoist stays raised until the simulation ends in this case.

The acceptance checks enforce 2 mm final horizontal accuracy, less than 0.001 rad residual sway, motion inhibition under overload, and immediate cancellation following a sampled sway violation. Forces, inertias and gains are simulation assumptions.
