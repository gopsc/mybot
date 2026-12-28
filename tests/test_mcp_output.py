"""Exercise both the POSIX and the Windows-compatible MCP output paths."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading

import pytest
from conftest import FIXTURE_ASSETS, ROOT

anyio = pytest.importorskip("anyio")

from pymybot.mcp_output import _Output


@pytest.fixture(params=[False, True], ids=["nonblocking", "threaded"])
def pipe(request):
    if not request.param and os.name == "nt":
        pytest.skip("Windows cannot select on pipes")
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, "rb", buffering=0) as reader:
        out = _Output(write_fd, threaded=request.param)
        try:
            yield reader, out
        finally:
            out.stop()
            if not request.param:
                os.close(write_fd)


def test_short_writes_preserve_utf8_and_frame_boundaries(pipe, monkeypatch):
    reader, out = pipe
    write = os.write

    def short_write(fd, data):
        return write(fd, data[:2] if fd == out._fd else data)

    monkeypatch.setattr(os, "write", short_write)

    async def scenario():
        lines = ['{"result":"机器人"}\n', '{"result":"λ"}\n']
        for line in lines:
            written = await out.write(line)
            assert written == len(line)
            await out.flush()
        received = reader.read(1024)
        assert received == "".join(lines).encode("utf-8")

    asyncio.run(scenario())


def test_broken_output_reports_one_disconnect(pipe):
    reader, out = pipe
    reader.close()
    disconnects = []
    out.on_disconnect = lambda: disconnects.append(True)

    async def scenario():
        for _ in range(2):
            with pytest.raises(anyio.ClosedResourceError):
                await out.write("reply\n")
        assert disconnects == [True]

    asyncio.run(scenario())


def test_stop_interrupts_a_full_pipe_without_a_reader_drain(pipe):
    reader, out = pipe

    async def scenario():
        writer = asyncio.create_task(out.write("x" * (4 * 1024 * 1024)))
        # One byte confirms that the actual write has started on both backends.
        first_byte = await asyncio.to_thread(reader.read, 1)
        assert first_byte == b"x"
        assert not writer.done()
        out.stop()
        with pytest.raises(anyio.ClosedResourceError):
            await asyncio.wait_for(writer, 2)

    asyncio.run(scenario())


@pytest.mark.parametrize("shutdown", ["resume", "eof", "broken", "sigterm"])
def test_real_server_handles_blocked_reply_and_backlog(tmp_path, shutdown):
    pytest.importorskip("mcp")
    if shutdown == "sigterm" and os.name == "nt":
        pytest.skip("Popen.terminate on Windows bypasses the signal handler")
    # MCP carries the text both as content and structuredContent. The ~120 KiB
    # reply exceeds a standard stdout pipe. Request a small one where supported.
    (tmp_path / "large.mt").write_text("# " + "x" * 60000, encoding="utf-8")
    command = [sys.executable, "-m", "pymybot", "mcp", "--source", "filesystem",
               "--robot", str(FIXTURE_ASSETS / "robots/relay-test.sql"),
               "--module-path", str(FIXTURE_ASSETS / "modules"), "--scripts-dir", str(tmp_path)]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MYBOT_", "BOT4CJ_"))}
    env.update(MYBOT_HOME=str(tmp_path / "home"), MYBOT_SESSION_LOG="0")
    with subprocess.Popen(command, cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, bufsize=0, pipesize=4096) as proc:
        def send(method, ident=None, **params):
            msg = {"jsonrpc": "2.0", "method": method, "params": params}
            if ident is not None:
                msg["id"] = ident
            proc.stdin.write(json.dumps(msg).encode() + b"\n")

        watchdog = threading.Timer(30, proc.kill)  # Bound the handshake and first-byte reads.
        watchdog.start()
        try:
            send("initialize", 1, protocolVersion="2025-11-25", capabilities={},
                 clientInfo={"name": "test", "version": "1"})
            assert "result" in json.loads(proc.stdout.readline())
            send("notifications/initialized")
            send("tools/call", 2, name="read_action_script", arguments={"script": "large.mt"})
            prefix = proc.stdout.readline(512)
            assert b"x" * 100 in prefix and not prefix.endswith(b"\n")
            for ident in range(3, 23):
                send("ping", ident)
            if shutdown == "resume":
                reply = json.loads(prefix + proc.stdout.readline())
                assert reply["id"] == 2
                assert reply["result"]["structuredContent"]["data"]["content"] == "# " + "x" * 60000
                assert {json.loads(proc.stdout.readline())["id"] for _ in range(20)} == set(range(3, 23))
                proc.stdin.close()
            elif shutdown == "eof":
                proc.stdin.close()
            elif shutdown == "broken":
                proc.stdout.close()  # Leave stdin open. The failed write must end the session.
            else:
                proc.terminate()
            assert proc.wait(timeout=10) == 0, proc.stderr.read()
        finally:
            watchdog.cancel()
            if proc.poll() is None:
                proc.kill()
