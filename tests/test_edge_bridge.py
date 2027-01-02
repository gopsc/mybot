"""Exercise the production C11 simulation host without ARM toolchains."""
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from pymybot.compiler.backend import emit
from pymybot.edge import bridge
from pymybot.matrix import Matrix, parse_matrices

pytest.importorskip("llvmlite.binding")
pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux") or not shutil.which("cc"),
                                reason="requires a native ELF C11 linker")
ROOT = Path(__file__).resolve().parents[1]
TICKET = {"device": "lab", "boot": "2", "seq": "3", "run": "01" * 16}
X = 1 + 2**-52
LARGE = {"result": "OK", "text": "a\x00中\n" * 700, "array": [True, False, 7]}


@pytest.fixture(scope="module")
def hosts(tmp_path_factory):
    folder = tmp_path_factory.mktemp("edge")
    tables = {"Probe": Matrix("Probe", [["name"], ["a"]])}
    source = """@Alias
name alias;
phase ready;
@
@Action
a.x a.label a.echo;
$(0x1.0000000000001p0) $(phase) ?;
@
"""
    emit(parse_matrices(source), tables, {}, output=folder / "action.o", kind="obj", opt=2)
    common = ["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(folder)]
    subprocess.run([*common, "-c", "mybot_rt.c", "mt_json.c", "mybot_edge.c"], cwd=folder, check=True)
    objects = sorted(folder.glob("*.o"))

    def link(name, calls=None):
        if calls:
            bridge.write_fixture(folder / "fixture.h", calls)
        exe = folder / name
        subprocess.run([*common, f"-DMT_EDGE_FIXTURE={int(bool(calls))}", ROOT / "edge/host.c",
                        *objects, "-lm", "-o", exe], cwd=folder, check=True)
        return exe
    return link("live"), link


def test_live_and_offline_match(hosts):
    live, link = hosts
    check = subprocess.run([live], input=b"SELFTEST\n", capture_output=True, timeout=5, check=True)
    assert check.stdout == b"OK\n"
    trace = io.BytesIO()
    result = bridge.run_bridge([live], lambda *_: LARGE, ticket=TICKET, trace=trace)
    assert result["requests"] == [("a", {"x": X, "label": "ready"}, LARGE)]
    assert result["receipts"] == [LARGE] and list(map(json.loads, result["echo"])) == [LARGE]
    assert result["trace_sha256"] == hashlib.sha256(trace.getvalue()).hexdigest()
    fixture = link("offline", result["requests"])
    replay = bridge.run_bridge([fixture], fixture=True, ticket=TICKET)
    assert replay == result
    wrong_mode = subprocess.run([fixture], input=b"RUN\n", capture_output=True, timeout=5)
    assert wrong_mode.returncode == 4 and not wrong_mode.stdout


@pytest.mark.parametrize("bad", ["order", "number", "extra"])
def test_fixture_rejects_wrong_calls(hosts, bad):
    _, link = hosts
    args = {"label": "ready", "x": X} if bad == "order" else {"x": X, "label": "ready"}
    if bad == "number":
        args["x"] += .01
    calls = [("a", args, LARGE)] * (2 if bad == "extra" else 1)
    fixture = link(bad, calls)
    result = subprocess.run([fixture], input=b"FIXTURE\n" + bridge._ticket(TICKET), capture_output=True, timeout=5)
    assert result.returncode == 2


@pytest.mark.parametrize("bad", ["stale", "index", "short", "oversize", "malformed"])
def test_bad_reply_stops_native_host(hosts, bad):
    live, _ = hosts
    wire = bridge._ticket(TICKET)
    body = b"{" if bad == "malformed" else b'{"result":"OK"}'
    reply = bridge._sized(bridge._HEADER.pack(b"A", bytes(64) if bad == "stale" else wire,
                                              2 if bad == "index" else 1) + body)
    if bad == "short":
        reply = reply[:-1]
    if bad == "oversize":
        reply = b"\xff" * 4 + reply[4:]
    result = subprocess.run([live], input=b"RUN\n" + wire + reply, capture_output=True, timeout=5)
    assert result.returncode == (1 if bad == "malformed" else 2)
    assert result.stdout.count(b"D" + wire) == 1
    assert b"R" + wire not in result.stdout


def test_collector_rejects_incomplete_stream_and_times_out():
    with pytest.raises(EOFError):
        bridge.run_bridge([sys.executable, "-c", "import sys; sys.stdin.buffer.read(72)"], fixture=True)
    with pytest.raises(subprocess.TimeoutExpired):
        bridge.run_bridge([sys.executable, "-c", "import time; time.sleep(30)"], fixture=True, timeout=.2)
