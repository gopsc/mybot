"""Positive and deliberately broken candidates for the optional SMT verifier."""

from __future__ import annotations

from dataclasses import replace

import pytest

z = pytest.importorskip("z3", reason="install pymybot[formal]")
from formal.model import VerificationError
from formal.run_proofs import run_proofs
from formal.scheduler import scheduling
from formal.verify_cir import verify_program
from pymybot.compiler.cir import Instruction, lower
from pymybot.compiler.optimizations import ScalarLoads
from pymybot.errors import ScriptError
from pymybot.hardware import Number, Registry
from pymybot.matrix import parse_matrices


def compile_script(text):
    return lower(parse_matrices(text))


def patched(program, rewrite):
    fn = program.functions[0]
    return replace(program, functions=(replace(fn, code=tuple(rewrite(list(fn.code)))), *program.functions[1:]))


def test_language_obligations():
    proofs = run_proofs()
    assert len(proofs) == len({p.name for p in proofs})
    assert all(p.status == "unsat" for p in proofs)
    assert {
        "float64.guard",
        "fmod.truncating_remainder",
        "expression.frontend_table",
        "execution.strict_backend",
        "expression.boolean_literals",
        "expression.comparator_hierarchy",
        "expression.hex_binary64",
        "expression.plus_conversion",
        "resource.concat_bytes",
        "expression.strict_unary",
        "resource.strict_unary",
        "scope.exact_restoration",
        "reflex.confinement",
        "parallel.pc_refinement",
        "merge.negative_phase_seed",
        "resource.depth",
        "lowering.capture_aware_load",
        "lowering.static_header_cache",
        "lowering.inplace_slot_update",
        "resource.compact_json_size",
        "edge.streaming_receipt_equiv",
    } <= {p.name for p in proofs}


def test_backend_policy_against_live_entry_point(monkeypatch, tmp_path):
    """Run the same Z3 policy check with both actual Robot.run exits observed."""
    from types import SimpleNamespace

    from formal.strict_expressions import backend_selection
    from pymybot.actions import ActionRunner
    from pymybot.compiler import backend
    from pymybot.robot import Robot

    robot = Robot("", module_paths=[tmp_path])
    robot.state = "Active"

    def prepare(*args, compat, **kwargs):
        assert compat is False
        return SimpleNamespace(matrices=(), run=lambda runner: "llvm")

    monkeypatch.setattr(backend, "prepare", prepare)
    monkeypatch.setattr(ActionRunner, "run", lambda *args: "interpreter")

    def probe(request, ready):
        monkeypatch.setattr(backend, "llvm_available", lambda: ready)
        return robot.run("", backend=request)

    assert next(backend_selection(probe)).status == "unsat"
    monkeypatch.setattr(backend, "llvm_available", lambda: True)
    assert robot.run("") == "llvm"

    def reject(*args, **kwargs):
        raise ScriptError("compile rejected")

    monkeypatch.setattr(backend, "prepare", reject)
    with pytest.raises(ScriptError, match="compile rejected"):
        robot.run("")


def test_strict_backend_fallback_mutation(monkeypatch):
    from formal.strict_expressions import backend_selection
    from pymybot import robot

    select = robot._select_backend
    monkeypatch.setattr(robot, "_select_backend", lambda mode, ready: select("auto" if mode == "llvm" else mode, ready))
    with pytest.raises(VerificationError, match="strict_backend: sat; counterexample"):
        list(backend_selection())


def test_literal_and_precedence_mutations(monkeypatch):
    from formal.strict_expressions import boolean_literals, comparator_hierarchy, hexadecimal_literals
    from pymybot import expr

    monkeypatch.setitem(expr._BOOLEANS, "false", True)
    with pytest.raises(VerificationError, match="boolean_literals: sat; counterexample"):
        list(boolean_literals())
    monkeypatch.setitem(expr._PRECEDENCE, "==", expr._PRECEDENCE["<"])
    with pytest.raises(VerificationError, match="comparator_hierarchy: sat; counterexample"):
        list(comparator_hierarchy())
    parse = expr._Parser.parse

    def flush_subnormal(self, *args, **kwargs):
        if self.text == "0x1p-1074":
            self.pos = len(self.text)
            return "literal", 0.0
        return parse(self, *args, **kwargs)

    monkeypatch.setattr(expr._Parser, "parse", flush_subnormal)
    with pytest.raises(VerificationError, match="hex_binary64: sat; counterexample"):
        list(hexadecimal_literals())


