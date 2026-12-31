import copy
import json
from pathlib import Path
import threading
import time

import pytest

from conftest import legacy_module_root
from pymybot.errors import BudgetExceeded, ControllerError, DriverError, ScriptError
from pymybot.robot import Robot

ROOT = Path(__file__).resolve().parents[1]
ASSETS = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "assets"


@pytest.fixture
def modules(tmp_path):
    (tmp_path / "Probe.lua").write_text('''
local count = 0
function build(d)
    if d.fail == "yes" then return {result="ERR", message="requested build failure"} end
    return {result="OK"}
end
function call(d)
    count = count + 1
    return {result="OK", count=count, value=d.value or 0, word="hello"}
end
function read(d) return {result="OK", count=count} end
function destroy(d) return {result="OK"} end
''')
    return [tmp_path, legacy_module_root(tmp_path)]


def probe_sql(extra=""):
    return "CREATE TABLE Probe(name String, fail String); INSERT INTO Probe(name,fail) VALUES('dev','no');" + extra


@pytest.mark.parametrize("declared,expected", [(None, "H"), ("H2", "H2")])
def test_lua_structure_mode_is_not_replaced_by_entrypoint(modules, declared, expected):
    (modules[0] / "ModeProbe.lua").write_text('''
function build(d)
    local value = d.mode or "H"
    if value ~= d.expected then return {result="ERR", message="structure mode was replaced"} end
    return {result="OK"}
end
function call(d) return {result="OK", mode=d.mode or "H"} end
function destroy(d) return {result="OK"} end
''', encoding="utf-8")
    column = ", mode String" if declared is not None else ""
    insert = ", mode" if declared is not None else ""
    value = f", '{declared}'" if declared is not None else ""
    sql = (f"CREATE TABLE ModeProbe(name String, expected String{column});"
           f"INSERT INTO ModeProbe(name, expected{insert}) VALUES('dev', '{expected}'{value});")
    with Robot(sql, module_paths=modules) as robot:
        assert robot.registry["dev"].read() == {"result": "OK", "mode": expected}


@pytest.mark.parametrize("backend", ["interpreter", "llvm"])
def test_parallel_depth_failure_then_reuse_same_robot(modules, backend):
    if backend == "llvm":
        from pymybot.compiler.backend import llvm_available
        if not llvm_available():
            pytest.skip("LLVM unavailable")
    from pymybot import hardware

    initial = getattr(hardware._local, "reflex", 0)
    definition = "@Reflex(step)\ndev.value; $(n);\n@\n"
    branch = "@Action\nstep.n; 1;\n@\n"
    with Robot(probe_sql(), module_paths=modules) as robot:
        with pytest.raises(ScriptError, match="nesting exceeds"):
            robot.run(definition + "@Parallel\n" + branch * 17 + "@\n", backend=backend)
        assert getattr(hardware._local, "reflex", 0) == initial
        assert robot.registry.get("n") is None
        assert robot.registry["dev"].budget is None
        outputs = robot.run(definition + "@Parallel\n" + branch * 2 + "@\n", backend=backend)
        assert [item["count"] for item in outputs] == [17, 18]


@pytest.mark.parametrize("parallel_depth", ["shared", "path"])
@pytest.mark.parametrize("backend", ["interpreter", "llvm"])
def test_parallel_cancel_during_blocking_driver_then_reuse(modules, backend, monkeypatch, parallel_depth):
    from concurrent.futures import ThreadPoolExecutor
    from pymybot import hardware

    if backend == "llvm":
        from pymybot.compiler.backend import llvm_available
        if not llvm_available():
            pytest.skip("LLVM unavailable")
    entered, release, cancel = threading.Event(), threading.Event(), threading.Event()
    source = ("@Reflex(step)\ndev.value dev.c; $(n) $local=value; 2 -;\n@\n"
              "@Parallel\n@Action\nstep.n; 1;\n@\n@Action\ndev.value; 3; 4;\n@\n@\n")
    with Robot(probe_sql(), module_paths=modules) as robot, ThreadPoolExecutor(max_workers=1) as worker:
        driver = robot.registry["dev"]
        original = driver.play
        calls = []

        def controlled(params):
            calls.append(params["value"])
            if params["value"] == 3:
                entered.set()
                assert release.wait(10)
            return original(params)

        def run_and_recover():
            initial = getattr(hardware._local, "reflex", 0)
            with pytest.raises(BudgetExceeded):
                robot.run(source, backend=backend, cancel=cancel, timeout=10, parallel_depth=parallel_depth)
            assert getattr(hardware._local, "reflex", 0) == initial
            assert driver.budget is None
            assert robot.registry.get("local") is robot.registry.get("n") is None
            return robot.run("@Action\ndev.value; 5;\n@\n", backend=backend)

        monkeypatch.setattr(driver, "play", controlled)
        future = worker.submit(run_and_recover)
        try:
            assert entered.wait(10)
            cancel.set()
            assert calls == [1, 3] and not future.done()
        finally:
            release.set()
        assert future.result(timeout=15)[0]["value"] == 5
        assert calls == [1, 3, 5]


@pytest.mark.parametrize("backend", ["interpreter", "llvm"])
def test_parallel_path_depth_is_opt_in_and_bounded(modules, backend):
    if backend == "llvm":
        from pymybot.compiler.backend import llvm_available
        if not llvm_available():
            pytest.skip("LLVM unavailable")
    definition = "@Reflex(step)\ndev.value; $(n);\n@\n"
    branch = "@Action\nstep.n; 1;\n@\n"
    wide = definition + "@Parallel\n" + branch * 32 + "@\n"
    with Robot(probe_sql(), module_paths=modules) as robot:
        def run(source):
            return robot.run(source, backend=backend, parallel_depth="path")

        assert len(run(wide)) == 32
        with pytest.raises(ScriptError, match="nesting exceeds"):
            robot.run(wide, backend=backend)
        assert len(run(wide)) == 32
        with pytest.raises(ScriptError, match="nesting exceeds"):
            run("@Reflex(loop)\nloop.n; 1;\n@\n@Parallel\n@Action\nloop.n; 1;\n@\n@\n")
        prior = robot.registry["dev"].read()["count"]
        with pytest.raises(ScriptError, match="parallel branch limit"):
            run(definition + "@Parallel\n" + branch * 65 + "@\n")
        assert robot.registry["dev"].read()["count"] == prior
        assert len(run(wide + wide[len(definition):])) == 64
        with pytest.raises(ScriptError, match="parallel_depth"):
            robot.run(wide, backend=backend, parallel_depth="invalid")


@pytest.mark.parametrize("backend", ["interpreter", "llvm"])
def test_parallel_reflex_action_yield(modules, backend):
    if backend == "llvm":
        from pymybot.compiler.backend import llvm_available
        if not llvm_available():
            pytest.skip("LLVM unavailable")
    definitions = ("@Reflex(step)\ndev.value; $(n);\n@\n"
                   "@Reflex(wrapper)\nstep.n; $(n);\n@\n")
    source = (definitions + "@Parallel\n@Action\nwrapper.n wrapper.c; 1 $x=value; 2 $x=value;\n@\n"
              "@Action\ndev.value; 3; 4; 5; 6;\n@\n@\n@Action\ndev.value; $(x);\n@\n")
    with Robot(probe_sql(), module_paths=modules) as robot:
        def values(**kwargs):
            return [r["value"] for r in robot.run(source, backend=backend, **kwargs)]

        assert values() == [1, 3, 4, 5, 2, 6, 2]
        assert values(parallel_yield="action") == [1, 3, 2, 4, 5, 6, 2]
        assert values(parallel_yield="action", parallel_depth="path") == [1, 3, 2, 4, 5, 6, 2]
        assert values(parallel_yield="row") == values()
        with pytest.raises(ScriptError, match="parallel_yield"):
            values(parallel_yield="invalid")


