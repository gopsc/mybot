"""serve: stdio JSON-RPC session server — real subprocess for protocol/session, in-process for the agent."""
import asyncio
import io
import json
import os
from pathlib import Path
import queue
from types import SimpleNamespace
import shutil
import subprocess
import sys
import threading
import time

import pytest

from pymybot import serve
from pymybot.errors import BudgetExceeded

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_MODULES = ROOT / "tests" / "fixtures" / "assets" / "modules"
VIRTUAL_SQL = """
CREATE TABLE Timer(name String);
INSERT INTO Timer(name) VALUES('t0');
CREATE TABLE Relay(name String);
INSERT INTO Relay(name) VALUES('relay0');
CREATE TABLE dummy(name String);
INSERT INTO dummy(name) VALUES('dev');
"""
ACTION = "@Action\nrelay0.test dev.echo;\n7 9;\n@\n"
PHYSICAL_SQL = "CREATE TABLE I2C(name String,path String); INSERT INTO I2C(name,path) VALUES('bus','/dev/i2c-99');"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for key in list(os.environ):
        if key != "MYBOT_HOME" and key.startswith(("BOT4CJ_", "PYMYBOT_", "MYBOT_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("MYBOT_SESSION_LOG", "0")


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / "robot.sql").write_text(VIRTUAL_SQL, encoding="utf-8")
    (tmp_path / "physical.sql").write_text(PHYSICAL_SQL, encoding="utf-8")
    (tmp_path / "action.mt").write_text(ACTION, encoding="utf-8")
    (tmp_path / "dev2.mt").write_text("@Action\ndev2.echo;\n5;\n@\n", encoding="utf-8")
    (tmp_path / "long.mt").write_text("@Action\nt0.delay;\n20000;\n@\n", encoding="utf-8")
    (tmp_path / "warmup.mt").write_text("@Action\nt0.delay; 200;\n@\n", encoding="utf-8")
    shutil.copy(ROOT / "tests" / "fixtures" / "virt" / "bh1750_virt.sql", tmp_path / "bh1750.sql")
    return tmp_path


class Client:
    def __init__(self, cwd, *args):
        self.proc = subprocess.Popen([sys.executable, "-m", "pymybot", "serve", *args], cwd=cwd,
                                     env=dict(os.environ, PYTHONPATH=str(ROOT)), stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")
        self.lines = queue.Queue()
        self.raw = []
        self.stderr = []
        self.notes = []
        self.replies = {}
        self.seq = 0
        threading.Thread(target=self._pump, args=(self.proc.stdout, self.lines), daemon=True).start()
        threading.Thread(target=lambda: self.stderr.extend(self.proc.stderr), daemon=True).start()

    def _pump(self, stream, sink):
        for line in stream:
            self.raw.append(line)
            sink.put(line)
        sink.put(None)

    def write(self, text):
        self.proc.stdin.write(text + "\n")
        self.proc.stdin.flush()

    def send(self, method, params=None):
        self.seq += 1
        message = {"jsonrpc": "2.0", "id": self.seq, "method": method}
        if params is not None:
            message["params"] = params
        self.write(json.dumps(message))
        return self.seq

    def next(self, timeout=20):
        line = self.lines.get(timeout=timeout)
        assert line is not None, "server exited: " + "".join(self.stderr[-20:])
        return json.loads(line)

    def wait(self, ident, timeout=20):
        deadline = time.monotonic() + timeout
        while ident not in self.replies:
            message = self.next(max(0.01, deadline - time.monotonic()))
            if "id" in message and "method" not in message:
                self.replies[message["id"]] = message
            else:
                self.notes.append(message)
        return self.replies.pop(ident)

    def call(self, method, params=None, timeout=20):
        reply = self.wait(self.send(method, params), timeout)
        assert "result" in reply, reply
        return reply["result"]

    def error(self, method, params=None, timeout=20):
        reply = self.wait(self.send(method, params), timeout)
        assert "error" in reply, reply
        return reply["error"]

    def close(self, timeout=20):
        self.proc.stdin.close()
        code = self.proc.wait(timeout)
        return code


@pytest.fixture
def client_factory():
    clients = []

    def make(cwd, *args):
        clients.append(Client(cwd, *args))
        return clients[-1]
    yield make
    for client in clients:
        if client.proc.poll() is None:
            client.proc.kill()
            client.proc.wait()


def test_protocol_errors(workspace, client_factory):
    client = client_factory(workspace)
    info = client.call("initialize")
    assert info["protocol"] == serve.PROTOCOL and info["status"]["state"] == "Inactive"
    client.write("not json")
    assert client.next()["error"]["code"] == serve.PARSE_ERROR
    client.write('{"jsonrpc":"2.0","id":NaN,"method":"initialize"}')
    assert client.next()["error"]["code"] == serve.PARSE_ERROR
    client.write('{"jsonrpc":"2.0","id":1.5,"method":"initialize"}')
    assert client.next()["error"]["code"] == serve.INVALID_REQUEST
    client.write('{"id":5,"method":"initialize"}')
    assert client.next() == {"jsonrpc": "2.0", "id": 5, "error": {"code": serve.INVALID_REQUEST,
                                                               "message": "Invalid JSON-RPC 2.0 message"}}
    client.write('{"jsonrpc":"2.0","method":"nobody-answers-notifications"}')
    assert client.error("nope")["code"] == serve.METHOD_NOT_FOUND
    assert client.error("run", {})["code"] == serve.INVALID_PARAMS
    assert client.error("run", {"input": "action.mt", "timeout": 0})["code"] == serve.INVALID_PARAMS
    assert client.error("sample", {"name": "../x"})["code"] == serve.INVALID_PARAMS
    assert client.error("run", {"input": "action.mt"})["code"] == serve.WRONG_STATE
    assert client.error("apply-sql", {"sql": "DELETE FROM dummy;"})["code"] == serve.WRONG_STATE
    assert client.close() == 0


def test_gui_robot_owned_across_agent_turns_and_structure_switch(tmp_path, monkeypatch):
    pytest.importorskip("pydantic_ai")
    from pymybot import agent

    class ClientStub:
        async def close(self):
            pass

    class Conversation:
        def __init__(self, executor, *args, **kwargs):
            self.executor, self.events = executor, []

        async def ask(self, task):
            context = await self.executor.start()
            assert "hardware" in context, context
            assert self.executor._robot is owner._robot
            assert self.executor.owner_thread_id == owner.owner_thread_id
            result = await self.executor.call("read_variables", {"names": ["heartbeat"]})
            assert result["ok"], result
            return {"answer": task}

        async def close(self):
            await self.executor.close()

    monkeypatch.setattr(agent, "create_model", lambda cfg: (object(), ClientStub()))
    monkeypatch.setattr(agent, "AgentSession", Conversation)
    owner = None

    async def run():
        nonlocal owner
        server = serve.Server(io.StringIO(), threading.Event(), enable_session_log=False)
        demo = ROOT / "demos/daemon_reflex"
        params = dict(robot=str(demo / "robot.sql"), modulePaths=[str(demo / "modules")],
                      scriptsDir=str(demo), readVars=["heartbeat"], task="hello", model="test")
        cancel = threading.Event()
        server.requests[1] = {"hooks": [], "cancel": cancel}
        try:
            active = await server.m_gui_load(1, serve.Params(dict(params, generation=1)), cancel)
            assert active["state"] == "Active"
            owner = server.gui_executor
            rig = server.active_rig
            daemon = owner._robot.registry["heartbeat"]
            for _ in range(2):
                await server.m_agent_ask(1, serve.Params(params), cancel)
                server.agent["session"].executor.cancel()
                assert not owner.stop_event.is_set()
                await server.m_agent_reset(1, serve.Params({}), cancel)
                assert server.active_rig is rig and server.gui_executor is owner
                assert not daemon._done.is_set() and server.status()["state"] == "Active"
            with pytest.raises(serve.RpcError):
                await server.m_agent_ask(1, serve.Params(dict(params, allowHardware=True)), cancel)
            await server.m_gui_load(1, serve.Params(dict(params, generation=2)), cancel)
            assert daemon._done.is_set() and server.gui_executor is not owner
            with pytest.raises(serve.RpcError):
                await server.m_gui_load(1, serve.Params(dict(params, generation=1)), cancel)
            stopped = await server.m_abort(1, serve.Params({}), cancel)
            assert stopped["aborted"] and server.gui_executor is None
        finally:
            server.requests.clear()
            await server.shutdown()

    asyncio.run(run())


def test_gui_preload_loads_during_splash_and_gui_start_activates(tmp_path):
    demo = ROOT / "demos" / "sim_spider"
    robot = tmp_path / "spider.sql"
    shutil.copy(demo / "spider_sim.sql", robot)
    params = {"robot": str(robot),
              "modulePaths": [str(demo / "modules"), str(ROOT / "tests" / "fixtures" / "basic")]}

    async def run():
        server = serve.Server(io.StringIO(), threading.Event(), enable_session_log=False)
        cancel = threading.Event()
        server.requests[1] = {"hooks": [], "cancel": cancel}
        try:
            loaded = await server.m_gui_load(
                1, serve.Params(dict(params, generation=1, preload=True)), cancel)
            assert loaded["state"] == "Loaded"
            executor = server.gui_executor
            rig = server.active_rig
            assert executor is not None and not executor.status()["active"]
            assert executor._robot.state == "Loaded"
            # Loading is complete while the game itself has not started: the
            # simulator clock is still stopped at t = 0.
            await asyncio.sleep(0.15)
            assert rig.world.t == 0.0
            started = await server.m_gui_start(1, serve.Params({"generation": 1}), cancel)
            assert started["state"] == "Active"
            assert executor.status()["active"]
            assert executor._robot.state == "Active"
            await asyncio.sleep(0.15)
            assert rig.world.t > 0.0
        finally:
            server.requests.clear()
            await server.shutdown()

    asyncio.run(run())


def test_gui_run_moves_the_subscribed_simulator_and_cancel_keeps_it_active(tmp_path, client_factory):
    demo = ROOT / "demos" / "sim_spider"
    robot = tmp_path / "spider.sql"
    shutil.copy(demo / "spider_sim.sql", robot)
    motion = tmp_path / "move.mt"
    motion.write_text("@Action\ns1.A spk.delay;\n60 10000;\n@\n", encoding="utf-8")
    quick = tmp_path / "quick.mt"
    quick.write_text("@Action\ns1.A;\n45;\n@\n", encoding="utf-8")
    client = client_factory(tmp_path, "--no-agent")
    load = {"robot": str(robot), "generation": 1, "modulePaths": [str(demo / "modules"),
            str(ROOT / "tests" / "fixtures" / "basic")]}
    args = {"input": str(motion), "generation": 1, "timeout": 15, "parallelDepth": "path"}
    assert client.error("gui.run", args)["code"] == serve.WRONG_STATE
    client.call("gui.load", load)
    assert client.error("gui.run", dict(args, generation=2))["code"] == serve.WRONG_STATE
    wrong = client.error("gui.run", dict(args, structure=str(tmp_path / "other.sql")))
    assert "not the active structure" in wrong["message"]
    client.call("sim.subscribe", {"intervalMs": 16})
    while True:
        message = client.notes.pop(0) if client.notes else client.next()
        if message.get("method") == "sim.state":
            initial = message["params"]
            break
    running = client.send("gui.run", args)
    deadline = time.monotonic() + 8
    while True:
        message = client.next(max(0.01, deadline - time.monotonic()))
        assert message.get("id") != running, message
        if message.get("method") == "sim.state" and abs(message["params"]["joints"][0] - 60) < 3:
            assert message["params"]["scene_revision"] == initial["scene_revision"]
            assert abs(initial["joints"][0] - 60) > 3
            break
    assert client.error("gui.run", dict(args, input=str(quick)))["code"] == serve.BUSY
    client.write(json.dumps({"jsonrpc": "2.0", "method": "cancel", "params": {"id": running}}))
    assert client.wait(running, timeout=5)["error"]["code"] == serve.CANCELLED
    assert client.call("session.status")["generation"] == 1
    assert "outputs" in client.call("gui.run", dict(args, input=str(quick), structure=str(robot)))
    with robot.open("a", encoding="utf-8") as stream:
        stream.write("\n-- edited after activation\n")
    changed = client.error("gui.run", dict(args, input=str(quick)))
    assert "changed on disk" in changed["message"]
    client.call("gui.load", dict(load, generation=2, allowHardware=True))
    denied = client.error("gui.run", dict(args, generation=2, input=str(quick)))
    assert "Disable physical hardware" in denied["message"]
    assert client.close() == 0


def test_gui_camera_follow_turns_hero_while_action_script_is_busy(tmp_path, client_factory):
    hero = ROOT / "demos" / "sim_hero"
    client = client_factory(tmp_path, "--no-agent")
    load = {"robot": str(hero / "hero_sim.sql"),
            "world": str(ROOT / "demos" / "hero_world.toml"),
            "generation": 1,
            "modulePaths": [str(ROOT / "demos" / "sim_spider" / "modules"),
                            str(ROOT / "tests" / "fixtures" / "basic")]}
    state = client.call("gui.load", load)
    assert state["state"] == "Active"
    primary = state["instances"][0]
    assert any(rule["event"] == "camera_orbit" and rule["follow"]
               for rule in primary["rules"])
    client.call("sim.subscribe", {"intervalMs": 16})
    walk = hero / "scripts" / "walk.mt"
    args = {"input": str(walk), "generation": 1, "timeout": 15}
    running = client.send("gui.run", args)
    # gui.camera does not wait for the busy action worker and rotates the body.
    reply = client.call("gui.camera", {"generation": 1, "instance": "hero",
                                       "yaw": 90.0, "pitch": -8.0})
    assert reply["ok"] is True
    assert reply["yaw"] == pytest.approx(1.570796, abs=1e-5)
    deadline = time.monotonic() + 5
    while True:
        remaining = deadline - time.monotonic()
        assert remaining > 0, "did not receive the camera-facing pose"
        message = client.notes.pop(0) if client.notes else client.next(remaining)
        if message.get("method") == "sim.state":
            pose = message["params"]["pose"]
            if abs(pose["yaw"] - 1.5708) < 0.05:
                break
    # The action slot is still occupied by the infinite walk loop.
    assert client.error("gui.run", dict(args, timeout=5))["code"] == serve.BUSY
    assert client.error("gui.camera", {"generation": 9, "yaw": 0})["code"] == serve.WRONG_STATE
    wrong = client.error("gui.camera", {"generation": 1, "instance": "spider", "yaw": 0})
    assert wrong["code"] == serve.WRONG_STATE and "not bound" in wrong["message"]
    client.write(json.dumps({"jsonrpc": "2.0", "method": "cancel", "params": {"id": running}}))
    assert client.wait(running, timeout=5)["error"]["code"] == serve.CANCELLED
    assert client.close() == 0


def test_gui_move_drives_system_movement_while_action_script_is_busy(tmp_path, client_factory):
    hero = ROOT / "demos" / "sim_hero"
    # Local filesystem event scripts resolve beside the primary model file.
    shutil.copy(hero / "hero.toml", tmp_path / "hero.toml")
    (tmp_path / "hero").mkdir()
    for name in ("walk.mt", "stand.mt"):
        shutil.copy(hero / "scripts" / name, tmp_path / "hero" / name)
    world = tmp_path / "world.toml"
    world.write_text('spec_version = 1\nname = "hero-move"\nprimary = "hero"\n'
                     '[[instances]]\nid = "hero"\nmodel = "hero.toml"\n'
                     'position = [0.0, 0.88, 0.0]\n', encoding="utf-8")
    client = client_factory(tmp_path, "--no-agent")
    load = {"robot": str(hero / "hero_sim.sql"),
            "world": str(world),
            "generation": 1,
            "modulePaths": [str(ROOT / "demos" / "sim_spider" / "modules"),
                            str(ROOT / "tests" / "fixtures" / "basic")]}
    state = client.call("gui.load", load)
    assert state["state"] == "Active"
    primary = state["instances"][0]
    walk = next(rule for rule in primary["rules"] if rule.get("key") == "w")
    assert walk["move"] == {"forward": 0.6}
    assert walk["script"] == "hero/walk.mt"
    client.call("sim.subscribe", {"intervalMs": 16})
    args = {"input": str(hero / "scripts" / "walk.mt"), "generation": 1, "timeout": 15}
    running = client.send("gui.run", args)
    # gui.move does not wait for the busy action worker; simultaneous bindings
    # combine their logical vectors and release axes independently.
    reply = client.call("gui.move", {"generation": 1, "instance": "hero",
                                     "source": "key:w", "active": True, "forward": 0.6})
    assert reply["ok"] and reply["forward"] == pytest.approx(0.6)
    reply = client.call("gui.move", {"generation": 1, "instance": "hero",
                                     "source": "key:a", "active": True, "right": -0.3})
    assert reply["forward"] == pytest.approx(0.6)
    assert reply["right"] == pytest.approx(-0.3)
    reply = client.call("gui.move", {"generation": 1, "instance": "hero",
                                     "source": "key:w", "active": False})
    assert reply["forward"] == pytest.approx(0.0)
    assert reply["right"] == pytest.approx(-0.3)
    deadline = time.monotonic() + 6
    moved = None
    while moved is None:
        remaining = deadline - time.monotonic()
        assert remaining > 0, "system movement did not move the hero"
        message = client.notes.pop(0) if client.notes else client.next(remaining)
        if message.get("method") == "sim.state":
            pose = message["params"]["pose"]
            if abs(pose["x"]) + abs(pose["z"]) > 0.02:
                moved = pose
    reply = client.call("gui.move", {"generation": 1, "instance": "hero",
                                     "source": "key:a", "active": False})
    assert reply["forward"] == pytest.approx(0.0)
    assert reply["right"] == pytest.approx(0.0)
    assert client.error("gui.move", {"generation": 9, "source": "key:w", "active": True})["code"] == serve.WRONG_STATE
    wrong = client.error("gui.move", {"generation": 1, "instance": "missing",
                                      "source": "key:w", "active": True, "forward": 0.6})
    assert wrong["code"] == serve.WRONG_STATE
    client.write(json.dumps({"jsonrpc": "2.0", "method": "cancel", "params": {"id": running}}))
    assert client.wait(running, timeout=5)["error"]["code"] == serve.CANCELLED
    assert client.close() == 0


def test_gui_run_accepts_one_shot_event_vars(tmp_path, client_factory):
    """Camera/key bindings inject variables without changing the session's vars."""
    demo = ROOT / "demos" / "sim_spider"
    robot = tmp_path / "spider.sql"
    shutil.copy(demo / "spider_sim.sql", robot)
    script = tmp_path / "angle.mt"
    script.write_text("@Vars\nname value;\nANGLE 0;\n@\n@Action\ns1.A;\n$(ANGLE);\n@\n", encoding="utf-8")
    client = client_factory(tmp_path, "--no-agent")
    load = {"robot": str(robot), "generation": 1, "modulePaths": [str(demo / "modules"),
            str(ROOT / "tests" / "fixtures" / "basic")], "vars": {"ANGLE": "12"}}
    client.call("gui.load", load)
    args = {"input": str(script), "generation": 1, "timeout": 5}
    result = client.call("gui.run", dict(args, vars={"ANGLE": "37"}))
    assert result["outputs"] == [{"result": "OK"}]
    assert client.call("gui.run", args)["outputs"] == [{"result": "OK"}]
    bad = client.error("gui.run", dict(args, vars={"1bad": "37"}))
    assert "Unsafe identifier" in bad["message"]
    returncode = client.close()
    assert returncode == 0


def test_gui_model_event_runs_on_only_the_requested_live_instance(tmp_path, client_factory):
    demo = ROOT / "demos"
    client = client_factory(tmp_path, "--no-agent")
    load = {"robot": str(demo / "sim_fuxi" / "fuxi.sql"), "generation": 1,
            "world": str(demo / "instance_events_world.toml"),
            "modulePaths": [str(ROOT / "tests" / "fixtures" / "basic")]}
    state = client.call("gui.load", load)
    left, right, planter = state["instances"]
    assert [row["id"] for row in (left, right, planter)] == ["fuxi-left", "fuxi-right", "planter"]
    assert left["rules"] == right["rules"] and len(left["rules"]) == 3
    assert not planter["runnable"] and not planter["rules"]
    args = {"input": "pose.mt", "generation": 1, "timeout": 5, "vars": {"ANGLE": "135"}}
    assert "no active robot" in client.error("gui.run", dict(args, instance="planter"))["message"]
    assert "not bound" in client.error("gui.run", dict(args, instance="fuxi-right", input="other.mt"))["message"]
    assert client.error("gui.run", dict(args, instance="fuxi-right", generation=9))["code"] == serve.WRONG_STATE
    client.call("sim.subscribe", {"intervalMs": 16})

    def observe(predicate):
        deadline = time.monotonic() + 5
        while True:
            remaining = deadline - time.monotonic()
            assert remaining > 0, "did not receive expected live joint state"
            message = client.notes.pop(0) if client.notes else client.next(remaining)
            if message.get("method") == "sim.state" and predicate(message["params"]):
                return message["params"]

    client.call("gui.run", dict(args, instance="fuxi-right"))
    right_only = observe(lambda state: state["instance_joints"].get("fuxi-right", [0])[0] > 120)
    assert right_only["joints"][0] == pytest.approx(90)
    client.call("gui.run", dict(args, instance="fuxi-left", vars={"ANGLE": "115"}))
    both = observe(lambda state: state["joints"][0] > 110
                   and state["instance_joints"]["fuxi-right"][0] > 130)
    assert both["joints"][0] <= 115
    returncode = client.close()
    assert returncode == 0


def test_idle_fuxi_streams_time_for_tail_without_servo_changes(tmp_path, client_factory):
    demo = ROOT / "demos" / "sim_fuxi"
    client = client_factory(tmp_path, "--no-agent")
    client.call("gui.load", {"robot": str(demo / "fuxi.sql"), "generation": 1,
                             "world": str(demo / "fuxi.toml"),
                             "modulePaths": [str(ROOT / "tests" / "fixtures" / "basic")]})
    client.call("sim.subscribe", {"intervalMs": 40})
    frames = []
    deadline = time.monotonic() + 5
    while len(frames) < 3:
        remaining = deadline - time.monotonic()
        assert remaining > 0
        message = client.notes.pop(0) if client.notes else client.next(remaining)
        if message.get("method") == "sim.state" and message["params"]["scene"].get("timeAnimated"):
            frames.append(message["params"])
    assert frames[-1]["t"] > frames[0]["t"]
    assert frames[-1]["joints"] == frames[0]["joints"]


def test_gui_scene_streams_autonomous_joint_motion_without_a_player_script(tmp_path, client_factory):
    demo = ROOT / "demos" / "sim_spider"
    client = client_factory(tmp_path, "--no-agent")
    args = {"robot": str(demo / "spider_sim.sql"), "generation": 1,
            "world": str(demo.parent / "autonomous_fuxi_world.toml"),
            "modulePaths": [str(demo / "modules"), str(ROOT / "tests" / "fixtures" / "basic")]}
    assert client.call("gui.load", args)["state"] == "Active"
    client.call("sim.subscribe", {"intervalMs": 16})
    deadline = time.monotonic() + 7
    raised = settled = None
    while settled is None:
        remaining = deadline - time.monotonic()
        assert remaining > 0, "did not see autonomous wave and return"
        message = client.notes.pop(0) if client.notes else client.next(remaining)
        if message.get("method") != "sim.state":
            continue
        state = message["params"]
        angles = state.get("instance_joints", {})
        assert set(angles) == {"fuxi-left", "fuxi-right"}
        if min(joints[0] for joints in angles.values()) > 115:
            raised = state
        if raised is not None and max(joints[0] for joints in angles.values()) < 95:
            settled = state
    assert settled["scene_revision"] == raised["scene_revision"]
    assert settled["scene"] == raised["scene"]
    assert client.close() == 0


def test_session_public_reflex_and_target_daemon(tmp_path, client_factory):
    demo = ROOT / "demos" / "daemon_reflex"
    client = client_factory(tmp_path)
    info = client.call("session.activate", {"robot": str(demo / "robot.sql"),
                                            "modulePaths": [str(demo / "modules")]})
    assert {row["name"] for row in info["hardware"]} == {"counter", "heartbeat"}
    sampled = client.call("sample", {"name": "heartbeat", "count": 2})
    assert sampled["count"] == 2
    frames = [n["params"]["value"] for n in client.notes if n.get("method") == "sample"]
    assert frames[1]["last"]["v0"] > frames[0]["last"]["v0"]
    value = client.call("run", {"input": str(demo / "call.mt")})["outputs"][0]["v0"]
    assert value >= frames[1]["v0"] + 5
    inactive = client.call("session.deactivate")
    assert inactive["state"] == "Inactive"
    exit_code = client.close()
    assert exit_code == 0


def test_session_persists_hot_sql_until_deactivate(workspace, client_factory):
    client = client_factory(workspace)
    active = client.call("session.activate", {"robot": str(workspace / "robot.sql")})
    assert active["state"] == "Active" and {h["name"] for h in active["hardware"]} == {"t0", "relay0", "dev"}
    assert client.notes[-1]["method"] == "session" and client.notes[-1]["params"]["state"] == "Active"
    assert client.error("session.activate", {"robot": str(workspace / "robot.sql")})["code"] == serve.WRONG_STATE
    assert len(client.call("run", {"input": str(workspace / "action.mt")})["outputs"]) == 2
    assert client.error("run", {"input": str(workspace / "dev2.mt")})["code"] == serve.EXECUTION_ERROR
    applied = client.call("apply-sql", {"sql": "INSERT INTO dummy(name) VALUES('dev2');"})
    assert "dev2" in {h["name"] for h in applied["hardware"]}
    assert client.call("run", {"input": str(workspace / "dev2.mt")})["outputs"]
    assert client.call("session.deactivate")["state"] == "Inactive"
    assert client.error("run", {"input": str(workspace / "action.mt")})["code"] == serve.WRONG_STATE
    again = client.call("session.activate", {"robot": str(workspace / "robot.sql")})
    assert "dev2" not in {h["name"] for h in again["hardware"]}  # Hot SQL never writes the file.
    assert client.close() == 0


@pytest.mark.parametrize("method", ["abort", "session.abort"])
def test_abort_ends_the_session(workspace, client_factory, method):
    client = client_factory(workspace)
    client.call("session.activate", {"robot": str(workspace / "robot.sql")})

    receipt = client.call(method)
    assert receipt["state"] == "Aborted"
    assert receipt["aborted"] is True
    assert client.call("session.status")["state"] == "Inactive"
    assert client.error("run", {"input": str(workspace / "action.mt")})["code"] == serve.WRONG_STATE
    assert client.call(method)["aborted"] is False
    assert client.close() == 0


def test_session_activate_applies_var_bindings(workspace, client_factory):
    modules = workspace / "probe-modules"
    modules.mkdir()
    (modules / "Probe.lua").write_text('''
local mpath = (__mpath or dofile((os.getenv("BOT4CJ_MODULE_PATH") or "./modules"):match("[^:]+") .. "/lib/mpath.lua"))
dofile(mpath.resolve("lib/drv_common.lua"))
function build(data)
    if data.word ~= "bound" then return err("unbound word") end
    return {result = "OK"}
end
function call(data)
    return {result = "OK", word = data.word}
end
''', encoding="utf-8")
    structure = workspace / "bound.sql"
    structure.write_text("CREATE TABLE Alias(name String, alias String);"
                         "INSERT INTO Alias(name, alias) VALUES('word','default');"
                         "CREATE TABLE Probe(name String, word String);"
                         "INSERT INTO Probe(name, word) VALUES('p','$word');", encoding="utf-8")
    paths = [str(modules), str(ROOT / "modules")]
    client = client_factory(workspace)
    active = client.call("session.activate",
                         {"robot": str(structure), "modulePaths": paths, "vars": {"word": "bound"}})
    assert active["state"] == "Active"
    assert client.call("session.deactivate")["state"] == "Inactive"
    assert client.error("session.activate",
                        {"robot": str(structure), "modulePaths": paths, "vars": {"word": "other"}}
                        )["code"] == serve.EXECUTION_ERROR
    assert client.close() == 0


def test_sample_streams_and_cancel_keeps_daemons_alive(workspace, client_factory):
    client = client_factory(workspace)
    client.call("session.activate", {"robot": str(workspace / "bh1750.sql"),
                                     "modulePaths": [str(FIXTURE_MODULES)]})
    # The BH1750 driver needs a warm-up before publishing its first sample.
    client.call("run", {"input": "warmup.mt"})
    client.notes.clear()
    result = client.call("sample", {"name": "cl0", "count": 3, "intervalMs": 20})
    samples = [n["params"] for n in client.notes if n.get("method") == "sample"]
    assert result == {"name": "cl0", "count": 3}
    assert [s["index"] for s in samples] == [0, 1, 2] and all(s["value"]["result"] == "OK" for s in samples)
    counts = [s["value"]["count"] for s in samples]
    assert counts == sorted(set(counts))

    long_run = client.send("run", {"input": str(workspace / "long.mt")})
    time.sleep(0.5)
    assert client.error("sample", {"name": "cl0"})["code"] == serve.BUSY
    began = time.monotonic()
    client.write(json.dumps({"jsonrpc": "2.0", "method": "cancel", "params": {"id": long_run}}))
    reply = client.wait(long_run)
    assert reply["error"]["code"] == serve.CANCELLED and time.monotonic() - began < 5
    # Per-request cancel must not set the robot-wide stop that permanently ends daemons.
    assert client.call("sample", {"name": "cl0", "count": 2})["count"] == 2

    endless = client.send("sample", {"name": "cl0", "count": serve.MAX_SAMPLES, "intervalMs": 10})
    client.next()
    client.call("session.deactivate")
    assert client.wait(endless)["error"]["code"] == serve.CANCELLED
    assert client.close() == 0


class _ReadTarget:
    kind = "sensor"
    budget = None

    def __init__(self, read):
        self._read = read

    def read(self):
        return self._read()


class _ReadRegistry:
    def __init__(self, target):
        self.target = target

    def require(self, name):
        assert name == "cl0"
        return self.target

    def values(self):
        return [self.target]


def sample_robot(read):
    return SimpleNamespace(stop_event=threading.Event(),
                           registry=_ReadRegistry(_ReadTarget(read)))


def test_sample_rechecks_cancel_after_read():
    cancel = threading.Event()
    server = serve.Server(io.StringIO(), threading.Event())
    robot = sample_robot(lambda: (cancel.set(), {"result": "OK", "value": 1})[1])
    with pytest.raises(BudgetExceeded):
        server.sample(robot, "s1", "cl0", 1, 0, None, cancel)


def test_sample_rechecks_deadline_after_read():
    server = serve.Server(io.StringIO(), threading.Event())
    robot = sample_robot(lambda: (time.sleep(0.02), {"result": "OK", "value": 1})[1])
    with pytest.raises(BudgetExceeded):
        server.sample(robot, "s1", "cl0", 1, 0, 0.01, threading.Event())


def test_sample_rechecks_budget_before_reporting_last_of_multiple():
    calls = []

    def read():
        calls.append(1)
        if len(calls) == 3:
            time.sleep(0.02)
        return {"result": "OK", "value": 1}

    server = serve.Server(io.StringIO(), threading.Event())
    with pytest.raises(BudgetExceeded):
        server.sample(sample_robot(read), "s1", "cl0", 3, 0, 0.01, threading.Event())


def test_stdout_carries_only_protocol_and_eof_deactivates(workspace, client_factory):
    client = client_factory(workspace)
    client.call("session.activate", {"robot": str(workspace / "bh1750.sql")})
    client.call("run", {"input": str(ROOT / "tests" / "fixtures" / "virt" / "bh1750_virt.mt")}, timeout=60)
    assert client.close() == 0
    *protocol, final = [json.loads(line) for line in client.raw]
    assert all(message["jsonrpc"] == "2.0" for message in protocol)
    assert protocol[-1] == {"jsonrpc": "2.0", "method": "session",
                            "params": {"state": "Inactive", "busy": None, "agent": False}}
    assert final == {"ok": True, "command": "serve", "stopped": False}
    assert "VIRTUAL" in "".join(client.stderr)  # Lua driver output goes to stderr.


def test_physical_hardware_needs_explicit_permission(workspace, client_factory):
    client = client_factory(workspace)
    error = client.error("session.activate", {"robot": str(workspace / "physical.sql")})
    assert error["code"] == serve.EXECUTION_ERROR and "--allow-hardware" in error["message"]
    assert client.call("session.status")["state"] == "Inactive"
    assert client.close() == 0


def test_no_agent_disables_agent_methods(workspace, client_factory):
    client = client_factory(workspace, "--no-agent")
    assert client.call("initialize")["agent"] is False
    error = client.error("agent.ask", {"task": "hi", "robot": "robot.sql", "scriptsDir": "."})
    assert error["code"] == serve.METHOD_NOT_FOUND
    assert client.close() == 0


def test_shutdown_with_eof_closes_active_session(workspace, client_factory):
    client = client_factory(workspace, "--no-agent")
    client.call("session.activate", {"robot": str(workspace / "robot.sql")})
    assert client.call("shutdown") == {}
    assert client.close() == 0
    assert client.next() == {"jsonrpc": "2.0", "method": "session",
                             "params": {"state": "Inactive", "busy": None, "agent": False}}
    assert client.next() == {"ok": True, "command": "serve", "stopped": False}


def test_shutdown_without_closing_stdin_exits_cleanly(workspace, client_factory):
    """A parent may keep the pipe open after shutdown; the reader must not own a
    buffered-I/O lock at interpreter finalization."""
    client = client_factory(workspace, "--no-agent")
    assert client.call("shutdown") == {}
    assert client.proc.wait(20) == 0
    time.sleep(0.2)
    assert "Fatal Python error" not in "".join(client.stderr)
    client.close()


def test_eof_without_newline_processes_final_line(workspace, client_factory):
    client = client_factory(workspace, "--no-agent")
    client.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 99, "method": "initialize"}))
    client.proc.stdin.flush()
    client.proc.stdin.close()
    reply = client.wait(99, timeout=5)
    assert reply["result"]["protocol"] == 1
    assert client.proc.wait(10) == 0
    assert "Fatal Python error" not in "".join(client.stderr)


