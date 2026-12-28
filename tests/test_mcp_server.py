"""Real stdio MCP clients exercise the controller without external hardware."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import pytest
from conftest import FIXTURE_ASSETS

pytest.importorskip("mcp")

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


def _read_timeout(seconds):
    """MCP SDK 2.x takes seconds; 1.x takes a timedelta."""
    try:
        major = int(importlib.metadata.version("mcp").split(".", 1)[0])
    except (importlib.metadata.PackageNotFoundError, ValueError):
        major = 1
    return seconds if major >= 2 else timedelta(seconds=seconds)


TOOLS = {"get_status", "list_hardware", "list_action_scripts", "read_action_script",
         "query_sql", "run_action_script", "read_variables", "capture_image", "deactivate"}


def command(robot=None, scripts=None, extra=()):
    return ["-m", "pymybot", "mcp", "--source", "filesystem",
            "--robot", str(robot or FIXTURE_ASSETS / "robots/relay-test.sql"),
            "--module-path", str(FIXTURE_ASSETS / "modules"),
            "--scripts-dir", str(scripts or FIXTURE_ASSETS / "scripts"), *extra]


@asynccontextmanager
async def client(tmp_path, *, robot=None, scripts=None, extra=(), env=None, diagnostics=None):
    inherited_paths = os.environ.get("PYTHONPATH", "").split(os.pathsep)
    python_path = os.pathsep.join([str(ROOT), *(str(Path(path).resolve()) for path in inherited_paths if path)])
    params = StdioServerParameters(command=sys.executable, args=command(robot, scripts, extra),
                                   cwd=tmp_path, env={"PYTHONPATH": python_path,
                                                      "MYBOT_HOME": str(tmp_path / "mybot-home"),
                                                      "MYBOT_SESSION_LOG": "0", **(env or {})})
    with tempfile.TemporaryFile(mode="w+t") as errors:
        try:
            async with stdio_client(params, errlog=errors) as streams:
                async with ClientSession(*streams, read_timeout_seconds=_read_timeout(20)) as session:
                    await session.initialize()
                    yield session
        except Exception as exc:
            errors.seek(0)
            stderr = errors.read()
            if stderr:
                exc.add_note(f"MCP subprocess stderr:\n{stderr}")
            raise
        finally:
            if diagnostics is not None:
                errors.seek(0)
                diagnostics.append(errors.read())


def wire(model):
    return model.model_dump(mode="json", by_alias=True)


def data(result):
    receipt = wire(result)["structuredContent"]
    assert receipt is not None
    assert json.loads(result.content[0].text) == receipt
    return receipt


def is_error(result):
    return wire(result)["isError"]


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for key in list(os.environ):
        if key != "MYBOT_HOME" and key.startswith(("BOT4CJ_", "MYBOT_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("MYBOT_SESSION_LOG", "0")


def test_standard_discovery_and_static_resources(tmp_path):
    async def scenario():
        async with client(tmp_path) as session:
            tools = (await session.list_tools()).tools
            assert {tool.name for tool in tools} == TOOLS
            for tool in tools:
                assert wire(tool)["inputSchema"]["additionalProperties"] is False
                assert wire(tool)["outputSchema"]["required"] == ["ok", "executed", "state"]
            definitions = {tool.name: wire(tool)["annotations"] for tool in tools}
            assert definitions["list_hardware"]["readOnlyHint"] is True
            assert definitions["read_variables"]["readOnlyHint"] is False
            assert definitions["deactivate"]["destructiveHint"] is False
            hardware = data(await session.call_tool("list_hardware", {}))
            assert hardware["ok"] and not hardware["executed"]
            assert {item["name"] for item in hardware["data"]["hardware"]} == {"timer-0", "relay0"}
            result = data(await session.call_tool("query_sql", {"sql": "SHOW TABLES;"}))
            assert "Relay" in result["data"]["output"]
            script = data(await session.call_tool("read_action_script", {"script": "relay-test.mt"}))
            assert "@Action" in script["data"]["content"]
            listed = (await session.list_resources()).resources
            uri = next(item.uri for item in listed if str(item.uri).endswith("/relay-test.mt"))
            content = await session.read_resource(uri)
            assert "@Action" in content.contents[0].text
            skill = next(item.uri for item in listed if str(item.uri).endswith("/references/action-mt.md"))
            assert "@Action" in (await session.read_resource(skill)).contents[0].text
            status = data(await session.call_tool("get_status", {}))["data"]
            assert status["state"] == "loaded" and not status["active"] and not status["faulted"]
    asyncio.run(scenario())


def test_read_only_by_default_never_activates(tmp_path):
    async def scenario():
        async with client(tmp_path) as session:
            for tool, args in [("run_action_script", {"script": "relay-test.mt"}),
                               ("read_variables", {"names": ["relay0"]}),
                               ("capture_image", {"name": "camera"})]:
                result = await session.call_tool(tool, args)
                assert is_error(result)
                receipt = data(result)
                assert receipt["state"] == "not_executed" and not receipt["executed"]
                assert receipt["error"]["type"] == "PermissionError"
            # Closed schemas and static validation still run before the gate.
            extra = await session.call_tool("run_action_script",
                                            {"script": "relay-test.mt", "allow_hardware": True})
            assert is_error(extra)
            assert is_error(await session.call_tool("query_sql", {"sql": "DROP TABLE Relay;"}))
            assert is_error(await session.call_tool("shell", {"command": "true"}))
            assert data(await session.call_tool("get_status", {}))["data"]["state"] == "loaded"
    asyncio.run(scenario())


def test_run_read_deactivate_and_reactivate(tmp_path):
    async def scenario():
        async with client(tmp_path, extra=("--allow-execution", "--read-var", "relay0")) as session:
            first = data(await session.call_tool("run_action_script", {"script": "relay-test.mt"}))
            assert first["ok"] and first["executed"]
            assert first["data"]["outputs"][-1]["slept"] == 1
            read = data(await session.call_tool("read_variables", {"names": ["relay0"]}))
            assert read["ok"] and read["executed"]
            status = data(await session.call_tool("get_status", {}))["data"]
            assert status["state"] == "active"
            assert status["last_receipt"]["tool"] == "read_variables"
            released = data(await session.call_tool("deactivate", {}))
            assert released["ok"] and released["data"] == {"active": False, "faulted": False}
            again = data(await session.call_tool("read_variables", {"names": ["relay0"]}))
            assert again["ok"] and again["executed"]
    asyncio.run(scenario())


@pytest.mark.parametrize("disconnect", ["eof", "reset"])
def test_fourth_tcp_action_explicitly_reconnects_after_peer_disconnect(tmp_path, disconnect):
    from test_tcp import LoopbackPeer

    peer = LoopbackPeer(connections=2)
    robot = tmp_path / "tcp.sql"
    robot.write_text("CREATE TABLE TCP(name String,host String,port Number);"
                     f"INSERT INTO TCP(name,host,port) VALUES('net','127.0.0.1',{peer.port});")
    script = tmp_path / "send.mt"
    script.write_text('@Action\nnet.connect;\n1;\n@\n@Action\nnet.send_str;\n$("X");\n@\n')

    async def scenario():
        async with client(tmp_path, robot=robot, scripts=tmp_path, extra=("--allow-execution",)) as session:
            for index in range(6):
                if index == 3:
                    peer.command(disconnect)
                reply = data(await session.call_tool("run_action_script", {"script": script.name}))
                assert reply["ok"], (index + 1, reply)
                assert reply["data"]["outputs"][-1]["sent"] == 1
                assert peer.command("capture", 1, index=index // 3) == b"X"
            assert data(await session.call_tool("get_status", {}))["data"]["state"] == "active"
            assert data(await session.call_tool("deactivate", {}))["ok"]
            assert peer.command("closed", index=1) == b""

    try:
        asyncio.run(scenario())
    finally:
        peer.close()


def test_tcp_reset_after_send_never_replays_or_exposes_driver_diagnostics(tmp_path):
    from test_tcp import LoopbackPeer

    peer = LoopbackPeer(connections=2)
    robot = tmp_path / "tcp.sql"
    robot.write_text("CREATE TABLE TCP(name String,host String,port Number);"
                     f"INSERT INTO TCP(name,host,port) VALUES('net','127.0.0.1',{peer.port});")
    script = tmp_path / "exchange.mt"
    script.write_text('@Action\nnet.connect net.timeout;\n1 5000;\n@\n@Action\nnet.send_str;\n$("X");\n@\n'
                      '@Action\nnet.recv_hex;\n1;\n@\n')
    diagnostics = []

    async def scenario():
        async with client(tmp_path, robot=robot, scripts=tmp_path, diagnostics=diagnostics,
                          extra=("--allow-execution", "--debug-tool-errors")) as session:
            args = {"script": script.name}
            call = asyncio.create_task(session.call_tool("run_action_script", args))
            assert await asyncio.to_thread(peer.command, "capture", 1) == b"X"
            peer.command("reset")
            failed = data(await call)
            assert failed["state"] == "unknown" and failed["error"]["type"] == "DriverError"
            assert "tcp_read" not in json.dumps(failed)
            assert data(await session.call_tool("run_action_script", args))["state"] == "not_executed"
            status = data(await session.call_tool("get_status", {}))["data"]
            assert status["faulted"] and status["fault_receipt"]["state"] == "unknown"
        assert "tcp_read" in diagnostics[0]
        assert not peer.accepted[1].is_set()

    try:
        asyncio.run(scenario())
    finally:
        peer.close()


def test_paths_allowlists_and_unknown_tools_are_rejected(tmp_path):
    async def scenario():
        async with client(tmp_path, extra=("--allow-execution",)) as session:
            for path in ("../scripts/relay-test.mt", str(ROOT / "scripts/relay-test.mt"), "missing.mt"):
                result = data(await session.call_tool("run_action_script", {"script": path}))
                assert not result["ok"] and not result["executed"]
            assert is_error(await session.call_tool("capture_image", {"name": "relay0"}))
            assert is_error(await session.call_tool("read_variables", {"names": ["relay0"]}))
            assert data(await session.call_tool("get_status", {}))["data"]["state"] == "loaded"
            assert is_error(await session.call_tool("not_a_tool", {}))
    asyncio.run(scenario())


def test_allow_hardware_requires_execution(tmp_path):
    result = subprocess.run([sys.executable, *command(extra=("--allow-hardware",))],
                            cwd=tmp_path, env=dict(os.environ, PYTHONPATH=str(ROOT)),
                            capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 2
    assert "--allow-hardware requires --allow-execution" in result.stderr
    assert not result.stdout.strip(), "MCP startup errors must not write to the protocol stream"
