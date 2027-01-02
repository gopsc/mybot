"""Cross-build, sign, verify, then run the graph workcells in ARM emulation."""
import argparse
from multiprocessing import get_context
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from demos import gain_workcells
from demos.industrial_mt import verify_industrial_suite as suite
from pymybot.edge.bridge import run_bridge
from pymybot.hardware import DriverVariable
from pymybot.robot import Robot
from pymybot.world_spec import load_world_spec


def _config(cell, name):
    if cell == "gain_workcells":
        return gain_workcells.ROOT, [gain_workcells.ROOT / "modules"], None, {}
    return suite.config(cell, name)


def plant(cell, name):
    """A new local simulated plant. No controller runs on the workstation."""
    folder, paths, world, options = _config(cell, name)
    return Robot.from_file(folder / "robot.sql", module_paths=paths, vars=options.get("vars"),
                           world_spec=load_world_spec(world) if world else None)


def _metrics(cell, name, receipts, bot):
    if cell == "gain_workcells":
        return {"register": gain_workcells._register, "wrist": gain_workcells._wrist}[name](receipts)
    return suite.contracts(cell).verify(name, receipts, bot)


def reference(cell, name):
    """Capture real calls at the interpreter's driver boundary for offline fixtures."""
    folder, _, _, options = _config(cell, name)
    script = (folder / f"{name}.mt").read_text(encoding="utf-8")
    requests = []
    play = DriverVariable.play

    def record(driver, params):
        result = play(driver, params)
        requests.append(deepcopy((driver.name, params, result)))
        return result

    with redirect_stdout(io.StringIO()) as echo, suite.monitor() as observed, plant(cell, name) as bot:
        with patch.object(DriverVariable, "play", record):
            receipts = bot.run(script, base_dir=folder, backend="interpreter", **options)
        metrics = _metrics(cell, name, receipts, bot)
    assert requests and receipts
    return {"requests": requests, "receipts": receipts, "echo": echo.getvalue().splitlines(),
            "metrics": metrics, **observed}


LINUX = {"linux-armv7hf": "qemu-arm", "linux-aarch64": "qemu-aarch64"}
MCU = ("bare-v7em", "rtos-v8m")
PRIMARY = ("lift", "gimbal")


def runner(port, image):
    if port in LINUX:
        return [LINUX[port], str(image)]
    from edge.mcu.build import run_command

    return run_command(port, image)


# Only these simulator parameters are JSON-encoded numeric vectors. Their
# drivers decode them before use. All other text, including echo, stays exact.
_VECTORS = {"head": {"torque"}, "rig": {"fused", "torque"}, "fleet": {"commands"},
            "tool": {"torque"}, "press": {"trim"}}


def _calls(requests):
    return [(dev, [(k, json.loads(v) if k in _VECTORS.get(dev, ()) else v) for k, v in args.items()], reply)
            for dev, args, reply in requests]


def simulate(command, cell, name, fixture, expected, trace):
    """Collect an independent target trace. Only a bridge advances physics."""
    checked = ("requests", "receipts", "echo")
    with trace.open("wb") as stream:
        if fixture:
            result = run_bridge(command, fixture=True, trace=stream)
        else:
            with suite.monitor() as observed, plant(cell, name) as bot:
                devices = {k: v for k, v in bot.registry.items() if isinstance(v, DriverVariable)}
                result = run_bridge(command, lambda dev, args: devices[dev].play(args), trace=stream)
                result["metrics"] = _metrics(cell, name, result["receipts"], bot)
            result.update(observed)
            checked = tuple(expected)
            assert cell == "gain_workcells" or observed["steps"] > 0
    assert not result["status"] and result["trace_sha256"] == suite.digest(trace.read_bytes())
    delta = {k: suite.compare(expected[k], result[k], path=k) for k in checked if k != "requests"}
    delta["requests"] = suite.compare(_calls(expected["requests"]), _calls(result["requests"]), path="calls")
    graph = suite.graph_usage(cell, result["receipts"])
    if cell == "gain_workcells":
        frames = [r for r in result["receipts"] if "participants" in r]
        assert len(frames) == (90 if name == "register" else 120)
        assert all(f["participants"] == (4 if name == "register" else 3) for f in frames)
        graph = {"graph_frames": len(frames), "min_weight": min(r["min_weight"] for r in frames)}
    return result["requests"], {**graph, "max_abs_delta": max(delta.values()), "deltas": delta,
            **{k: len(result[k]) for k in ("requests", "receipts", "echo")},
            **{k: result[k] for k in ("records", "trace_sha256", "ticket", "steps", "warnings",
                                      "max_abs_qfrc", "metrics") if k in result}}


