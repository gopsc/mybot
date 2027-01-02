"""Time matched, fresh closed-loop plants. Run python -m tools.bench_gain_simulations on Linux."""
import argparse
from hashlib import sha256
import json
import math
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
import z3

from demos.gain_workcells import _register, _wrist
from pymybot.compiler.backend import emit
from pymybot.compiler.llvm_ir import target_machine
from pymybot.gain_graph import rotation_error
from pymybot.include import expand_includes
from pymybot.matrix import parse_matrices
from pymybot.robot import Robot
from pymybot.sql import load_structure
from pymybot.world_spec import load_world_spec
from tests.graph_edge_host import edge_run, link_edge

DEMOS = Path(__file__).resolve().parents[1] / "demos"
# Directory, entry point, SQL, optional world and permitted external driver.
CASES = {
    "formation": ("sim_formation", "formation_run.mt", "formation.sql", "formation_world.toml", "fleet"),
    "polishing": ("sim_polishing", "polishing_run.mt", "polishing.sql", "polishing_world.toml", "rig"),
    "register": ("gain_workcells", "register.mt", "robot.sql", None, "press"),
    "wrist": ("gain_workcells", "wrist.mt", "robot.sql", None, "tool"),
}


def max_delta(left, right):
    """Compare every ordered receipt. A Boolean can never match a numeric value."""
    if isinstance(left, dict) and isinstance(right, dict) and left.keys() == right.keys():
        return max((max_delta(v, right[k]) for k, v in left.items()), default=0)
    if isinstance(left, list) and isinstance(right, list):
        return max((max_delta(a, b) for a, b in zip(left, right, strict=True)), default=0)
    if type(left) in (int, float) and type(right) in (int, float):
        if math.isfinite(left) and math.isfinite(right) and abs(left - right) <= 1e-10:
            return abs(left - right)
    elif type(left) is type(right) and left == right:
        return 0
    raise ValueError(f"simulation receipt mismatch {str(left)[:128]} vs {str(right)[:128]}")


def measure_plant(name, outputs):
    if name == "register":
        return _register(outputs)
    if name == "wrist":
        return _wrist(outputs)
    if name == "formation":
        poses = outputs[-1]["sample"]["poses"]
        error = max(abs(math.hypot(x, y) - 0.6) for x, y, _ in poses)
        if len(poses) != 3 or error > 0.004:
            raise ValueError("formation out of tolerance")
        return {"max_radius_error_m": error}
    samples = [r for r in outputs if "truth" in r]
    loads = [r["load"] for r in samples if r["sample"]["phase"] == "polish"]
    if len(samples) != 501 or len(loads) != 350 or min(loads) <= 0.1:
        raise ValueError("polisher lost contact")
    errors = [math.degrees(math.hypot(*rotation_error(r["truth"], r["sample"]["q_d"]))) for r in samples]
    return {"attitude_rms_deg": math.sqrt(sum(v*v for v in errors) / len(errors)),
            "force_rms_n": math.sqrt(sum((v-12)**2 for v in loads) / len(loads))}


def benchmark(name, repeats, folder):
    directory, entry, sql, world, device = CASES[name]
    base = DEMOS / directory
    script = (base / entry).read_text(encoding="utf-8")
    matrices = expand_includes(parse_matrices(script), base)
    tables = load_structure((base / sql).read_text(encoding="utf-8"), base_dir=base)
    # Use the serialized, verified IR as the sole input to native code generation.
    ir, obj = folder / "action.ll", folder / "action.o"
    report = emit(matrices, tables, {}, output=ir, kind="ll", opt=2, verify_z3=True)
    if set(report["proofs"].values()) != {"unsat"}:
        raise ValueError("incomplete proof report")
    with binding.parse_assembly(ir.read_text(encoding="utf-8")) as module:
        module.verify()
        obj.write_bytes(target_machine(module.triple, opt=2).emit_object(module))
    binary = link_edge(folder, obj)

    def simulate(mode):
        robot = Robot.from_file(base / sql, module_paths=[base / "modules"],
                                world_spec=load_world_spec(base / world) if world else None)
        # Include activation, all physical steps, receipts and shutdown in every mode.
        start = perf_counter_ns()
        if mode == "ir_c11":
            outputs = edge_run(binary, robot, device)
        else:
            with robot:
                outputs = robot.run(script, base_dir=base, backend=mode)
        return (perf_counter_ns() - start) / 1e6, outputs

    modes = ("interpreter", "llvm", "ir_c11")
    samples = {mode: [] for mode in modes}
    errors = {mode: 0 for mode in modes}
    _, reference = simulate("interpreter")
    metrics = measure_plant(name, reference)
    for mode in modes[1:]:
        elapsed, result = simulate(mode)
        if mode == "llvm":
            cold = elapsed
        errors[mode] = max_delta(reference, result)
    for index in range(repeats):
        # Rotate the first backend to reduce systematic warm-up bias.
        offset = index % len(modes)
        for mode in modes[offset:] + modes[:offset]:
            elapsed, result = simulate(mode)
            samples[mode].append(elapsed)
            errors[mode] = max(errors[mode], max_delta(reference, result))
            measure_plant(name, result)
    medians = {mode: median(values) for mode, values in samples.items()}
    return {"cir_sha256": report["cir_sha256"], "llvm_sha256": sha256(ir.read_bytes()).hexdigest(),
            "unsat": len(report["proofs"]), "receipts": len(reference), "max_abs_delta": errors,
            "metrics": metrics, "first_llvm_ms": cold, "samples_ms": samples, "median_ms": medians,
            "speedup": {mode: medians["interpreter"] / medians[mode] for mode in modes[1:]}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=9)
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat must be positive")
    if not __debug__:
        parser.error("the live HAL checks require Python assertions")
    results = {}
    for name in CASES:
        with TemporaryDirectory() as root:
            results[name] = benchmark(name, args.repeat, Path(root))
    print(json.dumps({"python": platform.python_version(), "machine": platform.machine(),
                      "cpu_affinity": sorted(os.sched_getaffinity(0)), "llvmlite": llvmlite.__version__,
                      "llvm": binding.llvm_version_info, "z3": z3.get_version_string(), "mujoco": mujoco.__version__,
                      "cc": subprocess.check_output(["cc", "--version"], text=True).splitlines()[0],
                      "opt": 2, "repeats": args.repeat, "cases": results}, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
