"""Run from the checkout with python -m demos.industrial_mt.verify_industrial_suite."""
import argparse
import hashlib
import importlib
import io
import json
import math
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import mujoco
import numpy as np

from pymybot import __version__
from pymybot.robot import Robot
from pymybot.world_spec import load_world_spec

BASE = Path(__file__).resolve().parent
ROOT = BASE.parents[1]
NATIVE = ("finishing", "inspection", "claw", "chute", "fleet")
CELLS = (*NATIVE, "arm", "crane", "conveyor", "weld", "cnc", "lift", "gimbal")
GRAPH_CELLS = {"finishing", "fleet", "lift", "gimbal"}
GRAPH_VC = {"cir.graph_contracts", "llvm.graph_descriptor_integrity"}
VC = {"cir.budget_cycles", "cir.row_atomicity", "cir.row_and_branch_refinement",
      "cir.expression_graphs", "cir.constant_folds", "llvm.budget_cycles", "llvm.fp_guards",
      "llvm.effect_order", "llvm.unwind_balance", "llvm.ssa_refinement"}


def digest(payload):
    return hashlib.sha256(payload).hexdigest()


def revision():
    """An unpacked source archive can still be verified by its file hashes."""
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT,
                                       text=True, stderr=subprocess.DEVNULL).strip()
    except (FileNotFoundError, subprocess.CalledProcessError):
        return None


def fingerprint():
    files = [p for folder in (BASE, ROOT / "pymybot", ROOT / "formal", ROOT / "tests/fixtures/basic")
             for p in folder.rglob("*") if p.suffix in {".py", ".mt", ".lua", ".toml", ".sql", ".c", ".h"}]
    files.extend([ROOT / "tests/test_industrial_mt.py", ROOT / "tests/test_sim_motion.py"])
    return {str(p.relative_to(ROOT)): digest(p.read_bytes()) for p in sorted(files) if p.is_file()}


def contracts(cell):
    return importlib.import_module(f"demos.industrial_mt.{cell}.assertions")


def cases(cells=CELLS):
    for cell in cells:
        programs = sorted(p.stem for p in (BASE / cell).glob("[!_]*.mt"))
        assert 3 <= len(programs) <= 5, (cell, programs)
        assert set() < set(contracts(cell).FAULTS) < set(programs)
        for name in programs:
            yield cell, name


def config(cell, name):
    rules = contracts(cell)
    folder = BASE / cell
    paths = [folder / "modules"]
    if getattr(rules, "BASIC", False):
        paths.append(ROOT / "tests/fixtures/basic")
    world = folder / getattr(rules, "WORLDS", {}).get(name, "world.toml") if cell in NATIVE else None
    return folder, paths, world, getattr(rules, "OPTIONS", {}).get(name, {})


def cli_args(cell, name, script=None):
    folder, paths, world, options = config(cell, name)
    args = ["--robot", folder / "robot.sql", "--input", script or folder / f"{name}.mt"]
    for path in paths:
        args.extend(["--module-path", path])
    if world:
        args.extend(["--world", world])
    for k, v in options.get("vars", {}).items():
        args.extend(["--var", f"{k}={v}"])
    return list(map(str, args))


def run_cmd(*args, timeout=240):
    command = [sys.executable, "-m", *args]
    result = subprocess.run(command, cwd=ROOT, text=True, capture_output=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"{command} failed ({result.returncode})\n{result.stdout[-2000:]}\n{result.stderr[-2000:]}")
    return result.stdout


def cli(command, *args):
    obj = json.loads(run_cmd("pymybot", command, *args))
    assert obj["ok"] is True and obj["command"] == command
    return obj


def language():
    results = re.findall(r"^(\S+): (\w+)", run_cmd("formal.run_proofs"), re.M)
    assert len(results) == len(dict(results)) == 54 and all(r == "unsat" for _, r in results)
    return dict(results)


def translate(cell, name, baseline, script=None):
    args = cli_args(cell, name, script)
    check = cli("check", *args)
    assert check["valid"] and not check["activated"]
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "cell.ll"
        response = cli("compile", *args, "--emit", "ll", "--opt", "2", "--verify-z3", "--stats", "-o", str(path))
        ir = path.read_bytes()
        assert response["verified_z3"] and response["bytes"] == len(ir) and b"define " in ir
        proofs = response["proofs"]
        expected = set(baseline) | VC
        blocks = check["action_blocks"]
        if cell in GRAPH_CELLS:
            assert any(x.startswith("GainGraph(") for x in blocks), (cell, name)
        if any(x.startswith(("GainGraph(", "GraphControl(")) for x in blocks):
            expected |= GRAPH_VC
        assert expected <= proofs.keys() and set(proofs.values()) == {"unsat"}
        assert set(response["stats"]["proofs_checked"]) == proofs.keys()
    return {"static": True, "cir_sha256": response["cir_sha256"], "llvm_sha256": digest(ir),
            "proofs": proofs, "blocks": check["action_blocks"]}


