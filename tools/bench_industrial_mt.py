"""Time the industrial MT suite on Linux. Run python -m tools.bench_industrial_mt."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import platform
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter_ns

import llvmlite
from llvmlite import binding
import mujoco
import numpy
import z3

from demos.industrial_mt import verify_industrial_suite as suite
from pymybot.compiler.llvm_ir import target_machine
from pymybot.robot import Robot
from pymybot.world_spec import load_world_spec
from tests.graph_edge_host import edge_run_active, link_edge

MODES = ("interpreter", "llvm", "ir_c11")


def build(job):
    """Reparse the verified, serialized IR and link it against its accompanying C runtime."""
    cell, name, directory = job
    directory.mkdir()
    ir, obj = directory / "case.ll", directory / "case.o"
    result = suite.cli("compile", *suite.cli_args(cell, name), "--emit", "ll", "--opt", "2",
                       "--verify-z3", "-o", str(ir))
    data = ir.read_bytes()
    assert result["verified_z3"] and result["bytes"] == len(data)
    assert suite.VC <= result["proofs"].keys() and set(result["proofs"].values()) == {"unsat"}
    if cell in suite.GRAPH_CELLS:
        assert suite.GRAPH_VC <= result["proofs"].keys(), (cell, name)
    with binding.parse_assembly(data.decode()) as module:
        module.verify()
        obj.write_bytes(target_machine(module.triple, opt=2).emit_object(module))
    return link_edge(directory, obj), {"cell": cell, "case": name, "cir_sha256": result["cir_sha256"],
                                      "llvm_sha256": suite.digest(data), "unsat": len(result["proofs"])}


def simulate(cell, name, mode, binary):
    folder, paths, world, options = suite.config(cell, name)
    script = (folder / f"{name}.mt").read_text(encoding="utf-8")
    spec = load_world_spec(world) if world else None
    with redirect_stdout(io.StringIO()) as echo:
        with Robot.from_file(folder / "robot.sql", module_paths=paths, world_spec=spec, vars=options.get("vars")) as bot:
            # The timed region includes C process launch and JSON IPC. Each plant starts fresh.
            start = perf_counter_ns()
            if mode == "ir_c11":
                receipts = edge_run_active(binary, bot)
            else:
                receipts = bot.run(script, base_dir=folder, backend=mode, **options)
            elapsed = (perf_counter_ns() - start) / 1e6
            metrics = suite.contracts(cell).verify(name, receipts, bot)
    return elapsed, {"receipts": receipts, "echo": echo.getvalue().splitlines(), "metrics": metrics}


def check_steps(cell, name, binary):
    """Inspect the MuJoCo integration boundaries outside the timed trials."""
    reference = suite.replay(cell, name, "interpreter")
    with suite.monitor() as observed:
        _, actual = simulate(cell, name, "ir_c11", binary)
    delta = suite.compare(reference, {**actual, **observed})
    return {**observed, "max_abs_delta": delta,
            "metrics_delta": suite.compare(reference["metrics"], actual["metrics"])}


def measure(cell, name, binary, repeat):
    samples = {mode: [] for mode in MODES}
    errors = {mode: 0 for mode in MODES}
    _, reference = simulate(cell, name, "interpreter", binary)
    for mode in MODES[1:]:
        _, candidate = simulate(cell, name, mode, binary)
        errors[mode] = suite.compare(reference, candidate)
    for index in range(repeat):
        offset = index % len(MODES)
        for mode in MODES[offset:] + MODES[:offset]:
            elapsed, candidate = simulate(cell, name, mode, binary)
            errors[mode] = max(errors[mode], suite.compare(reference, candidate))
            samples[mode].append(elapsed)
    medians = {mode: median(values) for mode, values in samples.items()}
    return {"fault": name in suite.contracts(cell).FAULTS, "receipts": len(reference["receipts"]),
            **suite.graph_usage(cell, reference["receipts"]),
            "echo": len(reference["echo"]), "metrics": reference["metrics"], "max_abs_delta": errors,
            "samples_ms": samples, "median_ms": medians,
            "speedup": {m: medians["interpreter"] / medians[m] for m in MODES[1:]}}


def run_batch(cpu, entries, repeat):
    # Workers own disjoint CPU subsets. Native driver banners must stay off the JSON stream.
    os.sched_setaffinity(0, {cpu})
    os.dup2(2, 1)
    results = []
    for binary, info in entries:
        cell, name = info["cell"], info["case"]
        timing = measure(cell, name, binary, repeat)
        checked = check_steps(cell, name, binary)
        results.append({**info, "cpu": cpu, **timing, "monitor": checked})
    return results


def summarize(rows):
    totals = {m: sum(r["median_ms"][m] for r in rows) for m in MODES}
    return {
        "cases": len(rows), "faults": sum(r["fault"] for r in rows),
        "receipts": sum(r["receipts"] for r in rows), "echoes": sum(r["echo"] for r in rows),
        "sum_of_median_ms": totals,
        "speedup_by_sum": {m: totals["interpreter"] / totals[m] for m in MODES[1:]},
        "median_of_case_speedups": {m: median(r["speedup"][m] for r in rows) for m in MODES[1:]},
        "faster_cases": {m: sum(r["speedup"][m] > 1 for r in rows) for m in MODES[1:]},
        "max_abs_delta": {m: max(r["max_abs_delta"][m] for r in rows) for m in MODES},
        "monitor": {"steps_per_mode": sum(r["monitor"]["steps"] for r in rows),
                    "warnings": sum(r["monitor"]["warnings"] for r in rows),
                    "max_abs_delta": max(r["monitor"]["max_abs_delta"] for r in rows),
                    "metrics_delta": max(r["monitor"]["metrics_delta"] for r in rows)},
    }


def source_identity():
    files = suite.fingerprint()
    for path in ("tools/bench_industrial_mt.py", "tests/graph_edge_host.py"):
        files[path] = suite.digest((suite.ROOT / path).read_bytes())
    return {"revision": suite.revision(),
            "source_sha256": suite.digest(json.dumps(files, sort_keys=True).encode())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cell", action="append", choices=suite.CELLS, help="restrict to a workcell, repeatable")
    parser.add_argument("--jobs", type=int, default=6, help="one worker per available CPU, up to this limit")
    parser.add_argument("--repeat", type=int, default=5, help="measured runs per mode after one warm-up")
    args = parser.parse_args()
    if not __debug__ or args.repeat < 1 or args.jobs < 1:
        parser.error("enable Python assertions and supply positive --jobs and --repeat")
    source = source_identity()
    work = list(suite.cases(dict.fromkeys(args.cell or suite.CELLS)))
    cpus = sorted(os.sched_getaffinity(0))[:min(args.jobs, len(work))]
    count = len(cpus)
    with TemporaryDirectory() as directory, ProcessPoolExecutor(count) as pool:
        # Finish compilation before any timing begins.
        builds = list(pool.map(build, [(c, n, Path(directory) / f"{c}-{n}") for c, n in work]))
        batches = [pool.submit(run_batch, cpu, builds[i::count], args.repeat) for i, cpu in enumerate(cpus)]
        rows = sorted((row for batch in batches for row in batch.result()), key=lambda r: (r["cell"], r["case"]))
    assert source == source_identity(), "source changed during measurement"
    print(json.dumps({**source, "python": platform.python_version(), "machine": platform.machine(),
                      "cpus": cpus, "jobs": count, "repeat": args.repeat, "opt": 2,
                      "llvmlite": llvmlite.__version__, "llvm": binding.llvm_version_info,
                      "mujoco": mujoco.__version__, "numpy": numpy.__version__, "z3": z3.get_version_string(),
                      "cc": subprocess.check_output(["cc", "--version"], text=True).splitlines()[0],
                      "summary": summarize(rows), "cases": rows}, allow_nan=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
