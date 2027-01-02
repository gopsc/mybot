"""Exercise the public compiler command, native artifacts and cache recovery."""
from __future__ import annotations

import ctypes
import json
import shutil
import subprocess
import sys

import pytest

from pymybot.cli import main
from pymybot.compiler.cache import CompilationCache
from pymybot.compiler.abi import ABI_VERSION
from pymybot.compiler.backend import prepare
from pymybot.errors import ScriptError

llvm = pytest.importorskip("llvmlite.binding")


@pytest.fixture
def inputs(tmp_path):
    robot = tmp_path / "robot.sql"
    robot.write_text("CREATE TABLE Probe(name String); INSERT INTO Probe(name) VALUES('servo');")
    source = tmp_path / "move.mt"
    source.write_text("@Action\nservo.x servo.y;\n" + "".join(f"{i} {40-i};\n" for i in range(20)) + "@\n")
    return robot, source


def compile_cli(inputs, capsys, kind, *args):
    robot, source = inputs
    destination = source.with_suffix("." + kind)
    rc = main(["compile", "--robot", str(robot), "--input", str(source), "--emit", kind,
               "-o", str(destination), *args])
    streams = capsys.readouterr()
    assert rc == 0, streams.err
    assert len(streams.out.splitlines()) == 1
    return destination, json.loads(streams.out)


@pytest.mark.parametrize(("triple", "machine", "bits"), [
    ("aarch64-unknown-linux-gnu", 183, 2), ("armv7-unknown-linux-gnueabihf", 40, 1),
    ("riscv64-unknown-linux-gnu", 243, 2), ("x86_64-unknown-linux-gnu", 62, 2),
])
def test_cross_object_elf_headers(inputs, capsys, triple, machine, bits):
    path, result = compile_cli(inputs, capsys, "obj", "--target", triple)
    obj = path.read_bytes()
    assert result["target"] == triple
    assert obj[:5] == b"\x7fELF" + bytes([bits])
    assert int.from_bytes(obj[18:20], "little") == machine
    if machine == 243:
        assert int.from_bytes(obj[48:52], "little") & 6 == 4  # ELF double-float ABI



def test_verify_and_read_ir_formats(inputs, capsys):
    pytest.importorskip("z3")
    path, result = compile_cli(inputs, capsys, "cir", "--verify-z3")
    assert result["proofs"] and set(result["proofs"].values()) == {"unsat"}
    assert json.loads(path.read_text())["functions"]
    for kind, read in (("ll", lambda p: llvm.parse_assembly(p.read_text())),
                       ("bc", lambda p: llvm.parse_bitcode(p.read_bytes()))):
        path, result2 = compile_cli(inputs, capsys, kind)
        with read(path) as module:
            module.verify()
            assert module.get_function("mt_run")
        assert result2["cir_sha256"] == result["cir_sha256"]


@pytest.mark.skipif(not sys.platform.startswith("linux") or not shutil.which("cc"), reason="requires native ELF linker")
def test_c_host_runs_without_python(inputs, capsys, tmp_path):
    obj, _ = compile_cli(inputs, capsys, "obj")
    shared, _ = compile_cli(inputs, capsys, "so")
    lib = ctypes.CDLL(str(shared))
    lib.mt_program_json.restype = ctypes.c_char_p
    assert json.loads(lib.mt_program_json())["functions"]
    host = tmp_path / "controller.c"
    host.write_text(r'''
#include "mybot_rt.h"
#include <string.h>
static int32_t play(void *ud, const char *name, size_t count, const mt_param *p) {
    int *index = ud;
    if (strcmp(name, "servo") || count != 2 || strcmp(p[0].name, "x") ||
        strcmp(p[1].name, "y") || p[0].value != *index || p[1].value != 40-*index)
        return 1;
    ++*index;
    return 0;
}
static int32_t stop(void *ud) { return *(int *)ud == 7; }
int main(void) {
    int index = 0;
    if (mt_run_numeric(&index, NULL, play) || index != 20) return 1;
    index = 0;
    if (mt_run_numeric(&index, stop, play) != 3 || index != 7) return 2;
    return 0;
}
''')
    exe = tmp_path / "controller"
    subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", str(host),
                    str(tmp_path / "mybot_rt.c"), str(obj), "-lm", "-o", str(exe)], check=True)
    subprocess.run([str(exe)], check=True)