def compare(a, b, tol=1e-10, path="root"):
    """Compare the entire ordered JSON tree, never coerce booleans or strings to numbers."""
    if isinstance(a, dict):
        assert isinstance(b, dict) and a.keys() == b.keys(), path
        return max((compare(v, b[k], tol, f"{path}.{k}") for k, v in a.items()), default=0)
    if isinstance(a, (list, tuple)):
        assert type(a) is type(b) and len(a) == len(b), path
        return max((compare(v, b[i], tol, f"{path}[{i}]") for i, v in enumerate(a)), default=0)
    if type(a) in (float, int):
        assert type(b) in (float, int) and math.isfinite(a) and abs(a - b) <= tol, (path, a, b)
        return abs(a - b)
    assert type(a) is type(b) and a == b, (path, a, b)
    return 0


@contextmanager
def monitor():
    """Split batched steps only under verification, observing every integration boundary."""
    step, forward = mujoco.mj_step, mujoco.mj_forward
    state = {"steps": 0, "warnings": 0, "max_abs_qfrc": 0.0}

    def inspect(d):
        warnings = sum(int(w.number) for w in d.warning)
        assert not warnings, d.warning
        values = np.concatenate((d.qpos, d.qvel, d.qacc, d.ctrl, d.act, d.actuator_force,
                                 d.qfrc_actuator, d.qfrc_applied, d.qfrc_constraint,
                                 d.qfrc_passive, d.efc_force, d.sensordata))
        assert math.isfinite(d.time) and np.isfinite(values).all(), d.time
        state["max_abs_qfrc"] = max(state["max_abs_qfrc"], float(np.abs(d.qfrc_actuator).max(initial=0)))

    def checked_step(m, d, nstep=1):
        for _ in range(nstep):
            step(m, d)
            inspect(d)
            state["steps"] += 1

    def checked_forward(m, d):
        forward(m, d)
        inspect(d)

    with patch.object(mujoco, "mj_step", checked_step), patch.object(mujoco, "mj_forward", checked_forward):
        yield state


def replay(cell, name, backend, source=None):
    folder, paths, world, options = config(cell, name)
    if source is None:
        source = (folder / f"{name}.mt").read_text(encoding="utf8")
    spec = load_world_spec(world) if world else None
    assert not spec or spec.shape.physics.backend == "mujoco"
    with redirect_stdout(io.StringIO()) as echo, monitor() as observed:
        with Robot.from_file(folder / "robot.sql", module_paths=paths, world_spec=spec,
                             vars=options.get("vars")) as bot:
            receipts = bot.run(source, base_dir=folder, backend=backend, **options)
            metrics = contracts(cell).verify(name, receipts, bot)
            assert receipts and metrics and observed["steps"] > 0, (cell, name, observed)
    return {"receipts": receipts, "echo": echo.getvalue().splitlines(), "metrics": metrics, **observed}


def graph_usage(cell, receipts):
    """Report live fusion or consensus calls separately from controller calls."""
    if cell not in GRAPH_CELLS:
        return {}
    frames = [r for r in receipts if "all_participated" in r]
    assert frames and all(r["all_participated"] for r in frames), cell
    return {"graph_frames": len(frames), "min_weight": min(r["min_weight"] for r in frames)}


def verify(job):
    cell, name, baseline = job
    details = translate(cell, name, baseline)
    a = replay(cell, name, "interpreter")
    b = replay(cell, name, "llvm")
    delta = compare(a, b)
    compare(a, replay(cell, name, "interpreter"), 0)
    data = json.dumps(a, sort_keys=True, allow_nan=False).encode()
    return {"cell": cell, "script": name, "fault": name in contracts(cell).FAULTS, **details,
            "max_abs_diff": delta, "exact_repeat": True, "run_sha256": digest(data),
            **graph_usage(cell, a["receipts"]),
            **{k: len(v) if k in ("receipts", "echo") else v for k, v in a.items()}}


def main():
    if not __debug__:
        raise RuntimeError("Assertions require a non-optimized Python interpreter")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cell", action="append", choices=CELLS, help="diagnostic subset without gate 5")
    parser.add_argument("--jobs", type=int, default=6)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    source = fingerprint()
    baseline = language()
    work = [(c, n, baseline) for c, n in cases(args.cell or CELLS)]
    if not args.cell:
        assert len(work) == 40 and sum(n in contracts(c).FAULTS for c, n, _ in work) == 18
    results = []
    with ProcessPoolExecutor(args.jobs) as pool:
        for row in pool.map(verify, work):
            results.append(row)
            print(f"{len(results)}/{len(work)} {row['cell']}/{row['script']} {row['metrics']}", flush=True)
    result = {"files": source, "baseline": baseline, "cases": results, "version": __version__,
              "mujoco": mujoco.__version__, "revision": revision()}
    if not args.cell:
        assert len(results) == len(work)
        with (out / "pytest.log").open("w") as log:
            subprocess.run([sys.executable, "-m", "pytest"], cwd=ROOT, stdout=log,
                           stderr=subprocess.STDOUT, check=True)
        lines = (out / "pytest.log").read_text().splitlines()
        # C-level driver banners can flush after the pytest terminal summary.
        summaries = [line.strip("= ") for line in lines if re.match(r"^=+ \d+ passed\b", line)]
        assert len(summaries) == 1 and "failed" not in summaries[0]
        result["pytest"] = summaries[0]
        assert source == fingerprint(), "Sources changed during verification"
        print(result["pytest"])
    filename = "diagnostic.json" if args.cell else "verified.json"
    (out / filename).write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
