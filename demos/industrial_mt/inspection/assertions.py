"""Check the survey log independently against force readings at each grid point."""

from decimal import ROUND_HALF_UP, Decimal

FAULTS = {"reject", "reprobe"}


def verify(name, receipts, bot):
    snapshot = bot.sim.snapshot()
    assert bot.sim.manual_clock and snapshot["up_axis"] == "z"
    assert not snapshot["contact"] and snapshot["pose"]["z"] > 0.029
    assert abs(snapshot["pose"]["x"] - 0.06) < 1e-4 and abs(snapshot["pose"]["y"] - 0.03) < 1e-4
    commands = [r for r in receipts if "command" in r]
    logs = [r for r in receipts if "verdict" in r]
    trials = [r for r in receipts if "trial" in r and "verdict" not in r]
    report = receipts[-1]["report"]
    assert len(logs) == 6 and len(trials) == 6 + (name in FAULTS)
    assert len(commands) == 44*6 + 30*(name in FAULTS)
    assert abs(snapshot["t"] - len(commands)*0.02) < 1e-8
    assert [r["tick"] for r in commands] == list(range(1, 1+len(commands)))
    cursor = 0
    for i, row in enumerate(logs):
        n = 2 if name in FAULTS and i == 3 else 1
        samples = trials[cursor:cursor+n]
        cursor += n
        assert row["number"] == i+1 and row["force"] == 0
        assert row["trial"] == report["attempts"][i] == n
        x, y = (i%3-1)*0.06, -0.03 if i < 3 else 0.03
        for attempt, sample in enumerate(samples, 1):
            assert sample["trial"] == attempt
            motion = commands[sample["tick"]-1]
            assert motion["command"][:2] == [x, y] and motion["force"] == sample["force"]
        assert report["initial"][i] == samples[0]["force"]
        assert report["final"][i] == samples[-1]["force"]
        graded = Decimal(str(samples[-1]["force"])).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        assert row["display"] == f"{graded:.3f}"
        expected = "accept" if 6 <= graded <= 8 else "reject"
        assert row["verdict"] == report["grade"][i] == expected
    assert report["grade"].count("reject") == (name == "reject")
    if name == "reject":
        assert report["initial"][3] > 9 and report["final"][3] > 9
    if name == "reprobe":
        assert report["initial"][3] == 0 and 6 <= report["final"][3] <= 8
    return {"zones": len(logs), "retries": len(trials)-len(logs), "ticks": len(commands),
            "rejects": report["grade"].count("reject"), "initial_min_n": min(report["initial"]),
            "final_min_n": min(report["final"]), "final_max_n": max(report["final"])}
