"""Compare observable traces and registry bindings in process, including failure prefixes."""
from __future__ import annotations

from contextlib import redirect_stdout
from io import StringIO
import random

import pytest

from pymybot.actions import ActionRunner
from pymybot.compiler.backend import prepare
from pymybot.errors import BudgetExceeded, DriverError, ScriptError
from pymybot.hardware import Budget, Registry
from pymybot.include import expand_includes
from pymybot.matrix import parse_matrices

pytest.importorskip("llvmlite.binding")


def observe(source, root, native, stop_after=None, fail_check=None, *, opt=2):
    registry = Registry()
    trace = []
    budget = Budget()
    if fail_check is not None:
        remaining = iter(range(fail_check))

        def count_check():
            if next(remaining, None) is None:
                raise BudgetExceeded("Injected checkpoint cancellation")

        budget.check = count_check

    class Driver:
        kind = "test"

        def __init__(self, name):
            self.name = name

        def play(self, params):
            trace.append((self.name, dict(params)))
            if len(trace) == stop_after:
                budget.stop_event.set()
            if params.get("fail"):
                raise DriverError("Injected driver failure")
            return {"v": float(params.get("p", len(trace))), "index": 1, "driver": self.name}

    for name in ("a", "b"):
        registry.add(Driver(name))
    artifact = prepare(source, {}, root, opt=opt) if native else None
    matrices = artifact.matrices if native else expand_includes(parse_matrices(source), root)
    runner = ActionRunner(registry, budget)
    stdout = StringIO()
    outputs, error = None, None
    with redirect_stdout(stdout):
        try:
            runner.declare_scalars(matrices)
            outputs = artifact.run(runner) if native else runner.run(matrices)
        except (BudgetExceeded, DriverError, ScriptError) as exc:
            error = type(exc)
    bindings = {key: (var.kind, var.read()) for key, var in registry.items()
                if var.kind in {"alias", "vars", "struct"}}
    return trace, outputs, bindings, error, stdout.getvalue()


@pytest.mark.parametrize("seed", range(16))
def test_generated_action_traces(tmp_path, seed):
    rng = random.Random(seed)
    rows = ["1 $n=v $(n)"]
    values = ["-", "?", "0x1.8p+2", "$(n+1)", "$(n%3)", "$(n*0.3)", "$(n)", '-0.5']
    for _ in range(6):
        rows.append(f"{rng.choice(values)} - {rng.choice(values)}")
    source = "@Vars\nname value round precision;\nn 0 1 3;\n@\n@Action\na.p a.capture b.q;\n"
    source += ";\n".join(rows) + ";\n@\n"
    a, b = [observe(source, tmp_path, mode) for mode in (False, True)]
    assert a == b and a[3] is None


@pytest.mark.parametrize(("tail", "stop_after", "error"), [
    ("", None, None), ("", 4, BudgetExceeded),
    ("@Action\na.fail;\n1;\n@\n", None, DriverError),
    ("@Action\na.p b.q;\n9 $(1/0);\n@\n", None, ScriptError),
    ("@Action\na.c;\n$cfg.values[0]=missing;\n@\n", None, ScriptError),
])
def test_control_capture_and_abort_prefix(tmp_path, tail, stop_after, error):
    (tmp_path / "branch.mt").write_text("@Action\nb.p;\n10;\n-;\n30;\n@\n")
    (tmp_path / "merged.mt").write_text("@Action\na.p;\n2;\n@\n@Merge\npath phase;\nbranch.mt -1;\n@\n")
    source = """@Struct(cfg)
{"values":[0,0],"i":0}
@
@Reflex(step)
a.p a.cap;
$(n) $cfg.values[cfg.i]=v;
@if(n>0)
step.n;
$(n-1);
@
@
@Vars
name value;
n 0;
@
@Parallel
@Action
step.n;
2;
@
@while(n<2)
a.p a.c;
$(n+1) $n=v;
@
@
@Action
a.p a.idx a.c b.p;
5 $cfg.i=index $cfg.values[cfg.i]=v $(cfg.i);
@
""" + tail
    source = "@Include\npath;\nmerged.mt;\n@\n" + source
    # Merge in its own main file so expansion preserves the compound program layout.
    merged = (tmp_path / "merged.mt").read_text()
    from pymybot.compiler.canonical import freeze_matrices
    (tmp_path / "merged.mt").write_text(freeze_matrices(expand_includes(parse_matrices(merged), tmp_path)))
    a, b = [observe(source, tmp_path, mode, stop_after) for mode in (False, True)]
    assert a == b and a[3] is error


def test_content_cache_keys_and_fragment_refresh(tmp_path, monkeypatch):
    from pymybot.compiler import backend
    from pymybot.compiler.cache import CompilationCache
    from pymybot.matrix import Matrix
    cache = CompilationCache()
    source = "@Action\na.p;\n2;\n@\n"
    schema = {"Probe": Matrix("Probe", [["name"], ["a"]])}
    first = prepare(source, schema, cache=cache)
    assert prepare("# note\n" + source, schema, cache=cache) is first
    with monkeypatch.context() as patch:
        patch.setattr(backend, "parse_matrices", lambda *_: pytest.fail("warm hit parsed the script"))
        assert prepare(source, schema, cache=cache) is first
    assert prepare(source, {}, cache=cache) is not first
    (tmp_path / "fragment.mt").write_text(source)
    include = "@Include\npath;\nfragment.mt;\n@\n"
    assert prepare(include, schema, tmp_path, cache=cache) is first
    (tmp_path / "fragment.mt").write_text(source.replace("2;", "3;"))
    assert prepare(include, schema, tmp_path, cache=cache) is not first


@pytest.mark.parametrize("opt", [0, 1, 2, 3])
def test_cancellation_at_each_checkpoint_preserves_exact_prefix(tmp_path, opt):
    source = """@Struct(cfg)
{"i":0,"values":[0,0]}
@
@Reflex(move)
@Vars
name value; side 1;
@
@if(n>0)
@Action
a.p a.c; $(n+side) $cfg.values[cfg.i]=v;
@
move.n; $(n-1);
@
@
@Parallel
@Action
move.n; 2;
@
@Action
b.p; 8;
@
@Action
a.p b.q a.q; $(1+2*3) 2 3; 4 5 6; 7 8 9;
@
@
""" + "@Action\na.p b.p a.q;\n" + "1 2 3;\n" * 16 + "@\n"
    for allowed in range(512):
        expected = observe(source, tmp_path, False, fail_check=allowed)
        actual = observe(source, tmp_path, True, fail_check=allowed, opt=opt)
        assert actual == expected, f"after {allowed} successful checkpoints"
        if expected[3] is None:
            break
        assert expected[3] is BudgetExceeded
    else:
        pytest.fail("Script did not finish within 512 checkpoints")