def test_invalid_utf8_line_is_reported_and_the_server_keeps_reading(workspace, client_factory):
    client = client_factory(workspace, "--no-agent")
    client.proc.stdin.buffer.write(b"\xff\xfe{bad}\n")
    client.proc.stdin.buffer.flush()
    error = client.next(timeout=5)
    assert error["id"] is None and error["error"]["code"] == serve.PARSE_ERROR
    info = client.call("initialize", timeout=5)
    assert info["protocol"] == serve.PROTOCOL
    assert client.close() == 0


def test_role_management_over_json_rpc(workspace, client_factory, monkeypatch):
    monkeypatch.setenv("MYBOT_HOME", str(workspace / "home"))
    client = client_factory(workspace)
    created = client.call("roles.create", {"name": "tech", "description": "Robot technician"})
    assert created["name"] == "tech" and created["history_turns"] == 0
    listed = client.call("roles.list")
    assert [item["name"] for item in listed["roles"]] == ["tech"]
    assert client.call("roles.show", {"name": "tech"})["prompts_dir"].endswith("prompts")
    assert client.call("roles.clear_history", {"name": "tech"})["history_turns"] == 0
    assert client.close() == 0


class Out:
    def __init__(self):
        self.lines = queue.Queue()

    def write(self, text):
        self.lines.put(json.loads(text))

    def flush(self):
        pass


