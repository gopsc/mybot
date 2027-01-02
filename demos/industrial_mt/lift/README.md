# Four-jack fixture lift

[简体中文](README.zh-CN.md) · [Industrial suite](../README.md)

The [MuJoCo plant](modules/LiftTable.py) models four vertical jacks supporting a guided 18 kg deck with an off-centre 2 kg fixture. Each support has a spring and damper. The deck can rise, roll and pitch under gravity. The simulation advances in 1 ms steps. The Python driver sets registers and reports physical measurements. The [MT cycle](_cycle.mt) schedules the motion, corrects the four setpoints and trips the skew interlock.

| Program | Test condition | Expected outcome |
| --- | --- | --- |
| [nominal.mt](nominal.mt) | Normal travel | Raise the loaded deck 120 mm. |
| [recovery.mt](recovery.mt) | 110 N downward drag on jack A for 200 ms | Keep lifting, then restore skew below 0.25 mm. |
| [jam.mt](jam.mt) | Mechanical travel limit at 60 mm on jack A | Stop the ramp, command all jacks to the blocked height and report tag 99. |

## How the graph drives the jacks

The driver reports height and 4 ms of projected displacement as a complex pair, in metres. The encoder orientations A through D multiply this pair by 1, i, −1 and −i respectively. Every 20 ms the graph transports readings into a common frame. Each of four synchronous rounds retains half the local value and weights the clockwise and reverse inputs by 3/8 and 1/8. Each output is rotated back into its local encoder frame.

The MT program removes the encoder rotation and subtracts the local reading from the corresponding graph output. Multiplying the sum of the two difference components by 0.35 gives that jack's correction to the 60 mm/s ramp. At the first measured skew of at least 2.3 mm, the ramp stops. Travel is measured from the loaded pose after 400 ms of settling.

In the recovery simulation the largest skew sampled during the ramp was 1.926 mm. With the graph still running but its correction gain set to zero, skew reached 2.526 mm and tripped the interlock. [The checks](assertions.py) independently recompute all four mixing rounds and compare each resulting correction with the next motor command. These tolerances describe this model only.

## Run from the checkout root

```sh
cell=demos/industrial_mt/lift
python -m pymybot run --no-agent --robot "$cell/robot.sql" --module-path "$cell/modules" \
  --input "$cell/recovery.mt" --backend llvm
python -m demos.industrial_mt.verify_industrial_suite --cell lift --jobs 2 --output .tmp/lift
python -m tools.bench_industrial_mt --cell lift --jobs 2 --repeat 5
```
