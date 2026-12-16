"""Structure-level MT libraries and driver/Reflex-backed ordinary Daemons."""
import threading
import time

import pytest

from pymybot.daemon import validate_config
from pymybot.errors import DriverError, ScriptError
from pymybot.robot import Robot
from pymybot.sql import load_structure, parse_sql


DEVICE = "CREATE TABLE Probe(name String); INSERT INTO Probe(name) VALUES ('dev');"
DAEMON = "CREATE TABLE Daemon(name String, target String, interval Number);"
LIB = "INCLUDE 'behavior.mt';"
CALL = "@Action\nStep.amount;\n7;\n@\n"


@pytest.fixture
def root(tmp_path):
    (tmp_path / "Probe.py").write_text('''
class Driver:
    def __init__(self, context):
        self.context = context
        self.count = 0
        self.busy = False
    def build(self, data):
        return {"result": "OK"}
    def call(self, data):
        assert not self.busy
        self.busy = True
        try:
            if "delay" in data:
                self.context.call("sleep_ms", data["delay"])
            self.count += 1
            return {"result": "OK", "v0": data.get("value", 42), "count": self.count,
                    "nested": {"key": 1}}
        finally:
            self.busy = False
    def destroy(self, data):
        assert not self.busy
        return {"result": "OK"}
''', encoding="utf-8")
    (tmp_path / "behavior.mt").write_text('''@Reflex(Step)
@Vars
name value;
amount 3;
@
@if(amount>0)
dev.value;
$(amount);
@
@
@Action
dev.value;
999;
@
''', encoding="utf-8")
    return tmp_path


def make(root, text):
    (root / "robot.sql").write_text(text, encoding="utf-8")
    return Robot.from_file(root / "robot.sql", module_paths=[root])


def target(name, task="worker", interval=10):
    return f"INSERT INTO Daemon(name,target,interval) VALUES ('{task}','{name}',{interval});"


@pytest.mark.parametrize("backend", ["interpreter", "llvm"])
def test_import_is_declarative_and_local_reflex_wins(root, backend):
    if backend == "llvm":
        from pymybot.compiler.backend import llvm_available
        if not llvm_available():
            pytest.skip("LLVM unavailable")
    with make(root, LIB + DEVICE) as robot:
        assert list(robot.tables) == ["Probe"] and set(robot.tables.reflexes) == {"Step"}
        assert robot.registry.get("Step") is None
        assert robot.registry["dev"].runtime.driver.count == 0
        local = "@Reflex(Step)\ndev.value;\n12;\n@\n"
        assert robot.run(CALL, backend=backend)[0]["v0"] == 7
        assert robot.run(local + CALL, backend=backend)[0]["v0"] == 12
        assert robot.run(CALL, backend=backend)[0]["v0"] == 7
        assert robot.registry["dev"].runtime.driver.count == 3
        with pytest.raises(ScriptError, match="Duplicate Reflex"):
            robot.run(local + local + CALL, backend=backend)


def test_library_nested_include_snapshot_and_new_robot_cache_key(root):
    sub = root / "parts"
    sub.mkdir()
    (sub / "all.mt").write_text("@Include\npath;\nstep.mt;\n@\n", encoding="utf-8")
    step = sub / "step.mt"
    step.write_text("@Reflex(Step)\ndev.value;\n7;\n@\n", encoding="utf-8")
    sql = "include 'parts/all.mt';" + DEVICE
    with make(root, sql) as robot:
        assert robot.run(CALL)[0]["v0"] == 7
        step.write_text("@Reflex(Step)\ndev.value;\n9;\n@\n", encoding="utf-8")
        assert robot.run(CALL)[0]["v0"] == 7
    with make(root, sql) as robot:
        assert robot.run(CALL)[0]["v0"] == 9


def test_public_reflex_nested_call_and_hardware_precedence(root):
    (root / "more.mt").write_text("@Reflex(Outer)\nStep.amount;\n123;\n@\n", encoding="utf-8")
    with make(root, LIB + "INCLUDE 'more.mt';" + DEVICE) as robot:
        assert robot.run("@Action\nOuter.x;\n0;\n@", backend="interpreter")[0]["v0"] == 123
    with make(root, LIB + DEVICE + "INSERT INTO Probe(name) VALUES ('Step');") as robot:
        assert robot.run("@Action\nStep.value;\n7;\n@", backend="interpreter")[0]["v0"] == 7
        assert robot.registry["dev"].runtime.driver.count == 0
        assert robot.registry["Step"].runtime.driver.count == 1