def test_cancelled_confirm_notifies_client_and_ignores_late_approval():
    async def scenario():
        out = Out()
        server = serve.Server(out, threading.Event())
        try:
            task = asyncio.create_task(server.ask_client("confirm", {"tool": "run_action_script"}))
            request = await asyncio.to_thread(out.lines.get, True, 5)
            assert request["method"] == "confirm"
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert out.lines.get_nowait() == {"jsonrpc": "2.0", "method": "cancel",
                                              "params": {"id": request["id"]}}
            server.receive(json.dumps({"jsonrpc": "2.0", "id": request["id"],
                                       "result": {"approved": True}}), asyncio.get_running_loop())
            assert out.lines.empty()
            assert server.client_calls == {}
        finally:
            await server.shutdown()
    asyncio.run(scenario())


def test_confirm_timeout_notifies_client():
    async def scenario():
        out = Out()
        server = serve.Server(out, threading.Event())
        try:
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(server.ask_client("confirm", {"tool": "run_action_script"}), 0.02)
            request = out.lines.get_nowait()
            assert request["method"] == "confirm"
            assert out.lines.get_nowait() == {"jsonrpc": "2.0", "method": "cancel",
                                              "params": {"id": request["id"]}}
        finally:
            await server.shutdown()
    asyncio.run(scenario())