def test_plus_conversion_and_budget_mutations(monkeypatch):
    from formal.strict_expressions import addition
    from pymybot import expr

    render = expr.render
    monkeypatch.setattr(expr, "render", lambda x: str(x) if isinstance(x, bool) else render(x))
    with pytest.raises(VerificationError, match="plus_conversion: sat; counterexample"):
        list(addition())
    monkeypatch.setattr(expr, "render", render)
    monkeypatch.setattr(expr, "_concat_fits", lambda left, right: left + right < 8 * 1024 * 1024)
    with pytest.raises(VerificationError, match="concat_bytes: sat; counterexample"):
        list(addition())


def test_strict_unary_mutations(monkeypatch):
    from formal import strict_expressions
    from pymybot import expr
    from pymybot.compiler.expr_ir import lower_values

    with monkeypatch.context() as context:
        context.setattr(strict_expressions, "lower_values", lambda s, compat: lower_values(s, compat=True))
        with pytest.raises(VerificationError, match="expression.strict_unary: sat; counterexample"):
            list(strict_expressions.strict_prefixes())
    monkeypatch.setattr(expr._Parser, "operator", lambda self: None)
    with pytest.raises(VerificationError, match="resource.strict_unary: sat; counterexample"):
        list(strict_expressions.strict_prefixes())


def test_production_type_table_mutation(monkeypatch):
    from formal.theorems import expression_types
    from pymybot.compiler import types

    production = types.operator_type

    def relaxed(op, left, right=None):
        if op == "==" and left == "number" and right == "boolean":
            return "boolean"
        return production(op, left, right)

    monkeypatch.setattr(types, "operator_type", relaxed)
    with pytest.raises(VerificationError, match=r"frontend_table: sat; counterexample"):
        list(expression_types())


def test_loop_and_recursion():
    program = compile_script("""
@Reflex(f)
@if(i>0)
f.i;
$(i-1);
@
@
@Parallel
@Action
f.i;
3;
@
@while(x>0)
device.p device.capture;
$(x) $x=value;
@
@
""")
    proofs = verify_program(program)
    assert {p.name for p in proofs} >= {"cir.budget_cycles", "cir.row_atomicity", "cir.row_and_branch_refinement"}


def test_cfg_rejects_unchecked_cycle():
    program = compile_script("@while(x>0)\ndev.x;\n1;\n@")

    def mutate(code):
        jump = next(i for i, ins in enumerate(code) if ins.op == "JUMP")
        code[jump] = Instruction("JUMP", (jump,))
        return code

    with pytest.raises(VerificationError, match=r"cir.budget_cycles: sat; counterexample"):
        verify_program(patched(program, mutate))


def test_row_atomicity_rejects_early_capture():
    program = compile_script("@Action\na.capture b.p;\n$x=y $(x);\n@")

    def mutate(code):
        effect = next(i for i, ins in enumerate(code) if ins.op == "CAPTURE_APPLY")
        evaluate = next(i for i, ins in enumerate(code) if ins.op == "EVAL_EXPR")
        code.insert(evaluate - 1, code.pop(effect))
        return code

    with pytest.raises(VerificationError, match=r"cir.row_atomicity: sat; counterexample"):
        verify_program(patched(program, mutate))


@pytest.mark.parametrize(
    "rows",
    [
        "dev.p dev.q;\n- -;\n$(x+1) ?;\n- -;",
        "dev.p dev.q;\n- -;\n- -;",
        "dev.p dev.q;\n$state.a[i]=r $(2.5*4.125+0.1);\n- -;",
    ],
)
def test_inheritance_and_capture_producers(rows):
    program = compile_script(f"@Action\n{rows}\n@")
    assert all(p.status == "unsat" for p in verify_program(program))


def test_changed_trajectory_table():
    source = "@Action\ndev.p;\n" + "\n".join(f"{i};" for i in range(18)) + "\n@"
    program = compile_script(source)
    verify_program(program)
    rows = list(program.tables[0])
    rows[0] = (-0.0,)  # observable through fmod/sign-sensitive native code
    with pytest.raises(VerificationError, match=r"row_and_branch_refinement: sat; counterexample"):
        verify_program(replace(program, tables=(tuple(rows),)))