@pytest.mark.parametrize("bad", ["'../escape.mt'", "'/outside.mt'", "'a.py'", "'a\\x.mt'", "foo.mt", "''"])
def test_bad_sql_include_paths_rejected_even_in_topology_mode(bad):
    with pytest.raises(ScriptError):
        load_structure(f"INCLUDE {bad};", topology_only=True)


def test_include_rules(root):
    assert parse_sql("CREATE TABLE include(name String, include String);")[0].table == "include"
    with pytest.raises(ScriptError, match="base_dir"):
        load_structure(LIB)
    with pytest.raises(ScriptError, match="Duplicate public Reflex"):
        make(root, LIB + LIB)
    with pytest.raises(ScriptError, match="Cannot open include"):
        make(root, "INCLUDE 'missing.mt';")
    with make(root, DEVICE) as robot:
        with pytest.raises(ScriptError, match="only during structure"):
            robot.apply_sql(LIB)
        with pytest.raises(ScriptError, match="only SELECT"):
            robot.query_sql(LIB)
    (root / "loop.mt").write_text("@Include\npath;\nloop.mt;\n@", encoding="utf-8")
    with pytest.raises(ScriptError, match="cycle"):
        make(root, "INCLUDE 'loop.mt';")


@pytest.mark.parametrize("name", ["Step", "dev"])
def test_target_snapshot_and_shutdown(root, name):
    with make(root, LIB + DAEMON + target(name) + DEVICE) as robot:
        worker = robot.registry["worker"]
        first = worker.wait_for_sample(timeout=2)
        assert first["v0"] == (3 if name == "Step" else 42)
        assert first["last"]["count"] == first["count"]
        first["last"]["nested"]["key"] = 0
        assert worker.read()["last"]["nested"]["key"] == 1
        second = worker.wait_for_sample(first["count"], timeout=2)
        assert second["count"] > first["count"]
        assert robot.registry.get("amount") is None
    assert worker._done.is_set()
    with pytest.raises(DriverError, match="stopped"):
        worker.read()


def test_daemon_target_runs_relative_action_script(root):
    scripts = root / "scripts"
    scripts.mkdir()
    (scripts / "walk.mt").write_text("@Action\ndev.value;\n7;\n@\n", encoding="utf-8")
    sql = (DEVICE + DAEMON
           + "INSERT INTO Daemon(name,target,interval) VALUES ('worker','scripts/walk.mt',5);")
    with make(root, sql) as robot:
        worker = robot.registry["worker"]
        assert worker.target == "scripts/walk.mt"
        first = worker.wait_for_sample(timeout=2)
        assert first["v0"] == 7
        assert first["last"]["result"] == "OK"
        second = worker.wait_for_sample(first["count"], timeout=2)
        assert second["v0"] == 7 and second["count"] > first["count"]
    assert worker._done.is_set()
    missing = make(root, DEVICE + DAEMON
                   + "INSERT INTO Daemon(name,target,interval) VALUES ('worker','missing.mt',5);")
    with pytest.raises(ScriptError, match="Daemon script not found"):
        missing.active()
    assert missing.state == "Loaded" and not missing.registry.values()


def test_lua_driver_and_custom_legacy_chunk(root):
    (root / "Pulse.lua").write_text('''
function build(d) return {result="OK"} end
function call(d) return {v0=6, v1=9} end
''', encoding="utf-8")
    with make(root, "CREATE TABLE Pulse(name String);INSERT INTO Pulse(name) VALUES(p);" + DAEMON + target("p")) as robot:
        assert robot.registry["worker"].wait_for_sample(timeout=2)["values"] == [6, 9]
    (root / "custom.lua").write_text('''
assert(DAEMON_CONFIG:match("target=custom"))
function daemon_tick() __daemon_call("publish", DAEMON_SLOT_ADDR, {17}) end
''', encoding="utf-8")
    with make(root, "CREATE TABLE Daemon(name String,chunk String,target String);"
                    "INSERT INTO Daemon(name,chunk,target) VALUES (worker,'custom.lua','custom');") as robot:
        receipt = robot.registry["worker"].wait_for_sample(timeout=2)
        assert receipt["v0"] == 17 and "last" not in receipt