def test_shutdown_revokes_unanswered_confirm():
    async def scenario():
        out = Out()
        server = serve.Server(out, threading.Event())
        task = asyncio.create_task(server.ask_client("confirm", {"tool": "run_action_script"}))
        request = await asyncio.to_thread(out.lines.get, True, 5)
        assert request["method"] == "confirm"
        await server.shutdown()
        assert await task is None
        messages = []
        while not out.lines.empty():
            messages.append(out.lines.get_nowait())
        assert messages == [{"jsonrpc": "2.0", "method": "cancel", "params": {"id": request["id"]}}]
    asyncio.run(scenario())


class LifecycleGate:
    """An explicit async barrier, also usable from the robot owner thread."""
    def __init__(self):
        self.loop = asyncio.get_running_loop()
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def wait(self):
        self.entered.set()
        await self.release.wait()

    def wait_on_worker(self):
        asyncio.run_coroutine_threadsafe(self.wait(), self.loop).result(timeout=10)

    async def reached(self):
        await asyncio.wait_for(self.entered.wait(), 5)


class LifecycleHarness:
    """Real RPC dispatch/worker, fake resources: no Lua, hardware or model IO."""
    def __init__(self, workspace, monkeypatch):
        self.server = serve.Server(self, threading.Event())
        self.seq = 0
        self.replies = {}
        self.tasks = {}
        self.gates = {}
        self.errors = set()
        self.robots = []
        self.agents = []
        self.params = {"robot": str(workspace / "robot.sql"), "scriptsDir": str(workspace), "task": "test"}
        harness = self

        class FakeRobot:
            def __init__(self, *args, **kwargs):
                self.owner = threading.get_ident()
                assert self.owner != threading.main_thread().ident
                self.stop_event = threading.Event()
                self.tables = {}
                self.live = False
                self.closed = 0
                harness.robots.append(self)

            def phase(self, name):
                assert threading.get_ident() == self.owner
                if name in harness.gates:
                    harness.gates[name].wait_on_worker()
                if name in harness.errors:
                    raise RuntimeError("synthetic " + name)

            def active(self):
                self.live = True
                self.phase("activate")

            def _rows(self, tables):
                self.phase("metadata")
                return {}

            def run(self, *args, cancel, **kwargs):
                self.phase("run")
                if cancel.is_set():
                    raise serve.BudgetExceeded("Stop requested")
                return []

            def deactivate(self):
                try:
                    self.phase("deactivate")
                finally:
                    self.live = False
                    self.closed += 1

        class FakeSession:
            def __init__(self):
                self.executor = self
                self.events = []
                self.stopped = False
                self.closed = False

            def cancel(self):
                self.stopped = True

            async def abort(self):
                self.stopped = True
                return {"ok": True, "executed": False, "state": "completed",
                        "data": {"state": "Aborted", "aborted": True, "reason": "operator",
                                 "safe_failures": [], "destroy_failures": []}}

            async def ask(self, task):
                await harness.phase("ask")
                if self.stopped:
                    raise serve.AgentInterrupted("Stop requested")
                return {"output": "fake"}

            async def close(self):
                try:
                    await harness.phase("agent_close")
                finally:
                    self.closed = True

        class FakeClient:
            def __init__(self):
                self.closed = False

            async def close(self):
                try:
                    await harness.phase("client_close")
                finally:
                    self.closed = True

        async def open_agent(key):
            await self.phase("open")
            agent = {"session": FakeSession(), "client": FakeClient()}
            self.agents.append(agent)
            return agent

        monkeypatch.setattr(serve, "Robot", FakeRobot)
        monkeypatch.setattr(self.server, "open_agent", open_agent)

    def block(self, name):
        gate = self.gates[name] = LifecycleGate()
        return gate

    async def phase(self, name):
        if name in self.gates:
            await self.gates[name].wait()
        if name in self.errors:
            raise RuntimeError("synthetic " + name)

    def write(self, text):
        message = json.loads(text)
        if "id" in message:
            self.replies[message["id"]].set_result(message)

    def flush(self):
        pass

    def start(self, method, params=None):
        self.seq += 1
        ident = self.seq
        self.replies[ident] = asyncio.get_running_loop().create_future()
        before = set(self.server.tasks)
        self.server.receive(json.dumps({"jsonrpc": "2.0", "id": ident, "method": method,
                                       "params": self.params if params is None else params}),
                            asyncio.get_running_loop())
        self.tasks[ident] = (self.server.tasks - before).pop()
        return ident

    async def reply(self, ident):
        return await asyncio.wait_for(asyncio.shield(self.replies[ident]), 5)

    async def call(self, method, params=None):
        reply = await self.reply(self.start(method, params))
        assert "result" in reply, reply
        return reply["result"]

    async def error(self, method, code, params=None):
        reply = await self.reply(self.start(method, params))
        assert reply.get("error", {}).get("code") == code, reply

    async def check_free(self):
        await self.call("session.activate")
        await self.error("agent.ask", serve.WRONG_STATE)
        await self.call("session.deactivate")
        await self.call("agent.ask")
        await self.error("session.activate", serve.WRONG_STATE)
        await self.call("agent.reset")

    async def finish(self):
        self.errors.clear()
        for gate in self.gates.values():
            gate.release.set()
        await asyncio.wait_for(asyncio.gather(*self.tasks.values(), return_exceptions=True), 10)
        await asyncio.wait_for(self.server.shutdown(), 10)