@pytest.mark.parametrize("backend", ["interpreter", "llvm"])
def test_parallel_timer_waits_overlap_and_resume_once(modules, backend, monkeypatch):
    if backend == "llvm":
        from pymybot.compiler.backend import llvm_available
        if not llvm_available():
            pytest.skip("LLVM unavailable")
    from pymybot import actions
    sql = probe_sql("CREATE TABLE Timer(name String); INSERT INTO Timer(name) VALUES('spk');")
    source = ("@Reflex(pause)\n@Action\nspk.delay spk.c; $(ms) $got=slept;\n@\n@Action\ndev.value; $(got);\n@\n@\n"
              "@Parallel\n@Action\npause.ms; 90;\n@\n@Parallel\n@Action\nspk.delay dev.value; 30 2;\n@\n"
              "@Action\ndev.value; 1; 3;\n@\n@\n@\n")
    now, waits = [0.0], []

    def advance(seconds):
        assert len(waits) < 5
        waits.append(seconds)
        now[0] += seconds

    with Robot(sql, module_paths=modules) as robot:
        monkeypatch.setattr(actions, "monotonic", lambda: now[0])
        monkeypatch.setattr(robot.stop_event, "wait", advance)
        out = robot.run(source, backend=backend, parallel_wait="timer", parallel_depth="path",
                        parallel_yield="action", timeout=None)
        assert [item.get("slept", item.get("value")) for item in out] == [1, 3, 30, 2, 90, 90]
        assert waits == pytest.approx([0.03, 0.06])
        assert robot.registry["dev"].read()["count"] == 4


@pytest.mark.parametrize("backend", ["interpreter", "llvm"])
def test_parallel_timer_cancel_and_reuse(modules, backend, monkeypatch):
    if backend == "llvm":
        from pymybot.compiler.backend import llvm_available
        if not llvm_available():
            pytest.skip("LLVM unavailable")
    sql = probe_sql("CREATE TABLE Timer(name String); INSERT INTO Timer(name) VALUES('spk');")
    source = ("@Parallel\n@Action\nspk.delay dev.value; 30000 9;\n@\n"
              "@Action\ndev.value; 1; 2;\n@\n@\n")
    cancel = threading.Event()
    with Robot(sql, module_paths=modules) as robot:
        with monkeypatch.context() as patch:
            def stop(seconds):
                assert 0 < seconds <= 0.025
                cancel.set()
            patch.setattr(robot.stop_event, "wait", stop)
            with pytest.raises(BudgetExceeded):
                robot.run(source, backend=backend, parallel_wait="timer", cancel=cancel, timeout=5)
        assert robot.registry["dev"].read()["count"] == 2
        assert robot.registry["spk"].budget is None
        assert robot.run("@Action\nspk.delay; 0;\n@\n", backend=backend)[0]["slept"] == 0
        with pytest.raises(ScriptError, match="parallel_wait"):
            robot.run(source, backend=backend, parallel_wait="wrong")


@pytest.mark.parametrize("backend", ["interpreter", "llvm"])
def test_parallel_timer_numeric_table_and_validation(modules, backend, monkeypatch):
    if backend == "llvm":
        from pymybot.compiler.backend import llvm_available
        if not llvm_available():
            pytest.skip("LLVM unavailable")
    from pymybot import actions
    sql = probe_sql("CREATE TABLE Timer(name String); INSERT INTO Timer(name) VALUES('spk');")
    source = "@Parallel\n@Action\nspk.delay;\n" + "1.6;\n" * 20 + "@\n@Action\ndev.value; 7; 8;\n@\n@\n"
    now = [0.0]
    with Robot(sql, module_paths=modules) as robot:
        with monkeypatch.context() as patch:
            patch.setattr(actions, "monotonic", lambda: now[0])
            patch.setattr(robot.stop_event, "wait", lambda delay: now.__setitem__(0, now[0] + delay))
            out = robot.run(source, backend=backend, parallel_wait="timer", timeout=None)
        assert [r.get("value", r.get("slept")) for r in out] == [7, 8] + [2] * 20
        assert now[0] == pytest.approx(0.04)
        short = "@Parallel\n@Action\nspk.delay; 1;\n@\n@Action\ndev.value; 4;\n@\n@\n"
        assert robot.run(short, backend=backend)[0]["slept"] == 1
        with pytest.raises(DriverError, match="negative"):
            robot.run(short.replace("delay; 1;", "delay; -1;"), backend=backend, parallel_wait="timer")
        long_wait = short.replace("delay; 1;", "delay; 30000;")
        with pytest.raises(BudgetExceeded):
            robot.run(long_wait, backend=backend, timeout=0.1, parallel_wait="timer")


def test_relay_controller_chain():
    with Robot.from_file(ASSETS / "robots" / "relay-test.sql") as robot:
        result = robot.run("@Action\nrelay0.test;\n1;\n@")
        assert result[-1]["result"] == "OK"
        assert result[-1]["slept"] == 1
    assert robot.state == "Inactive"
    robot.deactivate()


def test_question_cell_echoes_call_result_immediately(modules, capsys):
    with Robot(probe_sql(), module_paths=modules) as robot:
        capsys.readouterr()
        outputs = robot.run("@Action\ndev.value;\n1;\n?;\n@")
    assert [o["value"] for o in outputs] == [1, 0]
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    echoed = json.loads(lines[0])
    assert echoed["count"] == 2 and echoed["value"] == 0


def test_plain_cells_never_echo(modules, capsys):
    with Robot(probe_sql(), module_paths=modules) as robot:
        capsys.readouterr()
        robot.run("@Action\ndev.value;\n1;\n2;\n@")
    assert capsys.readouterr().out == ""


def test_dash_inherits_question_echo(modules, capsys):
    with Robot(probe_sql(), module_paths=modules) as robot:
        capsys.readouterr()
        outputs = robot.run("@Action\ndev.value;\n?;\n-;\n@")
    assert [o["value"] for o in outputs] == [0, 0]
    lines = capsys.readouterr().out.splitlines()
    assert [json.loads(line)["count"] for line in lines] == [1, 2]


def test_question_echoes_only_the_marked_column(modules, capsys):
    sql = probe_sql("INSERT INTO Probe(name,fail) VALUES('dev2','no');")
    with Robot(sql, module_paths=modules) as robot:
        capsys.readouterr()
        outputs = robot.run("@Action\ndev.value dev2.value;\n? 5;\n@")
    assert [o["value"] for o in outputs] == [0, 5]
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["value"] == 0


def test_variable_capture_conditional_loop_and_scope(modules):
    with Robot(probe_sql(), module_paths=modules) as robot:
        result = robot.run("""@Vars
name value;
i 0;
@
@while(i<3)
@Action
dev.value dev.capture;
$(i+1) $i=count;
@
@
@if(i==3)
@Action
dev.value;
99;
@
@
""")
        assert result[-1]["value"] == 99
        assert robot.registry.get("i") is None
        assert robot.registry["dev"].read()["count"] == 4


def test_nested_declarations_are_block_scoped(modules):
    with Robot(probe_sql(), module_paths=modules) as robot:
        result = robot.run("""@Action
@Vars
name value;
n 5;
@
@Struct(s)
{"v":7}
@
dev.value;
$(n+s.v);
@
""")
        assert result[-1]["value"] == 12
        assert robot.registry.get("n") is None
        assert robot.registry.get("s") is None
        with pytest.raises(ScriptError, match="n"):
            robot.run("""@Action
@Vars
name value;
n 5;
@
dev.value;
$(n);
@
@Action
dev.value;
$(n);
@
""")
        assert robot.registry.get("n") is None


def test_nested_struct_shadows_outer_and_restores(modules):
    with Robot(probe_sql(), module_paths=modules) as robot:
        outputs = robot.run("""@Struct(s)
{"v":1}
@
@Action
@Struct(s)
{"v":7}
@
dev.value;
$(s.v);
@
@Action
dev.value;
$(s.v);
@
""")
        assert [output["value"] for output in outputs] == [7, 1]


def test_injected_alias_and_scope_on_failure(modules):
    with Robot(probe_sql(), module_paths=modules) as robot:
        result = robot.run("@Action\ndev.value;\n$(arg);\n@", vars={"arg": "hello"})
        assert result[-1]["value"] == "hello"
        assert "arg" not in robot.registry
        with pytest.raises(ControllerError):
            robot.run("@Alias\nname alias;\nx dev;\n@\n@Action\nmissing.value;\n1;\n@")
        assert "x" not in robot.registry


