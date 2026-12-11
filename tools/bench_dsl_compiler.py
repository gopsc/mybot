"""Benchmark MCJIT compilation, warm lookup and Python, LLVM and standalone C execution."""
from __future__ import annotations

import argparse
from collections import Counter
import gc
import json
from pathlib import Path
import platform
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from pymybot.actions import ActionRunner
from pymybot.compiler.backend import emit, prepare
from pymybot.compiler.cache import CompilationCache
from pymybot.hardware import Budget, Registry
from pymybot.matrix import Matrix, parse_matrices


def workloads():
    def trajectory(device, length):
        return "@Action\n" + device + ".position;\n" + "".join(f"{i % 181};\n" for i in range(length)) + "@\n"

    return {
        "trajectory": trajectory("servo", 5000),
        "while": ("@Vars\nname value;\ni 0;\n@\n@while(i<500)\n"
                  "servo.position servo.capture;\n$(i+1) $i=position;\n@\n"),
        "parallel": "@Parallel\n" + trajectory("servo", 250) + trajectory("second", 250) + "@\n",
        "reflex": ("@Reflex(step)\nservo.position;\n$(n);\n"
                   "@if(n>0)\nstep.n;\n$(n-1);\n@\n@\n"
                   "@Action\nstep.n;\n" + "12;\n" * 32 + "@\n"),
    }


class Servo:
    kind = "benchmark"

    def __init__(self, name):
        self.name = name

    def play(self, params):
        return {"device": self.name, "position": params["position"]}


def measure(action):
    start = perf_counter_ns()
    result = action()
    return (perf_counter_ns() - start) / 1e6, result


def execute(matrices, artifact=None):
    registry = Registry()
    for name in ("servo", "second"):
        registry.add(Servo(name))
    runner = ActionRunner(registry, Budget())
    runner.declare_scalars(matrices)
    return artifact.run(runner) if artifact else runner.run(matrices)


def benchmark_edge(script, expected, repeats, opt, *, numeric=False, typed=False, hal_floor=False):
    # The clock in the standalone executable excludes ELF loading and output to
    # stdout. Each timed sample includes host initialization, receipts and teardown.
    tables = {"Servo": Matrix("Servo", [["name"], ["servo"], ["second"]])}
    with TemporaryDirectory() as tmp:
        directory = Path(tmp)
        obj = directory / "action.o"
        emit(parse_matrices(script), tables, {}, output=obj, kind="obj", opt=opt)
        flags = ["-DMT_BENCH_NUMERIC"] if numeric else []
        if hal_floor:
            flags.append("-DMT_BENCH_HAL_ONLY")
        if typed:
            flags.append("-DMT_BENCH_TYPED")
        sources = [directory / "mybot_rt.c"] if numeric else sorted(directory.glob("*.c"))
        exe = directory / "benchmark"
        host = Path(__file__).with_name("bench_dsl_edge.c")
        subprocess.run(["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", *flags,
                        "-I", directory, host, *sources, obj, "-lm", "-o", exe], check=True)
        run = subprocess.run([exe, str(repeats)], capture_output=True, text=True, check=True, timeout=120)
    result = json.loads(run.stdout)
    if result["status"]:
        raise RuntimeError(f"edge host status {result['status']} after {len(result['trace'])} calls: {run.stderr}")
    if (result["trace"] != expected or (not numeric and result["outputs"] != expected)
            or len(result["samples_ms"]) != repeats):
        raise RuntimeError("edge HAL trace differs from ActionRunner")
    return result["samples_ms"]


def ffi_counts(artifact, expected):
    """Count actual host crossings in a separate untimed run of the same artifact."""
    from unittest.mock import patch
    from pymybot.compiler.runtime_abi import _Host

    counts = Counter()
    def instrument(factory):
        def install(host, name):
            callback = factory(host, name)

            def counted(*args):
                counts[name] += 1
                return callback(*args)
            return counted
        return install

    with (patch.object(_Host, "callback", instrument(_Host.callback)),
          patch.object(_Host, "thin_entry", instrument(_Host.thin_entry))):
        result = execute(artifact.matrices, artifact)
    if result != expected:
        raise RuntimeError("instrumented JIT trace differs from ActionRunner")
    return dict(sorted(counts.items()))


def benchmark(name, script, repeats, opt, *, edge=True, hal_floor=False):
    cold, warm, interpreted, native = [], [], [], []
    for iteration in range(repeats):
        gc.collect()
        cache = CompilationCache()
        elapsed, artifact = measure(lambda: prepare(script, {}, opt=opt, cache=cache, cache_dir=False))
        cold.append(elapsed)
        elapsed, hit = measure(lambda: prepare(script, {}, opt=opt, cache=cache, cache_dir=False))
        assert hit is artifact
        warm.append(elapsed)
        matrices = parse_matrices(script)
        if iteration % 2 == 0:
            ref_ms, expected = measure(lambda: execute(matrices))
            jit_ms, actual = measure(lambda: execute(artifact.matrices, artifact))
        else:
            jit_ms, actual = measure(lambda: execute(artifact.matrices, artifact))
            ref_ms, expected = measure(lambda: execute(matrices))
        interpreted.append(ref_ms)
        native.append(jit_ms)
        if actual != expected:
            raise RuntimeError(f"{name}: benchmark traces differ")
    result = {"drivers_called": len(expected), "cold_compile_ms": median(cold),
            "warm_lookup_ms": median(warm), "interpreter_ms": median(interpreted),
            "llvm_ms": median(native), "interpreter_calls_s": 1000 * len(expected) / median(interpreted),
            "llvm_calls_s": 1000 * len(expected) / median(native),
            "samples_ms": {"cold_compile": cold, "warm_lookup": warm,
                           "interpreter": interpreted, "llvm": native}}
    result["ffi_calls"] = ffi_counts(artifact, expected)
    if edge:
        samples = benchmark_edge(script, expected, repeats, opt)
        result["samples_ms"]["edge"] = samples
        result["edge_ms"] = median(samples)
        result["edge_calls_s"] = 1000 * len(expected) / median(samples)
        typed = benchmark_edge(script, expected, repeats, opt, typed=True)
        result["samples_ms"]["edge_typed"] = typed
        result["edge_typed_ms"] = median(typed)
        result["edge_typed_calls_s"] = 1000 * len(expected) / median(typed)
        if hal_floor and name == "trajectory":
            samples = benchmark_edge(script, expected, repeats, opt, hal_floor=True)
            result["samples_ms"]["json_hal_only"] = samples
            result["json_hal_only_ms"] = median(samples)
    return result


def main():
    import llvmlite
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--opt", type=int, choices=range(4), default=2)
    parser.add_argument("--no-edge", action="store_true", help="measure only in-process Python and LLVM")
    parser.add_argument("--hal-floor", action="store_true", help="also time the trajectory JSON recording HAL alone")
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat must be positive")
    print(json.dumps({"python": platform.python_version(), "machine": platform.machine(),
                      "llvmlite": llvmlite.__version__, "opt": args.opt, "repeats": args.repeat,
                      "median": {name: benchmark(name, script, args.repeat, args.opt, edge=not args.no_edge, hal_floor=args.hal_floor)
                                 for name, script in workloads().items()}}, indent=2))


if __name__ == "__main__":
    main()
