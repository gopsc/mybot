# Tactile inspection

Run from the repository root. Each echoed trial goes to stderr. The final JSON response includes the complete zone log.

```sh
cell=demos/industrial_mt/inspection
.venv/bin/python -m pymybot run --no-agent --robot "$cell/robot.sql" --module-path "$cell/modules" --world "$cell/world.toml" --input "$cell/reprobe.mt" --backend llvm
```

The simulated gauge samples a flat plane at six XY positions in row order. Each 20 ms tick writes one XYZ position target with zero motor torque, advances the wrist and reads its normal load. The tool moves laterally at 30 mm height for 14 ticks, probes for 16 ticks and retracts for 14 ticks. A retry adds 30 ticks at the same XY point.

| Recipe | Fourth zone | Expected disposition |
|---|---|---|
| `routine.mt` | 1 mm target height | All six accepted on the first attempt |
| `reprobe.mt` | 7 mm target, then 1 mm | No first contact, then a passing reading |
| `reject.mt` | −1 mm target twice | High load persists and the zone is rejected |

The recipe varies the commanded depth to emulate a setup error. The simulator uses identical surface properties in all zones. A target height is a servo setpoint, so a negative value can preload the compliant contact.

In `_survey.mt`, `probe` returns the last measurement through explicit caller captures. The acceptance interval is 6–8 N inclusive after rounding to two decimal places. The driver receives the displayed number with three decimal places, while `log.initial` and `log.final` retain the unrounded sensor readings. The script records the verdict and trial count at the old zone index while capturing the next index on the same row.