def test_action_device_alias_requires_an_explicit_expression(tmp_path):
    """A bare @Alias name no longer retargets a column; it must be written $(alias)."""
    (tmp_path / "Probe.lua").write_text('''
local calls = 0
function build(d) return {result="OK"} end
function call(d) calls = calls + 1; return {result="OK", calls=calls, value=d.value or 0} end
function read(d) return {result="OK", calls=calls} end
function destroy(d) return {result="OK"} end
''', encoding="utf-8")
    sql = ("CREATE TABLE Probe(name String); INSERT INTO Probe(name) VALUES('dev');"
           "CREATE TABLE Alias(name String, alias String);"
           "INSERT INTO Alias(name,alias) VALUES('out','dev');")
    with Robot(sql, module_paths=[tmp_path]) as robot:
        with pytest.raises(ScriptError, match=r"write \$\(out\)\.<parameter>"):
            robot.run("@Action\nout.value;\n1;\n@")
        assert robot.registry["dev"].read()["calls"] == 0
        assert robot.run("@Action\n$(out).value;\n2;\n@")[-1]["value"] == 2
        assert robot.registry["dev"].read()["calls"] == 1
        # The expression may produce a device name, but never a second alias hop.
        with pytest.raises(ScriptError, match="one level of indirection"):
            robot.run("@Alias\nname alias;\nhop out;\n@\n@Action\n$(hop).value;\n3;\n@")
        assert robot.registry["dev"].read()["calls"] == 1


def test_structure_vars_round_column_rounds_values(tmp_path):
    """A structure Vars row can fix the value's decimals, not just its rendering."""
    (tmp_path / "Probe.lua").write_text('''
function build(d) return {result="OK"} end
function call(d) return {result="OK", value=d.value or 0} end
function destroy(d) return {result="OK"} end
''', encoding="utf-8")
    sql = ("CREATE TABLE Probe(name String); INSERT INTO Probe(name) VALUES('dev');"
           "CREATE TABLE Vars(name String, value String, round Number);"
           "INSERT INTO Vars(name,value,round) VALUES('x','2.675',2);")
    with Robot(sql, module_paths=[tmp_path]) as robot:
        assert robot.run("@Action\ndev.value;\n$(x);\n@")[-1]["value"] == 2.68
        assert robot.run("@Action\ndev.value;\n$(x*2);\n@")[-1]["value"] == 5.36


@pytest.mark.parametrize("kind", ["lua", "python", "daemon"])
@pytest.mark.parametrize("binding", [False, True])
def test_session_scalars_cannot_redirect_devices(modules, kind, binding):
    if kind == "lua":
        sql = probe_sql()
    else:
        sql = "CREATE TABLE Probe(name String,fail String);"
        if kind == "python":
            (modules[0] / "Native.py").write_text('''
class Driver:
    def __init__(self, context): self.context = context
    def build(self, data): return {"result": "OK"}
    def call(self, data): return {"result": "OK"}
''')
            sql += "CREATE TABLE Native(name String); INSERT INTO Native(name) VALUES('dev');"
        else:
            (modules[0] / "worker.lua").write_text("function daemon_tick() end\n")
            sql += "CREATE TABLE Daemon(name String,chunk String);"
            sql += "INSERT INTO Daemon(name,chunk) VALUES('dev','worker.lua');"
    sql += "INSERT INTO Probe(name,fail) VALUES('second','no');"
    with Robot(sql, module_paths=modules) as robot:
        original = robot.registry["dev"]
        script = "@Action\ndev.value;\n1;\n@\n"
        if not binding:
            script = "@Alias\nname alias;\ndev second;\n@\n" + script
        with pytest.raises(ScriptError, match="Cannot override hardware variable"):
            robot.run(script, vars={"dev": "second"} if binding else None)
        assert robot.registry["dev"] is original
        assert robot.registry["second"].read()["count"] == 0


def test_invalid_reference_rejected_before_activation(modules):
    robot = Robot("CREATE TABLE Probe(name String, src String); INSERT INTO Probe(name,src) VALUES('dev','$absent');", module_paths=modules)
    with pytest.raises(ScriptError, match="undefined"):
        robot.active()
    assert robot.state == "Loaded"
    assert len(robot.registry) == 0


def test_hot_insert_rollback_update_delete_and_query(modules):
    with Robot(probe_sql(), module_paths=modules) as robot:
        robot.apply_sql("INSERT INTO Probe(name,fail) VALUES('second','no');")
        assert "second" in robot.registry
        assert "second" in robot.query_sql("SELECT * FROM Probe WHERE name='second';")
        with pytest.raises(ControllerError, match="build failure"):
            robot.apply_sql("INSERT INTO Probe(name,fail) VALUES('third','no'); INSERT INTO Probe(name,fail) VALUES('fourth','yes');")
        assert set(robot.registry) == {"dev", "second"}
        assert len(robot.tables["Probe"].data) == 2
        robot.apply_sql("UPDATE Probe SET name='renamed' WHERE name='second';")
        assert set(robot.registry) == {"dev", "renamed"}
        robot.apply_sql("DELETE FROM Probe WHERE name='renamed';")
        assert set(robot.registry) == {"dev"}
        assert "Probe" in robot.query_sql("SHOW TABLES;")
        robot.apply_sql("DROP TABLE Probe;")
        assert not robot.tables


@pytest.mark.parametrize("same_table", [False, True])
def test_hot_temporary_duplicate_does_not_rebuild_original(same_table):
    sql = ("CREATE TABLE Vars(name String,value Number); INSERT INTO Vars(name,value) VALUES('n',1);"
           "CREATE TABLE Alias(name String,alias String);")
    mutation = ("INSERT INTO Vars(name,value) VALUES('n',2); DELETE FROM Vars WHERE value=2;"
                if same_table else "INSERT INTO Alias(name,alias) VALUES('n','temporary'); DELETE FROM Alias;")
    with Robot(sql) as robot:
        previous = robot.registry["n"]
        tables = copy.deepcopy(robot.tables)
        robot.apply_sql(mutation)
        assert robot.registry["n"] is previous
        assert robot.tables == tables


@pytest.mark.parametrize("cancel_after", ["a", "b"])
def test_hot_cancelled_deletion_preserves_dependency_validity(cancel_after):
    sql = ("CREATE TABLE Vars(name String,value Number);"
           "INSERT INTO Vars(name,value) VALUES('a','$(b+1)');"
           "INSERT INTO Vars(name,value) VALUES('b',1);")
    with Robot(sql) as robot:
        assert robot.registry.resolve_number("a") == 2
        cancel = threading.Event()
        robot.registry[cancel_after].destroy = cancel.set
        with pytest.raises(BudgetExceeded):
            robot.apply_sql("DELETE FROM Vars;", cancel=cancel)
        if cancel_after == "a":
            assert list(robot.registry) == ["b"]
            assert robot.registry.resolve_number("b") == 1
        else:
            assert not robot.registry
        assert set(robot._rows(robot.tables)) == set(robot.registry)


def test_hot_cancelled_cyclic_deletion_finishes_cleanup_group():
    sql = ("CREATE TABLE Vars(name String,value Number);"
           "INSERT INTO Vars(name,value) VALUES('a','$(b+1)');"
           "INSERT INTO Vars(name,value) VALUES('b','$(a+1)');")
    with Robot(sql) as robot:
        cancel = threading.Event()
        robot.registry["b"].destroy = cancel.set
        with pytest.raises(BudgetExceeded):
            robot.apply_sql("DELETE FROM Vars;", cancel=cancel)
        assert not robot.registry and not robot.tables["Vars"].data


@pytest.mark.parametrize("kind", ["UPDATE Probe SET fail='no'", "DELETE FROM Probe"])
def test_hot_sql_rejects_invalid_where_before_changing_devices(modules, kind):
    with Robot(probe_sql(), module_paths=modules) as robot:
        previous = robot.registry["dev"]
        with pytest.raises(ScriptError, match="no such column"):
            robot.apply_sql(f"{kind} WHERE missing='value';")
        assert robot.registry["dev"] is previous and previous.runtime is not None


