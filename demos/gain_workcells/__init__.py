"""Run and measure two closed-loop MT simulations without physical devices."""
import math
from pathlib import Path

from pymybot.robot import Robot

ROOT = Path(__file__).resolve().parent
CASES = ("register", "wrist")


def _require(ok, message):
    if not ok:
        raise AssertionError(message)


def _register(outputs):
    gaps = [r["sample"]["gap_mm"] for r in outputs if "sample" in r]
    printed = [r["printed_at"] for r in outputs if "printed_at" in r]
    peak = max(abs(v) for r in outputs if "trim_rad_s" in r for v in r["trim_rad_s"])
    _require(peak <= 0.5, "excess cylinder trim speed")
    _require(gaps[0] > 7 and gaps[45] > 2, "missing initial offset or slip")
    _require(printed == [k for k, g in enumerate(gaps[:-1]) if g < 0.05], "incorrect print interlock")
    _require(44 in printed and 70 in printed and gaps[-1] < 0.001, "register failed to recover")
    return {
        "initial_gap_mm": gaps[0],
        "final_gap_mm": gaps[-1],
        "peak_printed_gap_mm": max(gaps[i] for i in printed),
        "printed_ticks": len(printed),
        "recovery_s": (min(i for i in printed if i > 45) - 45) * 0.02,
    }


def _wrist(outputs):
    hits = [r for r in outputs if "drilled_at" in r]
    _require(len(hits) == 1, "expected exactly one drill command")
    hit = hits[0]
    # Rotate a 100 mm tool along local +Z using plant truth, independent of the fused estimate.
    w, x, y, z = hit["truth"]
    tip = (200 * (x*z + w*y), 200 * (y*z - w*x), 100 * (1 - 2*(x*x + y*y)))
    miss = math.dist(tip, (50, 0, 50 * math.sqrt(3)))
    speed = math.hypot(*hit["rate"])
    peak = max(abs(t) for r in outputs if "torque_nm" in r for t in r["torque_nm"])
    _require(peak <= 0.25, "excess spindle torque")
    _require(miss < 0.1 and speed < 2**-10, "drilled before alignment and settling")
    return {"drill_tick": hit["drilled_at"], "tip_error_mm": miss, "speed_rad_s": speed, "peak_torque_nm": peak}


def run_case(name, backend="llvm"):
    """Return a fresh, checked trace and metrics. Every call resets the plant and graph."""
    if name not in CASES:
        raise ValueError(f"Unknown workcell {name!r}")
    program = (ROOT / f"{name}.mt").read_text(encoding="utf-8")
    with Robot.from_file(ROOT / "robot.sql", module_paths=ROOT / "modules") as bot:
        outputs = bot.run(program, base_dir=ROOT, backend=backend)
    steps, nodes = (90, 4) if name == "register" else (120, 3)
    frames = [r for r in outputs if "participants" in r]
    _require([r["frame"] for r in frames] == list(range(steps)), "missing graph update")
    _require(all(r["participants"] == nodes and r["min_weight"] > 0 for r in frames), "missing graph input")
    _require([r["tick"] for r in outputs if "sample" in r] == list(range(steps + 1)), "missing plant sample")
    metrics = _register(outputs) if name == "register" else _wrist(outputs)
    return {"outputs": outputs, "metrics": metrics}
