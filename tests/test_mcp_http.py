"""Exercise the Streamable HTTP MCP transport against the real subprocess."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
import importlib.metadata
import json
import os
import socket
import subprocess
import sys
import time

import pytest
from conftest import FIXTURE_ASSETS, ROOT

pytest.importorskip("mcp")

from mcp import ClientSession

try:
    from mcp.client.streamable_http import streamable_http_client
except ImportError:  # MCP SDK 1.x spelling.
    from mcp.client.streamable_http import streamablehttp_client as streamable_http_client

TOOLS = {"get_status", "list_hardware", "list_action_scripts", "read_action_script",
         "query_sql", "run_action_script", "read_variables", "capture_image", "deactivate"}


def _read_timeout(seconds):
    """MCP SDK 2.x takes seconds; 1.x takes a timedelta."""
    try:
        major = int(importlib.metadata.version("mcp").split(".", 1)[0])
    except (importlib.metadata.PackageNotFoundError, ValueError):
        major = 1
    return seconds if major >= 2 else timedelta(seconds=seconds)


def wire(model):
    return model.model_dump(mode="json", by_alias=True)


def data(result):
    receipt = wire(result)["structuredContent"]
    assert receipt is not None
    assert json.loads(result.content[0].text) == receipt
    return receipt


def is_error(result):
    return wire(result)["isError"]


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def http_command(port, extra=()):
    return [sys.executable, "-m", "pymybot", "mcp", "--transport", "http",
            "--host", "127.0.0.1", "--port", str(port), "--source", "filesystem",
            "--robot", str(FIXTURE_ASSETS / "robots/relay-test.sql"),
            "--module-path", str(FIXTURE_ASSETS / "modules"),
            "--scripts-dir", str(FIXTURE_ASSETS / "scripts"), *extra]


@asynccontextmanager
async def http_client(url):
    async with streamable_http_client(url) as streams:
        read_stream, write_stream = streams[0], streams[1]
        async with ClientSession(read_stream, write_stream,
                                 read_timeout_seconds=_read_timeout(20)) as session:
            await session.initialize()
            yield session


@asynccontextmanager
async def http_server(tmp_path, *, extra=(), port=None):
    port = port or free_port()
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("MYBOT_", "BOT4CJ_"))}
    paths = env.get("PYTHONPATH", "").split(os.pathsep)
    env.update(MYBOT_HOME=str(tmp_path / "mybot-home"), MYBOT_SESSION_LOG="0",
               PYTHONPATH=os.pathsep.join([str(ROOT), *(os.path.abspath(path) for path in paths if path)]))
    process = subprocess.Popen(http_command(port, extra), cwd=tmp_path, env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, encoding="utf-8")
    try:
        deadline = time.monotonic() + 20
        while process.poll() is None:
            assert time.monotonic() < deadline, "HTTP MCP server did not start"
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.05)
        if process.poll() is not None:
            stdout, stderr = process.communicate(timeout=5)
            pytest.fail(f"HTTP MCP server exited ({process.returncode}): {stderr}{stdout}")
        yield process, f"http://127.0.0.1:{port}/mcp"
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            stdout, stderr = process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, stderr = process.communicate(timeout=5)
        assert not stdout, "HTTP MCP mode must not write CLI JSON to stdout"
        assert "Streamable HTTP listening on" in stderr
        if os.name == "posix":
            assert process.returncode == 0, (process.returncode, stderr)


def test_http_transport_serves_tools_and_keeps_read_only_default(tmp_path):
    async def scenario():
        async with http_server(tmp_path) as (_process, url):
            async with http_client(url) as session:
                tools = (await session.list_tools()).tools
                assert {tool.name for tool in tools} == TOOLS
                result = data(await session.call_tool("query_sql", {"sql": "SHOW TABLES;"}))
                assert result["ok"] and "Relay" in result["data"]["output"]
                denied = await session.call_tool("run_action_script", {"script": "relay-test.mt"})
                assert is_error(denied)
                receipt = data(denied)
                assert receipt["state"] == "not_executed" and not receipt["executed"]
                assert receipt["error"]["type"] == "PermissionError"
                assert data(await session.call_tool("get_status", {}))["data"]["state"] == "loaded"
            # A closed HTTP session must not kill the process for the next client.
            async with http_client(url) as session:
                assert data(await session.call_tool("get_status", {}))["data"]["state"] == "loaded"
    asyncio.run(scenario())


def test_http_transport_executes_allowlisted_actions(tmp_path):
    async def scenario():
        async with http_server(tmp_path, extra=("--allow-execution", "--read-var", "relay0")) as (_process, url):
            async with http_client(url) as session:
                first = data(await session.call_tool("run_action_script", {"script": "relay-test.mt"}))
                assert first["ok"] and first["executed"]
                assert first["data"]["outputs"][-1]["slept"] == 1
                read = data(await session.call_tool("read_variables", {"names": ["relay0"]}))
                assert read["ok"] and read["executed"]
                status = data(await session.call_tool("get_status", {}))["data"]
                assert status["state"] == "active"
                released = data(await session.call_tool("deactivate", {}))
                assert released["ok"] and released["data"] == {"active": False, "faulted": False}
    asyncio.run(scenario())


@pytest.mark.parametrize("extra, message", [
    (("--host", "127.0.0.1"), "--host/--port require --transport http"),
    (("--transport", "http", "--port", "70000"), "must be in 1..65535"),
    (("--transport", "http", "--host", "bad host"), "without whitespace"),
])
def test_http_flags_are_validated_without_polluting_stdout(tmp_path, extra, message):
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("MYBOT_", "BOT4CJ_"))}
    paths = env.get("PYTHONPATH", "").split(os.pathsep)
    env.update(MYBOT_HOME=str(tmp_path / "mybot-home"), MYBOT_SESSION_LOG="0",
               PYTHONPATH=os.pathsep.join([str(ROOT), *(os.path.abspath(path) for path in paths if path)]))
    result = subprocess.run(
        [sys.executable, "-m", "pymybot", "mcp", "--source", "filesystem",
         "--robot", str(FIXTURE_ASSETS / "robots/relay-test.sql"),
         "--module-path", str(FIXTURE_ASSETS / "modules"),
         "--scripts-dir", str(FIXTURE_ASSETS / "scripts"), *extra],
        cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 2
    assert message in result.stderr
    assert not result.stdout.strip()
