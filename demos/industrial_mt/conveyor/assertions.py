"""Measure independent support and separation after motion stops."""

FAULTS = {"overweight"}


def verify(name, receipts, bot):
    end = receipts[-1]
    heavy, light = end["heavy"], end["light"]
    peak = max(r.get("push", 0) for r in receipts)
    assert end["set"] == {"speed": 0, "ram": 0}
    assert end["speed_norm"] < 1e-4 and abs(end["stroke"]) < .001
    if name == "commission":
        tickets = [(r["ticket"], r["sample"]) for r in receipts if "ticket" in r]
        assert tickets == [("sample 6", 0), ("sample 7", 7), ("private 9", 9), ("batch 0", 9),
                           ("", 10), ("", 8), ("", 11), ("committed 11", 11)]
        assert [r["tag"] for r in receipts[:4:2]] == [7, 8]
        assert -.16 < heavy[0] < -.14 and peak == 0
        return {"tickets": len(tickets), "heavy_x_m": heavy[0], "time_s": end["t"]}
    assert any(r["beam"] == "heavy" and 3 < r["weight"] < 3.3 for r in receipts)
    if name in FAULTS:
        assert end["tag"] == 91 and peak == 0 and heavy[0] < 0 and light[0] < -.30
    else:
        assert any(r["beam"] == "light" and 1 < r["weight"] < 1.3 for r in receipts)
        assert end["tag"] == 1 and peak > 1 and 3 < end["rest"] < 3.3
        assert .20 < heavy[1] < .39 and abs(heavy[0]) < .1 and heavy[2] < .001
        assert .30 < light[0] < .43 and abs(light[1]) < .02 and .028 < light[2] < .032
    return {"heavy_y_m": heavy[1], "light_x_m": light[0], "peak_push_N": peak, "time_s": end["t"]}