def lifecycle_scenario(workspace, monkeypatch, scenario):
    async def run():
        harness = LifecycleHarness(workspace, monkeypatch)
        try:
            await scenario(harness)
        finally:
            await harness.finish()
    asyncio.run(run())


def test_owner_session_activation_blocks_agent(workspace, monkeypatch):
    async def scenario(h):
        gate = h.block("activate")
        active = h.start("session.activate")
        await gate.reached()
        assert (await h.call("session.status"))["busy"] == "session.activate"
        await h.error("agent.ask", serve.WRONG_STATE)
        await h.error("session.activate", serve.BUSY)
        assert not h.agents
        gate.release.set()
        assert "result" in await h.reply(active)
        await h.error("agent.ask", serve.WRONG_STATE)
    lifecycle_scenario(workspace, monkeypatch, scenario)


@pytest.mark.parametrize("phase", ["open", "ask", "agent_close", "client_close", "reconfigure"])
def test_owner_agent_transitions_block_session(workspace, monkeypatch, phase):
    async def scenario(h):
        if phase in {"agent_close", "client_close", "reconfigure"}:
            await h.call("agent.ask")
        gate = h.block("agent_close" if phase == "reconfigure" else phase)
        method = "agent.reset" if phase in {"agent_close", "client_close"} else "agent.ask"
        pending = h.start(method, {**h.params, "model": "changed"} if phase == "reconfigure" else None)
        await gate.reached()
        await h.call("session.status")  # The event loop remains responsive.
        await h.error("session.activate", serve.WRONG_STATE)
        await h.error("agent.ask", serve.BUSY)
        await h.error("agent.reset", serve.BUSY)
        assert not h.robots
        gate.release.set()
        assert "result" in await h.reply(pending)
        await h.call("agent.reset")
        await h.check_free()
    lifecycle_scenario(workspace, monkeypatch, scenario)


