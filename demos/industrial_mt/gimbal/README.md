# Stabilized inspection camera

[简体中文](README.zh-CN.md)

A ball joint suspends a camera one metre above a 3 mm radius registration
mark. Three motors steer the optical axis onto the mark. MuJoCo advances
ten 1 ms steps per control tick. The camera measures where its optical axis
intersects the inspection plane. Exposure records this point every millisecond
to measure motion blur geometrically, without rendering pixels.

| Program | World Y torque | Expected shutter behavior |
| --- | --- | --- |
| `nominal.mt` | None | One exposure at tick 91 |
| `recovery.mt` | 0.12 N·m on ticks 84–87 | Restart dwell after a roughly 30 mm excursion, expose at tick 130 |
| `blur.mt` | Alternating ±0.007 N·m at 50 Hz | Stay closed despite accurate pointing because angular speed is too high |

`_inspect.mt` owns the 100 Hz loop, load, stabilization and shutter timing.
The main IMU has a 1.2° pitch bias. The other two are mounted at −90° about
X and Z respectively. For mount quaternion `M` the driver removes the
physical mount from the right of the site orientation, adds deterministic
pitch error, then applies `M⁻¹` on the left to express the reading in its
local reference frame. Sensor signs alternate independently. The graph
aligns the readings and applies Markley fusion with weights 0.1, 0.6 and 0.3.
The fused attitude and body gyro drive `attitude_force` in `so3_body` mode.
Each motor is limited to ±0.15 N·m.

Starting at tick 80, all three sensors must participate for 12 consecutive
samples with attitude error ≤0.1°, target miss ≤3 mm and speed ≤0.004 rad/s.
The shutter then opens for one 10 ms interval. `assertions.py` independently
recomputes the principal quaternion and eigenvalue gap, checks ordered sample,
fusion, torque and step receipts, and requires every exposure point to remain
on the mark with less than 0.04 mm total smear.

Run from the repository root with the industrial suite dependencies installed.
The benchmark also requires Linux and a C11 compiler.

```sh
cell=demos/industrial_mt/gimbal
python -m pymybot run --no-agent --robot "$cell/robot.sql" --module-path "$cell/modules" --input "$cell/recovery.mt" --backend llvm
python -m demos.industrial_mt.verify_industrial_suite --cell gimbal --jobs 3 --output .tmp/gimbal-verification
python -m tools.bench_industrial_mt --cell gimbal --repeat 1 --jobs 2
```