def test_target_validation_and_legacy_config():
    assert validate_config({"chunk": "foo.lua", "target": "custom"})["target"] == "custom"
    for invalid in ("$dev", "worker", "", "dev.value", "../escape.mt", "missing.txt"):
        with pytest.raises(ScriptError):
            validate_config({"name": "worker", "target": invalid, "interval": 5})
    with pytest.raises(ScriptError, match="interval"):
        validate_config({"name": "worker", "target": "dev"})


def test_bad_target_or_invalid_library_fails_before_activation(root):
    robot = make(root, DEVICE + DAEMON + target("typo"))
    with pytest.raises(ScriptError, match="Unknown Daemon target"):
        robot.active()
    assert robot.state == "Loaded" and not robot.registry.values()
    with pytest.raises(ScriptError, match="must be a driver"):
        make(root, "CREATE TABLE Vars(name String,value Number);INSERT INTO Vars(name,value) VALUES(x,1);"
                   + DAEMON + target("x")).active()
    with pytest.raises(ScriptError, match="dev"):
        make(root, LIB + DAEMON + target("Step")).active()


def test_no_foreground_scope_leak_and_serialized_calls(root, capsys):
    (root / "behavior.mt").write_text("@Reflex(Step)\ndev.value dev.delay dev.echo;\n$(level) 3 ?;\n@", encoding="utf-8")
    scalar = "CREATE TABLE Vars(name String, value Number);INSERT INTO Vars(name,value) VALUES(level,2);"
    with make(root, LIB + scalar + DEVICE + DAEMON + target("Step", interval=1)) as robot:
        worker = robot.registry["worker"]
        first = worker.wait_for_sample(timeout=2)
        assert first["v0"] == 2
        with robot.registry.session():
            from pymybot.hardware import Number
            robot.registry.override("level", Number("level", 99))
            assert worker.wait_for_sample(first["count"], timeout=2)["v0"] == 2
            outputs = robot.run("@Action\ndev.value dev.delay;\n$(level) 4;\n$(level) 4;\n@", backend="interpreter")
            assert [r["v0"] for r in outputs] == [99, 99]
        assert worker.wait_for_sample(first["count"], timeout=2)["v0"] == 2
    assert capsys.readouterr().out == ""


def test_hot_insert_cannot_silently_retarget_a_public_reflex(root):
    with make(root, DEVICE + LIB + DAEMON + target("Step")) as robot:
        worker = robot.registry["worker"]
        first = worker.wait_for_sample(timeout=2)
        with pytest.raises(ScriptError, match="shadow active Daemon"):
            robot.apply_sql("INSERT INTO Probe(name) VALUES('Step');")
        assert worker.wait_for_sample(first["count"], timeout=2)["v0"] == 3


def test_driver_error_latches_and_stop_does_not_publish_stale_data(root):
    (root / "Fail.lua").write_text('''
local n = 0
function build(d) return {result="OK"} end
function call(d)
    n = n + 1
    if n == 1 then return {result="ERR", code="NOT_READY"} end
    if n == 2 then return {v0=17} end
    return {result="ERR", message="failed after first sample"}
end
''', encoding="utf-8")
    with make(root, "CREATE TABLE Fail(name String);INSERT INTO Fail(name) VALUES(dev);" + DAEMON + target("dev")) as robot:
        worker = robot.registry["worker"]
        assert worker._done.wait(2)
        assert worker.slot.snapshot()["count"] == 1
        with pytest.raises(DriverError, match="failed after first sample"):
            worker.read()


