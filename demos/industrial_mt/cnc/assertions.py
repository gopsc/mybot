"""A successful cycle must machine under load before it unloads the shuttle."""
import math

FAULTS = {"jam"}
OPTIONS = {"finish": {"vars": {"targetRPM": "1250"}}}


def verify(name, receipts, bot):
    target = 1250 if name == "finish" else 900
    dwell = {"stock": .32, "finish": .52, "jam": .36}[name]
    assert all(r["collision"] == 0 for r in receipts)
    assert all(r["door"] < .002 and r["x"] > .359 for r in receipts if r["rpm"] > 1 or r["set"]["spin"])
    assert sum(r["tag"] == 71 for r in receipts) == int(name == "jam")
    if name == "jam":
        assert .09 < receipts[2]["door"] < .11 and receipts[2]["rpm"] == 0
        assert receipts[3]["door"] > .145 and receipts[4]["door"] < .002
    changes = [(a, b) for a, b in zip(receipts, receipts[1:]) if a["set"]["load"] != b["set"]["load"]]
    assert len(changes) == 2
    for a, b in changes:
        assert min(a["door"], b["door"]) > .145 and max(a["rpm"], b["rpm"]) < 1
    assert changes[0][1]["x"] > .359 and changes[1][1]["x"] < .001
    assert len([r for r in receipts if 1 < r["rpm"] < .99*target]) >= 10
    start, end = [r for r in receipts if r["cut"] > 0]
    assert 10 < min(start["cut"], end["cut"]) <= max(start["cut"], end["cut"]) < 20
    assert end["tag"] == 72 and abs(end["rpm"] - target) < 2 and end["load_Nm"] > .0005
    assert math.isclose(end["t"] - start["t"], dwell)
    last = receipts[-1]
    assert last["door"] < .002 and last["x"] < .001 and last["rpm"] < 1 and not any(last["set"].values())
    return {"rpm": end["rpm"], "cut_N": end["cut"], "retries": int(name == "jam"),
            "loaded_m": end["x"], "unloaded_m": last["x"], "time_s": last["t"]}
