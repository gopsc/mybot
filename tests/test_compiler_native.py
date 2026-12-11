"""Runtime ABI regressions for checked native expression and selector lowering."""
from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

# These regressions build and JIT real LLVM modules via ``backend.prepare``;
# without the optional compiler extra (llvmlite) the whole module must skip
# instead of failing. Most tests guard through ``compiled()``, but the
# ``prepare()``-based ones would otherwise raise ScriptError at collection.
pytest.importorskip("llvmlite.binding")

from pymybot.actions import ActionRunner
from pymybot.compiler.abi import OPERATIONS
from pymybot.compiler.cir import lower
from pymybot.compiler.runtime_abi import execute
from pymybot.errors import ScriptError
from pymybot.hardware import Alias, Budget, Registry, Struct
from pymybot.matrix import parse_matrices


def test_vtable_slot_layout_matches_c_header():
    root = Path(__file__).resolve().parents[1]
    header = (root / "pymybot/compiler/c_runtime/mybot_rt.h").read_text()
    fields = header.split("#define MT_OPERATIONS(X)", 1)[1].split("#define MT_FIELD", 1)[0]
    assert tuple(re.findall(r"X\((\w+)\)", fields)) == OPERATIONS


def compiled(program):
    binding = pytest.importorskip("llvmlite.binding")
    from pymybot.compiler.llvm_ir import build_module, target_machine

    module = build_module(program)
    engine = binding.create_mcjit_compiler(module, target_machine())
    engine.finalize_object()
    return engine


class Echo:
    name = "probe"
    kind = "test"
    def play(self, params):
        return {"params": params, "value": 3}


def test_dynamic_header_and_index_use_compiled_value_graphs(monkeypatch):
    source = '@Action\n$("pro"+"be").$("a\x00b") probe.cap;\n$("x\x00y") $state.values[state.i+1]=value;\n@'
    program = lower(parse_matrices(source))
    descriptor = json.loads(program.to_json())
    assert descriptor["expressions"]['"pro"+"be"'][-1] == ["ADD_OR_CONCAT", 0, 1]
    assert descriptor["captures"]["$state.values[state.i+1]=value"][2][-1][1][-1][0] == "ADD_OR_CONCAT"
    engine = compiled(program)
    # All executable expressions and selector indices were compiled into
    # native functions. Re-evaluation by parsing text here is a regression.
    from pymybot import expr
    def reparsed(*args, **kwargs):
        pytest.fail("native execution reparsed source")
    monkeypatch.setattr(expr._Parser, "parse", reparsed)
    registry = Registry()
    registry.add(Echo())
    registry.add(Struct("state", {"values": [0, 0], "i": 0}))
    outputs = execute(program, engine.get_function_address("mt_run"), ActionRunner(registry, Budget()))
    assert outputs == [{"params": {"a\x00b": "x\x00y"}, "value": 3}]
    assert registry.resolve("state")["values"] == [0, 3]


@pytest.mark.parametrize("compat", [True, False])
def test_loaded_text_under_unary_plus_uses_module_dialect(compat):
    program = lower(parse_matrices("@Action\nprobe.arg;$(+name);\n@"), compat=compat)
    engine = compiled(program)
    registry = Registry()
    registry.add(Echo())
    registry.add(Alias("name", "value"))
    args = program, engine.get_function_address("mt_run"), ActionRunner(registry, Budget())
    if compat:
        assert execute(*args)[0]["params"] == {"arg": "value"}
    else:
        with pytest.raises(ScriptError, match="text operand"):
            execute(*args)


def test_hashed_program_owns_source_and_expression_tables():
    raw = parse_matrices('@Action\n@Vars\nname value;\nlocal 3;\n@\nprobe.p;$(local+2);\n@')
    program = lower(raw)
    digest = program.digest
    raw[0].children[0].rows[1][1] = "99"
    assert program.matrices[0].children[0].rows[1][1] == "3"
    with pytest.raises(TypeError):
        program.matrices[0].children[0].rows[1][1] = "42"
    with pytest.raises(TypeError):
        program.expressions["local+2"] = None
    with pytest.raises(TypeError):
        program.symbols["p"] = 9
    registry = Registry()
    registry.add(Echo())
    engine = compiled(program)
    assert program.digest == digest
    assert execute(program, engine.get_function_address("mt_run"), ActionRunner(registry, Budget())) == [
        {"params": {"p": 5.0}, "value": 3}]


