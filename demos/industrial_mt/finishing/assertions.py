"""Contact, sign-flip, delay and retraction criteria for the finishing trials."""

import math

from pymybot.gain_graph import rotation_error

FAULTS = {"delayed_hold", "overload"}


def _rms(values):
    return math.hypot(*values) / math.sqrt(len(values))


def verify(name, receipts, bot):
    state = bot.sim.snapshot()
    samples = [r for r in receipts if "truth" in r]
    frames = [r for r in receipts if "participants" in r]
    controls = [r for r in receipts if "q_pred" in r]
    moves = [r for r in receipts if "position" in r]
    assert state["up_axis"] == "z" and bot.sim.manual_clock
    assert abs(state["t"] - len(moves) * 0.02) < 1e-8
    assert not state["contact"] and state["pose"]["z"] > 0.05
    assert [m["next_tick"] for m in moves] == list(range(1, len(moves)+1))
    assert len(controls) == len(frames)
    assert all(r["participants"] == 3 and r["all_participated"] for r in frames)
    floor = 0.06506609774 if name == "buff" else 3/4096
    assert min(r["min_weight"] for r in frames) >= floor-1e-15
    assert all(("eig_gap" if name == "buff" else "min_dot") in r for r in frames)
    assert max(abs(t) for m in moves for t in m["torque"]) <= 3
    assert max(abs(r["z_offset_m"]) for r in controls) <= 0.002
    ages = [r["age_ticks"] for r in controls]
    assert 6 < max(ages) <= 64
    readings = [r["sample"] for r in samples]
    flips = sum(sum(x*y for x, y in zip(a, b)) < 0
                for prev, curr in zip(readings, readings[1:])
                for a, b in zip(prev["obs"], curr["obs"]))
    assert flips > 0
    loads = [s["load"] for s in readings if s["phase"] == "finish"]
    metrics = {"ticks": len(moves), "sign_flips": flips, "max_age_ticks": max(ages),
               "peak_force_n": max(loads), "clear_z_m": state["pose"]["z"]}
    if name == "overload":
        # The first over-limit observation preempts the next normal control.
        assert all(s["load"] < 16 for s in readings[:-1]) and readings[-1]["load"] >= 16
        assert len(readings) == len(controls)+1 and len(moves) == len(controls)+30
        retract = moves[len(controls):]
        assert all(m["position"][2] == 0.055 and m["torque"] == [0, 0, 0] for m in retract)
        assert all(m["load_after"] == 0 for m in retract[3:])
        return metrics

    assert len(moves) == len(samples) == len(controls) == 500
    assert [s["phase"] for s in readings] == ["approach"]*75+["finish"]*350+["retract"]*75
    angles = [math.atan2(m["position"][1]/0.035, m["position"][0]/0.055) for m in moves]
    passes = sum(math.remainder(b-a, math.tau) for a, b in zip(angles, angles[1:]))/math.tau
    assert abs(passes - (4 if name == "buff" else 3)) < 1e-8
    errors = [math.degrees(math.hypot(*rotation_error(r["truth"], r["sample"]["q_d"]))) for r in samples]
    metrics.update(passes=round(passes), contact_losses=sum(f <= 0.1 for f in loads),
                   force_rmse_n=_rms([f-12 for f in loads]), angle_rmse_deg=_rms(errors),
                   samples_in_band=sum(abs(f-12) < 1 for f in loads))
    if name == "delayed_hold":
        assert metrics["contact_losses"] > 0 and any(r["saturated"] for r in controls)
        assert metrics["force_rmse_n"] > 3
    else:
        assert metrics["contact_losses"] == 0 and metrics["samples_in_band"] >= 330
        assert metrics["force_rmse_n"] < 0.5 and metrics["angle_rmse_deg"] < 3
    return metrics