def test_hot_target_insert_delete_and_reactivate(root):
    robot = make(root, DEVICE + DAEMON)
    with robot:
        robot.apply_sql(target("dev"))
        worker = robot.registry["worker"]
        worker.wait_for_sample(timeout=2)
        with pytest.raises(ScriptError):
            robot.apply_sql("DELETE FROM Probe WHERE name='dev';")
        robot.apply_sql("DELETE FROM Daemon WHERE name='worker';")
        assert worker._done.is_set()
        robot.apply_sql(target("dev"))
        assert robot.registry["worker"].wait_for_sample(timeout=2)["v0"] == 42
    with robot:
        assert robot.registry["worker"].wait_for_sample(timeout=2)["v0"] == 42


def test_agent_uses_pinned_structure_library_with_separate_action_directory(root):
    import asyncio
    from pymybot.agent_executor import RobotExecutor

    robot_path = root / "robot.sql"
    robot_path.write_text(DEVICE + LIB + DAEMON + target("Step"), encoding="utf-8")
    scripts = root / "scripts"
    scripts.mkdir()
    (scripts / "call.mt").write_text(CALL, encoding="utf-8")
    (scripts / "behavior.mt").write_text("@Reflex(Step)\ndev.value;\n900;\n@", encoding="utf-8")

    async def execute():
        executor = RobotExecutor(robot_path, module_paths=[root], scripts_dir=scripts, read_vars=["worker"])
        try:
            assert (await executor.start())["robot"] == "robot"
            (root / "behavior.mt").write_text("@Reflex(Step)\ndev.value;\n89;\n@", encoding="utf-8")
            sample = await executor.call("read_variables", {"names": ["worker"]})
            assert sample["data"]["worker"]["v0"] == 3
            assert "last" not in sample["data"]["worker"]
            reply = await executor.call("run_action_script", {"script": "call.mt"})
            assert reply["data"]["outputs"][0]["v0"] == 7
        finally:
            await executor.close()

    asyncio.run(execute())


def test_hot_action_invokes_reflex_and_failed_insert_never_ticks(root):
    with make(root, DEVICE + LIB + DAEMON) as robot:
        robot.apply_sql("CREATE TABLE Action(Step.amount Number);INSERT INTO Action(Step.amount) VALUES(5);")
        driver = robot.registry["dev"].runtime.driver
        assert driver.count == 1
        with pytest.raises(ScriptError, match="not defined"):
            robot.apply_sql(target("Step") + "INSERT INTO Action(Step.amount) VALUES('$(missing)');")
        assert driver.count == 1 and robot.registry.get("worker") is None


def test_teardown_does_not_destroy_an_uncooperative_driver_in_use(root):
    (root / "Block.py").write_text('''
import threading
class Driver:
    def __init__(self, ctx):
        self.started = threading.Event()
        self.release = threading.Event()
        self.closed = threading.Event()
    def build(self, data):
        return {"result":"OK"}
    def call(self, data):
        self.started.set()
        self.release.wait(4)
        return {"result":"OK"}
    def destroy(self, data):
        self.closed.set()
        return {"result":"OK"}
''', encoding="utf-8")
    robot = make(root, "CREATE TABLE Block(name String);INSERT INTO Block(name) VALUES(dev);" + DAEMON + target("dev"))
    robot.deactivate_grace_ms = 20
    robot.active()
    driver = robot.registry["dev"].runtime.driver
    try:
        assert driver.started.wait(2)
        robot.deactivate()
        assert not driver.closed.is_set()
        with pytest.raises(DriverError, match="still exiting"):
            robot.active()
    finally:
        driver.release.set()
        robot.deactivate()
    assert driver.closed.wait(2)
    robot._pending_teardown.join(2)
    assert not robot._pending_teardown.is_alive()


def test_stop_cancels_inflight_sleep_before_driver_destroy(root):
    (root / "behavior.mt").write_text("@Reflex(Step)\ndev.delay;\n10000;\n@", encoding="utf-8")
    with make(root, LIB + DEVICE + DAEMON + target("Step")) as robot:
        worker = robot.registry["worker"]
        driver = robot.registry["dev"].runtime.driver
        deadline = time.monotonic() + 2
        while not driver.busy and time.monotonic() < deadline:
            threading.Event().wait(0.005)
        assert driver.busy
        robot.deactivate_grace_ms = 500
    assert worker._done.is_set() and not driver.busy
    assert worker.slot.status == 0