def test_scheduler_mutation():
    with pytest.raises(VerificationError, match=r"parallel.pc_refinement: sat; counterexample"):
        list(scheduling(reverse=True))


@pytest.mark.parametrize("field,value", [("value", 0.2), ("steps", 1)])
def test_production_folds_mutation(monkeypatch, field, value):
    from pymybot.compiler import optimizations

    program = compile_script("@Action\na.p;\n$(0.1+0.2);\n@")
    assert "cir.constant_folds" in {p.name for p in verify_program(program)}
    fold = optimizations.fold_constants

    def corrupt(node):
        folds = fold(node)
        folds[id(node)] = replace(folds[id(node)], **{field: value})
        return folds

    monkeypatch.setattr(optimizations, "fold_constants", corrupt)
    with pytest.raises(VerificationError, match=r"cir.constant_folds: sat; counterexample"):
        verify_program(program)


def test_forwarded_load_tracks_call_scope_and_absorbed_binding():
    loads = ScalarLoads()
    registry = Registry()
    registry.add(Number("n", "2.375", round_to=1))
    a, b = registry.fork(), registry.fork()

    def compare(view):
        assert loads.resolve(view, "n") == view.resolve("n")

    compare(registry)
    a.override("n", Number("n", "3.625", round_to=2))
    compare(a)
    compare(b)
    registry.absorb(a)
    compare(b)
    with b.session():
        b.override("n", Number("n", "0.0"))
        compare(b)
    compare(b)
    # In-place edits and dynamic expression bindings cannot use stale values.
    b.get("n").round_to = 1
    compare(b)
    b.override("n", Number("n", "$(k+1)", b.resolve_number))
    with pytest.raises(ScriptError, match="not numeric"):
        loads.resolve(b, "n")
    b.override("k", Number("k", "4"))
    compare(b)
    b.override("k", Number("k", "7"))
    compare(b)


@pytest.mark.parametrize("cell", ["expr", "capture", "header", "lazy"])
def test_register_graph_operand_mutation(monkeypatch, cell):
    from pymybot.compiler import cir
    from pymybot.compiler.expr_ir import Values

    source = {
        "expr": "@Action\na.p;\n$(x-1);\n@",
        "capture": "@Action\na.p;\n$s[x-1]=v;\n@",
        "header": "@Action\na.$(x-1);\n2;\n@",
        "lazy": "@Vars\nname value;\nv $(x-1);\n@\n@Action\na.p;\n2;\n@",
    }[cell]
    program = compile_script(source)
    verify_program(program)

    def reverse_operands(graph):
        rows = list(graph.registers)
        op, left, right = rows[-1]
        rows[-1] = (op, right, left)
        return Values(tuple(rows))

    if cell == "capture":
        original = cir.lower_capture

        def corrupt_capture(raw, compat):
            cap = original(raw, compat)
            (selector,) = cap.selectors
            return replace(cap, selectors=(("index", reverse_operands(selector[1])),))

        monkeypatch.setattr(cir, "lower_capture", corrupt_capture)
    else:
        original = cir.lower_values
        monkeypatch.setattr(cir, "lower_values", lambda body, compat: reverse_operands(original(body, compat)))
    with pytest.raises(VerificationError, match=r"expression_graphs: sat; counterexample"):
        verify_program(compile_script(source))


def _llvm_candidate(source, opt=2):
    from llvmlite import binding
    from pymybot.compiler.llvm_ir import build_module

    p = compile_script(source)
    module = build_module(p, opt=opt)
    return p, module, binding


@pytest.mark.parametrize("level", range(4))
def test_strict_literals_and_mixed_comparisons_in_optimized_ir(level):
    pytest.importorskip("llvmlite.binding")
    from formal.verify_llvm import verify_llvm
    from pymybot.compiler.llvm_ir import build_module

    script = (
        "@if(true&&a<b==c>d||false)\nprobe.phase probe.note;\n"
        '$(0x1p-1074+0x1.8p1) $("alarm="+false);\n@\n'
        "@if(!false)\nprobe.phase;\n$(0x1p-1074);\n@"
    )
    program = lower(parse_matrices(script), compat=False)
    proofs = verify_program(program) + verify_llvm(program, build_module(program, opt=level))
    assert {"cir.expression_graphs", "cir.constant_folds", "cir.hex_literals", "llvm.ssa_refinement"} <= {
        p.name for p in proofs
    }
    assert all(p.status == "unsat" for p in proofs)


