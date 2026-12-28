"""Exercise request cancellation over actual MCP stdio with software-only drivers."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
import queue
import subprocess
import sys
import threading
import time

import pytest
from conftest import FIXTURE_ASSETS, ROOT

pytest.importorskip("mcp")

# Hold the owner thread just after a real software timer or read, before the
# executor can issue its receipt. Count dispatches across process restarts.
SERVER = """
from pathlib import Path
import time
from pymybot.cli import main
from pymybot.robot import Robot

def pause(operation):
    def paused(robot, *args, **kwargs):
        with Path("calls").open("a") as log:
            print(operation.__name__, file=log)
        result = operation(robot, *args, **kwargs)
        Path("waiting").touch()
        cancel = kwargs.get("cancel")
        deadline = time.monotonic() + 20
        while not Path("release").exists():
            if robot.stop_event.is_set() or (cancel is not None and cancel.is_set()):
                break
            assert time.monotonic() < deadline, "test never released owner"
            time.sleep(0.01)
        return result
    return paused

Robot.run = pause(Robot.run)
Robot.query_sql = pause(Robot.query_sql)
raise SystemExit(main())
"""


class Peer:
    """Use explicit request IDs so the client can cancel one pending call."""

    def __init__(self, process):
        self.process = process
        self.messages = queue.Queue()
        self.cancelled = set()
        self.sequence = 0
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.process.stdout:
            self.messages.put(line)
        self.messages.put(None)

    def send(self, method, **params):
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if not method.startswith("notifications/"):
            self.sequence += 1
            message["id"] = self.sequence
        print(json.dumps(message), file=self.process.stdin, flush=True)
        return message.get("id")

    def receive(self, ident):
        while True:
            line = self.messages.get(timeout=20)
            assert line, "MCP server exited before responding"
            response = json.loads(line)
            # SDK 1.x may reply to the cancelled request with an error.
            if response.get("id") in self.cancelled:
                assert "error" in response, response
                self.cancelled.remove(response["id"])
                continue
            assert response.get("id") == ident and "result" in response, response
            return response["result"]

    def start(self, name, **arguments):
        return self.send("tools/call", name=name, arguments=arguments)

    def call(self, name, **arguments):
        return self.receive(self.start(name, **arguments))["structuredContent"]

    def cancel(self, ident):
        # Round trips on either side ensure the request has reached the server
        # and that cancellation has been processed before the owner is released.
        self.receive(self.send("ping"))
        self.cancelled.add(ident)
        self.send("notifications/cancelled", requestId=ident, reason="test")
        self.receive(self.send("ping"))


@contextmanager
def server(tmp_path):
    command = [sys.executable, "-c", SERVER, "mcp", "--source", "filesystem",
               "--robot", str(FIXTURE_ASSETS / "robots/relay-test.sql"),
               "--module-path", str(FIXTURE_ASSETS / "modules"),
               "--scripts-dir", str(FIXTURE_ASSETS / "scripts"), "--allow-execution"]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MYBOT_", "BOT4CJ_"))}
    paths = env.get("PYTHONPATH", "").split(os.pathsep)
    env.update(MYBOT_SESSION_LOG="0", MYBOT_HOME=str(tmp_path / "home"),
               PYTHONPATH=os.pathsep.join([str(ROOT), *(os.path.abspath(p) for p in paths if p)]))
    with subprocess.Popen(command, cwd=tmp_path, env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, encoding="utf-8") as process:
        try:
            peer = Peer(process)
            peer.receive(peer.send("initialize", protocolVersion="2025-11-25", capabilities={},
                                   clientInfo={"name": "test", "version": "1"}))
            peer.send("notifications/initialized")
            yield peer
        finally:
            (tmp_path / "release").touch()
            process.stdin.close()
            try:
                assert process.wait(timeout=10) == 0
            except subprocess.TimeoutExpired:
                process.kill()
                raise


def wait_for_owner(tmp_path):
    deadline = time.monotonic() + 15
    while not (tmp_path / "waiting").exists():
        assert time.monotonic() < deadline, "owner never reached the test barrier"
        time.sleep(0.01)


@pytest.mark.parametrize("queued", ["list_hardware", "run_action_script", "deactivate"])
def test_cancel_queued_tool_preserves_running_action(tmp_path, queued):
    with server(tmp_path) as peer:
        running = peer.start("run_action_script", script="relay-test.mt")
        wait_for_owner(tmp_path)
        args = {"script": "relay-test.mt"} if queued == "run_action_script" else {}
        peer.cancel(peer.start(queued, **args))
        (tmp_path / "release").touch()
        receipt = peer.receive(running)["structuredContent"]
        assert receipt["ok"] and receipt["state"] == "completed"
        assert receipt["data"]["outputs"][-1]["slept"] == 1
        assert peer.call("list_hardware")["ok"]
        assert peer.call("get_status")["data"]["state"] == "active"
    assert (tmp_path / "calls").read_text().splitlines() == ["run"]


def test_cancel_running_read_keeps_session_usable(tmp_path):
    with server(tmp_path) as peer:
        reading = peer.start("query_sql", sql="SHOW TABLES;")
        wait_for_owner(tmp_path)
        peer.cancel(reading)
        (tmp_path / "release").touch()
        assert peer.call("list_hardware")["ok"]
        assert peer.call("get_status")["data"]["state"] == "loaded"


def test_queue_delay_counts_against_action_deadline(tmp_path):
    with server(tmp_path) as peer:
        reading = peer.start("query_sql", sql="SHOW TABLES;")
        wait_for_owner(tmp_path)
        queued = peer.start("run_action_script", script="relay-test.mt", timeout=0.01)
        peer.receive(peer.send("ping"))
        time.sleep(0.05)
        (tmp_path / "release").touch()
        assert peer.receive(reading)["structuredContent"]["ok"]
        rejected = peer.receive(queued)["structuredContent"]
        assert rejected["state"] == "not_executed" and rejected["error"]["type"] == "BudgetExceeded"
        assert peer.call("list_hardware")["ok"]
    assert (tmp_path / "calls").read_text().splitlines() == ["query_sql"]


def test_invalid_frame_is_discarded_without_dropping_the_connection(tmp_path):
    with server(tmp_path) as peer:
        peer.process.stdin.buffer.write(b"\xff\n")
        peer.process.stdin.buffer.flush()
        assert peer.call("list_hardware")["ok"]


def assert_clean_reconnect(tmp_path):
    with server(tmp_path) as peer:
        assert peer.call("get_status")["data"]["last_receipt"] is None
        assert peer.call("list_hardware")["ok"]
    assert (tmp_path / "calls").read_text().splitlines() == ["run"]


def test_cancel_dispatched_action_faults_without_replay(tmp_path):
    with server(tmp_path) as peer:
        running = peer.start("run_action_script", script="relay-test.mt")
        wait_for_owner(tmp_path)
        peer.cancel(running)
        (tmp_path / "release").touch()
        deadline = time.monotonic() + 10
        while (status := peer.call("get_status")["data"])["last_receipt"] is None:
            assert time.monotonic() < deadline, status
            time.sleep(0.01)
        assert status["faulted"] and status["interrupted"]
        assert status["last_receipt"] == {
            "tool": "run_action_script", "ok": False, "executed": True, "state": "unknown"}
        assert peer.call("deactivate")["data"]["faulted"]
        assert peer.call("run_action_script", script="relay-test.mt")["state"] == "not_executed"
        after = peer.call("get_status")["data"]
        assert after["last_receipt"]["state"] == "not_executed"
        assert after["fault_receipt"] == status["last_receipt"]
    assert_clean_reconnect(tmp_path)


def test_eof_interrupts_action_and_drops_queue_without_replay(tmp_path):
    with server(tmp_path) as peer:
        peer.start("run_action_script", script="relay-test.mt")
        wait_for_owner(tmp_path)
        peer.start("run_action_script", script="relay-test.mt")
        peer.receive(peer.send("ping"))
        peer.process.stdin.close()
        # The only way past the barrier before teardown is cooperative stop.
        assert peer.process.wait(timeout=10) == 0
    assert_clean_reconnect(tmp_path)
