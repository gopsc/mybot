# Two-bin transfer

The 6 g box starts on the floor inside a prealigned gripper. Four articulated limbs share a floating base. Three support the machine while the fourth closes, lifts, slews and releases. Both jaws must contact the same free body. MuJoCo integrates the part with no weld or attachment. The green 36 mm square inlays mark drop zones. All dimensions and servo gains are simulation assumptions.

| Program | Operation |
| --- | --- |
| `near.mt` | Settle for 300 ms, close for 200 ms, lift at 35°, slew to 75° and release. |
| `far.mt` | Check lift clearance, then slew through 70° to 55° in two 200 ms stages before release. |
| `retry.mt` | First request a 20° closure. Both jaws touch but preload is below 0.03 N·m. Reclose before enabling the near transfer. |

In `near.mt`, a top-level merge with phase −1 drops the first dwell row and seeds the remaining dash from it. The local merge in `_transfer.mt` postpones the first slew command by one row. Dispatch order places the simulated clock last. An all-dash jaw column in `_grasp.mt` sends zero degrees. This replay exports the grip and torque captures. The release replay shadows the opening with 60° and the caller then uses the restored 25° value.

`PartGauge` sends each clock pulse over simulated I²C and reads the engine's contact pairs and box transforms at 10 ms intervals. The verification window starts once the lowest rotated corner exceeds 10 mm and ends before jaw opening. It requires at least 80 consecutive samples with more than 5 mm clearance and only the two finger contacts. After release all corners must lie inside the selected footprint with floor support alone and under 0.2 mm drift over 25 samples.

Run from the repository root.

```sh
cell=demos/industrial_mt/claw
.venv/bin/python -m pymybot run --no-agent --robot "$cell/robot.sql" \
    --world "$cell/world.toml" --module-path "$cell/modules" \
    --module-path tests/fixtures/basic --input "$cell/retry.mt" --backend llvm
.venv/bin/python -m demos.industrial_mt.verify_industrial_suite --cell claw --output /tmp/claw-check
```