@pytest.mark.parametrize("module,parameter", [("Ema", "in"), ("Kalman", "in"), ("Monitor", "v0")])
def test_snapshot_chain_can_build_without_samples_but_cannot_execute(module, parameter):
    sql = ("CREATE TABLE Monitor(name String,src String);"
           "INSERT INTO Monitor(name,src) VALUES('filter','-');" if module == "Monitor" else
           f"CREATE TABLE {module}(name String); INSERT INTO {module}(name) VALUES('filter');"
           "CREATE TABLE Monitor(name String,src String);")
    sql += ("INSERT INTO Monitor(name,src) VALUES('consumer','$filter');"
            "INSERT INTO Monitor(name,src) VALUES('downstream','$consumer');")
    with Robot(sql) as robot:
        with pytest.raises(DriverError, match="no sample yet"):
            robot.run("@Action\ndownstream.tick;\n1;\n@")
        outputs = robot.run(f"@Action\nfilter.{parameter};\n5;\n@\n"
                            "@Action\nconsumer.tick;\n1;\n@\n@Action\ndownstream.tick;\n1;\n@")
        assert outputs[-1]["out"] == outputs[0]["v0"]
        assert outputs[-1]["result"] == "OK"


def test_hot_sql_transient_action_executes_and_clears():
    with Robot("CREATE TABLE Timer(name String); INSERT INTO Timer(name) VALUES('t0');") as robot:
        result = robot.apply_sql("CREATE TABLE Action(t0.delay Number); INSERT INTO Action(t0.delay) VALUES(1);")
        assert "已生效" in result
        assert robot.tables["Action"].data == []
        assert list(robot.registry) == ["t0"]


@pytest.mark.parametrize("value", ["1", "2"])
def test_hot_same_name_scalar_replacement_rebuilds(value):
    sql = "CREATE TABLE Vars(name String,value Number); INSERT INTO Vars(name,value) VALUES('n',1);"
    with Robot(sql) as robot:
        previous = robot.registry["n"]
        receipt = robot.apply_sql(f"DELETE FROM Vars; INSERT INTO Vars(name,value) VALUES('n',{value});")
        assert robot.registry["n"] is not previous
        assert robot.registry.resolve_number("n") == float(value)
        assert robot.query_sql("SELECT * FROM Vars;").splitlines()[-1] == f"n\t{value}"
        assert "热更新 1 行" in receipt


def test_hot_same_name_driver_replacement_preserves_inherited_survivor(modules):
    sql = ("CREATE TABLE Probe(name String,value String);"
           "INSERT INTO Probe(name,value) VALUES('first',10);"
           "INSERT INTO Probe(name,value) VALUES('second','-');")
    with Robot(sql, module_paths=modules) as robot:
        first, second = robot.registry["first"], robot.registry["second"]
        robot.run("@Action\nfirst.tick second.tick;\n1 1;\n@")
        robot.apply_sql("DELETE FROM Probe WHERE name='first';"
                        "INSERT INTO Probe(name,value) VALUES('first',20);")
        assert first.runtime is None
        assert robot.registry["first"] is not first
        assert robot.registry["second"] is second
        output = robot.run("@Action\nfirst.tick second.tick;\n1 1;\n@")
        assert [(item["value"], item["count"]) for item in output] == [("20", 1), ("10", 2)]


def test_hot_same_name_replacement_can_change_driver_type(modules):
    sql = probe_sql("CREATE TABLE dummy(name String);")
    with Robot(sql, module_paths=modules) as robot:
        previous = robot.registry["dev"]
        robot.apply_sql("DELETE FROM Probe; INSERT INTO dummy(name) VALUES('dev');")
        assert previous.runtime is None
        assert robot.registry["dev"].path.name == "dummy.lua"
        assert robot.run("@Action\ndev.echo;\n7;\n@")[0]["echo"] == 7


def test_hot_same_name_failed_replacement_does_not_restore_old_device(modules):
    with Robot(probe_sql(), module_paths=modules) as robot:
        previous = robot.registry["dev"]
        with pytest.raises(DriverError, match="remain deactivated"):
            robot.apply_sql("DELETE FROM Probe; INSERT INTO Probe(name,fail) VALUES('dev','yes');")
        assert previous.runtime is None
        assert "dev" not in robot.registry
        assert not robot.tables["Probe"].data


def test_hot_same_name_replacement_rejects_surviving_references(modules):
    sql = probe_sql("CREATE TABLE Relay(name String,controller String);"
                    "INSERT INTO Relay(name,controller) VALUES('relay','dev');")
    with Robot(sql, module_paths=modules) as robot:
        previous = robot.registry["dev"]
        with pytest.raises(ScriptError, match="still referenced"):
            robot.apply_sql("DELETE FROM Probe; INSERT INTO Probe(name,fail) VALUES('dev','no');")
        assert robot.registry["dev"] is previous and previous.runtime is not None


@pytest.mark.parametrize("mutation", [
    "DELETE FROM Probe;",
    "DROP TABLE Probe;",
    "UPDATE Probe SET fail='no' WHERE name='dev';",
    "DELETE FROM Probe; INSERT INTO Probe(name,fail) VALUES('dev','no');",
    "INSERT INTO Probe(name,fail) VALUES('second','no');",
])
@pytest.mark.parametrize("robot_stop", [False, True])
def test_hot_sql_precancelled_has_no_side_effects(modules, monkeypatch, mutation, robot_stop):
    with Robot(probe_sql(), module_paths=modules) as robot:
        previous = robot.registry["dev"]
        tables = copy.deepcopy(robot.tables)
        cancel = robot.stop_event if robot_stop else threading.Event()
        cancel.set()
        with monkeypatch.context() as patch:
            patch.setattr(previous, "destroy", lambda: pytest.fail("Cancelled SQL destroyed a device"))
            patch.setattr(robot, "_assemble", lambda *args: pytest.fail("Cancelled SQL assembled variables"))
            with pytest.raises(BudgetExceeded):
                robot.apply_sql(mutation, cancel=None if robot_stop else cancel)
        assert robot.tables == tables
        assert list(robot.registry) == ["dev"] and robot.registry["dev"] is previous
        cancel.clear()


def test_hot_sql_cancelled_after_validation_has_no_side_effects(modules, monkeypatch):
    with Robot(probe_sql(), module_paths=modules) as robot:
        cancel = threading.Event()
        previous = robot.registry["dev"]
        validate = robot._validate
        def cancel_after_validation(tables):
            rows = validate(tables)
            cancel.set()
            return rows
        monkeypatch.setattr(robot, "_validate", cancel_after_validation)
        with pytest.raises(BudgetExceeded):
            robot.apply_sql("DELETE FROM Probe;", cancel=cancel)
        assert robot.registry["dev"] is previous and previous.runtime is not None
        assert robot.tables["Probe"].data == [["dev", "no"]]


def test_hot_sql_cancellation_stops_further_deletions(modules):
    sql = probe_sql("INSERT INTO Probe(name,fail) VALUES('second','no');")
    with Robot(sql, module_paths=modules) as robot:
        cancel = threading.Event()
        second = robot.registry["second"]
        destroy = second.destroy
        def cancel_after_destroy():
            destroy()
            cancel.set()
        second.destroy = cancel_after_destroy
        with pytest.raises(BudgetExceeded):
            robot.apply_sql("DELETE FROM Probe;", cancel=cancel)
        assert list(robot.registry) == ["dev"]
        assert robot.tables["Probe"].data == [["dev", "no"]]
        assert second.runtime is None


@pytest.mark.parametrize("result", [{"result": "ERR", "message": "source failed"}, {},
                                     {"result": "UNKNOWN"}, {"result": 1}])
def test_metadata_read_failure_blocks_downstream_and_allows_cleanup(modules, monkeypatch, result):
    sql = (probe_sql() + "CREATE TABLE Relay(name String,src String);"
           "INSERT INTO Relay(name,src) VALUES('relay','$dev');")
    with Robot(sql, module_paths=modules) as robot:
        source, downstream = robot.registry["dev"], robot.registry["relay"]
        monkeypatch.setattr(source, "read", lambda: result)
        def forbidden(*args, **kwargs):
            pytest.fail("Downstream driver executed after metadata read failure")
        with monkeypatch.context() as patch:
            patch.setattr(downstream.runtime, "call", forbidden)
            with pytest.raises(DriverError):
                downstream.play({"test": 7})
        assert downstream.metadata.collect(for_destroy=True) == downstream.metadata.static
        downstream.destroy()
        assert downstream.runtime is None


