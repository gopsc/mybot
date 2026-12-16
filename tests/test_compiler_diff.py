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


def observe(source, root, native, stop_after=None, fail_check=None, *, opt=2, parallel_yield="row"):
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
    artifact = prepare(source, {}, root, opt=opt, parallel_yield=parallel_yield) if native else None
    matrices = artifact.matrices if native else expand_includes(parse_matrices(source), root)
    runner = ActionRunner(registry, budget, parallel_yield=parallel_yield)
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


@pytest.mark.parametrize("opt", [0, 2])
@pytest.mark.parametrize("reverse", [False, True])
def test_parallel_idle_iteration_allows_sibling_commit(tmp_path, opt, reverse):
    wait = "@while(x==0)\n@if(x>0)\na.p; 1;\n@\n@\n"
    write = "@Action\nb.p b.c; 7 $x=v;\n@\n"
    source = ("@Vars\nname value; x 0;\n@\n@Parallel\n"
              + (write + wait if reverse else wait + write) + "@\n@Action\na.p; $(x);\n@\n")
    expected, actual = [observe(source, tmp_path, mode, fail_check=120, opt=opt) for mode in (False, True)]
    assert expected == actual
    assert expected[3] is None
    assert expected[0] == [("b", {"p": 7}), ("a", {"p": 7})]
    assert len(expected[1]) == 2


@pytest.mark.parametrize("inside", [False, True])
def test_parallel_error_excludes_suspended_reflex(tmp_path, inside):
    from pymybot import hardware

    source = ("@Reflex(good)\na.p; 1; 2;\n@\n@Reflex(bad)\na.p; $(missing);\n@\n"
              "@Parallel\n@Action\ngood.n; 1;\n@\n@Action\n"
              + ("bad.n; 1;" if inside else "a.p; $(missing);") + "\n@\n@\n")
    artifact = prepare(source, {}, tmp_path)
    registry = Registry()
    calls = []

    class Probe:
        name, kind = "a", "test"

        def play(self, params):
            calls.append(params["p"])
            return {"result": "OK"}

    registry.add(Probe())
    initial = getattr(hardware._local, "reflex", 0)
    messages = []
    for native in (False, True):
        runner = ActionRunner(registry, Budget())
        with pytest.raises(ScriptError, match="missing") as exc:
            if native:
                artifact.run(runner)
            else:
                runner.run(artifact.matrices)
        messages.append(str(exc.value))
        assert getattr(hardware._local, "reflex", 0) == initial
        assert registry.get("n") is None
    assert calls == [1, 1]
    assert messages[0] == messages[1]
    assert "reflex 'good'" not in messages[1]
    assert ("reflex 'bad'" in messages[1]) == inside


@pytest.mark.parametrize("native", [False, True])
def test_parallel_releases_finished_fork_before_long_sibling_returns(tmp_path, native):
    import gc
    import weakref

    registry = Registry()
    fork = registry.fork
    views = []
    released = []

    def track_fork():
        view = fork()
        views.append(weakref.ref(view))
        return view

    class Probe:
        name, kind = "dev", "test"

        def play(self, params):
            if params["p"] == 5:
                gc.collect()
                released.append([view() is None for view in views])
            return {"v": params["p"]}

    registry.fork = track_fork
    registry.add(Probe())
    source = ("@Reflex(step)\ndev.p; $(n);\n@\n@Parallel\n@Action\nstep.n step.c; 1 $x=v;\n@\n"
              "@Action\ndev.p; 2; 3; 4; 5;\n@\n@\n@Action\ndev.p; $(x);\n@\n")
    runner = ActionRunner(registry, Budget())
    results = prepare(source, {}, tmp_path).run(runner) if native else runner.run(parse_matrices(source))
    assert [item["v"] for item in results] == [1, 2, 3, 4, 5, 1]
    assert released == [[True, False]]


@pytest.mark.parametrize("native", [False, True])
def test_parallel_path_depth_nested_limits_and_unwind(tmp_path, native, monkeypatch):
    from pymybot import actions, hardware
    from pymybot.compiler import runtime_abi

    for module in (actions, runtime_abi):
        monkeypatch.setattr(module, "MAX_LIVE_BRANCHES", 4)
        monkeypatch.setattr(module, "MAX_LIVE_BLOCKS", 6)
    runner = ActionRunner(Registry(), Budget(), parallel_depth="path")
    initial = getattr(hardware._local, "reflex", 0)
    calls = []

    class Probe:
        name, kind = "a", "test"

        def play(self, params):
            calls.append(params["p"])
            return {"v": params["p"]}

    runner.registry.add(Probe())
    branch = "@Action\nr.n; 1;\n@\n"
    definition = "@Reflex(r)\na.p; $(n);\n@\n"

    def execute(body):
        source = definition + "@Parallel\n" + body + "@\n"
        if native:
            return prepare(source, {}, tmp_path, parallel_depth="path").run(runner)
        return runner.run(parse_matrices(source))

    with pytest.raises(ScriptError, match="parallel branch limit"):
        execute("@Parallel\n" + branch * 3 + "@\n" + branch)
    assert not calls
    with pytest.raises(ScriptError, match="live block limit"):
        execute(branch * 3)
    assert calls == [1, 1]
    assert getattr(hardware._local, "reflex", 0) == initial
    assert runner.live_branches == runner.live_blocks == 0
    assert len(execute(branch * 2)) == 2


