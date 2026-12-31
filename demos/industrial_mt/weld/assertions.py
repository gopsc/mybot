"""Check electrode pressure on the requested coupon and dwell, independent of tag."""
import math

FAULTS = {"short_stroke"}


def verify(name, receipts, bot):
    monitor = bot.registry.require("watchdog").wait_for_sample(timeout=3)
    assert monitor["count"] > 0 and 0 <= monitor["last"]["v0"] <= 32
    pulses = []
    for i, r in enumerate(receipts):
        if "set" not in r:
            continue
        if abs(r["rad_s"]) > .1:
            assert r["travel"] < .001 and r["watts"] < .001
        if r["set"]["power"] > 0:
            start = receipts[i - 1]
            assert 18 <= start["v0"] <= 30 and start["v1"] < .001
            assert 18 <= r["force_a"] + r["force_b"] <= 30
            assert abs(r["rad_s"]) < .001 and abs(r["angle"] - r["set"]["index"]) < .001
            assert math.isclose(r["watts"], r["set"]["power"], abs_tol=.01)
            pulses.append(("a" if r["force_a"] else "b", round(1000 * (r["t"] - start["t"]))))
    assert pulses == {"standard": [("a", 100), ("b", 120)], "reverse": [("b", 80), ("a", 90)],
                      "short_stroke": [("a", 100)]}[name]
    assert sum(r.get("tag") == 99 for r in receipts) == int(name in FAULTS)
    assert abs(receipts[-1]["travel"]) < .0001 and receipts[-1]["watts"] < .001
    return {"pulses": len(pulses), "duration_ms": sum(ms for _, ms in pulses),
            "peak_force_N": max(r.get("v0", 0) for r in receipts), "time_s": receipts[-1]["t"]}
