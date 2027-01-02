"""Palletizer acceptance. Positions in m, angles in rad, simulation time in s."""

import math

FAULTS = {"bad_slot", "miss"}
# Targets are independent of the motion tables. Indices 0/1 mean workpieces A/B.
_NEAR = (.200, .31890437, .055)
_FAR = (.090, .36551334, .055)
_TOP = (.200, .31890437, .105)
_FEED = ((.36, -.11, .025), (.36, .11, .025))
_CASES = {
    # Order lifted, final coordinates, final contact sets, safety tag.
    "stack": ([0, 1], (_NEAR, _TOP), ({"B", "pallet"}, {"A"}), 0),
    "spread": ([1, 0], (_FAR, _NEAR), ({"pallet"}, {"pallet"}), 0),
    "bad_slot": ([0], (_NEAR, _FEED[1]), ({"pallet"}, {"table"}), 401),
    "miss": ([], _FEED, ({"table"}, {"table"}), 402),
}


def verify(name, receipts, bot):
    order, goals, supports, fault = _CASES[name]
    plant = bot.registry.require("arm").runtime.driver
    last = receipts[-1]
    assert last["tcp"][2] > .18 and max(last["actual"][6:]) < .0001
    assert [r["tag"] for r in receipts if r["tag"] >= 400] == ([fault] if fault else [])
    lifted = []
    peak = [0., 0.]
    normal = max(r["max_normal_n"] for r in receipts)
    assert .1 < normal < 20
    for r in receipts:
        for q, qref, (lo, hi) in zip(r["actual"], r["target"], plant.model.jnt_range[:8], strict=True):
            assert lo <= q <= hi and lo <= qref <= hi
        for i, part in enumerate("AB"):
            z = r["parts"][i][2]
            peak[i] = max(peak[i], z)
            if i not in order:
                assert not r["held"][i] and math.dist(r["parts"][i], _FEED[i]) < .001
            if z > .115:
                # The free box was suspended only by the two moving finger pads.
                assert r["held"][i] == 1 and set(r["contacts"][part]) == {"left", "right"}
                if i not in lifted:
                    lifted.append(i)
    assert lifted == order
    for i in order:
        assert peak[i] > .18
    if name == "miss":
        assert any(r["target"][6] > .008 and r["tcp"][2] < .03 for r in receipts)
    if name == "spread":
        assert min(r["actual"][4] for r in receipts) < -.07
        assert max(r["actual"][4] for r in receipts) > .07
    # Verify the settled bodies directly and require a stable dwell after release.
    assert last["t"] - receipts[-2]["t"] >= .49
    errors = []
    for i, part in enumerate("AB"):
        body = plant.data.body(part)
        assert body.xmat[8] > .999
        errors.append(math.dist(body.xpos, goals[i]))
        assert abs(body.xpos[2] - goals[i][2]) < .0005
        for sample in receipts[-2:]:
            assert set(sample["contacts"][part]) == supports[i]
            assert sample["speed"][i] < .001
            assert math.dist(sample["parts"][i], body.xpos) < .0001
    assert max(errors) < .003
    return {
        "placed": len(order),
        "alarm": fault,
        "highest_center_m": max(v[2] for v in last["parts"]),
        "max_error_m": max(errors),
        "peak_lift_center_m": max(peak),
        "max_sampled_normal_n": normal,
        "final_speed_m_s": max(last["speed"]),
        "elapsed_s": last["t"],
    }
