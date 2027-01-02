# Three-cart formation docking

Run from the repository root.

```sh
cell=demos/industrial_mt/fleet
.venv/bin/python -m pymybot run --no-agent --robot "$cell/robot.sql" --module-path "$cell/modules" --world "$cell/world.toml" --input "$cell/recover.mt" --backend llvm
```

| Recipe | Control law | Destination |
|---|---|---|
| `stage.mt` | Linear complex readout, 12 rounds | Three staging slots at 450 mm radius |
| `dock.mt` | Unit-phase readout, 24 rounds | Three docking slots at 600 mm radius |
| `recover.mt` | Dock, inject a 0.6 s drive fault, apply 40 LTI-assisted steering ticks and redock | Return to 600 mm radius after displacing the east cart by more than 200 mm |

The mobile boxes each have six free velocities in the same Y-up MuJoCo model. The static dispatch station sits outside the travel lanes. Planar velocity registers prescribe horizontal translation and yaw rate, leaving roll, pitch and vertical motion to the solver. Clearing all three speed commands releases the hold. The carts can coast under contact friction before stopping. Wheel traction and motor dynamics are outside the model.

`Fleet.py` reads the three pose sensors and writes each velocity in body coordinates before a single 50 ms clock advance. The planar inputs are world X and Z in meters, plus heading in radians. `_formation.mt` mixes the live positions under 120° signature offsets. The carts choose the common orientation from those observations, so the target is a ring with equal angular spacing and radial headings. During recovery, the LTI prediction for each cart is halfway between its position and its predecessor's transported position. The planar loop converts that prediction to a bounded drive command.

`assertions.py` checks all three solved positions, final floor contacts and residual velocities. The maximum permitted radius error is 4 mm, spacing error 7 mm and heading error 0.015 rad. The recovery trial also checks the initial displacement and the reduction in disagreement during LTI control.
