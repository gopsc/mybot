# Contact sorting on a two-bay pallet

Two mirrored arms push free cartons away from the loading positions and into separate painted bays. A 2 kg base rests on the floor, and simulated PWM controls the shoulder and elbow on each side. The cartons weigh 22 g and 44 g with sliding friction coefficients of 0.60 and 0.76. The base and carton models use illustrative dimensions and material properties.

| Program | Operation |
| --- | --- |
| `paired.mt` | Engage both pushers together at 45°. |
| `staggered.mt` | Give the light carton a 250 ms head start, then push the heavy carton. Both shoulder targets are 35°. |
| `occlusion.mt` | Sample the shaded detector at tick 40. Its 36 lux reading interrupts both strokes and commands a retraction. |

Every 50 ms of the sweep the motion and sensor branches run one row apiece. The meter triggers the climate sensor through SQL, returning light, temperature and humidity. The motion branch pulses the simulation clock before the monitor runs. At the transition to tick 40 the first guard still sees 35 in the parent store, so it reads the overhead meter. On resuming, the motion branch has committed 40, so the second guard reads the shaded meter at the same physical pose. The loop stops below 200 lux, above 35 °C or above 75% relative humidity.

The sensor drivers use the simulator's register-offset reads for Bme280Sim and Bh1750Sim. The simulated registers differ from physical chips. CrateGauge also reads engine contacts directly after each 10 ms I²C clock pulse. Verification checks contact with each assigned pusher, onset timing, upright posture and stable floor support. Both successful programs must move each carton over 60 mm and fit its entire footprint into the correct 84 mm bay. The interrupted trial must release both cartons outside the bays and return home.

Run from the repository root.

```sh
cell=demos/industrial_mt/chute
.venv/bin/python -m pymybot run --no-agent --robot "$cell/robot.sql" \
    --world "$cell/world.toml" --module-path "$cell/modules" \
    --module-path tests/fixtures/basic --input "$cell/occlusion.mt" --backend llvm \
    --parallel-depth=path --parallel-yield=action
.venv/bin/python -m demos.industrial_mt.verify_industrial_suite --cell chute --output /tmp/chute-check
```
