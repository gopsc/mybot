"""Acceptance for suspended transfers and interlocked stops."""

import math


FAULTS = {"overload", "sway_trip"}
_GOALS = {"deliver": (.42, .21), "crosswind": (-.27, .34)}
_GUST = {"deliver": 0, "crosswind": 5, "sway_trip": 14}


def verify(name, receipts, bot):
    plant = bot.registry.require("crane").runtime.driver
    frames = [r["sample"] for r in receipts]
    start, end = frames[0], frames[-1]
    alarm = {"overload": 1, "sway_trip": 2}.get(name, 0)
    assert [r["alarm"] for r in receipts if r["alarm"]] == ([alarm] if alarm else [])
    maximum = max(f["sway"] for f in frames)
    assert maximum < .53
    assert all(f["tension"] > 0 and .35 < f["length"] < .70 for f in frames)
    assert all(abs(f["x"]) < .69 and abs(f["y"]) < .69 for f in frames)
    assert end["sway"] < .001 and end["rate"] < .002
    assert receipts[-1]["ctrl"][:2] == [0, 0]
    assert math.hypot(*plant.data.qvel) < .002
    assert math.dist(plant.data.body("hook").xpos, (end["px"], end["py"], end["pz"])) < 1e-10

    if name == "overload":
        assert start["tension"] > 30
        assert all(r["ctrl"] == [0, 0, .60] and r["down"] == 22 for r in receipts)
        assert all(.28 < f["pz"] < .29 for f in frames)
        goal = (0, 0)
    else:
        assert 13 < start["tension"] < 15
        assert maximum > .10 and max(f["tension"] for f in frames) < 30
        assert .29 < start["pz"] < .30
        assert [r["wind"] for r in receipts if r["wind"]] == ([_GUST[name]]*3 if _GUST[name] else [])
        # The hook must be above 430 mm during every horizontal traverse.
        assert all(f["pz"] > .43 for f in frames if 35 <= f["tick"] <= 205)
        if name == "sway_trip":
            first = next(i for i, f in enumerate(frames) if f["sway"] > .23)
            braking = receipts[first + 1]
            assert braking["alarm"] == 2 and braking["ctrl"][:2] == [0, 0]
            assert all(f["pz"] > .43 for f in frames[first:])
            goal = (braking["sample"]["x"], braking["sample"]["y"])
            assert math.dist(goal, _GOALS["deliver"]) > .04
        else:
            assert maximum <= .23
            goal = _GOALS[name]
            assert .29 < end["pz"] < .30
            # Check convergence before lowering, then check the settled load.
            transit = next(f for f in frames if f["tick"] == 205)
            assert math.dist((transit["px"], transit["py"]), goal) < .002
            assert transit["sway"] < .002

    error = math.dist((end["px"], end["py"]), goal)
    assert error < .002
    return {
        "alarm": alarm, "elapsed_s": receipts[-1]["t"], "preload_n": start["tension"],
        "max_sway_rad": maximum, "residual_sway_rad": end["sway"],
        "xy_error_m": error, "final_z_m": end["pz"],
    }
