# Six-axis palletizer

Run from the repository root with the simulation dependencies installed.

```sh
cell=demos/industrial_mt/arm
.venv/bin/python -m pymybot run --robot "$cell/robot.sql" --module-path "$cell/modules" --input "$cell/stack.mt" --backend llvm
```

| Entry | Expected result |
|---|---|
| `stack.mt` | A on the pallet and B on A, at nominal center heights of 55 and 105 mm |
| `spread.mt` | A wrist roll exercise followed by B in the near slot and A in the far slot |
| `bad_slot.mt` | Keep A on the pallet and leave B on the table after a base-angle violation (401) |
| `miss.mt` | Reopen and retract after the two pads fail to grasp A (402) |

The two 80 g boxes have unconstrained free joints. The gripper carries them through friction between parallel pads. Both arms of the planar linkage are 280 mm long. All feed and destination centers are on the same 376.43 mm radius. This lets the table in `_motion.mt` reuse shoulder and elbow angles across base rotations. The wrist pitch and turn cancel the net linkage pitch and base yaw. A 2 mm release allowance above each destination gives the box room to settle.

`_palletize.mt` checks travel limits before picking, chooses a layer and slot from the batch index, and checks the two-pad contact reading before transfer. `_motion.mt` interpolates each joint command with a cubic at 20 ms intervals. The simulated drive integrates at 1 ms. The optional integer `tag` register echoes the script's index or alarm. The jaw command `grip` is inward travel per pad in meters. Joint commands are radians.

The checks include pad-only support above 115 mm, a 3 mm placement tolerance, a 0.5 mm center-height tolerance and a half-second stability check. The reported normal force is the largest single contact normal at the sampled frames. Model masses, gains and friction are simulation assumptions.
