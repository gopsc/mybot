import threading
import time
from pathlib import Path

import pytest

from conftest import usable_symlink
from pymybot.errors import BudgetExceeded, DriverError, ScriptError
from pymybot.hardware import Budget, ensure_ok
from pymybot.robot import Robot
from pymybot.runtime import LuaState

ROOT = Path(__file__).resolve().parents[1]
ASSETS = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "assets"


class NoHardware:
    def call(self, operation, *args, **kwargs):
        raise AssertionError("Test must not touch hardware")

    def release_owner(self, owner):
        pass

    def sim_handle(self, handle):
        # This fake owns no handles at all, so nothing it holds is sim-backed.
        return False


@pytest.fixture
def state(tmp_path):
    runtime = LuaState([tmp_path], NoHardware(), threading.Event())
    yield runtime
    runtime.close()


def test_luajit_and_python_bridge_hidden(state):
    assert state.lua.eval("jit.version").startswith("LuaJIT")
    assert state.lua.eval("python == nil and debug == nil")
    assert state.lua.eval("os.execute == nil and io.open == nil and package.loadlib == nil")
    assert state.lua.eval("require('ffi') ~= nil")
    ok, _ = state.lua.eval("pcall(require, 'python')")
    assert not ok


def test_standard_lua_fallback_runs_a_driver(tmp_path, monkeypatch):
    lua54 = pytest.importorskip("lupa.lua54")
    import pymybot.runtime as runtime
    monkeypatch.setattr(runtime, "LuaRuntime", lua54.LuaRuntime)
    monkeypatch.setattr(runtime, "lua_type", lua54.lua_type)
    state = runtime.LuaState([tmp_path], NoHardware(), threading.Event())
    path = tmp_path / "fallback.lua"
    path.write_text('function build(d) return {result="OK"} end '
                    'function call(d) return {result="OK", value=7} end '
                    'function destroy(d) return {result="OK"} end', encoding="utf-8")
    try:
        state.load(path)
        assert state.call("call", {}) == {"result": "OK", "value": 7}
        assert state.lua.eval("jit == nil")
    finally:
        state.close()


def test_standard_lua_fallback_runs_a_python_only_example(monkeypatch):
    lua54 = pytest.importorskip("lupa.lua54")
    import pymybot.runtime as runtime
    monkeypatch.setattr(runtime, "LuaRuntime", lua54.LuaRuntime)
    monkeypatch.setattr(runtime, "lua_type", lua54.lua_type)
    with Robot.from_file(ASSETS / "robots" / "time.sql") as robot:
        outputs = robot.run((ASSETS / "scripts" / "time.mt").read_text(encoding="utf-8"))
    assert outputs[-1]["result"] == "OK"
    assert "formatted" in outputs[-1]


def test_error_recovery_and_return_contract(state, tmp_path):
    path = tmp_path / "test.lua"
    path.write_text('function call(d) if d.bad then error("bad") end return {result="OK", value=2} end')
    state.load(path)
    with pytest.raises(DriverError, match="bad"):
        state.call("call", {"bad": True})
    assert state.call("call", {}) == {"result": "OK", "value": 2}
    assert ensure_ok({"delay": 1}) == {"delay": 1}
    for value in ({}, None, {"result": "maybe"}, {"result": 4}, {"result": " ERR "}):
        with pytest.raises(DriverError):
            ensure_ok(value)


def test_values_arrays_and_cycles(state):
    value = state.lua.eval('{result="OK", arr={[0]=10,[2]=20}, empty={}, mixed={[2]=3,a=4}}')
    assert state.from_lua(value, outer=True) == {"result": "OK", "arr": [10, 20], "empty": [], "mixed": {"2": 3, "a": 4}}
    with pytest.raises(ScriptError, match="NUL"):
        state.to_lua({"bad": "x\x00y"})
    cycle = state.lua.eval("(function() local t={} t.self=t return t end)()")
    with pytest.raises(DriverError, match="nesting"):
        state.from_lua(cycle)


def test_loader_rejects_escape_and_symlinks(state, tmp_path):
    with pytest.raises(DriverError, match="outside"):
        state.load(tmp_path.parent / "outside.lua")
    with pytest.raises(ScriptError, match="escapes"):
        state._resolve("../outside.lua")
    target = tmp_path / "valid.lua"
    target.write_text("return {}")
    link = tmp_path / "linked.lua"
    if not usable_symlink(link, target):
        pytest.skip("Platform cannot create usable symbolic links")
    with pytest.raises(DriverError, match="Symlink"):
        state.load(link)