def test_metadata_read_failure_blocks_activation_before_downstream_build(monkeypatch):
    from pymybot.runtime import LuaState

    sql = ("CREATE TABLE Timer(name String); INSERT INTO Timer(name) VALUES('src');"
           "CREATE TABLE dummy(name String,src String); INSERT INTO dummy(name,src) VALUES('dev','$src');")
    calls = []
    original = LuaState.call
    def record(self, name, data=None, **kwargs):
        calls.append((name, dict(data or {})))
        return original(self, name, data, **kwargs)
    monkeypatch.setattr(LuaState, "call", record)
    robot = Robot(sql)
    with pytest.raises(DriverError, match="delay"):
        robot.active()
    assert len([name for name, _ in calls if name == "build"]) == 1
    assert robot.state == "Inactive"


def test_update_failure_does_not_restore_powered_down_variable(modules):
    with Robot(probe_sql(), module_paths=modules) as robot:
        with pytest.raises(ControllerError, match="remain deactivated"):
            robot.apply_sql("UPDATE Probe SET fail='yes' WHERE name='dev';")
        assert "dev" not in robot.registry
        assert not robot.tables["Probe"].data


def test_referenced_hardware_cannot_be_deleted(modules):
    sql = probe_sql("CREATE TABLE Relay(name String,controller String); INSERT INTO Relay(name,controller) VALUES('relay','dev');")
    with Robot(sql, module_paths=modules) as robot:
        with pytest.raises(ScriptError, match="referenced|defined before"):
            robot.apply_sql("DELETE FROM Probe;")
        assert set(robot.registry) == {"dev", "relay"}


def test_repeated_lifecycle_starts_fresh_state(modules):
    robot = Robot(probe_sql(), module_paths=modules)
    for _ in range(2):
        with robot:
            assert robot.run("@Action\ndev.value;\n1;\n@")[0]["count"] == 1


def test_repeated_lifecycle_reopens_hal(modules):
    robot = Robot(probe_sql(), module_paths=modules)
    previous = None
    for _ in range(2):
        with robot:
            assert robot.hal is not previous
            assert robot.registry["dev"].runtime is not None
            previous = robot.hal


def test_real_bus_refused_without_importing_backend(monkeypatch):
    import pymybot.hal as hal

    monkeypatch.setattr(hal.importlib, "import_module", lambda *a: pytest.fail("Physical backend imported"))
    sql = "CREATE TABLE UART(name String,path String,baud Number); INSERT INTO UART(name,path,baud) VALUES('uart','COM3',115200);"
    robot = Robot(sql)
    with pytest.raises(ControllerError, match="allow-hardware"):
        robot.active()
    assert robot.state == "Inactive"


@pytest.mark.parametrize("separator", [",", "|"])
def test_virtual_daemon_sources_and_dependency_deletion(separator, synthetic_modules):
    sql = f'''CREATE TABLE Daemon(name String,chunk String,proto String,driver String,addr Number,fields String,sources String);
INSERT INTO Daemon(name,chunk,proto,driver,addr,fields,sources) VALUES('a','lib/sensor_daemon.lua','virt','SyntheticI2C',49,'TAG:f','-');
INSERT INTO Daemon(name,chunk,proto,driver,addr,fields,sources) VALUES('b','lib/sensor_daemon.lua','virt','SyntheticI2C',49,'TAG:f','-');
INSERT INTO Daemon(name,chunk,proto,driver,addr,fields,sources) VALUES('combined','lib/sensor_aggregate.lua','virt','SyntheticI2C',49,'TAG:f','a{separator}b');'''
    with Robot(sql, module_paths=synthetic_modules) as robot:
        assert robot.registry["a"].wait_for_sample(timeout=3)["values"] == [7]
        assert robot.registry["b"].wait_for_sample(timeout=3)["values"] == [7]
        combined = robot.registry["combined"]
        deadline = time.monotonic() + 3
        sample = combined.wait_for_sample(timeout=3)
        while sample["nvals"] < 2:
            sample = combined.wait_for_sample(after=sample["count"], timeout=max(0, deadline - time.monotonic()))
        assert sample["values"] == [7, 7]
        with pytest.raises(ScriptError):
            robot.apply_sql("DELETE FROM Daemon WHERE name='a';")


@pytest.mark.parametrize("literal,expected", [("0x10", 16), ("0x1.8p+2", 6), ("1e2", 100)])
def test_numeric_variables_accept_source_numeric_literals(literal, expected):
    sql = f"CREATE TABLE Vars(name String,value Number); INSERT INTO Vars(name,value) VALUES('x','{literal}');"
    with Robot(sql) as robot:
        assert robot.registry.resolve_number("x") == expected


def test_library_probes_survive_drive_letters_and_colons(tmp_path, monkeypatch):
    # Shared Lua libraries used to split BOT4CJ_MODULE_PATH on ':', so a Windows drive
    # letter (or a POSIX directory containing ':') produced bogus probe paths and every
    # activation raised and swallowed Lua errors. Every probe must now hit a real file.
    import sys
    from conftest import I2C_DRIVER, PRELUDE
    from pymybot.runtime import LuaState

    root = tmp_path / ("drivers" if sys.platform == "win32" else "drivers:extra")
    root.mkdir()
    (root / "SyntheticI2C.lua").write_text(PRELUDE + I2C_DRIVER, encoding="utf-8")
    failures = []
    original = LuaState._loader
    def recording_loader(self, path):
        loaded = original(self, path)
        if isinstance(loaded, tuple):
            failures.append(str(path))
        return loaded
    monkeypatch.setattr(LuaState, "_loader", recording_loader)
    sql = '''CREATE TABLE Timer(name String); INSERT INTO Timer(name) VALUES('timer-0');
CREATE TABLE Relay(name String, controller String); INSERT INTO Relay(name,controller) VALUES('relay0','timer-0');
CREATE TABLE UART(name String,path String,baud Number); INSERT INTO UART(name,path,baud) VALUES('uart','loop://',115200);
CREATE TABLE I2C(name String,path String,proto String); INSERT INTO I2C(name,path,proto) VALUES('bus','virt-i2c-0','virt');
CREATE TABLE SyntheticI2C(name String,I2C String,address Number,proto String); INSERT INTO SyntheticI2C(name,I2C,address,proto) VALUES('dev','$bus',49,'virt');
CREATE TABLE Daemon(name String,chunk String,proto String,driver String,addr Number,fields String);
INSERT INTO Daemon(name,chunk,proto,driver,addr,fields) VALUES('d','lib/sensor_daemon.lua','virt','SyntheticI2C',49,'TAG:f');'''
    with Robot(sql, module_paths=[root, ASSETS / "modules"]) as robot:
        assert robot.run("@Action\nrelay0.test;\n1;\n@")[-1]["result"] == "OK"
        assert robot.registry["d"].wait_for_sample(timeout=3)["values"] == [7]
    # The only expected miss: sensor_daemon prefers a standalone lib/virtbus/<driver>.lua
    # model and falls back to the driver's embedded *_VIRT factory by design.
    unexpected = [p for p in failures if not p.replace("\\", "/").endswith("lib/virtbus/synthetici2c.lua")]
    assert unexpected == []


def test_empty_module_path_segments_use_default(monkeypatch):
    import os
    from pymybot.robot import module_roots

    monkeypatch.setenv("BOT4CJ_MODULE_PATH", os.pathsep * 2)
    assert module_roots() == [ASSETS / "modules"]
    monkeypatch.setenv("BOT4CJ_MODULE_PATH", os.pathsep.join(["", str(ASSETS / "modules"), str(ASSETS / "modules"), ""]))
    assert module_roots() == [ASSETS / "modules"]


@pytest.mark.parametrize("chunk, columns, values, consumer", [
    ("sensor_daemon.lua", "driver String,addr Number,fields String",
     "'SyntheticI2C',49,'COUNT:f'", "sample-d0"),
    ("sensor_daemon_multi.lua", "devices String",
     "'SyntheticI2C@0x31@COUNT:f'", r"sample-d0\[0\]"),
])
def test_single_consumer_rejected_before_device_open(single_consumer_modules, monkeypatch,
                                                    chunk, columns, values, consumer):
    from pymybot.hal import HALManager
    from pymybot.runtime import LuaState

    def forbidden(*args, **kwargs):
        pytest.fail("Single-consumer validation must precede Lua and hardware access")

    monkeypatch.setattr(HALManager, "call", forbidden)
    monkeypatch.setattr(LuaState, "__init__", forbidden)
    names = ",".join(column.split()[0] for column in columns.split(","))
    sql = f'''
CREATE TABLE I2C(name String,path String);
INSERT INTO I2C(name,path) VALUES('bus','/dev/i2c-99');
CREATE TABLE SyntheticI2C(name String,I2C String,address String);
INSERT INTO SyntheticI2C(name,I2C,address) VALUES('sample0','$bus','0x31');
CREATE TABLE Daemon(name String,chunk String,proto String,path String,{columns});
INSERT INTO Daemon(name,chunk,proto,path,{names}) VALUES('sample-d0','lib/{chunk}','i2c','/dev/i2c-99',{values});
'''
    robot = Robot(sql, module_paths=single_consumer_modules, allow_hardware=True)
    with pytest.raises(ScriptError, match=f"Single-consumer.*{consumer}.*sample0"):
        robot.active()
    assert robot.state == "Loaded"
    assert not robot.registry and not robot.hal._handles