def test_disk_cache_key_and_corruption_recovery(tmp_path, monkeypatch):
    from pymybot.compiler import llvm_ir
    private = tmp_path / "cache"
    src = "@Action\na.x;\n1;\n@\n"
    first = prepare(src, {}, cache=CompilationCache(), cache_dir=private)
    with monkeypatch.context() as patch:
        patch.setattr(llvm_ir, "build_module", lambda *args, **kw: pytest.fail("ignored warm bitcode"))
        assert prepare(src, {}, cache=CompilationCache(), cache_dir=private).program.digest == first.program.digest
    entry, = private.iterdir()
    entry.write_bytes(b"interrupted write")
    prepare(src, {}, cache=CompilationCache(), cache_dir=private)
    assert entry.stat().st_size > 32


def test_cache_isolates_compilation_modes(tmp_path):
    from pymybot.compiler.abi import ABI_VERSION
    cache = CompilationCache()
    source = "@Action\nservo.x;\n" + "2;\n" * 20 + "@\n"
    modes = [(compat, fuse) for compat in (False, True) for fuse in (False, True)]
    artifacts = [prepare(source, {}, compat=c, fuse_tables=f, cache=cache, cache_dir=tmp_path)
                 for c, f in modes]
    assert len(set(map(id, artifacts))) == len(list(tmp_path.glob("*.bc"))) == 4
    assert {(key.compat, key.fuse_tables, key.abi) for key in cache.artifacts} == {
        (c, f, ABI_VERSION) for c, f in modes}
    for (c, f), artifact in zip(modes, artifacts):
        assert prepare(source, {}, compat=c, fuse_tables=f, cache=cache, cache_dir=tmp_path) is artifact


def test_compile_stats_reports_actual_proof_scope(inputs, capsys):
    pytest.importorskip("z3")
    _, result = compile_cli(inputs, capsys, "ll", "--stats", "--verify-z3")
    stats = result["stats"]
    assert stats["abi_version"] == ABI_VERSION
    assert stats["fused_trajectories"] == 1
    assert stats["native_ssa"] == stats["dynamic"] == 0
    assert set(stats["proofs_checked"]) == set(result["proofs"])
    assert {"llvm.budget_cycles", "llvm.effect_order", "llvm.unwind_balance"} <= result["proofs"].keys()


def test_warm_include_rechecks_input_bytes_and_paths(tmp_path, monkeypatch):
    from pymybot.compiler import backend
    script = "@Include\npath;\n$(part);\n@\n"
    target = tmp_path / "part.mt"
    target.write_text("@Action\ndev.p;\n1;\n@\n")
    cache = CompilationCache()
    def prepared():
        return prepare(script, {}, tmp_path, {"part": "part.mt"}, cache=cache)
    first = prepared()
    with monkeypatch.context() as patch:
        patch.setattr(backend, "parse_matrices", lambda *args: pytest.fail("reparsed unchanged inputs"))
        assert prepared() is first
    target.unlink()
    with pytest.raises(ScriptError):
        prepared()


def test_numeric_table_batches_and_abort(tmp_path):
    from test_compiler_diff import observe
    # Distinct columns for one device must be batched before the sibling call.
    rows = [f"{n} {n+10} {n+1};" for n in range(20)]
    source = "@Action\na.q b.p a.p;\n" + "\n".join(rows) + "\n@\n"
    for stop in (None, 3, 15):
        left = observe(source, tmp_path, False, stop)
        assert left == observe(source, tmp_path, True, stop)


def test_explicit_robot_and_cli_backends(tmp_path, capsys, monkeypatch):
    from pymybot.actions import ActionRunner
    from pymybot.robot import Robot
    from pymybot.scaffold import create_robot

    assets = create_robot(tmp_path, "Probe")
    sql = tmp_path / assets["robot"]
    source = tmp_path / assets["script"]
    source.write_text("@Action\nprobe0.ping probe0.c;\n$(n+1) $n=ping;\n- -;\n@\n")
    modules = tmp_path / "modules"
    with Robot.from_file(sql, module_paths=[modules]) as robot:
        expected = robot.run(source.read_text(), backend="interpreter", vars={"n": "2"})
        assert [row["ping"] for row in expected] == [3, 4]
        monkeypatch.setattr(ActionRunner, "run", lambda *_: pytest.fail("LLVM replayed via the interpreter"))
        assert robot.run(source.read_text(), backend="llvm", vars={"n": "2"}) == expected
        assert robot.registry.get("n") is None
    args = ["run", "--robot", str(sql), "--input", str(source),
            "--module-path", str(modules), "--var", "n=2"]
    for options in ([], ["--backend", "llvm"]):
        assert main([*args, *options]) == 0
        output = capsys.readouterr().out
        assert len(output.splitlines()) == 1 and json.loads(output)["outputs"] == expected
    from pymybot.compiler import backend
    monkeypatch.setattr(backend, "llvm_available", lambda: False)
    assert main(args) != 0
    error = capsys.readouterr().out
    assert len(error.splitlines()) == 1 and not json.loads(error)["ok"]
    assert "pymybot[compiler]" in error