def test_c_numeric_host_parallel_expression_and_error_prefix(tmp_path):
    import shutil
    import subprocess
    import sys

    pytest.importorskip("llvmlite")
    if not sys.platform.startswith("linux") or not shutil.which("cc"):
        pytest.skip("requires a native ELF C compiler")
    from pymybot.compiler.llvm_ir import build_module, target_machine

    script = """@Parallel
@Action
left.x;$(1+2);$(2*3);
@
@if(1<2&&2>=2)
right.x;$(22%5);$(1/0);
@
@
"""
    program = lower(parse_matrices(script), compat=False)
    obj = tmp_path / "action.o"
    obj.write_bytes(target_machine().emit_object(build_module(program)))
    host = tmp_path / "main.c"
    host.write_text(r'''
#include "mybot_rt.h"
#include <string.h>
static int32_t play(void *u, const char *dev, size_t n, const mt_param *params) {
    int *index = u;
    const char *names[] = {"left", "right", "left"};
    const double values[] = {3, 2, 6};
    if (*index >= 3 || strcmp(dev, names[*index]) || n != 1 ||
        strcmp(params[0].name, "x") || params[0].value != values[*index]) return 1;
    ++*index;
    return 0;
}
int main(void) {
    int hits = 0;
    int status = mt_run_numeric(&hits, NULL, play);
    return status == 1 && hits == 3 ? 0 : 1;
}
''')
    runtime = Path(__file__).resolve().parents[1] / "pymybot/compiler/c_runtime"
    exe = tmp_path / "native"
    subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(runtime),
                    str(host), str(runtime / "mybot_rt.c"), str(obj), "-lm", "-o", str(exe)], check=True)
    subprocess.run([str(exe)], check=True)


def lazy_run(source, monkeypatch, *, compat=True):
    from pymybot.expr import Expression
    matrices = parse_matrices(source)
    p = lower(matrices, compat=compat)
    engine = compiled(p)
    registry = Registry()
    registry.add(Echo())
    runner = ActionRunner(registry, Budget())
    runner.declare_scalars(matrices)
    with monkeypatch.context() as patch:
        def interpreted(*_):
            pytest.fail("a compiled Vars dependency returned to the expression interpreter")
        patch.setattr(Expression, "evaluate", interpreted)
        return execute(p, engine.get_function_address("mt_run"), runner,
                       evaluator=engine.get_function_address("mt_eval_vars"))


def test_native_lazy_vars_capture_rounding_and_header_reads(monkeypatch):
    source = """@Struct(config)
{"a":-2.675}
@
@Vars
name value round precision;
value $(config.a) 2 3;
nested $(value*2) 1 2;
@
@Action
probe.value probe.q probe.cap;
$(nested) 3 $config.a=value;
- - -;
@
"""
    program = lower(parse_matrices(source))
    desc = json.loads(program.to_json())
    assert desc["vars_evaluators"] == ["config.a", "value*2"]
    assert desc["numeric_declarations"][0]["read"] == [
        ["EVAL_VARS", 0], ["CHECK_FINITE_F64"], ["ROUND_HALF_UP", 2]]
    assert desc["numeric_declarations"][0]["precision"] == 3
    # Header once, row values repeatedly. The second read observes the capture.
    assert [receipt["params"] for receipt in lazy_run(source, monkeypatch)] == [
        {"-2.680": "-5.40", "q": 3.0}, {"-2.680": "6.00", "q": 3.0}]


def test_native_lazy_vars_share_steps_and_enforce_numeric_only_resolution(monkeypatch):
    from pymybot import expr
    rows = ["n0 1;"] + [f"n{i} $(n{i-1}+n{i-1});" for i in range(1, 8)]
    source = "@Vars\nname value;\n" + "\n".join(rows) + "\n@\n@Action\nprobe.n;$(n7);\n@"
    monkeypatch.setattr(expr, "MAX_EVAL_STEPS", 20)
    with pytest.raises(ScriptError) as rejected:
        lazy_run(source, monkeypatch)
    cause = rejected.value
    while cause.__cause__:
        cause = cause.__cause__
    assert "step budget" in str(cause)
    source = "@Alias\nname alias;k 22;\n@\n@Vars\nname value;n $(k);\n@\n@Action\nprobe.p;$(n);\n@"
    with pytest.raises(ScriptError) as rejected:
        lazy_run(source, monkeypatch)
    assert "must be an @Vars number or @Struct value" in str(rejected.value.__cause__)


