# Quaternion polishing at 50 Hz

[简体中文](README.zh-CN.md) · [Graph control specification](../../docs/mt-formal-spec.md)

Run from the checkout root with `pymybot[mujoco]` installed. For the LLVM backend, also install the `compiler` extra. The CLI emits one JSON line with all sensor, graph, controller and motor receipts. Redirect it to a file for analysis.

```sh
pymybot run --robot demos/sim_polishing/polishing.sql \
  --module-path demos/sim_polishing/modules \
  --world demos/sim_polishing/polishing_world.toml \
  --input demos/sim_polishing/polishing_run.mt --backend llvm \
  --var METHOD=aligned --var PRESET=retained_half --var PREDICT=1 > polishing.json
```

Choose `aligned` or `markley` for `METHOD`, `retained_half` or `maximin_4link` for `PRESET`, and `1` to predict or `0` to hold delayed observations. These switches select statically checked declarations in [_quat_control.mt](_quat_control.mt). Start a fresh robot for each run.

## What the loop measures

The Z-up MuJoCo model has three Cartesian position servos and three torque motors in yaw, pitch, roll order. A 0.45 kg ellipsoid pad makes three elliptical passes. Each 20 ms interval contains twenty 1 ms solver steps. The `sim_clock` device disables automatic wall-clock stepping. Writing one byte `[1]` advances the plant by one interval after all commands are set.

[Polisher.py](modules/Polisher.py) supplies the programmed references, samples the buses and simulates network delivery. [polishing_run.mt](polishing_run.mt) runs consensus and control. The controller uses measured rates, normal load and a delayed fused orientation. The recorded `truth` quaternion is for scoring only. Each frame uses twelve slots with per-link latency of one to four slots and at most two successive drops. The root-to-wrist channel has separate burst losses and two to six ticks of transit. The first root reading initializes the receiver. A frame acquired at tick k completes at k+1.

The simulated I²C bus `sim://wrist` uses big-endian doubles. Select a byte offset with a one-byte write before reading at most 16 bytes per transfer.

| Address | Device | Data |
| --- | --- | --- |
| 0x10–0x12 | `quat_imu` | Scalar-first signed local readings in frames 1, i, j. The world seed, trial, sensor index, angular noise and sign-toggle probability determine the perturbations. |
| 0x13 | `quat_imu` | Identity calibration, no noise or sign flips. |
| 0x14 | `force_sensor` | Normal force in newtons. |
| 0x15 | `wrist_torque` | Read three hinge rates in rad/s. Write six doubles together for XYZ setpoints in metres and ZYX torques in N·m. The adapter rejects nonfinite data, displacements beyond ±1 m and torques beyond the configured limit. |
| 0x16 | `sim_clock` | One tick per write. |

## Reproduction

`pytest -q tests/test_quat_polishing_parity.py` checks trial 0 against the QSBG `burst_cap2` sensor schedule with `cascade` delivery. Each predicted run should have 500 fully participating frames, 501 samples and contact above 0.1 N at all 350 polishing samples. The test compares sign-flipped and clean runs. On Linux with a C compiler and LLVM, it also starts fresh plants for interpreter, JIT and standalone C11 execution and compares receipts with absolute tolerance 1e-10. The C test host uses the same Python simulator via its HAL callback. Its graph and controller execute in C.

To compare both predicted estimators and presets with all 32 sign-flipped trials in the local research artifact, run the following from the checkout. Set the argument to the directory containing `retained-series.npz` and `weighted-series.npz`.

```sh
PYTHONPATH=. python demos/sim_polishing/replay_trials.py /path/to/QuaternionConsensus-Artifact --backend llvm
```

This reproduction checks the sampled simulated plant under the specified network conditions. It provides no real-hardware safety or timing guarantee.
