"""Check the print and drill interlocks against the simulated plant on each backend."""
from pathlib import Path
import runpy

import pytest

from graph_edge_host import build_edge, compare_receipts, edge_run
from pymybot.robot import Robot

ROOT = Path(__file__).resolve().parents[1] / "demos" / "gain_workcells"
run_case = runpy.run_path(str(ROOT / "__init__.py"))["run_case"]
CASES = ("register", "wrist")


@pytest.fixture(scope="module", params=CASES)
def reference(request):
    return request.param, run_case(request.param, "interpreter")


def test_industrial_tolerances(reference):
    name, case = reference
    metrics = case["metrics"]
    if name == "register":
        assert metrics["printed_ticks"] == 48
        assert metrics["recovery_s"] == pytest.approx(0.36)
        assert metrics["peak_printed_gap_mm"] < 0.05
    else:
        assert metrics["drill_tick"] == 79
        assert metrics["tip_error_mm"] < 0.01
        assert metrics["speed_rad_s"] < 2**-10


def test_llvm_receipts_and_plant_match(reference):
    pytest.importorskip("llvmlite.binding")
    name, case = reference
    assert run_case(name, "llvm") == case


def test_c11_live_replay(reference, tmp_path):
    name, case = reference
    program = (ROOT / f"{name}.mt").read_text(encoding="utf-8")
    sql = ROOT / "robot.sql"
    exe = build_edge(tmp_path, ROOT, program, sql)
    bot = Robot.from_file(sql, module_paths=ROOT / "modules")
    actual = edge_run(exe, bot, "press" if name == "register" else "tool")
    compare_receipts(case["outputs"], actual)


@pytest.mark.parametrize("name", CASES)
def test_z3_graph_and_optimized_translation(name):
    pytest.importorskip("z3")
    pytest.importorskip("llvmlite.binding")
    from formal.verify_cir import verify_program
    from formal.verify_llvm import verify_llvm
    from pymybot.compiler.cir import lower
    from pymybot.compiler.llvm_ir import build_module
    from pymybot.matrix import parse_matrices

    source = (ROOT / f"{name}.mt").read_text(encoding="utf-8")
    program = lower(parse_matrices(source), compat=False)
    proofs = [*verify_program(program), *verify_llvm(program, build_module(program, opt=2))]
    assert {"cir.graph_contracts", "llvm.graph_descriptor_integrity", "llvm.ssa_refinement"} <= {p.name for p in proofs}
    assert all(p.status == "unsat" for p in proofs)