def verify(job):
    from pymybot.edge import verify_package
    from pymybot.edge.build import build, hal_contract, profile

    cell, name, port, args = job
    folder, _, _, options = _config(cell, name)
    robot = folder / "robot.sql"
    oracle = reference(cell, name)
    rows = []
    fixture = None
    for mode in (("bridge", "fixture") if cell in PRIMARY else ("bridge",)):
        spec = profile(port, mode)
        board = spec["target"]["board"]
        out = args.out / port / cell / name / mode
        build(robot=robot, input=folder / f"{name}.mt", profiles=[spec], out=out, key=args.key,
              bindings=options.get("vars"), fixture=fixture)
        package = out / board
        manifest = verify_package(package, key=args.public_key, profile=spec, hal=hal_contract(robot))
        evidence = out / "evidence" / board
        compile_data = json.loads((evidence / "compile.json").read_bytes())
        assert compile_data["cir_sha256"] == manifest["cir_sha256"]
        proofs = compile_data["proofs"]
        if cell != "inspection":
            assert suite.GRAPH_VC <= proofs.keys()
        deployment = json.loads((evidence / "deployment-proofs.json").read_bytes())
        assert len(deployment) >= 4 and set(deployment.values()) == set(proofs.values()) == {"unsat"}
        command = runner(port, package / "image")
        startup = subprocess.run(command, input=b"SELFTEST\n", capture_output=True, timeout=15, check=True)
        assert startup.stdout == b"OK\n", (board, startup)
        # A target replays its own validated live calls, including exact text
        # encodings. Independently compare both runs with the interpreter.
        calls, result = simulate(command, cell, name, mode == "fixture", oracle, out / f"{board}.trace")
        if mode == "bridge":
            fixture = calls
        else:
            suite.compare(fixture, calls, tol=0)
        row = {"cell": cell, "case": name, "port": port, "board": board, "io": mode,
               "fault": cell != "gain_workcells" and name in suite.contracts(cell).FAULTS,
               "host_glibc_tunables": os.environ.get("GLIBC_TUNABLES", ""),
               "package": suite.digest((package / "manifest.json").read_bytes()),
               "image_sha256": manifest["payload"]["sha256"], "image_bytes": manifest["payload"]["bytes"],
               "cir_sha256": manifest["cir_sha256"], "schema_sha256": manifest["schema_sha256"],
               "compile_unsat": len(proofs), "deployment_unsat": len(deployment), **result}
        (out / f"{board}.json").write_text(json.dumps(row, allow_nan=False) + "\n", encoding="utf-8")
        rows.append(row)
        print(cell, name, mode, board, result["max_abs_delta"], file=sys.stderr, flush=True)
    return rows


def _jobs(args):
    for cell in dict.fromkeys(args.cell or [*PRIMARY, "fleet", "finishing", "gain_workcells", "inspection"]):
        if cell == "gain_workcells":
            names = gain_workcells.CASES
        elif cell == "inspection":
            names = ("routine",)  # exercises visible echoes
        else:
            names = [name for _, name in suite.cases([cell])]
        for name in names:
            if args.case and name not in args.case:
                continue
            for port in dict.fromkeys(args.port or [*LINUX, *MCU]):
                if port in LINUX or cell in PRIMARY:
                    yield cell, name, port, args


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--key", required=True, type=Path, help="Ed25519 PKCS8 simulation signing key")
    parser.add_argument("--public-key", required=True, type=Path)
    parser.add_argument("--jobs", type=int, default=6)
    parser.add_argument("--port", action="append", choices=[*LINUX, *MCU])
    parser.add_argument("--cell", action="append", choices=[*sorted(suite.GRAPH_CELLS), "gain_workcells", "inspection"])
    parser.add_argument("--case", action="append")
    args = parser.parse_args()
    jobs = list(_jobs(args))
    if not __debug__ or args.jobs < 1 or not jobs:
        parser.error("enable Python assertions and select at least one job and one simulation")
    args.out.mkdir(parents=True, exist_ok=False)
    # VFPv3 has no FMA. Select the matching glibc libm path for both the
    # workstation reference and the simulated plant on every ARMv7-A run.
    # The intentionally unstable delayed_hold case magnifies a one-ulp torque
    # difference across hundreds of feedback steps. Keep the same tolerance.
    # Spawn starts libc with that policy and gives each job a fresh Z3 context.
    rows = []
    for vfpv3 in (True, False):
        group = [job for job in jobs if (job[2] == "linux-armv7hf") == vfpv3]
        if not group:
            continue
        settings = {"GLIBC_TUNABLES": "glibc.cpu.hwcaps=-FMA"} if vfpv3 else {}
        with patch.dict(os.environ, settings):
            with get_context("spawn").Pool(min(args.jobs, len(group)), maxtasksperchild=1) as pool:
                for batch in pool.imap_unordered(verify, group):
                    rows.extend(batch)
    rows.sort(key=lambda row: (row["cell"], row["case"], row["port"], row["io"]))
    for cell, name in {(r["cell"], r["case"]) for r in rows}:
        assert len({(r["cir_sha256"], r["schema_sha256"]) for r in rows
                    if r["cell"] == cell and r["case"] == name}) == 1
    summary = {"runs": len(rows), "max_abs_delta": max(r["max_abs_delta"] for r in rows),
               **{key: sum(r.get(key, 0) for r in rows)
                  for key in ("requests", "receipts", "echo", "steps", "warnings", "graph_frames")},
               "primary": {mode: sum(r["cell"] in PRIMARY and r["io"] == mode for r in rows)
                           for mode in ("bridge", "fixture")},
               "linux_graph_bridges": sum(r["port"] in LINUX and r["cell"] in suite.GRAPH_CELLS
                                          and r["io"] == "bridge" for r in rows)}
    if not (args.port or args.cell or args.case):
        assert summary["primary"] == {"bridge": 24, "fixture": 24}
        assert summary["linux_graph_bridges"] == 26 and summary["runs"] == 68
    report = {"revision": suite.revision(), "host_sha256": suite.digest((suite.ROOT / "edge/host.c").read_bytes()),
              "verifier_sha256": suite.digest(Path(__file__).read_bytes()),
              "summary": summary, "cases": rows}
    (args.out / "report.json").write_text(json.dumps(report, allow_nan=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, allow_nan=False))


if __name__ == "__main__":
    main()