def test_native_lazy_vars_keep_the_declaring_registry_in_parallel(monkeypatch):
    source = """@Vars
name value;
n 7;
lazy $(n);
@
@Parallel
@Action
@Action
probe.cap; $n=value;
@
@Action
probe.p; $(lazy);
@
@
@Action
probe.p; 0; 0;
@
@
"""
    outputs = lazy_run(source, monkeypatch)
    assert [r["params"] for r in outputs] == [{}, {"p": 0.0}, {"p": 7.0}, {"p": 0.0}]


def test_ssa_numeric_control_and_row_need_no_boxed_value_callbacks(monkeypatch):
    from pymybot.compiler.backend import prepare
    from pymybot.compiler.runtime_abi import _Host
    registry = Registry()
    registry.add(Echo())
    program = prepare("@Vars\nname value; n 1;\n@\n@if(n>0)\nprobe.p;$(n+2);\n@",
                      {}, cache_dir=False)
    runner = ActionRunner(registry, Budget())
    runner.declare_scalars(program.matrices)
    def unexpected(*_):
        pytest.fail("typed numeric path used an operand or checkpoint trampoline")
    for method in ("budget_check", "eval_step", "push_f64", "push_bool", "condition",
                   "number_pair", "binary_value", "param_set_f64", "param_set_value"):
        monkeypatch.setattr(_Host, method, unexpected)
    assert program.run(runner)[0]["params"] == {"p": 3.0}


def test_native_empty_loop_observes_external_stop_and_deadline():
    # A subprocess timeout makes an accidental removal of a native backedge
    # checkpoint a bounded test failure. No action in the loop calls a driver.
    import subprocess
    import sys
    import textwrap
    probe = r"""
        from threading import Thread
        from time import sleep
        from pymybot.actions import ActionRunner
        from pymybot.compiler.backend import prepare
        from pymybot.errors import BudgetExceeded
        from pymybot.hardware import Budget, Registry

        artifact = prepare('@while(1==1)\n@if(1==0)\nservo.x;\n1;\n@\n@', {})
        for use_timeout in (False, True):
            budget = Budget(timeout=0.05 if use_timeout else None)
            if not use_timeout:
                def stop():
                    sleep(0.05)
                    budget.stop_event.set()
                worker = Thread(target=stop)
                worker.start()
            try:
                artifact.run(ActionRunner(Registry(), budget))
            except BudgetExceeded as exc:
                assert ('timed out' if use_timeout else 'Stop requested') in str(exc)
            else:
                raise AssertionError('unchecked loop returned normally')
            if not use_timeout:
                worker.join()
    """
    subprocess.run([sys.executable, "-c", textwrap.dedent(probe)], check=True, timeout=15)


@pytest.mark.parametrize("precision", [None, 2])
def test_buffered_numeric_row_freezes_precision_before_first_driver(precision):
    from pymybot.compiler.backend import prepare
    from pymybot.hardware import Number
    number = Number("v", 3, precision=precision)
    class Mutate:
        name = "first"
        kind = "test"
        def play(self, params):
            number.precision = 3 if precision is None else None
            return {"result": "OK"}
    registry = Registry()
    for var in (number, Mutate(), Echo()):
        registry.add(var)
    artifact = prepare("@Action\nfirst.x probe.x;1 $(v);\n@", {}, cache_dir=False)
    outputs = artifact.run(ActionRunner(registry, Budget()))
    assert outputs[-1]["params"] == {"x": 3.0 if precision is None else "3.00"}


def test_native_slots_never_execute_skipped_custom_number_reader():
    from pymybot.compiler.backend import prepare
    from pymybot.hardware import Number
    number = Number("v", 1)
    number.numeric = lambda: pytest.fail("speculated skipped custom read")
    registry = Registry()
    registry.add(Echo())
    registry.add(number)
    artifact = prepare("@if(1==1||v>0)\nprobe.x;2;\n@", {}, cache_dir=False)
    assert artifact.run(ActionRunner(registry, Budget()))[0]["params"] == {"x": 2.0}


def test_dynamic_numeric_suffix_and_boolean_ssa_avoid_boxing(monkeypatch):
    from pymybot.compiler.backend import prepare
    from pymybot.compiler.runtime_abi import _Host
    script = '@Struct(on)\ntrue\n@\n@Struct(c)\n{"x":3}\n@\n@if(on)\nprobe.p;$(c.x+4);\n@'
    artifact = prepare(script, {}, cache_dir=False)
    registry = Registry()
    registry.add(Echo())
    runner = ActionRunner(registry, Budget())
    runner.declare_scalars(artifact.matrices)
    def unexpected(*_):
        pytest.fail("boxed a native numeric operand or boolean condition")
    for method in ("condition", "number_pair", "binary_value", "push_f64", "push_bool"):
        monkeypatch.setattr(_Host, method, unexpected)
    assert artifact.run(runner)[0]["params"] == {"p": 7.0}