def test_hot_delete_failure_removes_dead_variable_and_rolls_back_additions(modules):
    with Robot(probe_sql(), module_paths=modules) as robot:
        variable = robot.registry["dev"]
        destroy = variable.destroy

        def failing_destroy():
            destroy()
            raise RuntimeError("device cleanup failed")

        variable.destroy = failing_destroy
        with pytest.raises(ControllerError, match="cleanup failed"):
            robot.apply_sql("INSERT INTO Probe(name,fail) VALUES('new','no'); DELETE FROM Probe WHERE name='dev';")
        assert not robot.tables["Probe"].data
        assert set(robot.registry) == set()


def test_shell_driver_end_to_end_with_allow_hardware():
    sql = ("CREATE TABLE Shell(name String, timeout Number); "
           "INSERT INTO Shell(name,timeout) VALUES('sh',10000);")
    with Robot(sql, module_paths=[ASSETS / "modules"], allow_hardware=True) as robot:
        result = robot.run('@Action\nsh.cmd;\n$("echo\\te2e-shell-ok");\n$("exit\\t7");\n@')
        assert result[0]["result"] == "OK" and result[0]["code"] == 0
        assert "e2e-shell-ok" in result[0]["out"] and result[0]["err"] == ""
        # a non-zero exit code is a normal completion, not an ERR
        assert result[1]["result"] == "OK" and result[1]["code"] == 7


def test_shell_driver_refused_without_allow_hardware():
    sql = ("CREATE TABLE Shell(name String, timeout Number); "
           "INSERT INTO Shell(name,timeout) VALUES('sh',10000);")
    robot = Robot(sql, module_paths=[ASSETS / "modules"])
    try:
        # activation fails at build: the session gate refuses shell_open
        with pytest.raises(DriverError, match="allow-hardware"):
            robot.active()
    finally:
        robot.deactivate()


def test_struct_loop_capture_and_per_run_scope(modules):
    script = '''@Struct(state)
{"count":0,"points":[{"x":10}],"enabled":true}
@
@while(state.enabled&&state.count<3)
@Action
dev.value dev.capture;
$(state.count+1) $state.count=value;
@
@
@Action
dev.value dev.capture;
$(state.points[0].x) $state.points[0].x=count;
$(state.points[0].x) -;
@
'''
    with Robot(probe_sql(), module_paths=modules) as robot:
        outputs = robot.run(script)
        assert [v["value"] for v in outputs] == [1, 2, 3, 10, 4]
        assert robot.registry.get("state") is None
        assert robot.run(script)[0]["value"] == 1
        assert robot.registry["dev"].read()["count"] == 10


def test_struct_capture_indices_and_values_are_frozen_before_row_dispatch(modules):
    script = '''@Struct(state)
{"values":[0,0]}
@
@Vars
name value;
i 0;
@
@Action
dev.value dev.i dev.slot;
$(state.values[i]) $i=count $state.values[i]=count;
- - -;
@
@Action
dev.value;
$(state.values[0]*10+state.values[1]);
@
'''
    with Robot(probe_sql(), module_paths=modules) as robot:
        outputs = robot.run(script)
        assert [v["value"] for v in outputs] == [0, 0, 12]


def test_vars_precision_formats_rendered_parameters(modules):
    script = '''@Vars
name value precision;
ratio 2.3456 2;
whole 2.6 0;
@
@Action
dev.value;
$(ratio);
@
@Action
dev.value;
$(whole);
@
'''
    with Robot(probe_sql(), module_paths=modules) as robot:
        assert [result["value"] for result in robot.run(script)] == ["2.35", "3"]


def test_structure_vars_precision_formats_parameters(modules):
    sql = probe_sql() + (
        "CREATE TABLE Vars(name String,value Number,precision Number);"
        "INSERT INTO Vars(name,value,precision) VALUES('ratio','2.3456',2);"
    )
    with Robot(sql, module_paths=modules) as robot:
        output = robot.run("@Action\ndev.value;\n$(ratio);\n@")[0]
        assert output["value"] == "2.35"


def test_vars_precision_rejects_invalid_values(modules):
    script = '''@Vars
name value precision;
x 1 nope;
@
@Action
dev.value;
1;
@
'''
    with Robot(probe_sql(), module_paths=modules) as robot:
        with pytest.raises(ScriptError, match="precision"):
            robot.run(script)


def test_struct_hoisting_and_vars_can_read_numeric_members(modules):
    script = '''@Vars
name value;
scaled $(state.value*2);
@
@Action
dev.value dev.capture;
$(scaled) $state.value=count;
- -;
@
@Struct(state)
{"value":3}
@
'''
    with Robot(probe_sql(), module_paths=modules) as robot:
        assert [v["value"] for v in robot.run(script)] == [6, 2]


def test_struct_whole_assignment_and_nested_capture_preserve_receipts(modules):
    (modules[0] / "JsonProbe.lua").write_text('''
function build(d) return {result="OK"} end
function call(d)
    return {result="OK", payload={points={{x=1},{x=2}},flag=true}, number=7, flag=false, value=d.value}
end
function destroy(d) return {result="OK"} end
''', encoding="utf-8")
    sql = "CREATE TABLE JsonProbe(name String); INSERT INTO JsonProbe(name) VALUES('dev');"
    script = '''@Struct(state)
{}
@
@Action
dev.capture;
$state=payload;
$state.points[0].x=number;
$state.points[1]=payload;
$state.flag=flag;
@
@if(!state.flag)
@Action
dev.value;
$(state.points[0].x+state.points[1].points[1].x);
@
@
@Action
dev.capture;
$state=number;
@
@Action
dev.value;
$(state);
@
'''
    with Robot(sql, module_paths=modules) as robot:
        outputs = robot.run(script)
        assert outputs[0]["payload"]["points"][0]["x"] == 1
        assert outputs[4]["value"] == 9
        assert outputs[-1]["value"] == 7
        assert robot.registry.get("state") is None


def test_struct_whole_value_and_fields_render_as_text(modules):
    script = '''@Struct(state)
{"note":"hi","point":{"x":1},"items":[1,2]}
@
@Action
dev.value;
$(state);
@
@Action
dev.value;
$(state.note);
@
@Action
dev.value;
$(state.point);
@
@Action
dev.value;
$(state.items);
@
'''
    with Robot(probe_sql(), module_paths=modules) as robot:
        outputs = robot.run(script)

    assert json.loads(outputs[0]["value"]) == {"note": "hi", "point": {"x": 1}, "items": [1, 2]}
    assert outputs[1]["value"] == "hi"
    assert json.loads(outputs[2]["value"]) == {"x": 1}
    assert json.loads(outputs[3]["value"]) == [1, 2]


def test_struct_capture_to_alias_serializes_and_takes_fields(modules):
    (modules[0] / "StructProbe.lua").write_text('''
function build(d) return {result="OK"} end
function call(d)
    return {result="OK", value=d.value, payload={points={{x=1},{x=2}},flag=true}, meta={note="hi"}}
end
function destroy(d) return {result="OK"} end
''', encoding="utf-8")
    sql = "CREATE TABLE StructProbe(name String); INSERT INTO StructProbe(name) VALUES('dev');"
    script = '''@Alias
name alias;
out "";
@
@Action
dev.capture;
$out=payload;
@
@Action
dev.value;
$(out);
@
@Action
dev.capture dev.capture2;
$plain=payload $note=meta.note;
@
@Action
dev.value;
$(plain);
@
@Action
dev.value;
$(note);
@
'''
    with Robot(sql, module_paths=modules) as robot:
        outputs = robot.run(script)

    expected = {"points": [{"x": 1}, {"x": 2}], "flag": True}
    assert json.loads(outputs[1]["value"]) == expected
    assert json.loads(outputs[3]["value"]) == expected
    assert outputs[4]["value"] == "hi"
    assert robot.registry.get("out") is None
    assert robot.registry.get("plain") is None


