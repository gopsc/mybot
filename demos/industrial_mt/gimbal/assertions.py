"""Cross-check inertial fusion, actuator writes, optical dwell and exposure geometry."""
import math

import mujoco
import numpy as np

from pymybot.gain_graph import rotation_error

FAULTS = {"recovery", "blur"}


def _check_fusion(model, readings, frame):
    # Recover neutral-frame measurements using the physical mounts. Use a
    # dense eigensolve independent of the graph runtime's Jacobi sweeps.
    moment = np.zeros((4, 4))
    weights = (.1, .6, .3)
    assert math.dist(frame["weights"], weights) < 1e-12
    for name, value, weight in zip(("main", "side", "rear"), readings, weights, strict=True):
        q = np.empty(4)
        mujoco.mju_mulQuat(q, model.site(name).quat, np.array(value))
        moment += weight * np.outer(q, q)
    values, axes = np.linalg.eigh(moment)
    principal = axes[:, -1]
    assert abs(frame["eig_gap"] - (values[-1] - values[-2])) < 1e-10
    assert min(math.dist(principal, frame["q"]), math.dist(-principal, frame["q"])) < 1e-10


def verify(name, receipts, bot):
    head = bot.registry.require("head").runtime.driver
    order = ("sample", "weights", "q_pred", "next_tick")
    stream = [r for r in receipts if any(key in r for key in order)]
    assert head.tick == 155 and len(stream) == 4 * head.tick
    assert all(key in r for key, r in zip(order * head.tick, stream, strict=True))
    samples, frames, controls, steps = (stream[i::4] for i in range(4))
    shutters = [(r["tick"], r["shutter"]) for r in receipts if "shutter" in r]
    assert abs(head.data.time - 1.55) < 1e-10 and not head.open

    flips = 0
    fused_errors = []
    misses = []
    eligible = []
    exposures = []
    for tick, (reading, frame, servo, step) in enumerate(zip(samples, frames, controls, steps, strict=True)):
        obs = reading["sample"]
        assert tick == obs["tick"] == frame["frame"] == servo["source_tick"] == step["next_tick"] - 1
        assert frame["all_participated"] and frame["participants"] == 3 and frame["eig_gap"] > .99
        _check_fusion(head.model, obs["obs"], frame)
        assert math.dist(frame["q"], servo["q_pred"]) < 1e-10, "gimbal controller bypassed fused attitude"
        assert math.dist(servo["torque"], step["torque_nm"]) < 1e-10, "gimbal torque bypassed controller"
        # Independently reconstruct the shortest body rotation and motor limits.
        error = np.empty(3)
        mujoco.mju_subQuat(error, np.array([1., 0., 0., 0.]), np.array(frame["q"]))
        request = 1.4 * error - .109 * np.array(obs["rate"])
        assert math.dist(np.clip(request, -.15, .15), step["torque_nm"]) < 1e-10
        assert abs(math.degrees(math.hypot(*error)) - servo["error_deg"]) < 1e-9
        assert abs(math.hypot(*obs["rate"]) - obs["speed"]) < 1e-12
        if tick:
            flips += sum(sum(x*y for x, y in zip(a, b)) < 0 for a, b in zip(
                samples[tick-1]["sample"]["obs"], obs["obs"]))
        truth = reading["truth"]
        assert math.degrees(math.hypot(*rotation_error(truth, obs["obs"][0]))) > 1.19
        fused_errors.append(math.degrees(math.hypot(*rotation_error(truth, frame["q"]))))
        # Derive beam radius from the true quaternion, separately from cam_xmat.
        w, x, y, z = truth
        radius = 2000 * math.hypot(x*z + w*y, y*z - w*x) / (1 - 2*(x*x + y*y))
        assert abs(radius - obs["miss_mm"]) < 1e-8
        misses.append(radius)
        eligible.append(tick >= 80 and radius <= 3 and servo["error_deg"] <= .1 and obs["speed"] <= .004)
        assert obs["frames"] == len(exposures)
        if step["exposure_mm"]:
            exposures.append(tick)
        load = .12 if name == "recovery" and 84 <= tick < 88 else 0
        if name == "blur":
            load = .007 * (-1)**tick
        assert abs(step["load_nm"] - load) < 1e-12

    assert flips > 250 and max(fused_errors) < .13
    assert misses[0] > 250 and max(misses[-12:]) < 3
    ready = [k for k in range(11, head.tick) if all(eligible[k-11:k+1])]
    assert exposures == ready[:1], "shutter must wait for the first uninterrupted dwell"
    assert head.frames == len(exposures)
    metrics = {"ticks": head.tick, "sign_flips": flips, "frames": head.frames,
               "max_fusion_error_deg": max(fused_errors), "armed_peak_mm": max(misses[80:]),
               "final_miss_mm": misses[-1]}
    if name == "blur":
        assert not shutters and not exposures
        assert max(misses[80:]) < 3 and max(c["error_deg"] for c in controls[80:]) < .1
        speed = min(s["sample"]["speed"] for s in samples[80:])
        assert speed > .012
        return {**metrics, "min_armed_rate_rad_s": speed}

    tick, = exposures
    assert shutters == [(tick, True), (tick + 1, False)]
    if name == "recovery":
        assert max(misses[80:85]) < 3 and max(misses[85:100]) > 25
        assert 115 < tick < 150
    else:
        assert tick == 91 and max(misses[80:]) < 3
    path = steps[tick]["exposure_mm"]
    assert len(path) == 11 and max(math.hypot(*p) for p in path) < 3
    assert abs(math.hypot(*path[0]) - misses[tick]) < 1e-8
    assert abs(math.hypot(*path[-1]) - misses[tick+1]) < 1e-8
    smear = max(math.dist(p, q) for p in path for q in path)
    assert smear < .04
    return {**metrics, "exposure_tick": tick, "smear_mm": smear}