def test_legacy_row_followed_by_planned_capture_drops_previous_argument():
    program = lower(parse_matrices("@Action\nprobe.x probe.z;1 ?;$got=value 2;\n@"))
    registry = Registry()
    registry.add(Echo())
    engine = compiled(program)
    results = execute(program, engine.get_function_address("mt_run"), ActionRunner(registry, Budget()))
    assert [r["params"] for r in results] == [{"x": 1.0}, {"z": 2.0}]
    assert registry.resolve("got") == 3


def test_literal_header_sees_new_scalar_and_driver_after_capture():
    from pymybot.compiler.backend import prepare
    from pymybot.hardware import Number

    program = prepare("@while(i<2)\nprobe.key probe.get;$(i+1) $i=value;\n@", {}, cache_dir=False)
    registry = Registry()
    registry.add(Number("i", 0))

    class Replacement(Echo):
        def play(self, params):
            return {"params": params, "value": 2}

    class First(Echo):
        def play(self, params):
            registry.override("key", Alias("key", "changed"))
            registry.remove("probe")
            registry.add(Replacement())
            return {"params": params, "value": 1}

    registry.add(First())
    results = program.run(ActionRunner(registry, Budget()))
    assert [r["params"] for r in results] == [{"key": 1.0}, {"changed": 2.0}]


def test_scalar_read_rechecks_round_and_method_replacement_after_play():
    from pymybot.compiler.backend import prepare
    from pymybot.hardware import Number

    program = prepare("@Action\nprobe.p;$(n);$(n);$(n);\n@", {}, cache_dir=False)
    registry = Registry()
    number = Number("n", 2.675)
    registry.add(number)

    class Mutator(Echo):
        def play(self, params):
            if number.round_to is None:
                number.round_to = 2
            else:
                number.numeric = lambda: -7.0
            return {"p": params["p"]}

    registry.add(Mutator())
    results = program.run(ActionRunner(registry, Budget()))
    assert results == [{"p": 2.675}, {"p": 2.68}, {"p": -7.0}]


def test_planned_reflex_unwind_restores_registry_and_depth_after_driver_error():
    from pymybot.compiler.backend import prepare
    from pymybot.hardware import Number, _local

    source = "@Reflex(call)\nprobe.p;$(n);\n@\n@Action\ncall.n;2;\n@"
    program = prepare(source, {}, cache_dir=False)
    registry = Registry()
    registry.add(Number("n", 41))
    depth = getattr(_local, "reflex", 0)

    class Broken(Echo):
        def play(self, params):
            assert params["p"] == registry.resolve("n") == 2
            raise ScriptError("failure in child")

    registry.add(Broken())
    with pytest.raises(ScriptError, match="failure in child"):
        program.run(ActionRunner(registry, Budget()))
    assert registry.resolve("n") == 41
    assert getattr(_local, "reflex", 0) == depth


def test_field_only_capture_plan_retains_nested_member_path():
    from pymybot.compiler.backend import prepare

    program = prepare("@Action\nprobe.send probe.keep;1 $state.inside.a=value;\n@", {}, cache_dir=False)
    registry = Registry()
    registry.add(Struct("state", {"inside": {"a": 0, "b": 9}}))
    registry.add(Echo())
    program.run(ActionRunner(registry, Budget()))
    assert registry.resolve("state") == {"inside": {"a": 3, "b": 9}}
    assert list(program.program.row_plans[0][2].values()) == [(("state", ("inside", "a"), "value"),)]


def test_slot_generation_rollover_expires_active_and_pooled_handles():
    from types import SimpleNamespace
    from pymybot.compiler.runtime_abi import Frame, NativeValue, _Host

    program = lower(parse_matrices("@Action\nprobe.p;$(v);\n@"))
    host = _Host(program, ActionRunner(Registry(), Budget()), None, None)
    try:
        frames = [SimpleNamespace(frame=Frame(slots=(NativeValue * 1)(NativeValue(1, 1, 99)))) for _ in range(2)]
        host.frames.append(frames[0])
        host.pool.append(frames[1])
        host.runtime.generation = 0x7fffffff
        host.advance_generation()
        assert host.runtime.generation == 1
        assert [f.frame.slots[0].source for f in frames] == [0, 0]
    finally:
        host.context = None
        host.runtime = None
        host.callbacks.clear()