@pytest.mark.parametrize(
    "script",
    [
        "@Action\na.$(0X.8P+1); 2;\n@",
        "@Action\na.capture; $s[(0x1)]=v;\n@",
        "@Vars\nname value; v $(-((0x1p-1074)));\n@\n@Action\na.p; $(v);\n@",
        "@Action\na.p; $(0x1.00000000000008" + "0" * 5000 + "1p0);\n@",
        "@Action\na.p; $(0x1p-" + "9" * 5000 + ");\n@",
        "@Action\na.p; $(0x0p+" + "9" * 5000 + ");\n@",
    ],
    ids=["header", "capture", "initializer", "sticky-round-up", "deep-underflow", "zero"],
)
def test_hexadecimal_source_spans(script):
    proofs = verify_program(lower(parse_matrices(script), compat=False))
    assert "cir.hex_literals" in {p.name for p in proofs}


def test_cir_rejects_common_parser_and_lowering_hex_error(monkeypatch):
    from pymybot import expr

    parse = expr.parse_number
    token = "0x1.000000000000080000001p0"
    # The AST and the CIR agree on the wrong value. The trailing nonzero
    # bit should make this round up instead of going to the even neighbor.
    monkeypatch.setattr(expr, "parse_number", lambda text: 1.0 if text == token else parse(text))
    with pytest.raises(VerificationError, match="cir.hex_literals: sat; counterexample"):
        verify_program(compile_script(f"@Action\na.p; $({token});\n@"))


@pytest.mark.parametrize("payload", [False, 1])
def test_cir_boolean_mutations(monkeypatch, payload):
    from pymybot.compiler import cir
    from pymybot.compiler.expr_ir import Values

    monkeypatch.setattr(cir, "lower_values", lambda body, compat: Values((("BOOL", payload),)))
    expected = "invalid BOOL payload" if type(payload) is int else "expression_graphs: sat; counterexample"
    with pytest.raises(VerificationError, match=expected):
        verify_program(compile_script("@if(true)\na.p; 1;\n@"))


def test_postopt_false_boolean_result_mutation():
    pytest.importorskip("llvmlite.binding")
    from formal.verify_llvm import verify_llvm

    program, module, llvm = _llvm_candidate("@if(!false)\na.p; 1;\n@")
    body = str(module.get_function("mt_ssa_0"))
    damaged = body.replace("store double 1.000000e+00,", "store double 0.000000e+00,")
    assert body != damaged
    candidate = llvm.parse_assembly(str(module).replace(body, damaged))
    candidate.verify()
    with pytest.raises(VerificationError, match="llvm.ssa_refinement: sat; counterexample"):
        verify_llvm(program, candidate)


@pytest.mark.parametrize("level", range(4))
def test_postopt_real_module(level):
    pytest.importorskip("llvmlite.binding")
    from formal.verify_llvm import verify_llvm

    p, m, _ = _llvm_candidate(
        """@Reflex(step)
@if(n>0)
a.p;
$(3/n);
@
@
@Parallel
@while(n>0)
a.c b.q;
$s[n-1]=v $(n%3);
@
@Action
step.n;
3;
@
@
""",
        level,
    )
    results = verify_llvm(p, m)
    assert {v.name for v in results} == {
        "llvm.budget_cycles",
        "llvm.fp_guards",
        "llvm.effect_order",
        "llvm.unwind_balance",
        "llvm.ssa_refinement",
    }
    assert all(v.status == "unsat" for v in results)


@pytest.mark.parametrize("action_yield", [False, True])
def test_parallel_path_depth_jit_module(action_yield):
    pytest.importorskip("llvmlite.binding")
    from formal.verify_llvm import verify_llvm
    from pymybot.compiler.llvm_ir import build_module

    program = compile_script("@Reflex(r)\na.p; $(n);\n@\n@Parallel\n@Action\nr.n; 1;\n@\n@Action\nr.n; 2;\n@\n@\n")
    module = build_module(program, path_depth=True, action_yield=action_yield)
    assert all(v.status == "unsat" for v in verify_llvm(program, module))


@pytest.mark.parametrize("opt", [0, 2])
def test_parallel_timer_resume_targets(opt):
    pytest.importorskip("llvmlite.binding")
    from formal.verify_llvm import verify_llvm
    from pymybot.compiler.llvm_ir import build_module

    program = compile_script("@Parallel\n@Action\nt.delay a.p; 10 2;\n@\n@Action\nb.p; 3; 4;\n@\n@\n")
    module = build_module(program, timer_wait=True, opt=opt)
    assert all(v.status == "unsat" for v in verify_llvm(program, module))