def test_struct_null_field_cannot_be_action_parameter(modules):
    script = '''@Struct(state)
{"x":null}
@
@Action
dev.value;
$(state.x);
@
'''
    with Robot(probe_sql(), module_paths=modules) as robot:
        with pytest.raises(ScriptError, match="null"):
            robot.run(script)


def test_struct_container_cannot_enter_arithmetic(modules):
    script = '''@Struct(state)
{"x":1}
@
@Action
dev.value;
$(state+1);
@
'''
    with Robot(probe_sql(), module_paths=modules) as robot:
        with pytest.raises(ScriptError, match="scalar"):
            robot.run(script)


def test_struct_container_cannot_name_action_device(modules):
    script = '''@Struct(state)
{"point":{"x":1}}
@
@Action
$(state.point).text;
1;
@
'''
    with Robot(probe_sql(), module_paths=modules) as robot:
        with pytest.raises(ScriptError, match="device expression"):
            robot.run(script)


def test_struct_container_cannot_name_action_parameter(modules):
    script = '''@Struct(state)
{"point":{"x":1}}
@
@Action
dev.$(state.point);
1;
@
'''
    with Robot(probe_sql(), module_paths=modules) as robot:
        with pytest.raises(ScriptError, match="parameter name"):
            robot.run(script)


@pytest.mark.parametrize("target", ["state.missing", "state.points[1]", "state.points[-1]",
                                       "state.points[0].x", "absent.x", "state.points[0.5]"])
def test_struct_invalid_capture_targets_restore_scope(modules, target):
    script = '@Struct(state)\n{"points":[1]}\n@\n@Action\ndev.value;\n$' + target + '=count;\n@\n'
    with Robot(probe_sql(), module_paths=modules) as robot:
        with pytest.raises(ScriptError):
            robot.run(script)
        assert robot.registry.get("state") is None


def test_struct_assignment_failure_restores_previous_struct_without_undoing_driver(modules):
    from pymybot.hardware import Struct

    with Robot(probe_sql(), module_paths=modules) as robot:
        state = Struct("state", {"count": 0})
        robot.registry.add(state)
        with pytest.raises(ScriptError):
            robot.run('@Action\ndev.value;\n$state.count=count;\n$state.missing=count;\n@\n')
        assert robot.registry.get("state") is state and state.read() == {"count": 0}
        assert robot.registry["dev"].read()["count"] == 2


@pytest.mark.parametrize("before,after", [
    ('@Struct(state)\n{}\n@\n', '@Struct(state)\n[]\n@\n'),
    ('@Struct(state)\n{}\n@\n', '@Alias\nname alias;\nstate dev;\n@\n'),
    ('@Alias\nname alias;\nstate dev;\n@\n', '@Struct(state)\n{}\n@\n'),
    ('@Vars\nname value;\nstate 1;\n@\n', '@Struct(state)\n{}\n@\n'),
    ('@Struct(dev)\n{}\n@\n', ''),
])
def test_struct_rejects_duplicate_or_shadowed_declarations_before_play(modules, before, after):
    with Robot(probe_sql(), module_paths=modules) as robot:
        with pytest.raises(ScriptError, match="Duplicate"):
            robot.run(before + after + '@Action\ndev.value;\n1;\n@\n')
        assert robot.registry["dev"].read()["count"] == 0
        assert robot.registry.get("state") is None


def test_struct_rejects_cli_binding_override(modules):
    with Robot(probe_sql(), module_paths=modules) as robot:
        with pytest.raises(ScriptError, match="Struct"):
            robot.run('@Struct(state)\n{}\n@\n@Action\ndev.value;\n1;\n@\n', vars={"state": "text"})
        assert robot.registry["dev"].read()["count"] == 0


def test_struct_reflex_outer_capture_returns_values_between_calls_and_clears_each_run(modules):
    script = '''@Struct(state)
{"count":0}
@
@Reflex(read)
dev.capture;
$state.count=count;
@
@Reflex(use)
dev.value;
$(state.count);
@
@Action
read.capture;
$state.count=count;
@
@Action
use.unused;
0;
@
@Action
read.capture;
$state.count=count;
@
@Action
use.unused;
0;
@
'''
    with Robot(probe_sql(), module_paths=modules) as robot:
        assert [v["value"] for v in robot.run(script)] == [0, 1, 0, 3]
        assert robot.registry.get("state") is None
        assert [v["value"] for v in robot.run(script)] == [0, 5, 0, 7]
        assert robot.registry.get("state") is None
        assert robot.registry["dev"].read()["count"] == 8


@pytest.mark.parametrize("fail", [False, True])
def test_reflex_action_bindings_and_struct_captures_are_run_local(modules, fail):
    sql = probe_sql("CREATE TABLE Vars(name String,value Number); INSERT INTO Vars(name,value) VALUES('x',10);")
    script = '''@Struct(state)
{"count":0}
@
@Reflex(step)
dev.value dev.capture;
$(x+1) $state.count=count;
@
@Action
step.x;
2;
@
@Action
dev.value;
$(x+state.count);
@
'''
    if fail:
        script += "@Action\nstep.x;\n$(missing);\n@\n"
    with Robot(sql, module_paths=modules) as robot:
        original = robot.registry["x"]
        if fail:
            with pytest.raises(ScriptError, match="missing"):
                robot.run(script)
        else:
            outputs = robot.run(script)
            assert [v["value"] for v in outputs] == [3, 10]
        assert robot.registry["x"] is original
        assert robot.registry.resolve("x") == 10
        assert robot.registry.get("state") is None
        assert robot.registry.get("step") is None
        # Strict admission checks the last call before executing any row.
        assert robot.registry["dev"].read()["count"] == (0 if fail else 2)
        with pytest.raises(ScriptError, match="step"):
            robot.run("@Action\nstep.x;\n1;\n@\n")


@pytest.mark.parametrize("flow", ["controller", "trigger"])
@pytest.mark.parametrize("source", ["argument", "Alias", "Vars"])
def test_reflex_bindings_cannot_override_sql_flow_references(modules, flow, source):
    sql = probe_sql(f"CREATE TABLE Relay(name String,{flow} String);"
                    f"INSERT INTO Relay(name,{flow}) VALUES('relay','dev');")
    declaration = "" if source == "argument" else (
        f"@{source}\nname {'alias' if source == 'Alias' else 'value'};\ndev 1;\n@\n")
    script = ("@Reflex(f)\n" + declaration + "relay.test;\n1;\n@\n"
              + f"@Action\nf.{'dev' if source == 'argument' else 'unused'};\n1;\n@\n")
    with Robot(sql, module_paths=modules) as robot:
        original = robot.registry["dev"]
        with pytest.raises(ScriptError, match="(?i)cannot replace|override|referenced"):
            robot.run(script)
        assert robot.registry["dev"] is original
        assert "dev" in robot.registry.flow_refs
        assert original.read()["count"] == 0


