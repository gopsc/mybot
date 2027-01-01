"""Reconstruct each graph update and check the lift and stop against the physical plant."""
import math

FAULTS = {"recovery", "jam"}
SIGNS = (1, 1j, -1, -1j)
TRIP = 0.0023


def _check_feedback(before, graph, after, frame):
    sample = before["sample"]
    assert graph["frame"] == frame and graph["all_participated"] and graph["participants"] == 4
    assert graph["weights"] == [121/512, 104/512, 135/512, 152/512]
    assert sample["tick"] == 20 + frame and after["sample"]["tick"] == 21 + frame
    assert sample["skew"] < TRIP
    # Start from raw jack measurements. Compute four synchronous rounds in
    # common coordinates independently of the library's precomputed matrix.
    raw = [complex(h, .004 * v) for h, v in zip(sample["height"], before["speed"], strict=True)]
    mixed = raw
    for _ in range(4):
        mixed = [.5*z + .375*mixed[i-1] + .125*mixed[(i+1) % 4] for i, z in enumerate(mixed)]
    corrections = []
    for i, (axis, sign) in enumerate(zip("abcd", SIGNS)):
        assert abs(complex(*sample["obs"][i]) - sign * raw[i]) < 1e-12
        estimate = complex(*graph["states"][i]) / sign
        assert abs(estimate - mixed[i]) < 1e-12, "lift graph estimate mismatch"
        difference = estimate - raw[i]
        correction = .35 * (difference.real + difference.imag)
        expected = .0012 * (frame + 1) + correction
        assert abs(after["set"][axis] - expected) < 1e-12, "lift graph feedback mismatch"
        corrections.append(abs(correction))
    return max(corrections)


def verify(name, receipts, bot):
    data = bot.registry.require("jacks").runtime.driver.data
    positions = [i for i, r in enumerate(receipts) if "states" in r]
    corrections = [_check_feedback(receipts[i-1], receipts[i], receipts[i+1], k)
                   for k, i in enumerate(positions)]
    assert corrections and max(corrections) > .00002, "lift graph feedback mismatch"
    preload, last, end = receipts[1], receipts[-2], receipts[-1]
    moves = [receipts[i+1] for i in positions]
    assert preload["t"] == .4 and moves[-1] is last
    assert all(r.get("tag", 0) == 0 for r in receipts[:-1])
    assert end["t"] == last["t"] + .5 and end["set"]["drag"] == 0
    assert end["stroke"] == (.06 if name == "jam" else .15)
    assert all(.072 < length < .08 for r in [preload, *moves, end] for length in r["support_m"])
    peak = max(abs(f) for r in moves for f in r["force_n"])
    tilt = max(math.degrees(math.hypot(*r["deck"][1:])) for r in moves)
    assert peak < 225 and tilt < .55
    assert math.dist(data.qpos, end["sample"]["height"] + end["deck"]) < 1e-12
    assert math.hypot(*data.qvel) < .003 and end["sample"]["skew"] < .0003
    assert abs(sum(end["force_n"]) - 20*9.81) < 2

    loads = [(r["sample"]["tick"], r["set"]["drag"]) for r in moves if r["set"]["drag"]]
    assert loads == ([(t, 110) for t in range(51, 61)] if name == "recovery" else [])
    travel = end["deck"][0] - preload["deck"][0]
    skew = max(r["sample"]["skew"] for r in moves)
    if name == "jam":
        # The first blocked sample above the interlock must end the ramp.
        assert end["tag"] == 99 and TRIP <= last["sample"]["skew"] < .003
        blocked = last["sample"]["height"][0]
        assert .06 <= blocked < .0602 and last["force_n"][0] > 150
        assert all(end["set"][k] == blocked for k in "abcd")
        assert .059 < travel < .061 and max(end["force_n"]) < 60
    else:
        assert end["tag"] == 1 and len(moves) == 100 and abs(travel - .12) < .0002
        assert all(end["set"][k] == .12 for k in "abcd")
        if name == "recovery":
            assert .0015 < skew < .0021 and max(corrections) > .0004
            assert all(r["sample"]["skew"] < .00025 for r in moves if r["sample"]["tick"] > 60)
        else:
            assert skew < .0003

    return {"travel_m": travel, "peak_skew_m": skew, "peak_tilt_deg": tilt,
            "max_trim_m": max(corrections), "peak_force_n": peak, "elapsed_s": end["t"],
            "stop": end["tag"] == 99, "residual_skew_m": end["sample"]["skew"]}