def test_abort_agent_closes_an_idle_conversation(workspace, monkeypatch):
    async def scenario(h):
        await h.call("agent.ask")
        receipt = await h.call("abort")
        assert receipt["agent"] is True and receipt["conversationClosed"] is True
        assert receipt["state"] == "Aborted"
        assert h.agents[0]["session"].closed and h.agents[0]["client"].closed
        await h.check_free()
    lifecycle_scenario(workspace, monkeypatch, scenario)


def test_owner_session_cleanup_blocks_new_owners(workspace, monkeypatch):
    async def scenario(h):
        await h.call("session.activate")
        gate = h.block("deactivate")
        first = h.start("session.deactivate")
        await gate.reached()
        second = h.start("session.deactivate")
        await h.error("agent.ask", serve.WRONG_STATE)
        await h.error("session.activate", serve.BUSY)
        await h.error("run", serve.BUSY, {"input": str(workspace / "action.mt")})
        assert not h.replies[second].done()
        assert not h.agents
        gate.release.set()
        assert (await h.reply(first))["result"]["state"] == "Inactive"
        assert (await h.reply(second))["result"]["state"] == "Inactive"
        assert h.robots[0].closed == 1
        await h.check_free()
    lifecycle_scenario(workspace, monkeypatch, scenario)


@pytest.mark.parametrize("cancel_kind", ["rpc", "deactivate", "task"])
def test_owner_activation_cancel_keeps_claim_until_rollback(workspace, monkeypatch, cancel_kind):
    async def scenario(h):
        activation = h.block("activate")
        cleanup = h.block("deactivate")
        pending = h.start("session.activate")
        await activation.reached()
        deactivation = None
        if cancel_kind == "deactivate":
            cancelled = asyncio.Event()
            h.server.requests[pending]["hooks"].append(cancelled.set)
            deactivation = h.start("session.deactivate")
            await asyncio.wait_for(cancelled.wait(), 5)
            assert not h.replies[deactivation].done()
        elif cancel_kind == "task":
            h.tasks[pending].cancel()
        else:
            h.server.cancel({"id": pending})
        await h.error("agent.ask", serve.WRONG_STATE)
        activation.release.set()
        await cleanup.reached()
        await h.error("agent.ask", serve.WRONG_STATE)
        await h.error("session.activate", serve.BUSY)
        cleanup.release.set()
        if cancel_kind == "task":
            with pytest.raises(asyncio.CancelledError):
                await h.tasks[pending]
        else:
            assert (await h.reply(pending))["error"]["code"] == serve.CANCELLED
        if deactivation:
            assert (await h.reply(deactivation))["result"]["state"] == "Inactive"
        assert h.robots[0].closed == 1 and not h.robots[0].live
        await h.check_free()
    lifecycle_scenario(workspace, monkeypatch, scenario)


@pytest.mark.parametrize("phase", ["activate", "metadata", "deactivate", "open"])
def test_owner_exception_releases_after_cleanup(workspace, monkeypatch, phase):
    async def scenario(h):
        if phase == "deactivate":
            await h.call("session.activate")
        h.errors.add(phase)
        method = "agent.ask" if phase == "open" else "session.deactivate" if phase == "deactivate" else "session.activate"
        await h.error(method, serve.EXECUTION_ERROR)
        assert all(not robot.live and robot.closed == 1 for robot in h.robots)
        h.errors.clear()
        await h.check_free()
    lifecycle_scenario(workspace, monkeypatch, scenario)


@pytest.mark.parametrize("cancel_kind", ["rpc", "task"])
@pytest.mark.parametrize("phase", ["open", "ask"])
def test_owner_agent_cancel_closes_before_reopen(workspace, monkeypatch, phase, cancel_kind):
    pytest.importorskip("pydantic_ai")

    async def scenario(h):
        gate = h.block(phase)
        cleanup = h.block("agent_close")
        pending = h.start("agent.ask")
        await gate.reached()
        if cancel_kind == "task":
            h.tasks[pending].cancel()
        else:
            h.server.cancel({"id": pending})
        await h.error("session.activate", serve.WRONG_STATE)
        gate.release.set()
        await cleanup.reached()
        await h.error("session.activate", serve.WRONG_STATE)
        await h.error("agent.ask", serve.BUSY)
        cleanup.release.set()
        if cancel_kind == "task":
            with pytest.raises(asyncio.CancelledError):
                await h.tasks[pending]
        else:
            assert (await h.reply(pending))["error"]["code"] == serve.CANCELLED
        assert all(resource.closed for resource in h.agents[0].values())
        await h.check_free()
    lifecycle_scenario(workspace, monkeypatch, scenario)


@pytest.mark.parametrize("phase", ["ask", "agent_close", "client_close"])
def test_owner_agent_failure_cleanup_is_exclusive(workspace, monkeypatch, phase):
    pytest.importorskip("pydantic_ai")

    async def scenario(h):
        h.errors.add(phase)
        cleanup = h.block("client_close")
        if phase == "ask":
            pending = h.start("agent.ask")
        else:
            await h.call("agent.ask")
            pending = h.start("agent.reset")
        await cleanup.reached()
        await h.error("session.activate", serve.WRONG_STATE)
        await h.error("agent.ask", serve.BUSY)
        cleanup.release.set()
        reply = await h.reply(pending)
        assert "error" in reply if phase == "ask" else "result" in reply
        assert all(resource.closed for resource in h.agents[0].values())
        h.errors.clear()
        await h.check_free()
    lifecycle_scenario(workspace, monkeypatch, scenario)