def test_budget_interrupts_lua_and_runtime_is_reusable(state, tmp_path):
    path = tmp_path / "test.lua"
    path.write_text('function call(d) if d.spin then while true do end end return {result="OK"} end')
    state.load(path)
    with pytest.raises(BudgetExceeded):
        state.call("call", {"spin": True}, budget=Budget(timeout=0.02))
    assert state.call("call", {})["result"] == "OK"


def test_secret_environment_hidden(state, monkeypatch):
    monkeypatch.setenv("BOT4CJ_LLM_KEY", "not-a-real-key")
    assert state.lua.eval("os.getenv('BOT4CJ_LLM_KEY')") is None


@pytest.mark.parametrize("operation,args", [
    ("i2c_open", ["ftdi://ftdi:232h/1"]),
    ("spi_open", ["/dev/spidev0.0"]),
    ("uart_open", ["COM3", 115200]),
    ("shell_open", [1000]),
    ("camera_capture", [1, {}]),
])
def test_physical_hardware_requires_opt_in(state, operation, args):
    with pytest.raises(DriverError, match="allow-hardware"):
        state._hal_call(operation, *(state.to_lua(v) for v in args))


def test_result_null_is_not_an_absent_result():
    with pytest.raises(DriverError, match="string"):
        ensure_ok({"result": None})


def test_missing_optional_module_preserves_pcall_fallback(state, tmp_path):
    path = state._resolve("optional.lua")
    assert Path(path) == tmp_path / "optional.lua"
    ok, error = state.lua.eval("function(path) return pcall(dofile, path) end")(path)
    assert not ok and "optional.lua" in error


def test_timer_sleep_honors_budget_and_cleanup_ignores_stop(tmp_path):
    import time
    from pymybot.hal import HALManager

    stop = threading.Event()
    hal = HALManager()
    with_runtime = LuaState([tmp_path], hal, stop)
    path = tmp_path / "Timer.lua"
    path.write_text('''
function call(d) __hal_call("sleep_ms", 10000); return {result="OK"} end
function destroy(d) __hal_call("sleep_ms", 1); return {result="OK"} end
''')
    try:
        with_runtime.load(path)
        started = time.monotonic()
        with pytest.raises(BudgetExceeded):
            with_runtime.call("call", {}, budget=Budget(stop, .02))
        assert time.monotonic() - started < 1
        stop.set()
        assert with_runtime.call("destroy", {})["result"] == "OK"
    finally:
        with_runtime.close()
        hal.close()


def test_lua_uart_polling_receives_call_budget(tmp_path):
    pytest.importorskip("serial")
    from pymybot.hal import HALManager

    hal = HALManager()
    state = LuaState([tmp_path], hal, threading.Event())
    path = tmp_path / "Uart.lua"
    path.write_text('''
function call(d)
    local h = __hal_call("uart_open", "loop://", 115200)
    local data = __hal_call("uart_read", h, 1, 350)
    return {result="OK", n=#data}
end
''')
    try:
        state.load(path)
        started = time.monotonic()
        with pytest.raises(BudgetExceeded):
            state.call("call", {}, budget=Budget(timeout=0.02))
        assert time.monotonic() - started < 0.2
    finally:
        state.close()
        hal.close()


def test_close_releases_handles_owned_by_the_state(tmp_path):
    pytest.importorskip("serial")
    from pymybot.hal import HALManager

    hal = HALManager()
    path = tmp_path / "Open.lua"
    path.write_text('function call(d) return {result="OK", '
                    'fd=__hal_call("uart_open", "loop://", 115200)} end')
    state = LuaState([tmp_path], hal, threading.Event())
    try:
        state.load(path)
        assert state.call("call", {})["fd"] >= 0
        assert len(hal._handles) == 1 and len(hal._buses) == 1
    finally:
        state.close()
    assert not hal._handles and not hal._buses
    hal.close()


def test_shared_bus_survives_until_last_owner_closes(tmp_path):
    pytest.importorskip("serial")
    from pymybot.hal import HALManager

    hal = HALManager()
    path = tmp_path / "Open.lua"
    path.write_text('function call(d) return {result="OK", '
                    'fd=__hal_call("uart_open", "loop://", 115200)} end')
    first = LuaState([tmp_path], hal, threading.Event())
    second = LuaState([tmp_path], hal, threading.Event())
    try:
        for state in (first, second):
            state.load(path)
            assert state.call("call", {})["fd"] >= 0
        assert len(hal._handles) == 2 and len(hal._buses) == 1
        bus = next(iter(hal._buses.values()))
        first.close()
        assert len(hal._handles) == 1 and not bus.closed
        second.close()
        assert not hal._handles and not hal._buses and bus.closed
    finally:
        first.close()
        second.close()
        hal.close()


