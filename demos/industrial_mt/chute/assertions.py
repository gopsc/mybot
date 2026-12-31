"""Two cartons must be sorted by pusher contact, or both stopped on occlusion."""

import math

BASIC = True
FAULTS = {"occlusion"}
OPTIONS = {name: {"parallel_depth": "path", "parallel_yield": "action"}
           for name in ("occlusion", "paired", "staggered")}


def verify(name, receipts, bot):
    fault = name in FAULTS
    world = bot.sim.world
    e = world._engine
    drops = {item.id: item.position for item in world.instances}
    frames = [f for row in receipts for f in row.get("history", ())]
    assert len(frames) == round(world.t / world.dt)
    samples = [row for row in receipts if "lux" in row]
    assert all(abs(r["temp_c"] - 23) < 0.01 and abs(r["humidity_pct"] - 44) < 0.01
               for r in samples)
    assert samples[0]["lux"] == 480
    ticks = [round(s["sample_s"] / world.dt) for s in samples]
    if fault:
        # While the first branch is still active its tick is invisible. After
        # its commit the resumed guard selects the second meter at the same pose.
        assert ticks[-2:] == [40, 40]
        assert samples[-1]["lux"] < 200
        samples = samples[:-1]
        ticks = ticks[:-1]
    assert all(s["lux"] >= 200 for s in samples)
    assert ticks[0] == 20 and all(b - a == 5 for a, b in zip(ticks, ticks[1:]))
    assert len(ticks) >= (5 if fault else 18)
    assert all(abs(world.joints[i] - home) < 1 for i, home in enumerate([90, 0, 0, 90, 0, 0]))

    metrics = {"monitor_samples": len(ticks) + int(fault), "min_lux": min(
        row["lux"] for row in receipts if "lux" in row)}
    onsets = []
    for part, bay, tip in (("light", "bayA", "thigh0"), ("heavy", "bayB", "thigh1")):
        history = [f[part] for f in frames]
        contacts = [i for i, sample in enumerate(history) if tip in sample["touching"]]
        assert len(contacts) >= 5
        onsets.append(contacts[0])
        assert all(r["upright"] > 0.99 for r in history)
        assert all(r["touching"] == ["floor"] for r in history[-25:])
        geom = e.model.body_geomadr[e.instances[part]]
        center = e.data.geom_xpos[geom]
        assert center.tolist() == history[-1]["center"]
        assert max(math.dist(r["center"], center) for r in history[-25:]) < 0.0002
        travel = math.dist(center, drops[part])
        if fault:
            # Interrupt in progress, before either carton reaches its bay.
            assert 0.005 < travel < 0.035
            assert max(contacts) < ticks[-1] + 5
            assert abs(center[2] - drops[bay][2]) > 0.042
        else:
            assert travel > 0.06
            # Test all corners against the painted 84 mm square bay.
            extent = abs(e.data.geom_xmat[geom].reshape(3, 3)) @ e.model.geom_size[geom]
            for axis in (0, 2):
                assert abs(center[axis] - drops[bay][axis]) + extent[axis] < 0.042
        metrics.update({part + "_travel_m": travel, part + "_contact_ticks": len(contacts),
                        part + "_x_m": float(center[0]), part + "_z_m": float(center[2])})
    lag = onsets[1] - onsets[0]
    assert (lag >= 20 if name == "staggered" else abs(lag) <= 2)
    return {**metrics, "contact_lag_ticks": lag}