def test_parallel_idle_loop_resume_targets():
    pytest.importorskip("llvmlite.binding")
    from formal.verify_llvm import verify_llvm

    program, module, _ = _llvm_candidate(
        "@Parallel\n@while(x==0)\n@if(x>0)\na.p; 1;\n@\n@\n@Action\nb.p b.c; 7 $x=v;\n@\n@\n"
    )
    assert all(v.status == "unsat" for v in verify_llvm(program, module))


def test_postopt_missing_budget_callback():
    import re

    pytest.importorskip("llvmlite.binding")
    from formal.verify_llvm import verify_llvm

    p, m, llvm = _llvm_candidate("@while(x>0)\na.p;\n1;\n@")
    corrupted, n = re.subn(
        r"(?m)^(  %mt_rt_budget_check(?:\.\d+)? =) (?:tail )?call i32 [^\n]+", r"\1 add i32 0, 0", str(m), count=1
    )
    assert n == 1
    bad = llvm.parse_assembly(corrupted)
    bad.verify()
    with pytest.raises(VerificationError, match="llvm.budget_cycles: sat; counterexample"):
        verify_llvm(p, bad)


def test_postopt_zero_guard_and_finite_guard():
    import re

    pytest.importorskip("llvmlite.binding")
    from formal.verify_llvm import verify_llvm

    p, m, llvm = _llvm_candidate("@Action\na.p;\n$(x/y);\n@")
    for pattern, sub in [
        (r"(fcmp oeq double %[^, ]+, )0\.000000e\+00", r"\g<1>1.000000e+00"),
        (r"fcmp ugt double (%[^, ]+), 0x7FEFFFFFFFFFFFFF", r"fcmp oeq double \1, 0x7FEFFFFFFFFFFFFF"),
    ]:
        corrupted, n = re.subn(pattern, sub, str(m))
        assert n
        bad = llvm.parse_assembly(corrupted)
        bad.verify()
        with pytest.raises(VerificationError, match="llvm.fp_guards: sat; counterexample"):
            verify_llvm(p, bad)


def test_postopt_dispatch_moved_before_freeze():
    import re

    pytest.importorskip("llvmlite.binding")
    from formal.verify_llvm import verify_llvm

    p, m, llvm = _llvm_candidate("@Action\na.capture b.p;\n$x=v 2;\n@")
    text = str(m)
    # Move the first valid dispatch callback into the row before capture
    # freezing. The later status still has a well-formed SSA definition.
    dispatch = re.search(r"(?m)^  (%mt_rt_dispatch_device) = call i32 (%[\w.]+)(\([^\n]+)$", text)
    assert dispatch
    name, slot, args = dispatch.groups()
    original = re.search(r"(?m)^  " + re.escape(slot) + r" = load ptr, ptr (%[\w.]+), align \d+$", text)
    gep = re.search(r"(?m)^  " + re.escape(original[1]) + r" = (getelementptr [^\n]+)$", text)
    assert gep
    moved = (
        f"  %early_ptr = {gep[1]}\n  %early_slot = load ptr, ptr %early_ptr\n  %early = call i32 %early_slot{args}\n"
    )
    bad = text[: dispatch.start()] + f"  {name} = add i32 0, 0" + text[dispatch.end() :]
    insertion = bad.index("  %mt_rt_capture_freeze =")
    module = llvm.parse_assembly(bad[:insertion] + moved + bad[insertion:])
    module.verify()
    with pytest.raises(VerificationError, match="llvm.effect_order: sat; counterexample"):
        verify_llvm(p, module)


def test_postopt_ssa_wrong_operator():
    import re

    pytest.importorskip("llvmlite.binding")
    from formal.verify_llvm import verify_llvm

    p, m, llvm = _llvm_candidate("@Action\ndev.p;\n$(x-y);\n@")
    changed, n = re.subn(r"fsub double ([^\n]+), !mt.reg", r"fadd double \1, !mt.reg", str(m))
    assert n == 1
    bad = llvm.parse_assembly(changed)
    bad.verify()
    with pytest.raises(VerificationError, match="llvm.ssa_refinement: sat; counterexample"):
        verify_llvm(p, bad)