def test_http_gate_loopback_without_allow_hardware(tmp_path):
    from pymybot.hal import HALManager

    hal = HALManager()
    state = LuaState([tmp_path], hal, threading.Event())
    probe = tmp_path / "probe.lua"
    probe.write_text('function call(d) return {result="OK", fd=__hal_call("http_open", d.base, 100)} end')
    try:
        state.load(probe)
        for base in ("http://127.0.0.1:1/", "https://localhost:8443/api",
                     "http://[::1]:8000/", "http://127.0.0.1/api/v1"):
            assert state.call("call", {"base": base})["fd"] >= 0
        for base in ("http://qsont.me:8004/", "https://example.com/", "http://192.168.1.5:8000/",
                     "http://0.0.0.0:8000/", "loop://", "not a url"):
            with pytest.raises(DriverError, match="loopback"):
                state.call("call", {"base": base})
    finally:
        state.close()
        hal.close()


def test_http_gate_loopback_semantics_match_tcp():
    from pymybot.runtime import _loopback_addresses

    # Every 127.0.0.0/8 literal is loopback, not just 127.0.0.1.
    for base in ("http://127.0.0.1/", "http://127.0.0.2:8000/", "http://127.255.255.254/",
                 "http://[::1]:8000/", "https://localhost:8443/api"):
        assert _loopback_addresses(base)
    for base in ("http://192.168.1.5/", "http://0.0.0.0/", "https://example.com/",
                 "http://localhost.evil.com/", "loop://", "not a url", None, 5):
        assert _loopback_addresses(base) == ()


def test_http_gate_rejects_localhost_resolving_offloop(monkeypatch):
    import socket as socket_module

    from pymybot.runtime import _loopback_addresses

    real = socket_module.getaddrinfo

    def poisoned(host, port, *args, **kwargs):
        if host == "localhost":
            return [(socket_module.AF_INET, socket_module.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
        return real(host, port, *args, **kwargs)

    monkeypatch.setattr(socket_module, "getaddrinfo", poisoned)
    assert _loopback_addresses("http://localhost:8000/") == ()

    def broken(host, port, *args, **kwargs):
        raise OSError("resolver failure")

    monkeypatch.setattr(socket_module, "getaddrinfo", broken)
    assert _loopback_addresses("http://localhost:8000/") == ()


@pytest.mark.parametrize("addresses", [(), ("127.0.0.1", "192.0.2.20")])
def test_http_gate_rejects_empty_or_mixed_localhost_results(monkeypatch, addresses):
    import socket
    from pymybot.runtime import _loopback_addresses

    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, **kwargs: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port)) for address in addresses])
    assert _loopback_addresses("http://localhost") == ()


def test_http_literal_addresses_do_not_use_dns(monkeypatch):
    import socket
    from pymybot.runtime import _loopback_addresses

    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: pytest.fail("Unexpected DNS lookup"))
    assert _loopback_addresses("http://127.0.0.2") == ("127.0.0.2",)
    assert _loopback_addresses("https://[::1]") == ("::1",)


def test_http_gate_offloop_open_with_allow_hardware(tmp_path):
    import socket

    from pymybot.hal import HALManager

    hal = HALManager()
    state = LuaState([tmp_path], hal, threading.Event(), allow_hardware=True)
    probe = tmp_path / "probe.lua"
    # open never connects; the follow-up request to a closed port must return
    # a plain ERR table instead of raising.
    probe.write_text('''
function call(d)
    local fd = __hal_call("http_open", d.base, 300)
    return __hal_call("http_request", fd, "GET", "/", nil, nil)
end
''')
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    try:
        state.load(probe)
        out = state.call("call", {"base": f"http://127.0.0.1:{port}/"})
        assert out["result"] == "ERR" and "message" in out
    finally:
        state.close()
        hal.close()


def test_shell_gate_runs_with_allow_hardware(tmp_path):
    from pymybot.hal import HALManager

    hal = HALManager()
    state = LuaState([tmp_path], hal, threading.Event(), allow_hardware=True)
    probe = tmp_path / "probe.lua"
    probe.write_text('''
function call(d)
    local fd = __hal_call("shell_open", 5000)
    return __hal_call("shell_run", fd, d.cmd)
end
''')
    try:
        state.load(probe)
        out = state.call("call", {"cmd": "echo gate-ok"})
        assert out["result"] == "OK" and out["code"] == 0
        assert "gate-ok" in out["out"]
    finally:
        state.close()
        hal.close()