def test_parallel_depth_cache_and_runner_must_match(tmp_path):
    source = "@Parallel\n@Action\na.p; 1;\n@\n@\n"
    legacy = prepare(source, {}, tmp_path)
    isolated = prepare(source, {}, tmp_path, parallel_depth="path")
    assert isolated is not legacy
    assert prepare(source, {}, tmp_path, parallel_depth="shared") is legacy
    with pytest.raises(ScriptError, match="parallel_depth"):
        isolated.run(ActionRunner(Registry(), Budget()))


@pytest.mark.parametrize("header,rows,expected", [
    ("r.n", "1; 2;", [1, 3, 2, 4, 5, 6]),
    ("r.n b.p", "1 10; 2 20;", [1, 3, 10, 4, 2, 5, 20, 6]),
    ("b.p r.n", "10 1; 20 2;", [10, 1, 3, 4, 20, 2, 5, 6]),
    ("r.n", "0; 2;", [3, 2, 4, 5, 6]),
    ("r.n empty.n", "1 0; 2 0;", [1, 3, 2, 4, 5, 6]),
])
@pytest.mark.parametrize("custom", [False, True])
def test_parallel_action_yield_traces(tmp_path, header, rows, expected, custom):
    source = ("@Reflex(r)\n@if(n>0)\na.p; $(n);\n@\n@\n"
              "@Reflex(empty)\n@if(n>0)\na.p; 9;\n@\n@\n"
              f"@Parallel\n@Action\n{header}; {rows}\n@\n@Action\nb.p; 3; 4; 5; 6;\n@\n@\n")
    results = [observe(source, tmp_path, mode, parallel_yield="action", fail_check=300 if custom else None)
               for mode in (False, True)]
    assert results[0] == results[1] and results[0][3] is None
    assert [params["p"] for _, params in results[0][0]] == expected


@pytest.mark.parametrize("opt", [0, 2])
def test_parallel_action_yield_capture_echo_and_cancel(tmp_path, opt):
    source = ("@Vars\nname value; x 0;\n@\n@Reflex(step)\na.p; $(n); $(n+1);\n@\n"
              "@Parallel\n@while(x<4)\nstep.n step.c step.out; $(x+1) $x=v ?;\n@\n"
              "@Action\nb.p; 10; 11; 12; 13; 14;\n@\n@\n@Action\na.p; $(x);\n@\n")
    for allowed in range(320):
        left, right = [observe(source, tmp_path, mode, fail_check=allowed, opt=opt, parallel_yield="action")
                       for mode in (False, True)]
        assert left == right, allowed
        if left[3] is None:
            break
        assert left[3] is BudgetExceeded
    else:
        pytest.fail("Reflex loop did not finish")
    assert [params["p"] for _, params in left[0]] == [1, 10, 2, 11, 3, 12, 4, 13, 14, 4]
    assert len(left[1]) == 10 and len(left[4].splitlines()) == 2


def test_parallel_conditional_loop_preserves_row_order(tmp_path):
    source = ("@Vars\nname value; x 0;\n@\n@Parallel\n@while(x<2)\n@if(x<2)\n"
              "a.p a.c; $(x+1) $x=v;\n@\n@\n@Action\nb.p; 3; 4;\n@\n@\n")
    expected, actual = [observe(source, tmp_path, mode, fail_check=160) for mode in (False, True)]
    assert expected == actual and actual[3] is None
    assert [params["p"] for _, params in actual[0]] == [1, 3, 2, 4]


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


def test_replay_matches_native_and_cache_tracks_target(tmp_path):
    part = tmp_path / "part.mt"
    part.write_text("@Action\na.p a.capture;\n2 $x=v;\n@\n@if(x==0)\na.p; 9;\n@\n", encoding="utf-8")
    source = ("@Vars\nname value; x 0;\n@\n@Action\n@Replay\npath;\npart.mt;\n@\n"
              "a.p; $(x);\n@\n")
    expected, actual = [observe(source, tmp_path, mode) for mode in (False, True)]
    assert expected == actual and expected[3] is None
    assert expected[0] == [("a", {"p": 2.0}), ("a", {"p": 2.0})]
    from pymybot.compiler.cache import CompilationCache
    cache = CompilationCache()
    script = "@Replay\npath;\npart.mt;\n@\n"
    first = prepare(script, {}, tmp_path, cache=cache)
    assert prepare(script, {}, tmp_path, cache=cache) is first
    part.write_text("@Action\na.p;\n3;\n@\n", encoding="utf-8")
    assert prepare(script, {}, tmp_path, cache=cache) is not first


def test_replay_declaration_scope_matches_native(tmp_path):
    part = tmp_path / "part.mt"
    part.write_text(
        "@Vars\nname value; x 10;\n@\n@Struct(state)\n{\"v\":0}\n@\n"
        "@Action\na.p a.c1 a.c2;\n$(x+1) $x=v $state.v=v;\n@\n"
        "@Action\na.p;\n$(x+state.v);\n@\n", encoding="utf-8")
    source = ("@Vars\nname value; x 5;\n@\n@Struct(state)\n{\"v\":1}\n@\n"
              "@Replay\npath;\npart.mt;\n@\n"
              "@Action\na.p; $(x+state.v);\n@\n")
    expected, actual = [observe(source, tmp_path, mode) for mode in (False, True)]
    assert expected == actual and expected[3] is None
    assert expected[0] == [("a", {"p": 11.0}), ("a", {"p": 22.0}), ("a", {"p": 6.0})]
    assert expected[2]["x"][0] == "vars" and float(expected[2]["x"][1]) == 5.0
    assert expected[2]["state"] == ("struct", {"v": 1})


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