def test_owner_deactivate_waits_for_cancelled_run(workspace, monkeypatch):
    async def scenario(h):
        await h.call("session.activate")
        running = h.block("run")
        cleanup = h.block("deactivate")
        pending = h.start("run", {"input": str(workspace / "action.mt")})
        await running.reached()
        await h.error("agent.ask", serve.WRONG_STATE)
        await h.error("run", serve.BUSY, {"input": str(workspace / "action.mt")})
        cancelled = asyncio.Event()
        h.server.requests[pending]["hooks"].append(cancelled.set)
        deactivation = h.start("session.deactivate")
        await asyncio.wait_for(cancelled.wait(), 5)
        await h.error("agent.ask", serve.WRONG_STATE)
        assert not cleanup.entered.is_set()
        running.release.set()
        await cleanup.reached()
        await h.error("agent.ask", serve.WRONG_STATE)
        assert (await h.reply(pending))["error"]["code"] == serve.CANCELLED
        cleanup.release.set()
        assert "result" in await h.reply(deactivation)
        await h.check_free()
    lifecycle_scenario(workspace, monkeypatch, scenario)


@pytest.mark.parametrize("phase", ["deactivate", "agent_close", "client_close"])
def test_owner_cleanup_survives_repeated_task_cancel(workspace, monkeypatch, phase):
    async def scenario(h):
        session = phase == "deactivate"
        await h.call("session.activate" if session else "agent.ask")
        gate = h.block(phase)
        pending = h.start("session.deactivate" if session else "agent.reset")
        await gate.reached()
        for _ in range(2):
            h.tasks[pending].cancel()
            await h.error("agent.ask" if session else "session.activate", serve.WRONG_STATE)
            assert not h.tasks[pending].done()
        gate.release.set()
        with pytest.raises(asyncio.CancelledError):
            await h.tasks[pending]
        if session:
            assert h.robots[0].closed == 1
        else:
            assert all(resource.closed for resource in h.agents[0].values())
        await h.check_free()
    lifecycle_scenario(workspace, monkeypatch, scenario)


@pytest.mark.parametrize("owner", ["session", "agent"])
def test_owner_cleanup_survives_cancellation_before_task_starts(workspace, monkeypatch, owner):
    async def scenario(h):
        await h.call("session.activate" if owner == "session" else "agent.ask")
        create_task = asyncio.create_task
        interrupted = []
        def cancel_first_cleanup(coro, *args, **kwargs):
            task = create_task(coro, *args, **kwargs)
            if not interrupted and coro.cr_code.co_name == ("_deactivate" if owner == "session" else "close"):
                interrupted.append(task)
                task.cancel()
            return task
        monkeypatch.setattr(asyncio, "create_task", cancel_first_cleanup)
        pending = h.start("session.deactivate" if owner == "session" else "agent.reset")
        with pytest.raises(asyncio.CancelledError):
            await h.tasks[pending]
        assert interrupted
        if owner == "session":
            assert h.robots[0].closed == 1
        else:
            assert all(resource.closed for resource in h.agents[0].values())
        assert h.server.owner is None and h.server.robot is None and h.server.agent is None
        await h.check_free()
    lifecycle_scenario(workspace, monkeypatch, scenario)


def test_owner_cleanup_survives_inner_and_outer_task_cancellation(workspace, monkeypatch):
    async def scenario(h):
        await h.call("session.activate")
        running = h.block("run")
        cleanup = h.block("deactivate")
        operation = h.start("run", {"input": str(workspace / "action.mt")})
        await running.reached()
        waiting = asyncio.Event()
        wait_idle = h.server.robot_idle.wait
        async def wait_for_idle():
            waiting.set()
            await wait_idle()
        monkeypatch.setattr(h.server.robot_idle, "wait", wait_for_idle)
        deactivation = h.start("session.deactivate")
        await asyncio.wait_for(waiting.wait(), 5)
        inner = h.server.deactivating
        h.tasks[operation].cancel()
        h.tasks[deactivation].cancel()
        inner.cancel()
        await asyncio.sleep(0)
        assert h.server.owner == "session" and h.server.robot is not None
        assert not inner.done()
        await h.error("agent.ask", serve.WRONG_STATE)
        running.release.set()
        await cleanup.reached()
        assert h.server.owner == "session"
        cleanup.release.set()
        await asyncio.gather(h.tasks[operation], h.tasks[deactivation], inner, return_exceptions=True)
        assert h.robots[0].closed == 1 and not h.robots[0].live
        assert h.server.owner is None and h.server.robot is None
        await h.check_free()
    lifecycle_scenario(workspace, monkeypatch, scenario)


@pytest.mark.parametrize("failure", ["error", "task_cancel"])
def test_owner_run_failure_keeps_session_but_releases_operation(workspace, monkeypatch, failure):
    async def scenario(h):
        await h.call("session.activate")
        gate = h.block("run")
        pending = h.start("run", {"input": str(workspace / "action.mt")})
        await gate.reached()
        if failure == "error":
            h.errors.add("run")
        else:
            h.tasks[pending].cancel()
        await h.error("agent.ask", serve.WRONG_STATE)
        gate.release.set()
        expected = serve.EXECUTION_ERROR if failure == "error" else serve.CANCELLED
        assert (await h.reply(pending))["error"]["code"] == expected
        h.errors.clear()
        assert (await h.call("session.status"))["busy"] is None
        assert not h.robots[0].stop_event.is_set()
        await h.call("run", {"input": str(workspace / "action.mt")})
        await h.error("agent.ask", serve.WRONG_STATE)
        await h.call("session.deactivate")
        await h.check_free()
    lifecycle_scenario(workspace, monkeypatch, scenario)


@pytest.mark.parametrize("constructor", ["executor", "session"])
def test_owner_real_open_agent_cleans_partial_construction(workspace, monkeypatch, constructor):
    pytest.importorskip("pydantic_ai")
    from pymybot import agent as agent_module, agent_executor

    async def scenario(h):
        gate = h.block("client_close")
        closed = []

        class FakeClient:
            async def close(self):
                await h.phase("client_close")
                closed.append("client")

        class FakeExecutor:
            def __init__(self, *args, **kwargs):
                if constructor == "executor":
                    raise RuntimeError("synthetic executor construction")

            async def close(self):
                closed.append("executor")

        def fail_session(*args, **kwargs):
            raise RuntimeError("synthetic session construction")

        monkeypatch.setattr(agent_module, "create_model", lambda config: (object(), FakeClient()))
        monkeypatch.setattr(agent_module, "AgentSession", fail_session)
        monkeypatch.setattr(agent_executor, "RobotExecutor", FakeExecutor)
        fake_open = h.server.open_agent
        monkeypatch.setattr(h.server, "open_agent", serve.Server.open_agent.__get__(h.server))
        pending = h.start("agent.ask")
        await gate.reached()
        await h.error("session.activate", serve.WRONG_STATE)
        await h.error("agent.ask", serve.BUSY)
        gate.release.set()
        assert (await h.reply(pending))["error"]["code"] == serve.EXECUTION_ERROR
        assert closed == (["executor", "client"] if constructor == "session" else ["client"])
        monkeypatch.setattr(h.server, "open_agent", fake_open)
        await h.check_free()
    lifecycle_scenario(workspace, monkeypatch, scenario)


@pytest.mark.parametrize("owner", ["session", "agent"])
def test_owner_eof_waits_for_initialization_and_cleanup(workspace, monkeypatch, owner):
    pytest.importorskip("pydantic_ai")

    async def scenario(h):
        gate = h.block("activate" if owner == "session" else "open")
        cleanup = h.block("deactivate" if owner == "session" else "agent_close")
        pending = h.start("session.activate" if owner == "session" else "agent.ask")
        await gate.reached()
        cancelled = asyncio.Event()
        h.server.requests[pending]["hooks"].append(cancelled.set)
        lines = asyncio.Queue()
        serving = asyncio.create_task(h.server.serve(lines))
        try:
            lines.put_nowait(None)
            await asyncio.wait_for(cancelled.wait(), 5)
            await h.error("session.activate", serve.BUSY)
            await h.error("agent.ask", serve.BUSY)
            gate.release.set()
            await cleanup.reached()
            assert not serving.done()
            cleanup.release.set()
            await asyncio.wait_for(serving, 5)
            assert (await h.reply(pending))["error"]["code"] == serve.CANCELLED
            assert h.server.owner is None
            assert h.server.robot is None and h.server.agent is None
        finally:
            gate.release.set()
            cleanup.release.set()
            await asyncio.wait_for(serving, 5)
    lifecycle_scenario(workspace, monkeypatch, scenario)