def test_postopt_missing_unwind():
    import re

    pytest.importorskip("llvmlite.binding")
    from formal.verify_llvm import verify_llvm

    p, m, llvm = _llvm_candidate("@Action\na.p;\n1;\n@")
    text, n = re.subn(r"(?m)^(  %mt_rt_unwind =) call i32 [^\n]+", r"\1 add i32 0, 0", str(m), count=1)
    assert n == 1
    bad = llvm.parse_assembly(text)
    bad.verify()
    from formal.verify_llvm import Graph, _unwind_checks

    with pytest.raises(VerificationError, match="llvm.unwind_balance: sat; counterexample"):
        _unwind_checks(Graph(bad))
    with pytest.raises(VerificationError, match="sat; counterexample"):
        verify_llvm(p, bad)


def test_postopt_recursive_callback_same_frame():
    import re

    pytest.importorskip("llvmlite.binding")
    from formal.verify_llvm import verify_llvm

    p, m, llvm = _llvm_candidate("@Reflex(f)\na.p;\n1;\n@\n@Action\nf.n;\n1;\n@")
    # Keep the correct function target but replace the child pointer with the
    # current frame. Such a call cannot consume the finite active-child rank.
    text, n = re.subn(
        r"(call (?:fastcc )?i32 @mt_step_\d+\(ptr (?:nonnull )?%\.1, ptr nonnull )%[\w.]+(\))",
        r"\g<1>%.2\2",
        str(m),
        count=1,
    )
    assert n
    bad = llvm.parse_assembly(text)
    bad.verify()
    with pytest.raises(VerificationError, match="llvm.budget_cycles: sat; counterexample"):
        verify_llvm(p, bad)


def test_postopt_premature_row_completion():
    import re

    pytest.importorskip("llvmlite.binding")
    from formal.verify_llvm import verify_llvm

    program, module, llvm = _llvm_candidate("@Action\na.p;\n1;\n@")
    ir, count = re.subn(
        r"(%mt_rt_param_begin_row = call[^\n]*\n[^\n]*\n  br i1 [^\n]*label %unwind, label )%[\w.]+",
        r"\1%early_done\n\nearly_done:\n  ret i32 0",
        str(module),
        count=1,
    )
    assert count == 1
    damaged = llvm.parse_assembly(ir)
    damaged.verify()
    with pytest.raises(VerificationError, match="llvm.effect_order: sat; counterexample"):
        verify_llvm(program, damaged)


@pytest.mark.parametrize("body", ["x/-(1+y%3)", "x/(-y/2)"])
def test_postopt_derived_divisor(body):
    pytest.importorskip("llvmlite.binding")
    from formal.verify_llvm import verify_llvm

    program, module, _ = _llvm_candidate("@Action\na.p;\n$(" + body + ");\n@")
    assert all(proof.status == "unsat" for proof in verify_llvm(program, module))


def test_postopt_scheduler_sizes_and_unused_reflex():
    pytest.importorskip("llvmlite.binding")
    from formal.verify_llvm import verify_llvm

    for script in [
        "",
        "@Reflex(unused)\n@Action\na.p;\n$(x/2);\n@\n@",
        "\n".join("@Parallel\n" + "@Action\na.p;\n1;\n@\n" * count + "@" for count in (1, 2, 3)),
    ]:
        p, m, _ = _llvm_candidate(script)
        results = verify_llvm(p, m)
        assert all(r.status == "unsat" for r in results)
        if "unused" in script:
            assert any("dyadic_scale" in r.name for r in results)


def test_postopt_callee_function_id():
    import re

    pytest.importorskip("llvmlite.binding")
    from formal.verify_llvm import verify_llvm

    p, m, llvm = _llvm_candidate("@Reflex(r)\na.p;\n1;\n@\n@Action\nr.a;\n2;\n@")
    ir, count = re.subn(r"(call (?:fastcc )?i32 @mt_step_)1(\(ptr [^\n]+)", r"\g<1>0\2", str(m), count=1)
    assert count == 1
    damaged = llvm.parse_assembly(ir)
    damaged.verify()
    with pytest.raises(VerificationError, match="llvm.budget_cycles: sat; counterexample"):
        verify_llvm(p, damaged)