@pytest.mark.parametrize("backend", ["interpreter", "llvm"])
def test_parallel_cancel_after_trigger_stops_before_runtime_entry(modules, backend, monkeypatch):
    if backend == "llvm":
        from pymybot.compiler.backend import llvm_available
        if not llvm_available():
            pytest.skip("LLVM unavailable")
    sql = ("CREATE TABLE Probe(name String,trigger String);"
           "INSERT INTO Probe(name,trigger) VALUES('source','-');"
           "INSERT INTO Probe(name,trigger) VALUES('consumer','source');")
    script = "@Parallel\n@Action\nconsumer.value; 7;\n@\n@Action\nsource.value; 8;\n@\n@\n"
    cancel = threading.Event()
    with Robot(sql, module_paths=modules) as robot:
        source = robot.registry["source"]
        runtime = robot.registry["consumer"].runtime
        play, call = source.play, runtime.call
        entries = []

        def cancel_on_return(params):
            result = play(params)
            cancel.set()
            return result

        def record_entry(name, *args, **kwargs):
            entries.append(name)
            return call(name, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(source, "play", cancel_on_return)
            patch.setattr(runtime, "call", record_entry)
            with pytest.raises(BudgetExceeded):
                robot.run(script, backend=backend, cancel=cancel)
        assert entries == []
        assert source.read()["count"] == 1
        assert robot.run(script, backend=backend)[0]["count"] == 1


def test_sql_trigger_still_executes_when_driver_is_called_from_reflex(modules):
    sql = ("CREATE TABLE Probe(name String,trigger String);"
           "INSERT INTO Probe(name,trigger) VALUES('source','-');"
           "INSERT INTO Probe(name,trigger) VALUES('consumer','source');")
    script = "@Reflex(f)\nconsumer.value;\n7;\n@\n@Action\nf.unused;\n0;\n@\n"
    with Robot(sql, module_paths=modules) as robot:
        outputs = robot.run(script)
        assert len(outputs) == 1 and outputs[0]["value"] == 7
        assert robot.registry["source"].read()["count"] == 1
        assert robot.registry["consumer"].read()["count"] == 1
        assert "source" in robot.registry.flow_refs


def test_reflex_local_scalars_override_defaults_without_leaking_between_calls_or_runs(modules):
    sql = probe_sql("CREATE TABLE Vars(name String,value Number);"
                    "INSERT INTO Vars(name,value) VALUES('x',100);"
                    "CREATE TABLE Alias(name String,alias String);"
                    "INSERT INTO Alias(name,alias) VALUES('label','parent');")
    script = '''@Vars
name value;
seed 2;
@
@Alias
name alias;
target dev;
@
@Reflex(step)
@Vars
name value precision;
x $(seed+1) -;
ratio 2.3456 2;
@
@Alias
name alias;
label default;
@
$(target).value;
$(x);
@Action
@if(x>0)
$(target).value;
$(label);
@
@
$(target).value;
$(ratio);
@
@Action
step.x step.label;
4 $("argument");
@
@Action
step.unused;
0;
@
@Action
dev.value;
$(x);
$(label);
@
'''
    with Robot(sql, module_paths=modules) as robot:
        original_x, original_label = robot.registry["x"], robot.registry["label"]
        for _ in range(2):
            outputs = robot.run(script)
            assert [item["value"] for item in outputs] == [4, "argument", "2.35", 3, "default", "2.35", 100, "parent"]
            assert robot.registry["x"] is original_x and robot.registry["label"] is original_label
            assert all(robot.registry.get(name) is None for name in ("seed", "target", "ratio", "unused", "step"))


@pytest.mark.parametrize("fail", [False, True])
def test_nested_reflex_struct_writes_never_reach_parent_without_outer_capture(modules, fail):
    script = '''@Struct(state)
{"count":10}
@
@Reflex(inner)
dev.value dev.capture;
1 $state.count=count;
@
@Reflex(outer)
@Action
inner.capture;
$local=count;
@
dev.value;
$(state.count+local);
'''
    if fail:
        script += "$(missing);\n"
    script += '''@
@Action
outer.capture;
$returned=count;
@
@Action
dev.value;
$(state.count+returned);
@
'''
    with Robot(probe_sql(), module_paths=modules) as robot:
        if fail:
            with pytest.raises(ScriptError, match="missing"):
                robot.run(script)
            assert robot.registry["dev"].read()["count"] == 2
        else:
            assert [item["value"] for item in robot.run(script)] == [1, 11, 12]
        assert all(robot.registry.get(name) is None for name in ("state", "local", "returned"))


@pytest.mark.parametrize("directive", ["Include", "Merge"])
def test_struct_composed_scripts_run_without_payload_loss(modules, tmp_path, directive):
    (tmp_path / "part.mt").write_text('''@Struct(cfg)
{"word":"text # ; @ with spaces", "value":7}
@
@Action
dev.value;
$(cfg.word);
$(cfg.value);
@
''', encoding="utf-8")
    with Robot(probe_sql(), module_paths=modules) as robot:
        outputs = robot.run(f'@{directive}\npath;\npart.mt;\n@\n', base_dir=tmp_path)
        assert [v["value"] for v in outputs] == ["text # ; @ with spaces", 7]
        assert robot.registry.get("cfg") is None


def test_reactivation_keeps_the_injected_simulation_rig(tmp_path):
    """A deactivate/reactivate cycle must not swap the operator's sim world.

    Agent mode reuses one Robot across `deactivate`; a new HALManager without
    `sim=` silently falls back to `default_rig()`, whose 0x40 device is a
    read-only PoseSensor that ignores writes, so actions report OK while the
    shared world (and the GUI view) never moves.
    """
    from pymybot.sim import ServoBank, SimRig, SimWorld

    (tmp_path / "SimProbe.py").write_text('''
class Driver:
    def __init__(self, context):
        self.context = context
        self.handle = None

    def build(self, data):
        self.handle = self.context.call("i2c_open", "sim://probe")
        return {"result": "OK"}

    def call(self, data):
        value = int(data["value"])
        self.context.call("i2c_transfer", self.handle, 0x40,
                          [0, value >> 8, value & 0xFF], 0)
        return {"result": "OK"}

    def destroy(self, data):
        if self.handle is not None:
            self.context.call("close_handle", self.handle)
            self.handle = None
        return {"result": "OK"}
''', encoding="utf-8")
    world = SimWorld()
    rig = SimRig(world)
    rig.attach("i2c", 0x40, ServoBank(world))
    sql = "CREATE TABLE SimProbe(name String); INSERT INTO SimProbe(name) VALUES('arm');"
    robot = Robot(sql, module_paths=[tmp_path], sim=rig)
    robot.active()
    try:
        robot.run("@Action\narm.value;\n900;\n@", base_dir=str(tmp_path), timeout=10)
        assert world.targets[0] == pytest.approx(90.0)
        robot.deactivate()
        robot.active()
        assert robot.hal.sim is rig
        robot.run("@Action\narm.value;\n450;\n@", base_dir=str(tmp_path), timeout=10)
        assert world.targets[0] == pytest.approx(45.0)
    finally:
        robot.deactivate()


def test_run_default_requires_llvm_and_never_retries_interpreted(modules, monkeypatch):
    from pymybot.compiler import backend
    source = "@Action\ndev.value; 1;\n@"
    with Robot(probe_sql(), module_paths=modules) as robot:
        monkeypatch.setattr(backend, "llvm_available", lambda: False)
        with pytest.raises(ScriptError, match=r"pymybot\[compiler\]"):
            robot.run(source)
        assert robot.registry["dev"].read()["count"] == 0
        assert robot.run(source, backend="auto")[0]["count"] == 1
        assert robot.run(source, backend="interpreter")[0]["count"] == 2


def test_strict_admission_checks_unreached_code_and_changed_session_before_io(modules):
    with Robot(probe_sql(), module_paths=modules) as robot:
        prefix = "@Action\ndev.value; 0;\n@\n"
        for raw in ('+"abc"', '--"abc"', '!!1', 'true+1'):
            with pytest.raises(ScriptError, match="operand types"):
                robot.run(prefix + f"@if(false)\ndev.value; $({raw});\n@")
        assert robot.registry["dev"].read()["count"] == 0
        script = prefix + "@Action\ndev.value; $(x*2);\n@"
        assert robot.run(script, vars={"x": "3"})[-1]["value"] == 6
        for invalid in ({"x": "alias"}, {}, {"x": "$(!!1)"}):
            with pytest.raises(ScriptError):
                robot.run(script, vars=invalid)
        assert robot.registry["dev"].read()["count"] == 2


def test_default_jit_matches_interpreter_for_boolean_text_and_grouped_comparisons(modules, monkeypatch):
    from pymybot.actions import ActionRunner
    source = '''@Struct(s)
{"flag":false,"x":3}
@
@if(0x1 < s.x == 0x1.8p+1 > 2)
dev.value;
$("alarm=" + s.flag);
$(true + " " + 1 + 2);
$((1 + 2) + " " + (s.x == 3));
@
'''
    with Robot(probe_sql(), module_paths=modules) as robot:
        def values(**options):
            return [r["value"] for r in robot.run(source, **options)]
        expected = ["alarm=false", "true 12", "3 true"]
        assert values(backend="interpreter") == expected
        monkeypatch.setattr(ActionRunner, "run", lambda *_: pytest.fail("unexpected interpreter dispatch"))
        assert values() == values(backend="llvm") == expected
