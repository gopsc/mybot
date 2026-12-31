"""Check support, transport and placement independently from the MT interlocks."""

import math

BASIC = True
FAULTS = {"retry"}


def verify(name, receipts, bot):
    world = bot.sim.world
    e = world._engine
    frames = [frame for row in receipts for frame in row.get("history", ())]
    assert len(frames) == round(world.t / 0.01)
    assert all(row["tick"] == i for i, row in enumerate(frames, 1))
    assert frames[0]["supports"] == ["floor"] and not frames[0]["shared_instances"]
    assert max(abs(r["torque_nm"]) for r in frames) <= world.shape.physics.claw["max_torque"]

    # Inspect a continuous interval ending just before the release command.
    # The jaw-rate limit allows for brief contact during opening.
    closing = next(i for i, r in enumerate(frames) if r["shared_instances"] == ["stock"]
                   and r["torque_nm"] < -0.03 and "floor" in r["supports"])
    if name in FAULTS:
        # A misleading two-finger signal at low preload must precede the retry.
        weak = [r for r in frames[:closing] if r["shared_instances"] == ["stock"]
                and r["jaw_deg"] > 19 and abs(r["torque_nm"]) < 0.01]
        assert len(weak) >= 5
        assert all("floor" in r["supports"] for r in frames[:closing])
    start = next(i for i, r in enumerate(frames) if r["clearance"] > 0.01)
    stop = next(i for i in range(start, len(frames)) if frames[i]["jaw_target_rad"] > 0.01)
    assert closing < start and stop - start >= 80
    transport = frames[start:stop]
    assert all(r["shared_instances"] == ["stock"] and r["supports"] == ["left0", "right0"]
               for r in transport)
    clearance = min(r["clearance"] for r in transport)
    assert clearance > 0.005
    assert transport[-1]["center"][2] - transport[0]["center"][2] > 0.025

    assert max(r["jaw_deg"] for r in frames[stop:]) > 55
    assert abs(frames[-1]["jaw_deg"] - 25) < 1  # replay restored the loading aperture
    assert len(frames) - stop >= 50
    assert all(r["supports"] == ["floor"] and not r["shared_instances"]
               and abs(r["clearance"]) < 0.002 for r in frames[-25:])
    slot = "far" if name == "far" else "near"
    x, _, z = next(t.position for t in world.instances if t.id == slot)
    g = e.model.body_geomadr[e.instances["stock"]]
    center = e.data.geom_xpos[g]
    assert center.tolist() == frames[-1]["center"]
    # All eight corners must fit inside the 36 mm square marker.
    extent = abs(e.data.geom_xmat[g].reshape(3, 3)) @ e.model.geom_size[g]
    assert abs(center[0] - x) + extent[0] <= 0.018
    assert abs(center[2] - z) + extent[2] <= 0.018
    drift = max(math.dist(r["center"], center) for r in frames[-25:])
    assert drift < 0.0002
    return {"carry_ticks": len(transport), "min_clearance_m": clearance,
            "peak_clearance_m": max(r["clearance"] for r in transport),
            "landed_x_m": float(center[0]), "landed_z_m": float(center[2]),
            "target_error_m": math.hypot(center[0] - x, center[2] - z),
            "settled_drift_m": drift}
