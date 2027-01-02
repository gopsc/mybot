"""Check graph bypasses in signed simulation images and diagnose ARMv7 libm drift."""
import argparse
from contextlib import contextmanager
import json
import math
from multiprocessing import get_context
import os
from pathlib import Path
from unittest.mock import patch

from pymybot.edge import verify_package
from pymybot.edge.bridge import run_bridge
from pymybot.edge.build import build, hal_contract, profile
from pymybot.gain_graph import _zyx
from tools.verify_edge_simulations import LINUX, MCU, PRIMARY, plant, reference, runner, suite

# Keep the fusion call and its trace intact while disconnecting feedback.
BYPASSES = (
    ("fleet", "dock", "_formation.mt", "$(goals)", "$(frozen)", "fleet graph target"),
    ("finishing", "deburr", "_cycle.mt", "$(link.q)", "$(sample.obs[0])", "delivered fusion"),
    ("lift", "recovery", "_cycle.mt", "syncGain 0.35;", "syncGain 0;", "lift graph feedback mismatch"),
    ("gimbal", "nominal", "_inspect.mt", "$(drive.q)", "$(sample.obs[0])", "gimbal controller bypassed"),
)


@contextmanager
def _run(package, port, cell, name, key, trace):
    robot = suite.BASE / cell / "robot.sql"
    verify_package(package, key=key, profile=profile(port), hal=hal_contract(robot))
    with trace.open("wb") as stream, suite.monitor() as observed, plant(cell, name) as bot:
        result = run_bridge(runner(port, package / "image"), lambda dev, p: bot.registry.require(dev).play(p),
                            trace=stream)
        yield bot, result["receipts"], {"package": suite.digest((package / "manifest.json").read_bytes()),
                                        "trace_sha256": result["trace_sha256"], **observed}


def bypass(job):
    port, (cell, name, fragment, live, disconnected, reason), args = job
    folder = suite.BASE / cell
    out = args.out / port / cell
    out.mkdir(parents=True)
    for file in folder.glob("_*.mt"):
        (out / file.name).write_bytes(file.read_bytes())
    cycle = (out / fragment).read_text(encoding="utf-8")
    if cell == "fleet":
        cycle = "@Struct(frozen)\n[[1,0],[-0.5,0.8660254037844386],[-0.5,-0.8660254037844386]]\n@\n" + cycle
    assert cycle.count(live) == 1
    (out / fragment).write_text(cycle.replace(live, disconnected), encoding="utf-8")
    program = out / f"bypass-{name}.mt"
    program.write_bytes((folder / f"{name}.mt").read_bytes())
    spec = profile(port)
    build(robot=folder / "robot.sql", input=program, profiles=[spec], out=out / "build", key=args.key)
    package = out / "build" / spec["target"]["board"]
    with _run(package, port, cell, name, args.public_key, out / "run.trace") as (bot, receipts, row):
        row.update(port=port, cell=cell, case=name, **suite.graph_usage(cell, receipts))
        try:
            suite.contracts(cell).verify(name, receipts, bot)
        except AssertionError as error:
            assert reason in str(error), str(error)
            row["rejected"] = str(error)
        else:
            raise AssertionError(f"accepted disconnected feedback on {port} {cell}")
        if cell == "gimbal":
            row["miss_mm"] = [r["sample"] for r in receipts if "sample" in r][-1]["miss_mm"]
            row["exposures"] = bot.registry.require("head").runtime.driver.frames
            assert row["miss_mm"] > 20 and not row["exposures"]
        if cell == "lift":
            row["travel_m"] = receipts[-1]["deck"][0] - receipts[1]["deck"][0]
            row["tag"] = receipts[-1]["tag"]
            assert row["tag"] == 99 and .03 < row["travel_m"] < .04
    return row


def witness(job):
    """Measure the same signed ARMv7 image on a fresh plant for each host libm."""
    args, label = job
    port, cell, name = "linux-armv7hf", "finishing", "delayed_hold"
    package = args.matrix / port / cell / name / "bridge" / port
    expected = reference(cell, name)["receipts"]
    with _run(package, port, cell, name, args.public_key, args.out / f"{label}.trace") as (bot, actual, row):
        suite.contracts(cell).verify(name, actual, bot)
        # Diagnostic only. Measure the full error even beyond the acceptance threshold.
        deltas = [suite.compare(a, b, tol=math.inf) for a, b in zip(expected, actual, strict=True)]
        if label == "vfpv3":
            suite.compare(expected, actual)
        tick = 91
        index = 5 * tick + 3
        yaw = _zyx(expected[index]["q_pred"])[0][0]
        a, b = expected[index]["torque"][1], actual[index]["torque"][1]
        row.update(glibc_tunables=os.environ.get("GLIBC_TUNABLES", ""), tick=tick,
                   yaw_rad=yaw.hex(), host_sin=math.sin(yaw).hex(), torque_interpreter=a.hex(),
                   torque_target=b.hex(), torque_abs=abs(a - b), torque_ulps=abs(a - b) / math.ulp(a),
                   first_receipt_diff=next((i for i, x in enumerate(deltas) if x), None),
                   max_receipt_abs=max(deltas), within_tolerance=max(deltas) <= 1e-10)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matrix", type=Path, required=True, help="output of tools.verify_edge_simulations")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--public-key", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=3)
    args = parser.parse_args()
    if not __debug__ or args.jobs < 1:
        parser.error("enable assertions and select at least one worker")
    args.out.mkdir(parents=True)
    results = {"bypasses": [], "libm": {}}
    for label, setting in (("default", ""), ("vfpv3", "glibc.cpu.hwcaps=-FMA")):
        ports = ["linux-armv7hf"] if setting else ["linux-aarch64", *MCU]
        jobs = [(port, case, args) for case in BYPASSES for port in ports if port in LINUX or case[0] in PRIMARY]
        with patch.dict(os.environ, GLIBC_TUNABLES=setting):
            with get_context("spawn").Pool(args.jobs, maxtasksperchild=1) as pool:
                results["libm"][label] = pool.apply(witness, ((args, label),))
                results["bypasses"].extend(pool.map(bypass, jobs, chunksize=1))
    assert len(results["bypasses"]) == 12
    (args.out / "report.json").write_text(json.dumps(results, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(json.dumps(results, allow_nan=False))


if __name__ == "__main__":
    main()
