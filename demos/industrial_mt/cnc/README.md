# Guarded pallet mill

The part is clamped to a 360 mm shuttle. The interlock allows transfer only with the door raised and spindle stopped. MT polls speed every 40 ms, squeezes the rotating tool onto the stock and enables a timed dwell after a 10–20 N force reading. The 900 RPM stock cycle dwells 320 ms. The finish cycle uses `--var targetRPM=1250` and 520 ms. Jam adds 80 N of opposing force, then the recovery reflex reopens and reseats the door before running a 360 ms dwell. The guard must close again after unloading.

Contact and loaded rotation are a proxy for machining. The clamped workpiece retains its geometry throughout, with no chip removal. The verification checks the physical positions, twist rate, load, absence of guard collisions and timing.