def test_first_device_dispatch_and_dynamic_headers():
    for header, columns in [
        ("a.p b.q a.r", [0, 1]),
        ("a.$(key) b.q a.r", [0, 1]),
        ("a.p $(device).q a.r", [0, 1, 2]),
    ]:
        p = compile_script(f"@Action\n{header};\n1 2 3;\n@")
        assert [i.args[0] for i in p.functions[0].code if i.op == "DISPATCH_DEVICE"] == columns
        verify_program(p)

    def duplicate(code):
        end = next(i for i, ins in enumerate(code) if ins.op == "ROW_YIELD")
        code[end:end] = [
            Instruction("BUDGET_CHECK", (3,)),
            Instruction("DISPATCH_DEVICE", (2,)),
            Instruction("CAPTURE_APPLY", (2,)),
        ]
        return code

    p = compile_script("@Action\na.p b.q a.r;\n1 2 3;\n@")
    with pytest.raises(VerificationError, match="cir.row_and_branch_refinement: sat; counterexample"):
        verify_program(patched(p, duplicate))


def test_static_capture_plan_mutation(monkeypatch):
    from pymybot.compiler.cir import Program

    p = compile_script("@Action\na.p a.q;\n1 $state.left.x=value;\n@")
    ((headers, rows, dispatches),) = p.row_plans
    assert list(dispatches.values()) == [(("state", ("left", "x"), "value"),)]
    verify_program(p)
    del p.__dict__["row_plans"]
    wrong = dict.fromkeys(dispatches, (("state", ("x", "left"), "value"),))
    monkeypatch.setattr(Program, "row_plans", ((headers, rows, wrong),))
    with pytest.raises(VerificationError, match="cir.row_and_branch_refinement: sat; counterexample"):
        verify_program(p)


@pytest.mark.parametrize(
    "mutation", ["clear_size", "capture_pc", "header_block", "row_count", "table_data", "fallback"]
)
def test_native_row_plan_mutations(mutation):
    """Keep machine IR well-formed while corrupting one runtime observation."""
    import re

    pytest.importorskip("llvmlite.binding")
    from formal.verify_llvm import Graph, verify_llvm

    p, module, llvm = _llvm_candidate("@Action\na.p a.q;\n" + "\n".join(f"{i} {i + 1};" for i in range(17)) + "\n@")
    fn = Graph(module).fns["mt_step_0"]
    ir = str(module)

    def replace_call(name, pattern, new):
        ins = next(k for k, c in fn.calls.items() if c.name == name)
        start = ir.index(f"%{ins.name} = call ", ir.index("define "))
        end = ir.index("\n", start)
        line, n = re.subn(pattern, new, ir[start:end])
        assert n == 1
        return ir[:start] + line + ir[end:]

    if mutation == "clear_size":
        ir, n = re.subn(r"(call void @llvm.memset.p0.i32\([^\n]*i8 0, i32 )32, i1 false", r"\g<1>16, i1 false", ir)
        assert n == 1
    elif mutation == "capture_pc":
        ir = replace_call("row_dispatch", r"(i32 0, i32 )\d+, ptr", r"\g<1>0, ptr")
    elif mutation == "header_block":
        ir = replace_call("static_header", r"i32 0, i32 0, ptr", "i32 1, i32 0, ptr")
    elif mutation == "row_count":
        ir = replace_call("numeric_table", r"1\.700000e\+01", "1.600000e+01")
    elif mutation == "table_data":
        ir, n = re.subn(r"(@mt_trajectory_0 = [^\n]*?\[double )0.000000e\+00", r"\g<1>1.000000e+00", ir)
        assert n == 1
    else:
        ins = next(i for i, c in fn.calls.items() if c.name == "numeric_table")
        ir, n = re.subn(r"(icmp )eq( i32 %" + re.escape(ins.name) + r", 0\b)", r"\1ne\2", ir)
        assert n == 1
    candidate = llvm.parse_assembly(ir)
    candidate.verify()
    with pytest.raises(VerificationError, match="llvm.effect_order: sat; counterexample"):
        verify_llvm(p, candidate)