def test_agent_tool_approval_round_trip(workspace, monkeypatch):
    pytest.importorskip("pydantic_ai")
    from pydantic_ai import models
    from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
    from pydantic_ai.models.function import DeltaToolCall, FunctionModel
    import pymybot.agent as agent_module

    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", False)

    def make_model():
        responses = iter([[ToolCallPart("run_action_script", {"script": "action.mt"}, "c1")], [TextPart("完成")]])

        async def respond(messages, info):
            return ModelResponse(parts=next(responses))

        async def stream(messages, info):
            for part in next(responses):
                if isinstance(part, TextPart):
                    yield part.content
                else:
                    yield {0: DeltaToolCall(name=part.tool_name, json_args=json.dumps(part.args),
                                            tool_call_id=part.tool_call_id)}
        return FunctionModel(respond, stream_function=stream)

    class FakeClient:
        async def close(self):
            pass

    monkeypatch.setattr(agent_module, "create_model", lambda config: (make_model(), FakeClient()))
    params = {"task": "执行动作", "robot": str(workspace / "robot.sql"), "scriptsDir": str(workspace),
              "model": "openai:fake", "modulePaths": [str(FIXTURE_MODULES)]}

    async def scenario():
        out = Out()
        server = serve.Server(out, threading.Event())
        lines = asyncio.Queue()
        task = asyncio.create_task(server.serve(lines))

        def put(message):
            lines.put_nowait(json.dumps({"jsonrpc": "2.0", **message}))

        async def until(ident, approve=None):
            seen = []
            while True:
                message = await asyncio.to_thread(out.lines.get, True, 20)
                if message.get("method") == "confirm":
                    assert message["params"]["tool"] == "run_action_script"
                    put({"id": message["id"], "result": {"approved": approve}})
                elif message.get("id") == ident:
                    return message, seen
                else:
                    seen.append(message)

        put({"id": 1, "method": "agent.ask", "params": params})
        reply, seen = await until(1, approve=True)
        assert reply["result"]["output"] == "完成"
        assert reply["result"]["tool_events"] == [{"tool": "run_action_script", "ok": True,
                                                   "executed": True, "state": "completed"}]
        assert any(m.get("method") == "agent.event" and m["params"]["event"]["type"] == "tool_call" for m in seen)

        put({"id": 2, "method": "session.activate", "params": {"robot": params["robot"]}})
        reply, _ = await until(2)
        assert reply["error"]["code"] == serve.WRONG_STATE
        put({"id": 3, "method": "agent.reset"})
        assert (await until(3))[0]["result"]["agent"] is False

        put({"id": 4, "method": "agent.ask", "params": params})
        reply, _ = await until(4, approve=False)
        assert reply["result"]["tool_events"][0]["executed"] is False
        lines.put_nowait(None)
        await task
        assert server.agent is None and server.robot is None

    asyncio.run(scenario())


def test_agent_ask_forwards_context_summary_settings(workspace, monkeypatch):
    """The GUI's 模型与预算 summary settings must reach AgentConfig.

    serve derives the conversation identity from an explicit whitelist; when the
    three summary fields were missing, AgentConfig kept summarize off, so
    over-budget history was pruned turn by turn instead of being summarized.
    """
    captured = {}

    class FakeSession:
        def __init__(self):
            self.executor = SimpleNamespace(cancel=lambda: None)
            self.events = []

        async def ask(self, task):
            return {"output": "ok"}

        async def close(self):
            pass

    class FakeClient:
        async def close(self):
            pass

    async def open_agent(key):
        captured.update(key)
        return {"session": FakeSession(), "client": FakeClient()}

    async def scenario():
        out = Out()
        server = serve.Server(out, threading.Event())
        monkeypatch.setattr(server, "open_agent", open_agent)
        lines = asyncio.Queue()
        task = asyncio.create_task(server.serve(lines))

        def put(message):
            lines.put_nowait(json.dumps({"jsonrpc": "2.0", **message}))

        async def reply(ident):
            while True:
                message = await asyncio.to_thread(out.lines.get, True, 20)
                if message.get("id") == ident:
                    return message

        params = {"task": "hi", "robot": str(workspace / "robot.sql"), "scriptsDir": str(workspace),
                  "maxContextTokens": 32768, "summarizeContext": True,
                  "summaryTargetTokens": 2048, "summaryKeepRecentTurns": 3,
                  "parallelDepth": "path", "parallelYield": "action", "parallelWait": "timer"}
        put({"id": 1, "method": "agent.ask", "params": params})
        assert (await reply(1))["result"]["output"] == "ok"

        # Out-of-range values are rejected while parsing, before any owner is claimed.
        put({"id": 2, "method": "agent.ask", "params": {**params, "summaryTargetTokens": 99}})
        assert (await reply(2))["error"]["code"] == serve.INVALID_PARAMS

        put({"id": 3, "method": "agent.ask", "params": {**params, "parallelWait": "invalid"}})
        assert (await reply(3))["error"]["code"] == serve.INVALID_PARAMS
        lines.put_nowait(None)
        await task

    asyncio.run(scenario())
    assert (captured["parallelDepth"], captured["parallelYield"], captured["parallelWait"]) == ("path", "action", "timer")
    assert captured["summarizeContext"] is True
    assert captured["summaryTargetTokens"] == 2048
    assert captured["summaryKeepRecentTurns"] == 3


def test_open_agent_wires_workspace_shell_and_file_write_grants(monkeypatch, tmp_path):
    pytest.importorskip("pydantic_ai")
    import io

    from pymybot import agent as agent_module, agent_executor

    calls = {}

    class FakeClient:
        async def close(self):
            pass

    class FakeExecutor:
        def __init__(self, *args, **kwargs):
            calls["executor"] = kwargs

        async def close(self):
            pass

    class FakeSession:
        def __init__(self, executor, model, config, **kwargs):
            calls["config"] = config
            calls["session"] = kwargs

        async def close(self):
            pass

    monkeypatch.setattr(agent_module, "create_model", lambda config: (object(), FakeClient()))
    monkeypatch.setattr(agent_executor, "RobotExecutor", FakeExecutor)
    monkeypatch.setattr(agent_module, "AgentSession", FakeSession)

    server = serve.Server(io.StringIO(), threading.Event())
    robot_path = tmp_path / "robot.sql"
    robot_path.write_text("CREATE TABLE Dummy (name String);\n", encoding="utf-8")
    key = {
        "robot": str(robot_path), "modulePaths": [], "cameraSrcDir": "", "scriptsDir": "scripts",
        "skillsDir": "", "model": "", "baseUrl": "", "apiKeyEnv": "", "readVars": [],
        "cameraVars": [], "allowActions": False, "allowHardware": False, "vars": {},
        "parallelDepth": "path", "parallelYield": "action", "parallelWait": "timer",
        "timeout": 10, "maxRequests": 1, "maxToolCalls": 1, "historyTurns": 6,
        "maxHistoryBytes": 65536, "maxContextTokens": 32768, "contextReserveTokens": 1024,
        "summarizeContext": True, "summaryTargetTokens": 2048, "summaryKeepRecentTurns": 3,
        "mcpConfig": "", "allowMcpTools": False,
        "workspaceDir": str(tmp_path), "enableShell": True, "allowShell": True,
        "allowFileWrites": True,
    }
    asyncio.run(server.open_agent(key))
    assert calls["executor"]["workspace_dir"] == tmp_path.absolute()
    assert calls["executor"]["enable_shell"] is True
    assert {k: calls["executor"][k] for k in ("parallel_depth", "parallel_yield", "parallel_wait")} == {
        "parallel_depth": "path", "parallel_yield": "action", "parallel_wait": "timer"}
    assert server._device_key(key) == server._device_key({**key, "parallelWait": "blocking"})
    assert calls["config"].allow_shell is True and calls["config"].allow_file_writes is True
    assert calls["config"].history_bytes == 65536
    assert calls["config"].max_context_tokens == 32768
    assert calls["config"].context_reserve_tokens == 1024
    assert calls["config"].context_summarize is True
    assert calls["config"].summary_target_tokens == 2048
    assert calls["config"].summary_keep_recent_turns == 3
    assert calls["session"]["workspace"] is True
    assert calls["session"]["enable_shell"] is True

    with pytest.raises(agent_module.AgentConfigurationError):
        asyncio.run(server.open_agent({**key, "workspaceDir": "", "enableShell": True}))
    # Summarizing needs the context cap it compresses against.
    with pytest.raises(agent_module.AgentConfigurationError):
        asyncio.run(server.open_agent({**key, "maxContextTokens": None}))