def test_prebound_header_marker_mutation():
    import re

    pytest.importorskip("llvmlite.binding")
    from formal.verify_llvm import Graph, _frame_field, _ops, _const, verify_llvm

    p, m, llvm = _llvm_candidate("@Reflex(r)\na.p;\n1;\n@\n@Action\nr.x;\n2;\n@")
    f = Graph(m).fns["mt_step_1"]
    compare = next(
        inst
        for inst in f.defs
        if inst.opcode == "icmp"
        and (load := f.defs.get(_ops(inst)[0])) is not None
        and load.opcode == "load"
        and _frame_field(f, _ops(load)[0], 11)
    )
    old = _const(_ops(compare)[1])
    body = str(m.get_function("mt_step_1"))
    changed, n = re.subn(
        r"(%" + re.escape(compare.name) + r" = icmp [^\n]*, )" + str(old) + r"\b", r"\g<1>" + str(old + 1), body
    )
    assert n == 1
    candidate = llvm.parse_assembly(str(m).replace(body, changed))
    candidate.verify()
    with pytest.raises(VerificationError, match="llvm.effect_order: sat; counterexample"):
        verify_llvm(p, candidate)


def test_json_size_model_rejects_implementation_undercount(monkeypatch):
    from formal.theorems import json_accounting
    from pymybot import receipt_size

    real = receipt_size.compact_json_size
    monkeypatch.setattr(
        receipt_size, "compact_json_size", lambda value: real(value) - (1 if value == {"é": "中"} else 0)
    )
    with pytest.raises(VerificationError, match="resource.compact_json_size: sat; counterexample"):
        next(json_accounting())


def _gain_source(mutation=None):
    import json

    spec = {
        "algebra": "complex", "root": "a",
        "nodes": [{"id": "a", "signature": [1, 0], "self_weight": 0.5},
                  {"id": "b", "signature": [-1, 0], "self_weight": 0.5}],
        "edges": [{"from": "a", "to": "b", "gain": [-1, 0], "weight": 1},
                  {"from": "b", "to": "a", "gain": [-1, 0], "weight": 1}],
    }
    if mutation == "holonomy":
        spec["edges"][0]["gain"] = [1, 0]
    elif mutation == "swap":
        for node in spec["nodes"]:
            node["self_weight"] = 0
    elif mutation == "deadline":
        spec["deadline"] = {"slots": 5, "slot_ms": 2, "max_latency": 4, "max_burst_drop": 2}
    return ("@GainGraph(g)\n" + json.dumps(spec) + "\n@\n@Struct(v)\n[[1,0],[-1,0]]\n@\n"
            "@Action\ng.obs g.out; $(v) $x=re;\n@")


@pytest.mark.parametrize("mutation", ["holonomy", "swap", "deadline", "stochastic"])
def test_graph_contract_mutations(mutation):
    program = compile_script(_gain_source(mutation))
    if mutation == "stochastic":
        program.graph_definitions.analyses["g"].P[0][1] += 0.125
    with pytest.raises(VerificationError, match=r"cir.graph_contracts: sat; counterexample"):
        verify_program(program)


def test_graph_controller_mutations():
    from formal.graph_theorems import sign_invariance, controller

    with pytest.raises(VerificationError, match=r"graph.sign_invariance_error: sat; counterexample"):
        list(sign_invariance(canonicalize=False))
    with pytest.raises(VerificationError, match=r"graph.actuator_saturation: sat; counterexample"):
        list(controller(clamp=False))


@pytest.mark.parametrize("level", range(4))
def test_graph_descriptor_optimized(level):
    pytest.importorskip("llvmlite.binding")
    from formal.verify_llvm import verify_llvm

    program, module, _ = _llvm_candidate(_gain_source(), opt=level)
    results = verify_program(program) + verify_llvm(program, module)
    assert {"cir.graph_contracts", "llvm.graph_descriptor_integrity"} <= {r.name for r in results}
    assert all(r.status == "unsat" for r in results)


@pytest.mark.parametrize("export", ["mt_program_json", "mt_edge_schema"])
def test_graph_descriptor_mutations(export):
    pytest.importorskip("llvmlite.binding")
    from formal.verify_llvm import verify_llvm

    program, module, llvm = _llvm_candidate(_gain_source())
    # Change the actual returned global's contents, preserving type and length.
    getter = str(module.get_function(export))
    global_value = next(str(v) for v in module.global_variables if f"@{v.name}," in getter)
    damaged = global_value.replace("complex", "Complex", 1)
    assert damaged != global_value
    candidate = llvm.parse_assembly(str(module).replace(global_value, damaged))
    candidate.verify()
    with pytest.raises(VerificationError, match=r"llvm.graph_descriptor_integrity: sat; counterexample"):
        verify_llvm(program, candidate)
