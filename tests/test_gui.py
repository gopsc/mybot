"""GUI plumbing: argv building, result parsing, the serve client and the window shell.

Robot behaviour is not re-tested here: the window never executes robot code.
"""
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace

import pytest

from pymybot import cli
from pymybot.gui import protocol as gui_protocol
from pymybot.gui.config import GuiConfig, merge_args
from pymybot.gui.protocol import (CliCall, RpcError, ServeClient, cli_args, parse_result,
                                  resolve_python, sessions_args)

ROOT = Path(__file__).resolve().parents[1]


# -- argv building ----------------------------------------------------------
def test_check_arguments_use_equals_form():
    args = cli_args("check", robot="robots/a.sql", script="scripts/a.mt")
    assert args == ["-m", "pymybot", "check", "--robot=robots/a.sql", "--input=scripts/a.mt"]


def test_activating_commands_carry_timeout_and_opt_in():
    args = cli_args("run", robot="r.sql", script="s.mt", timeout=30, allow_hardware=True)
    assert "--timeout=30" in args and "--allow-hardware" in args
    plain = cli_args("run", robot="r.sql", script="s.mt", timeout=30)
    assert "--allow-hardware" not in plain


def test_check_never_carries_hardware_opt_in():
    args = cli_args("check", robot="r.sql", allow_hardware=True)
    assert "--allow-hardware" not in args


def test_sample_arguments_and_validation():
    args = cli_args("sample", robot="r.sql", name="th0", count=3, interval_ms=20, timeout=10)
    assert args[-3:] == ["--name=th0", "--count=3", "--interval-ms=20"]
    assert "--timeout=10" in args
    with pytest.raises(ValueError):
        cli_args("sample", robot="r.sql")


@pytest.mark.parametrize("command", ["check", "run", "query", "apply-sql", "sample"])
def test_each_command_requires_its_inputs(command):
    with pytest.raises(ValueError):
        cli_args(command)


def test_scripts_command_takes_no_robot():
    assert cli_args("scripts") == ["-m", "pymybot", "scripts"]
    assert cli_args("scripts", scripts_dir="scripts")[-1] == "--scripts-dir=scripts"


def test_unknown_flag_like_text_stays_one_argument():
    args = cli_args("query", robot="r.sql", sql="-- comment\nSHOW TABLES;")
    assert args.count("--sql=-- comment\nSHOW TABLES;") == 1


# -- output parsing ---------------------------------------------------------
def test_parse_result_reads_the_last_json_line():
    stdout = 'progress\n{"ok": true, "command": "check"}\n'
    assert parse_result(stdout) == {"ok": True, "command": "check"}


@pytest.mark.parametrize("stdout", ["", "noise\n", '{"command": "x"}\n'])
def test_parse_result_ignores_foreign_lines(stdout):
    assert parse_result(stdout) is None


# -- config -----------------------------------------------------------------
def test_config_roundtrip_drops_runtime_grants(tmp_path):
    path = tmp_path / "settings.json"
    cfg = GuiConfig(workspace=str(tmp_path), robot="robots/a.sql", task="hello",
                    module_paths=["a", "", 3], model="openai:gpt-4o", read_vars=["v0", "bad name"],
                    vars={"user": "alice"}, allow_hardware=True, allow_actions=True, timeout=30,
                    session_log=False)
    cfg.store(path)
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert "task" not in stored and "allow_hardware" not in stored and "allow_actions" not in stored
    assert "vars" not in stored
    assert stored["module_paths"] == ["a"] and stored["read_vars"] == ["v0"]
    assert stored["session_log"] is False
    loaded = GuiConfig.load(path)
    assert loaded.workspace == str(tmp_path) and loaded.timeout == 30
    assert loaded.session_log is False
    assert loaded.vars == {}
    assert loaded.allow_hardware is False and loaded.allow_actions is False


def test_config_keeps_tool_preferences_but_drops_grants(tmp_path):
    path = tmp_path / "settings.json"
    cfg = GuiConfig(workspace=str(tmp_path), mcp_config="mcp.json",
                    enable_file_tools=True, enable_shell=True,
                    allow_file_writes=True, allow_shell=True, allow_mcp_tools=True,
                    history_turns=9, max_history_bytes=8 * 1024 * 1024,
                    max_context_tokens=32768, context_reserve_tokens=1024,
                    context_summarize=True, summary_target_tokens=2048, summary_keep_recent_turns=3)
    cfg.store(path)
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["enable_file_tools"] is True and stored["enable_shell"] is True
    assert "allow_file_writes" not in stored and "allow_shell" not in stored
    assert "allow_mcp_tools" not in stored
    loaded = GuiConfig.load(path)
    assert loaded.history_turns == 9 and loaded.max_history_bytes == 8 * 1024 * 1024
    assert loaded.max_context_tokens == 32768 and loaded.context_reserve_tokens == 1024
    assert loaded.context_summarize is True
    assert loaded.summary_target_tokens == 2048 and loaded.summary_keep_recent_turns == 3
    assert loaded.enable_file_tools and loaded.enable_shell
    assert not loaded.allow_file_writes and not loaded.allow_shell and not loaded.allow_mcp_tools


def test_config_rejects_hostile_values(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"timeout": "soon", "max_requests": 0, "api_key_env": "bad name",
                                "workspace": 5, "python": "x" * 9000}), encoding="utf-8")
    cfg = GuiConfig.load(path)
    assert cfg.timeout == 180 and cfg.max_requests == 20 and cfg.api_key_env == ""
    assert cfg.workspace == "" and cfg.python == ""


def test_merge_args_prefers_explicit_flags():
    cfg = GuiConfig(workspace="/stored", model="openai:stored", module_paths=["old"])
    args = SimpleNamespace(workspace_dir="/flag", robot="r.sql", model="deepseek:chat",
                           module_path=["m1", "m2"], read_var=[], timeout=12)
    merged = merge_args(cfg, args)
    assert merged.workspace == "/flag" and merged.model == "deepseek:chat"
    assert merged.module_paths == ["m1", "m2"] and merged.timeout == 12


# -- serve client -----------------------------------------------------------
STUB_SERVER = r'''
import json
import sys

pending = None


def send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


for line in sys.stdin:
    message = json.loads(line)
    method = message.get("method")
    ident = message.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": ident,
              "result": {"protocol": 1, "version": "0", "agent": True,
                         "status": {"state": "Inactive", "busy": None, "agent": False}}})
    elif method == "probe":
        pending = ident
        send({"jsonrpc": "2.0", "method": "session",
              "params": {"state": "Active", "busy": None, "agent": True}})
        send({"jsonrpc": "2.0", "id": "s1", "method": "confirm",
              "params": {"tool": "run_action_script", "arguments": {"script": "a.mt"}}})
    elif method == "shutdown":
        send({"jsonrpc": "2.0", "id": ident, "result": {}})
        break
    elif ident == "s1":
        send({"jsonrpc": "2.0", "id": pending,
              "result": {"approved": (message.get("result") or {}).get("approved")}})
        pending = None
'''


def wait_for(predicate, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_serve_client_notifications_and_client_requests(tmp_path):
    script = tmp_path / "stub.py"
    script.write_text(STUB_SERVER, encoding="utf-8")
    events, requests = [], []
    client = ServeClient(
        sys.executable,
        tmp_path,
        python_args=[str(script)],
        on_notify=lambda method, params: events.append((method, params)),
        on_request=lambda ident, method, params: requests.append((ident, method, params)),
    )
    try:
        info = client.request("initialize", timeout=30)
        assert info["protocol"] == 1 and info["agent"] is True
        _, future = client.start_request("probe")
        assert wait_for(lambda: bool(requests)), "server did not ask the client"
        ident, method, params = requests[0]
        assert (ident, method) == ("s1", "confirm")
        client.respond(ident, {"approved": True})
        assert future.result(20) == {"approved": True}
        assert events and events[0][0] == "session" and events[0][1]["agent"] is True
    finally:
        client.stop(grace=5)


def test_serve_client_reports_missing_interpreter(tmp_path):
    with pytest.raises(OSError):
        ServeClient(str(tmp_path / "definitely-missing-python"), tmp_path)


def test_serve_client_rejects_requests_after_exit(tmp_path):
    script = tmp_path / "stub.py"
    script.write_text(STUB_SERVER, encoding="utf-8")
    client = ServeClient(sys.executable, tmp_path, python_args=[str(script)])
    client.stop(grace=5)
    with pytest.raises(RpcError) as error:
        client.request("initialize", timeout=5)
    assert error.value.code == gui_protocol.EXITED


# -- one-shot CLI process ---------------------------------------------------
def test_cli_call_parses_json_and_streams_stderr(tmp_path):
    robot = tmp_path / "robot.sql"
    robot.write_text("CREATE TABLE Timer(name String); INSERT INTO Timer(name) VALUES('t0');", encoding="utf-8")
    lines = []
    call = CliCall(resolve_python(str(ROOT), ""), cli_args("check", robot=str(robot)), ROOT,
                   on_stderr=lines.append)
    result = call.wait()
    assert result.code == 0 and result.json["ok"] is True and result.json["valid"] is True
    assert result.stderr == "".join(lines)


def test_cli_call_reports_usage_errors(tmp_path):
    call = CliCall(resolve_python(str(ROOT), ""), cli_args("query", robot="missing.sql", sql="SHOW TABLES;"), ROOT)
    result = call.wait()
    assert result.code == 1 and result.json["ok"] is False
    assert "pymybot:" in result.stderr


# -- entry routing ----------------------------------------------------------
def test_default_entry_is_the_gui(monkeypatch, capsys):
    import pymybot.gui as gui

    called = []
    monkeypatch.setattr(gui, "run_gui", lambda args: called.append(args.command) or {"closed": True})
    code = cli.main([])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0 and payload["command"] == "gui" and called == ["gui"]


def test_no_gui_keeps_the_terminal_agent(monkeypatch, capsys, tmp_path):
    robot = tmp_path / "robot.sql"
    robot.write_text("CREATE TABLE Timer(name String); INSERT INTO Timer(name) VALUES('t0');", encoding="utf-8")
    called = []

    async def run_cli_agent(args, stop):
        called.append(args)
        return {"mode": "agent", "output": "offline", "tool_events": []}

    monkeypatch.setitem(sys.modules, "pymybot.agent", SimpleNamespace(run_cli_agent=run_cli_agent))
    code = cli.main(["--no-gui", "--robot", str(robot), "--task", "hi", "--model", "openai:test"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0 and payload["mode"] == "agent" and called[0].command == "agent"


def test_no_gui_after_a_subcommand_still_selects_the_cli(monkeypatch, capsys, tmp_path):
    robot = tmp_path / "robot.sql"
    robot.write_text("CREATE TABLE Timer(name String); INSERT INTO Timer(name) VALUES('t0');", encoding="utf-8")
    code = cli.main(["--no-gui", "hardware", "--robot", str(robot)])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0 and payload["command"] == "hardware" and payload["activated"] is False


def test_top_level_no_agent_selects_the_cli_controller(capsys, tmp_path):
    """--no-agent cannot mean anything to the GUI, so it implies --no-gui."""
    robot = tmp_path / "robot.sql"
    robot.write_text("CREATE TABLE Timer(name String); INSERT INTO Timer(name) VALUES('t0');", encoding="utf-8")
    script = tmp_path / "action.mt"
    script.write_text("@Action\nt0.delay;\n5;\n@\n", encoding="utf-8")
    code = cli.main(["--no-agent", "--robot", str(robot), "--input", str(script)])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0 and payload["command"] == "run"
    assert payload["outputs"] == [{"slept": 5, "result": "OK"}]


def test_missing_display_is_actionable(monkeypatch, capsys):
    import pymybot.gui as gui

    def unavailable(args):
        raise gui.GuiUnavailable("no display name and no $DISPLAY environment variable")

    monkeypatch.setattr(gui, "run_gui", unavailable)
    code = cli.main([])
    payload = json.loads(capsys.readouterr().out)
    assert code == 1 and payload["ok"] is False
    assert "--no-gui" in payload["error"]["message"]


def test_frozen_gui_uses_the_sibling_cli(monkeypatch, tmp_path):
    gui = tmp_path / "mybot-gui"
    cli = tmp_path / ("pymybot.exe" if os.name == "nt" else "pymybot")
    gui.write_text("", encoding="utf-8")
    cli.write_text("", encoding="utf-8")
    monkeypatch.setattr(gui_protocol.sys, "frozen", True, raising=False)
    monkeypatch.setattr(gui_protocol.sys, "executable", str(gui))

    assert gui_protocol.resolve_python(str(tmp_path), "") == str(cli)
    assert gui_protocol._frozen_args(str(cli), ["-m", "pymybot", "serve"]) == ["serve"]
    assert gui_protocol._frozen_args("/usr/bin/python", ["-m", "pymybot", "serve"]) == [
        "-m", "pymybot", "serve"]


def test_gui_package_and_protocol_import_without_qt():
    script = '''
import importlib.abc
import sys
from types import SimpleNamespace
class NoQt(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "PySide6" or fullname.startswith("PySide6."):
            raise ModuleNotFoundError("PySide6 unavailable", name=fullname)
sys.meta_path.insert(0, NoQt())
import pymybot.gui as gui
from pymybot.gui import config, protocol
from pymybot import cli
assert "pymybot.gui.app" not in sys.modules
assert not any(name.startswith("PySide6") for name in sys.modules)
try:
    gui.run_gui(SimpleNamespace())
except gui.GuiUnavailable as exc:
    assert "PySide6" in str(exc) and "pymybot[gui]" in str(exc)
    assert "--no-gui" in str(exc)
else:
    raise AssertionError("missing Qt was not reported")
'''
    result = subprocess.run([sys.executable, "-c", script], cwd=ROOT, text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr


# -- native window ----------------------------------------------------------
@pytest.fixture(scope="session")
def qapp():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("QT_QPA_PLATFORM", "offscreen")
        application = QApplication.instance() or QApplication([])
        application.setQuitOnLastWindowClosed(False)
        yield application


class FakeClient:
    def __init__(self, *args, **kwargs):
        self.alive = True
        self.requests = []
        self.replies = []
        self.cancelled = []
        self.futures = []
        self.stopped = threading.Event()
        self.options = kwargs

    def request(self, method, timeout=None):
        return {"protocol": 1, "agent": True}

    def start_request(self, method, params):
        self.requests.append((method, params))
        future = Future()
        self.futures.append(future)
        return len(self.requests), future

    def respond(self, ident, result):
        self.replies.append((ident, result))

    def cancel(self, ident):
        self.cancelled.append(ident)

    def stop(self, grace=1):
        self.alive = False
        for future in self.futures:
            if not future.done():
                future.set_exception(RpcError("stopped", code=gui_protocol.CANCELLED))
        self.stopped.set()


@pytest.fixture
def app_factory(monkeypatch, qapp, tmp_path):
    from pymybot.gui import app as gui_app

    instances = []
    monkeypatch.setattr(gui_app, "ServeClient", FakeClient)

    def build(config_path=None, config=None):
        config = config or GuiConfig(workspace=str(ROOT), robot=str(ROOT / "robots" / "relay-test.sql"))
        with monkeypatch.context() as patch:
            patch.setattr(gui_app.App, "_refresh_hardware", lambda self, *args, **kwargs: None)
            instance = gui_app.App(config, config_path or tmp_path / "settings.json")
        instance._start_timer.stop()
        instance.show()
        instance.activateWindow()
        qapp.processEvents()
        instances.append(instance)
        return gui_app, instance

    yield build
    for instance in instances:
        instance.shutdown()
        instance.close()
        instance.wait_for_shutdown()
        instance.deleteLater()
    qapp.processEvents()


@pytest.fixture
def ui(app_factory):
    return app_factory()


@pytest.fixture
def interact(qapp):
    from PySide6.QtCore import QTimer
    from PySide6.QtTest import QTest

    failures = []

    def schedule(action):
        def run():
            dialog = qapp.activeModalWidget()
            try:
                assert dialog is not None, "expected a real modal widget"
                action(dialog, QTest)
            except BaseException as exc:
                failures.append(exc)
                if dialog is not None:
                    dialog.reject()
        QTimer.singleShot(0, run)

    yield schedule
    assert not failures, failures


def qt_wait(qapp, predicate, timeout=3000):
    from PySide6.QtTest import QTest

    deadline = time.monotonic() + timeout / 1000
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        QTest.qWait(10)
    return False


def attach_client(app):
    client = FakeClient()
    app.serve = client
    app.agent_available = True
    return client


def test_role_selector_binds_agent_params_and_reset(app_factory, monkeypatch, tmp_path):
    from pymybot.roles import create_role

    monkeypatch.setenv("MYBOT_HOME", str(tmp_path / "home"))
    role = create_role("tech")
    config = GuiConfig(workspace=str(ROOT), robot=str(ROOT / "robots" / "relay-test.sql"),
                       role=role.name, skills_dir="global-skills", mcp_config="global-mcp.json")
    gui, app = app_factory(config=config)
    assert app.role_box.currentData() == "tech"
    assert app.context_entries["skills_dir"].text() == str(role.skills_dir)
    assert not app.context_entries["skills_dir"].isEnabled()
    app.agent_parallel.depth.setChecked(True)
    app.agent_parallel.yield_action.setChecked(True)
    app.agent_parallel.timer.setChecked(True)
    params = app._agent_params("hello")
    assert (params["parallelDepth"], params["parallelYield"], params["parallelWait"]) == ("path", "action", "timer")
    assert params["role"] == "tech"
    assert "skillsDir" not in params and "mcpConfig" not in params

    client = attach_client(app)
    app.new_conversation()
    assert client.requests[-1] == ("agent.reset", {"clearHistory": True, "role": "tech"})


def test_window_builds_with_robot_context(ui):
    gui, app = ui
    assert isinstance(app, gui.QMainWindow)
    assert app.robot_box.currentText() == "robots/relay-test.sql"
    assert app.send_button.isEnabled() and not app.stop_button.isEnabled()
    assert "未启动" in app.status_state.text()
    assert [app.notebook.tabText(i) for i in range(2)] == ["对话", "日志"]


def color_contrast(first, second):
    def luminance(color):
        rgb = (color.redF(), color.greenF(), color.blueF())
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return sum(c * weight for c, weight in zip(linear, (0.2126, 0.7152, 0.0722)))

    values = sorted((luminance(first), luminance(second)))
    return (values[1] + 0.05) / (values[0] + 0.05)


@pytest.mark.parametrize("dark_system", [False, True])
def test_theme_is_readable_without_changing_system_palette(app_factory, qapp, dark_system):
    from PySide6.QtGui import QColor, QPalette

    original = qapp.palette()
    system = QPalette(original)
    if dark_system:
        for role in (QPalette.ColorRole.Window, QPalette.ColorRole.Base, QPalette.ColorRole.Button):
            system.setColor(role, QColor("#202020"))
        for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
            system.setColor(role, QColor("#eeeeee"))
    qapp.setPalette(system)
    dialogs = []
    try:
        gui, app = app_factory()
        dialogs = [gui.SettingsDialog(app, app.cfg, str(ROOT)), gui.ToolDialog(app, "run", "{}")]
        for dialog in dialogs:
            dialog.show()
        qapp.processEvents()
        assert qapp.palette() == system
        assert app.font().pointSizeF() >= 10
        for widget in [app, *dialogs]:
            palette = widget.palette()
            assert palette.color(QPalette.ColorRole.Window).lightnessF() > 0.9
            assert color_contrast(palette.windowText().color(), palette.window().color()) >= 4.5
        for widget in (app.chat, app.log, app.task_box, app.robot_box, app.timeout_box,
                       app.hardware_tree, dialogs[0].entries["model"], dialogs[1].arguments):
            for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
                palette = widget.palette()
                assert color_contrast(palette.color(group, QPalette.ColorRole.Text),
                                      palette.color(group, QPalette.ColorRole.Base)) >= 4.5
                assert color_contrast(palette.color(group, QPalette.ColorRole.HighlightedText),
                                      palette.color(group, QPalette.ColorRole.Highlight)) >= 4.5
        for color in gui.PALETTE.values():
            assert color_contrast(QColor(color), app.chat.palette().base().color()) >= 4.5
        assert app.task_box.palette().placeholderText().color().alpha() == 255
        assert color_contrast(app.task_box.palette().placeholderText().color(),
                              app.task_box.palette().base().color()) >= 4.5
        for label in app.findChildren(gui.QLabel):
            assert color_contrast(label.palette().windowText().color(), QColor("#f3f5f8")) >= 4.5
        for enabled in (True, False):
            app.send_button.setEnabled(enabled)
            app.stop_button.setEnabled(enabled)
            qapp.processEvents()
            for button in (app.send_button, app.stop_button):
                palette = button.palette()
                assert color_contrast(palette.buttonText().color(), palette.button().color()) >= 4.5
        assert dialogs[1].deny_button.isDefault()
        assert not dialogs[1].approve_button.autoDefault()
    finally:
        for dialog in dialogs:
            dialog.close()
            dialog.deleteLater()
        qapp.setPalette(original)


def test_chat_lines_and_deltas_form_one_transcript(ui):
    _, app = ui
    app._chat_line("你：你好", "user")
    app._chat_delta("第一段")
    app._chat_delta("接续")
    app._chat_line("→ list_hardware {}", "tool")
    app._chat_delta("结论")
    assert app.chat.toPlainText().strip().splitlines() == ["你：你好", "第一段接续", "→ list_hardware {}", "结论"]


def test_assistant_markdown_is_rendered_without_loading_html(ui):
    gui, app = ui
    app._chat_delta("**粗体**\n\n- 甲\n- 乙")
    app._chat_line("[完成]", "system")
    bold = app.chat.document().find("粗体")
    assert not bold.isNull()
    assert bold.charFormat().fontWeight() == gui.QFont.Weight.Bold
    assert "**粗体**" not in app.chat.toPlainText()
    assert not app.chat.openLinks() and not app.chat.openExternalLinks()

    text = '<img src="file:///etc/passwd"><b>not HTML</b> & entity'
    app._chat_delta(text)
    app._chat_line("[完成]", "system")
    assert text in app.chat.toPlainText()


def test_streaming_and_logs_are_colored_plain_text(ui):
    gui, app = ui
    text = '<img src="file:///etc/passwd"><b>not HTML</b> & entity'
    app._chat_line(text, "user")
    app._chat_delta(text)
    app._log(text)
    assert app.chat.toPlainText() == text + "\n" + text
    assert app.log.toPlainText() == text + "\n"
    cursor = app.chat.textCursor()
    cursor.setPosition(1)
    assert cursor.charFormat().foreground().color().name() == gui.PALETTE["user"]
    cursor.movePosition(gui.QTextCursor.MoveOperation.End)
    assert cursor.charFormat().foreground().color().name() == gui.PALETTE["assistant"]
    assert app.chat.isReadOnly() and app.log.isReadOnly()


@pytest.mark.parametrize("decision", ["approve", "deny", "close", "escape"])
def test_confirm_request_round_trips_to_the_server(ui, interact, decision):
    gui, app = ui
    client = attach_client(app)

    def choose(dialog, test):
        assert isinstance(dialog, gui.ToolDialog)
        assert dialog.arguments.isReadOnly()
        assert '"script": "<b>a.mt</b>"' in dialog.arguments.toPlainText()
        if decision == "close":
            dialog.close()
        elif decision == "escape":
            test.keyClick(dialog, gui.Qt.Key.Key_Escape)
        else:
            button = dialog.approve_button if decision == "approve" else dialog.deny_button
            test.mouseClick(button, gui.Qt.MouseButton.LeftButton)

    interact(choose)
    app._on_request(app.generation, "s1", "confirm",
                    {"tool": "run_action_script", "arguments": {"script": "<b>a.mt</b>"}})
    assert client.replies == [("s1", {"approved": decision == "approve"})]


def test_oversized_tool_arguments_are_denied(ui, interact):
    gui, app = ui
    client = attach_client(app)

    def dismiss(dialog, test):
        assert isinstance(dialog, gui.QMessageBox)
        assert "参数过长" in dialog.windowTitle()
        assert dialog.textFormat() == gui.Qt.TextFormat.PlainText
        test.mouseClick(dialog.button(gui.QMessageBox.StandardButton.Ok), gui.Qt.MouseButton.LeftButton)

    interact(dismiss)
    app._on_request(app.generation, "s1", "confirm",
                    {"tool": "<b>run</b>", "arguments": {"script": "s" * 5000}})
    assert client.replies == [("s1", {"approved": False})]
    assert "已拒绝（参数过长）" in app.chat.toPlainText()


@pytest.mark.parametrize("invalidate", ["restart", "exit", "close", "replace"])
def test_approval_never_replies_to_a_replacement(ui, interact, invalidate):
    gui, app = ui
    old = attach_client(app)
    replacement = FakeClient()
    generation = app.generation

    def replace(dialog, test):
        if invalidate == "restart":
            app._restart_server()
        elif invalidate == "exit":
            app._on_serve_exit(generation, 1)
        elif invalidate == "close":
            app.close()
        app.serve = replacement
        test.mouseClick(dialog.approve_button, gui.Qt.MouseButton.LeftButton)

    interact(replace)
    app._on_request(generation, "s1", "confirm", {"tool": "run", "arguments": {}})
    assert old.replies == [] and replacement.replies == []
    app.serve = None
    old.stop()


def test_settings_save_reports_success_and_failure(app_factory, tmp_path):
    _, app = app_factory()
    assert app._save() is True
    assert "设置已写入" in app.log.toPlainText()
    assert (tmp_path / "settings.json").is_file()
    _, failing = app_factory(config_path=tmp_path)
    assert failing._save() is False
    assert "设置保存失败" in failing.log.toPlainText()
    assert "配置写入失败" in failing.status_notice.text()


def test_settings_dialog_save_updates_controls_and_restarts(ui, interact, monkeypatch, tmp_path):
    gui, app = ui
    restarted = []
    monkeypatch.setattr(app, "_restart_server", lambda: restarted.append(True))
    monkeypatch.setattr(app, "_refresh_hardware", lambda: None)

    def save(dialog, test):
        assert isinstance(dialog, gui.SettingsDialog)
        dialog.entries["model"].setText("openai:test")
        dialog.entries["module_paths"].setPlainText("modules\n extra \n")
        dialog.entries["read_vars"].setText("v0,v0,bad name,v1")
        dialog.entries["camera_vars"].setText("camera0")
        dialog.entries["vars"].setPlainText("user=alice\npass=secret\nbad line")
        dialog.entries["scripts_dir"].setText("scripts")
        dialog.timeout.setValue(12.5)
        dialog.requests.setValue(3)
        dialog.tools.setValue(5)
        dialog.session_log.setChecked(False)
        test.mouseClick(dialog.buttons.button(gui.QDialogButtonBox.StandardButton.Save), gui.Qt.MouseButton.LeftButton)

    interact(save)
    app.open_settings()
    assert restarted == [True]
    assert app.cfg.model == "openai:test" and app.cfg.module_paths == ["modules", "extra"]
    assert app.timeout_box.value() == 12.5 and app.requests_box.value() == 3 and app.tools_box.value() == 5
    assert app.read_vars_entry.text() == "v0,v1" and app.camera_vars_entry.text() == "camera0"
    assert app.cfg.vars == {"user": "alice", "pass": "secret"}
    assert app.context_entries["scripts_dir"].text() == "scripts"
    assert "openai:test" in app.model_label.text()
    stored = json.loads((tmp_path / "settings.json").read_text())
    assert stored["session_log"] is False and stored["timeout"] == 12.5
    assert "vars" not in stored
    assert "设置已保存" in app.status_notice.text()


@pytest.mark.parametrize("cancel", ["button", "escape", "close"])
def test_settings_cancel_does_not_apply(ui, interact, tmp_path, cancel):
    gui, app = ui
    original = app.cfg.model

    def dismiss(dialog, test):
        dialog.entries["model"].setText("must-not-save")
        dialog.session_log.setChecked(False)
        if cancel == "button":
            test.mouseClick(dialog.buttons.button(gui.QDialogButtonBox.StandardButton.Cancel), gui.Qt.MouseButton.LeftButton)
        elif cancel == "escape":
            test.keyClick(dialog, gui.Qt.Key.Key_Escape)
        else:
            dialog.close()

    interact(dismiss)
    app.open_settings()
    assert app.cfg.model == original and app.cfg.session_log is True
    assert not (tmp_path / "settings.json").exists()


def test_settings_failure_notice_after_modal_save(app_factory, interact, monkeypatch, tmp_path):
    gui, app = app_factory(config_path=tmp_path)
    monkeypatch.setattr(app, "_refresh_hardware", lambda: None)
    interact(lambda dialog, test: test.mouseClick(
        dialog.buttons.button(gui.QDialogButtonBox.StandardButton.Save), gui.Qt.MouseButton.LeftButton))
    app.open_settings()
    assert "已应用" in app.status_notice.text() and "写入失败" in app.status_notice.text()


@pytest.mark.parametrize("wide", [False, True])
def test_permission_toggle_never_persists(ui, tmp_path, wide):
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QStyle, QStyleOptionButton

    gui, app = ui
    for toggle in (app.hardware_toggle, app.actions_toggle):
        if wide:
            toggle.setFixedWidth(toggle.sizeHint().width() * 3)
        option = QStyleOptionButton()
        toggle.initStyleOption(option)
        indicator = toggle.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, option, toggle)
        QTest.mouseClick(toggle, gui.Qt.MouseButton.LeftButton, pos=indicator.center())
    assert app.hardware_toggle.isChecked() and app.actions_toggle.isChecked()
    assert "允许硬件" in app.status_busy.text() and "自动批准动作" in app.status_busy.text()
    app._save()
    stored = json.loads((tmp_path / "settings.json").read_text())
    assert "allow_hardware" not in stored and "allow_actions" not in stored
    assert not GuiConfig.load(tmp_path / "settings.json").allow_hardware


@pytest.mark.parametrize("allow", [True, False])
def test_hardware_permission_is_confirmed_before_each_turn(ui, interact, allow):
    gui, app = ui
    client = attach_client(app)
    app.hardware_toggle.setChecked(True)
    app.actions_toggle.setChecked(True)
    app.task_box.setPlainText("列出硬件")

    def decide(dialog, test):
        assert isinstance(dialog, gui.QMessageBox)
        assert dialog.windowTitle() == "确认硬件权限"
        button = gui.QMessageBox.StandardButton.Ok if allow else gui.QMessageBox.StandardButton.Cancel
        test.mouseClick(dialog.button(button), gui.Qt.MouseButton.LeftButton)

    interact(decide)
    app.send_task()
    if allow:
        assert client.requests[0][1]["allowHardware"] is True
        assert client.requests[0][1]["allowActions"] is True
        app._turn_done(app.generation, app.turn_id, {}, None)
        app.task_box.setPlainText("第二轮")
        interact(decide)
        app.send_task()
        assert len(client.requests) == 2
    else:
        assert not client.requests and app.task_box.toPlainText() == "列出硬件"


def test_hardware_confirmation_cannot_authorize_replacement(ui, interact):
    gui, app = ui
    old = attach_client(app)
    new = FakeClient()
    app.hardware_toggle.setChecked(True)
    app.task_box.setPlainText("列出硬件")

    def replace(dialog, test):
        app.generation += 1
        app.serve = new
        test.mouseClick(dialog.button(gui.QMessageBox.StandardButton.Ok), gui.Qt.MouseButton.LeftButton)

    interact(replace)
    app.send_task()
    assert not old.requests and not new.requests
    assert app.task_box.toPlainText() == "列出硬件"


@pytest.mark.parametrize("key", ["Key_Return", "Key_Enter"])
def test_ctrl_enter_sends_with_native_shortcut(ui, qapp, key):
    from PySide6.QtTest import QTest

    gui, app = ui
    client = attach_client(app)
    app.task_box.setPlainText("列出硬件")
    app.task_box.setFocus()
    assert qt_wait(qapp, app.task_box.hasFocus)
    QTest.keyClick(app.task_box, getattr(gui.Qt.Key, key), gui.Qt.KeyboardModifier.ControlModifier)
    assert len(client.requests) == 1 and client.requests[0][0] == "agent.ask"
    assert client.requests[0][1]["task"] == "列出硬件"
    assert client.requests[0][1]["allowHardware"] is False
    assert app.task_box.toPlainText() == ""
    assert not app.send_button.isEnabled() and not app.new_button.isEnabled()
    assert app.stop_button.isEnabled()


def test_request_includes_current_paths_variables_and_budgets(ui):
    _, app = ui
    client = attach_client(app)
    app.context_entries["skills_dir"].setText("skills")
    app.context_entries["camera_src_dir"].setText("images")
    app.context_entries["module_paths"].setText(os.pathsep.join(["modules", "other"]))
    app.read_vars_entry.setText("v0，v1,v0,bad name")
    app.camera_vars_entry.setText("cam")
    app.timeout_box.setValue(2.5)
    app.requests_box.setValue(2)
    app.tools_box.setValue(4)
    app.cfg.vars = {"user": "alice"}
    app.task_box.setPlainText("hello")
    app.send_button.click()
    params = client.requests[0][1]
    assert params["skillsDir"] == str(ROOT / "skills")
    assert params["cameraSrcDir"] == str(ROOT / "images")
    assert params["modulePaths"] == [str(ROOT / "modules"), str(ROOT / "other")]
    assert params["readVars"] == ["v0", "v1"] and params["cameraVars"] == ["cam"]
    assert params["vars"] == {"user": "alice"}
    assert (params["timeout"], params["maxRequests"], params["maxToolCalls"]) == (2.5, 2, 4)


def test_abort_button_targets_the_server_not_the_agent_turn(ui, qapp):
    _, app = ui
    client = attach_client(app)
    app.task_box.setPlainText("hello")
    app.send_button.click()
    app.abort_button.click()

    assert client.requests[-1] == ("abort", {})
    assert client.cancelled == [1]
    client.futures[-1].set_result({"state": "Aborted", "safe_failures": []})
    assert qt_wait(qapp, lambda: "急停完成" in app.status_notice.text())


def test_composer_sends_without_a_server_and_remembers_the_task(ui, monkeypatch):
    _, app = ui
    started = []
    monkeypatch.setattr(app, "_start_server", lambda: started.append(True))
    app.task_box.setPlainText("列出硬件")
    app.send_task()
    assert app.pending_task == "列出硬件" and started == [True]
    assert app.stop_button.isEnabled()
    app.stop_button.click()
    assert app.pending_task == "" and not app.stop_button.isEnabled()


@pytest.mark.parametrize("cancel", [False, True])
def test_startup_sends_only_the_queued_task_and_preserves_new_draft(ui, monkeypatch, cancel):
    _, app = ui
    monkeypatch.setattr(app, "_start_server", lambda: None)
    app.task_box.setPlainText("queued task")
    app.send_task()
    app.task_box.setPlainText("unsent draft")
    if cancel:
        app.stop_button.click()
    client = FakeClient()
    app._server_started(app.generation, (client, {"agent": True, "protocol": 1}), None)
    assert app.task_box.toPlainText() == "unsent draft"
    assert app.pending_task == ""
    assert len(client.requests) == (0 if cancel else 1)
    if not cancel:
        assert client.requests[0][1]["task"] == "queued task"


def test_stop_and_reset_native_buttons(ui, qapp):
    _, app = ui
    client = attach_client(app)
    app.task_box.setPlainText("hello")
    app.send_button.click()
    app.stop_button.click()
    assert client.cancelled == [1]
    client.futures[0].set_exception(RpcError("cancelled", code=gui_protocol.CANCELLED))
    assert qt_wait(qapp, lambda: not app.busy)
    assert "[已停止]" in app.chat.toPlainText()
    app.new_button.click()
    assert client.requests[-1] == ("agent.reset", {})
    client.futures[-1].set_result({})
    assert qt_wait(qapp, lambda: "新对话，硬件已释放" in app.chat.toPlainText())


def test_stale_generations_and_reused_turn_ids_are_ignored(ui):
    _, app = ui
    attach_client(app)
    app.generation = 5
    app.turn_id = 1
    app._set_busy(True)
    app._on_notify(4, "agent.event", {"id": 1, "event": {"type": "text_delta", "text": "stale"}})
    app._on_request(4, "s1", "confirm", {})
    app._turn_done(4, 1, {"output": "stale"}, None)
    app._on_reset(4, None)
    app._on_serve_exit(4, 1)
    assert app.busy and app.turn_id == 1 and app.chat.toPlainText() == ""
    app._on_notify(5, "agent.event", {"id": 1, "event": {"type": "text_delta", "text": "current"}})
    app._turn_done(5, 1, {"output": "not duplicated", "usage": {"requests": 2}}, None)
    assert app.chat.toPlainText().startswith("current\n[完成 · 请求 2")
    assert "not duplicated" not in app.chat.toPlainText() and not app.busy


def test_callbacks_are_marshaled_to_qt_thread(ui, qapp):
    from PySide6.QtCore import QThread

    _, app = ui
    threads = []
    worker = threading.Thread(target=lambda: app.post(lambda: threads.append(QThread.currentThread())))
    worker.start()
    worker.join()
    assert threads == []
    assert qt_wait(qapp, lambda: bool(threads))
    assert threads == [qapp.thread()]


def test_restart_while_starting_defers_until_old_launch_returns(ui, monkeypatch, qapp):
    gui, app = ui
    initialized, release = threading.Event(), threading.Event()
    clients = []

    class StartingClient(FakeClient):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            clients.append(self)

        def request(self, method, timeout=None):
            if len(clients) == 1:
                initialized.set()
                assert release.wait(5)
            return super().request(method, timeout)

    monkeypatch.setattr(gui, "ServeClient", StartingClient)
    app._start_server()
    try:
        assert initialized.wait(2)
        app._set_busy(True)
        app.turn_id = 1
        app._restart_server()
        app._restart_server()
        assert app.starting and app._restart_pending and not app.busy and app.turn_id is None
        assert len(clients) == 1 and not app._start_timer.isActive()
    finally:
        release.set()
    assert qt_wait(qapp, lambda: app.serve is not None)
    assert len(clients) == 2 and clients[0].stopped.is_set()
    assert clients[0] not in app._clients
    assert app.serve is clients[1] and not app._restart_pending


def test_finished_lifecycle_workers_are_released(ui):
    _, app = ui
    for _ in range(4):
        app._background(lambda: None, lifecycle=True)
        app.wait_for_shutdown()
        assert len(app._lifecycle_workers) == 1


def test_restart_stops_an_existing_client_before_the_replacement(ui, monkeypatch, qapp):
    gui, app = ui
    stopping, release = threading.Event(), threading.Event()

    class SlowStop(FakeClient):
        def stop(self, grace=1):
            stopping.set()
            assert release.wait(5)
            super().stop(grace)

    old = app.serve = SlowStop()
    app._restart_server()
    try:
        assert stopping.wait(2)
        app._restart_server()
        app._start_server()
        assert app._retiring and app.serve is None and not app.starting
    finally:
        release.set()
    assert qt_wait(qapp, lambda: app.serve is not None)
    assert old.stopped.is_set() and isinstance(app.serve, FakeClient)


def test_close_during_initialize_stops_child_without_pumping(ui, monkeypatch):
    gui, app = ui
    initialized = threading.Event()
    clients = []

    class StartingClient(FakeClient):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            clients.append(self)

        def request(self, method, timeout=None):
            initialized.set()
            assert self.stopped.wait(5)
            raise RpcError("closed")

    monkeypatch.setattr(gui, "ServeClient", StartingClient)
    app._start_server()
    assert initialized.wait(2)
    start = time.monotonic()
    app.close()
    assert not app.isVisible()
    # Closing must not wait for the initialize request's five-second guard;
    # leave headroom for scheduling on loaded CI workers.
    assert time.monotonic() - start < 4
    assert clients[0].stopped.wait(2)
    app.wait_for_shutdown()
    assert not app._pump_timer.isActive() and not app._start_timer.isActive()
    assert app.serve is None and not app._restart_pending


def test_close_before_client_constructor_finishes_stops_late_child(ui, monkeypatch):
    gui, app = ui
    constructing, release = threading.Event(), threading.Event()
    clients = []

    class LateClient(FakeClient):
        def __init__(self, *args, **kwargs):
            constructing.set()
            assert release.wait(5)
            super().__init__(*args, **kwargs)
            clients.append(self)

    monkeypatch.setattr(gui, "ServeClient", LateClient)
    app._start_server()
    try:
        assert constructing.wait(2)
        app._restart_server()
        app.close()
        assert not app.isVisible()
    finally:
        release.set()
    app.wait_for_shutdown()
    assert len(clients) == 1 and clients[0].stopped.is_set()
    assert not app._restart_pending and not app._start_timer.isActive()


def test_close_after_initialize_before_callback_stops_registered_child(ui):
    _, app = ui
    app._start_server()
    app.wait_for_shutdown()
    assert app.starting and not app.queue.empty()
    clients = list(app._clients)
    app.close()
    app.wait_for_shutdown()
    assert all(client.stopped.is_set() for client in clients)
    assert app.serve is None and not app.isVisible()


def test_close_while_retiring_never_starts_replacement(ui, qapp):
    _, app = ui
    old = attach_client(app)
    app._restart_server()
    app.close()
    app.wait_for_shutdown()
    assert qt_wait(qapp, lambda: old.stopped.is_set())
    assert app.serve is None and not app._start_timer.isActive()
    app._retired(None, None)
    app._schedule_start()
    app._restart_server()
    app._start_server()
    assert app.serve is None and not app._start_timer.isActive()


@pytest.mark.parametrize("confirm", [False, True])
def test_busy_close_can_cancel_or_shut_down(ui, interact, confirm):
    gui, app = ui
    client = attach_client(app)
    app._set_busy(True)
    button = gui.QMessageBox.StandardButton.Ok if confirm else gui.QMessageBox.StandardButton.Cancel
    interact(lambda dialog, test: test.mouseClick(dialog.button(button), gui.Qt.MouseButton.LeftButton))
    app.close()
    assert app.isVisible() is not confirm
    assert app._stopping is confirm
    if confirm:
        assert client.stopped.wait(2)
    else:
        assert not client.stopped.is_set()


def test_close_stops_real_serve_process_without_ui_callback(ui, tmp_path):
    _, app = ui
    script = tmp_path / "stub.py"
    script.write_text(STUB_SERVER, encoding="utf-8")
    client = ServeClient(sys.executable, tmp_path, python_args=[str(script)])
    assert client.request("initialize", timeout=5)["agent"]
    app.serve = client
    try:
        app.close()
        app.wait_for_shutdown()
        assert client._proc.wait(timeout=3) == 0
        assert not app.isVisible()
    finally:
        client.stop(grace=1)


def test_session_logging_flag_reaches_server(ui, monkeypatch, qapp):
    gui, app = ui
    app.cfg.session_log = False
    app._start_server()
    assert qt_wait(qapp, lambda: app.serve is not None)
    assert app.serve.options["python_args"] == ("-m", "pymybot", "serve", "--no-session-log")


def test_workspace_sql_and_directory_choosers(ui, monkeypatch, tmp_path):
    gui, app = ui
    robot = tmp_path / "outside.sql"
    robot.write_text("-- structure", encoding="utf-8")
    monkeypatch.setattr(app, "_refresh_hardware", lambda: None)
    restarted = []
    monkeypatch.setattr(app, "_restart_server", lambda: restarted.append(True))
    monkeypatch.setattr(gui.QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path))
    app.pick_workspace()
    assert app.cfg.workspace == str(tmp_path) and app.cfg.robot == str(robot)
    assert restarted == [True]
    external = ROOT / "robots" / "relay-test.sql"
    monkeypatch.setattr(gui.QFileDialog, "getOpenFileName", lambda *args: (str(external), "SQL (*.sql)"))
    app.pick_robot()
    assert app.cfg.robot == str(external) and app.robot_box.currentData() == str(external)
    app._browse_into(app.context_entries["scripts_dir"])
    assert app.cfg.scripts_dir == str(tmp_path)
    monkeypatch.setattr(gui.QFileDialog, "getExistingDirectory", lambda *args: "")
    app.pick_workspace()
    assert app.cfg.robot == str(external) and restarted == [True]


def test_hardware_tree_ignores_outdated_results(ui, monkeypatch):
    _, app = ui
    callbacks = []
    monkeypatch.setattr(app, "_background", lambda work, done, **kwargs: callbacks.append(done))
    app._refresh_hardware()
    app._refresh_hardware()
    stale = SimpleNamespace(json={"ok": True, "hardware": [{"name": "stale"}]})
    current = SimpleNamespace(json={"ok": True, "hardware": [{"name": "v0", "type": "Timer", "metadata": {"x": 1}}]})
    callbacks[0](stale, None)
    assert app.hardware_tree.topLevelItemCount() == 0
    callbacks[1](current, None)
    assert app.hardware_tree.topLevelItemCount() == 1
    item = app.hardware_tree.topLevelItem(0)
    assert [item.text(i) for i in range(3)] == ["v0", "Timer", '{"x": 1}']
    assert app.hardware_note.text() == "1 个变量（结构预览，非实时状态）"


def test_missing_display_fails_before_qapplication(ui, monkeypatch):
    gui, _ = ui
    from pymybot.gui import GuiUnavailable

    monkeypatch.setattr(gui.sys, "platform", "linux")
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(gui, "QApplication", lambda *a: pytest.fail("QApplication must not be touched"))
    with pytest.raises(GuiUnavailable, match="No graphical display"):
        gui.run_gui(SimpleNamespace())
    for platform in ("offscreen", "minimal"):
        monkeypatch.setenv("QT_QPA_PLATFORM", platform)
        gui._check_display()


def test_run_gui_uses_existing_qapplication_and_returns_closed(ui, monkeypatch, qapp, tmp_path):
    gui, _ = ui
    monkeypatch.setenv("MYBOT_GUI_SPLASH", "0")
    monkeypatch.setattr(gui, "config_home", lambda: tmp_path)
    monkeypatch.setattr(gui.App, "_refresh_hardware", lambda self, *args, **kwargs: None)

    def close_window():
        for window in qapp.topLevelWidgets():
            if isinstance(window, gui.App) and window.isVisible():
                window.close()

    gui.QTimer.singleShot(20, close_window)
    assert gui.run_gui(SimpleNamespace(workspace_dir=str(tmp_path))) == {"closed": True}


# -- management console -----------------------------------------------------
def test_sessions_args_builds_safe_commands():
    assert sessions_args() == ["-m", "pymybot", "sessions"]
    assert sessions_args(delete=["a"], dry_run=True) == [
        "-m", "pymybot", "sessions", "--delete=a", "--dry-run"]
    assert sessions_args(prune=True, keep=3, older_than=7, yes=True) == [
        "-m", "pymybot", "sessions", "--prune", "--keep=3", "--older-than=7", "--yes"]
    for kwargs in ({"prune": True, "delete": ["a"], "yes": True},
                   {"delete": ["a"], "dry_run": True, "yes": True},
                   {"delete": ["a"]},
                   {"delete": [""], "yes": True}):
        with pytest.raises(ValueError):
            sessions_args(**kwargs)


def test_settings_cover_backend_budgets_and_permissions(ui):
    gui, app = ui
    dialog = gui.SettingsDialog(app, app.cfg, app.cfg.workspace, "")
    try:
        assert dialog.entries["mcp_config"].text() == app.cfg.mcp_config
        assert dialog.history_turns.value() == app.cfg.history_turns
        assert dialog.history_bytes.value() == app.cfg.max_history_bytes // 1024
        dialog.file_tools.setChecked(True)
        dialog.shell_tools.setChecked(True)
        dialog.shell_grant.setChecked(True)
        dialog.history_turns.setValue(9)
        dialog.history_bytes.setValue(4096)
        dialog.max_context_enabled.setChecked(True)
        dialog.max_context_tokens.setValue(32768)
        dialog.context_reserve_tokens.setValue(1024)
        dialog.summarize_context.setChecked(True)
        dialog.summary_target_tokens.setValue(2048)
        dialog.summary_keep_recent_turns.setValue(3)
        dialog._save()
        assert dialog.values["enable_file_tools"] is True
        assert dialog.values["enable_shell"] is True
        assert dialog.values["allow_shell"] is True
        assert dialog.values["history_turns"] == 9
        assert dialog.values["max_history_bytes"] == 4096 * 1024
        assert dialog.values["max_context_tokens"] == 32768
        assert dialog.values["context_reserve_tokens"] == 1024
        assert dialog.values["context_summarize"] is True
        assert dialog.values["summary_target_tokens"] == 2048
        assert dialog.values["summary_keep_recent_turns"] == 3
    finally:
        dialog.close()


def test_send_forwards_workspace_shell_file_and_mcp_controls(ui):
    gui, app = ui
    client = attach_client(app)
    app.cfg.mcp_config = str(ROOT / "mcp.json")
    app.context_entries["mcp_config"].setText(str(ROOT / "mcp.json"))
    app._confirm_grant = lambda kind: True
    app.file_tools_toggle.setChecked(True)
    app.file_writes_toggle.setChecked(True)
    app.shell_tools_toggle.setChecked(True)
    app.shell_grant_toggle.setChecked(True)
    app.mcp_tools_toggle.setChecked(True)
    app.history_box.setValue(9)
    app.cfg.max_context_tokens = 32768
    app.cfg.context_reserve_tokens = 1024
    app.cfg.context_summarize = True
    app.cfg.summary_target_tokens = 2048
    app.cfg.summary_keep_recent_turns = 3
    assert app._send("列出硬件")
    method, params = client.requests[-1]
    assert method == "agent.ask"
    assert params["workspaceDir"] == str(Path(app.cfg.workspace).absolute())
    assert params["allowFileWrites"] is True
    assert params["enableShell"] is True and params["allowShell"] is True
    assert params["allowMcpTools"] is True
    assert params["historyTurns"] == 9
    assert params["maxHistoryBytes"] == app.cfg.max_history_bytes
    assert params["maxContextTokens"] == 32768
    assert params["contextReserveTokens"] == 1024
    assert params["summarizeContext"] is True
    assert params["summaryTargetTokens"] == 2048
    assert params["summaryKeepRecentTurns"] == 3


def test_dnfs_structure_selector_lists_config_robots(ui, tmp_path):
    gui, app = ui
    cfg_path = tmp_path / "dnfs.toml"
    cfg_path.write_text('[robots.camera]\nroot = 1\nstructure = "cam.sql"\n', encoding="utf-8")
    app.cfg.source = "dnfs"
    app.cfg.dnfs_config = str(cfg_path)
    app.cfg.dnfs_robot = "camera"
    app._load_robot_list()
    assert app.robot_box.count() == 1
    assert app.robot_box.itemData(0) == "camera"
    assert app.cfg.dnfs_robot == "camera"
    assert app._robot_path() == "camera"


def test_gui_has_no_dnfs_sync_controls(ui):
    _, app = ui
    assert not hasattr(app, "dnfs_sync_button")
    assert not hasattr(app, "_sync_dnfs")
    assert not hasattr(app, "_dnfs_cache_ready")


def test_startup_refreshes_hardware_without_dnfs_sync(qapp, monkeypatch, tmp_path):
    from pymybot.gui import app as gui_app

    calls = []
    monkeypatch.setattr(gui_app, "ServeClient", FakeClient)
    monkeypatch.setattr(gui_app.App, "_refresh_hardware", lambda self: calls.append(True))
    config = GuiConfig(workspace=str(ROOT), source="dnfs", dnfs_robot="camera")
    instance = gui_app.App(config, tmp_path / "settings.json")
    try:
        assert calls == [True]
    finally:
        instance._start_timer.stop()
        instance.shutdown()
        instance.close()
        instance.wait_for_shutdown()
        instance.deleteLater()
        qapp.processEvents()


def test_dnfs_load_uses_cache_and_clears_loading_overlay(ui, monkeypatch, qapp):
    _, app = ui
    app.cfg.source = "dnfs"
    app.cfg.dnfs_robot = "camera"
    app.context_entries["source"].setText("dnfs")
    app._gui_load = True
    client = attach_client(app)
    callbacks = []
    monkeypatch.setattr(app, "_background", lambda work, done=None, **kwargs: callbacks.append(done) if done else work())

    app._load_structure()
    assert client.requests and client.requests[-1][0] == "gui.load"
    params = client.requests[-1][1]
    assert "cachedOnly" not in params
    assert app._dnfs_blocked()
    callbacks.pop(0)({"state": "Active"}, None)
    assert not app._dnfs_blocked()
    assert app.center_tabs.isEnabled() and app.send_button.isEnabled()
    assert app.editor.run_button.isEnabled()

    app._load_structure()
    callbacks.pop(0)(None, RpcError("dnfs cache missing"))
    assert not app._dnfs_blocked()
    assert "dnfs cache missing" in app.hardware_note.text()


def test_dnfs_loading_and_restart_suppress_world_weather(ui, monkeypatch, qapp):
    from unittest.mock import Mock

    _, app = ui
    app.cfg.source = "dnfs"
    app.cfg.dnfs_robot = "camera"
    app.context_entries["source"].setText("dnfs")
    app._gui_load = True
    app._robot_active = True
    attach_client(app)
    recorder = {}
    rain = Mock()
    played = []
    monkeypatch.setattr(app.scene3d, "_set", lambda name, value: recorder.__setitem__(name, value) or True)
    monkeypatch.setattr(app.scene3d, "_reset_view", lambda *a, **k: None)
    monkeypatch.setattr(app.scene3d, "_push_floor", lambda *a, **k: True)
    monkeypatch.setattr(app.scene3d, "_start_rain", rain)
    monkeypatch.setattr(app.scene3d, "_play_thunder", lambda: played.append(True))

    def frame(t, strike=0, flash=0.0):
        return {
            "pose": {"x": 0.0, "y": 0.0, "z": 0.0, "yaw": 0.0, "roll": 0.0, "pitch": 0.0},
            "joints": [90.0] * 14,
            "scene_revision": 1,
            "t": t,
            "objects": [],
            "weather": {"rain_mm_h": 25, "strike": strike, "flash": flash},
            "scene": {"legs": [{"id": "lf", "x": 0.1, "z": 0.1, "yaw": 0.0}],
                      "parts": {"floor": {}}, "order": []},
        }

    app._apply_sim_state(frame(1))
    assert app.scene3d._weather_enabled
    assert recorder["rainRate"] == 25 and rain.call_count == 1

    app._show_dnfs_loading("正在加载 dnfs 缓存…")
    assert app._dnfs_blocked()
    assert not app.scene3d._weather_enabled
    assert recorder["rainRate"] == recorder["lightning"] == 0
    assert rain.return_value.stop.call_count == 1
    app._apply_sim_state(frame(2, strike=1, flash=0.8))
    assert recorder["rainRate"] == recorder["lightning"] == 0
    assert played == [] and rain.call_count == 1

    app._show_dnfs_loading()
    assert not app._dnfs_blocked() and app.scene3d._weather_enabled
    app._apply_sim_state(frame(3, strike=1))
    assert recorder["rainRate"] == 25 and played == [] and rain.call_count == 2
    app._apply_sim_state(frame(4, strike=2, flash=0.4))
    assert recorder["lightning"] == 0.4 and played == [True]

    app._restart_server()
    assert not app.scene3d._weather_enabled
    assert recorder["rainRate"] == recorder["lightning"] == 0
    app._apply_sim_state(frame(5, strike=3, flash=0.9))
    assert recorder["rainRate"] == recorder["lightning"] == 0
    assert len(played) == 1
    app.serve = None


def test_compact_sim_state_reuses_cached_scene_until_revision_changes(ui, monkeypatch):
    _, app = ui
    seen = []
    monkeypatch.setattr(app.scene3d, "set_pose", lambda *a, **k: True)
    monkeypatch.setattr(app.scene3d, "set_scene",
                        lambda state: seen.append((state.get("scene_revision"), state.get("scene"))) or True)
    base = {
        "pose": {"x": 0.0, "y": 0.0, "z": 0.0, "yaw": 0.0, "roll": 0.0, "pitch": 0.0},
        "joints": [90.0] * 14, "scene_revision": 7, "t": 1, "objects": [],
    }
    scene = {"legs": [], "parts": {}, "order": []}
    app._apply_sim_state({**base, "scene": scene})
    app._apply_sim_state({**base, "t": 2})
    assert seen[-1] == (7, scene)
    new_scene = {"legs": [], "parts": {"floor": {}}, "order": []}
    app._apply_sim_state({**base, "scene_revision": 8, "scene": new_scene})
    assert seen[-1] == (8, new_scene)
    app._apply_sim_state({**base, "scene_revision": 8, "t": 3})
    assert seen[-1] == (8, new_scene)


def test_retry_resends_the_last_task(ui):
    gui, app = ui
    client = attach_client(app)
    app.last_task = "列出硬件"
    app._refresh_status()
    assert app.composer_retry.isEnabled()
    app.retry_task()
    assert client.requests[-1][0] == "agent.ask"
    assert client.requests[-1][1]["task"] == "列出硬件"


def test_clear_chat_requires_confirmation(ui, interact):
    gui, app = ui
    app._chat_line("要清空的内容", "user")

    def confirm(dialog, test):
        assert isinstance(dialog, gui.QMessageBox)
        test.mouseClick(dialog.button(gui.QMessageBox.StandardButton.Ok),
                        gui.Qt.MouseButton.LeftButton)

    interact(confirm)
    app.clear_chat()
    assert app.chat.toPlainText() == ""


def test_resource_panel_previews_cached_scripts_and_skills(qapp, tmp_path):
    from pymybot.gui.dialogs import ResourcePanel

    scripts = tmp_path / "scripts"
    scripts.mkdir()
    action = scripts / "demo.mt"
    action.write_text("@Action\nrelay0.test;\n1;\n@\n", encoding="utf-8")
    skill = tmp_path / "skills" / "demo"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: demo\ndescription: demo skill\n---\n# 标题\n正文\n", encoding="utf-8")

    panel = ResourcePanel()
    try:
        panel.set_roots(scripts, tmp_path / "skills")
        panel.reload()
        assert panel.tree.topLevelItemCount() >= 2
        found = []
        for group_index in range(panel.tree.topLevelItemCount()):
            group = panel.tree.topLevelItem(group_index)
            for child_index in range(group.childCount()):
                found.append(group.child(child_index))
        script_item = next(item for item in found if item.text(0) == "demo.mt")
        panel.tree.setCurrentItem(script_item)
        panel._on_select()
        assert panel.preview.currentWidget() is panel.code
        assert "@Action" in panel.code.toPlainText()
        panel.index.read(panel._selected())
        mtime = Path(script_item.toolTip(0)).stat().st_mtime
        assert panel.index._cache[str(script_item.toolTip(0))][0] == mtime

        panel.filter.setText("demo.mt")
        assert not script_item.isHidden()
        panel.filter.setText("no-such-resource")
        assert script_item.isHidden()
    finally:
        panel.deleteLater()


def test_mcp_dialog_validates_hides_secrets_and_saves(qapp, tmp_path):
    from pymybot.gui.dialogs import McpConfigDialog

    path = tmp_path / "mcp.json"
    path.write_text(json.dumps({"mcpServers": {"demo": {
        "command": "python", "args": ["-m", "demo"], "env": {"TOKEN": "s3cret"}}}}),
        encoding="utf-8")
    dialog = McpConfigDialog(None, str(path), base_dir=str(tmp_path))
    try:
        assert dialog.table.rowCount() == 1
        assert dialog.table.item(0, 3).text() == "TOKEN"
        assert "s3cret" not in dialog.status.text() and "校验通过" in dialog.status.text()
        dialog.editor.setPlainText('{"mcpServers": {"bad name!": {"command": "python"}}}')
        assert dialog.validate() is None and "校验失败" in dialog.status.text()
        dialog.editor.setPlainText(json.dumps({"mcpServers": {"x": {
            "command": "python", "args": []}}}))
        dialog.save()
        assert dialog.saved_path == str(path)
        assert json.loads(path.read_text(encoding="utf-8"))["mcpServers"]["x"]["command"] == "python"
    finally:
        dialog.deleteLater()


def _fake_session(root, name, robot, started):
    directory = root / name
    directory.mkdir(parents=True)
    (directory / "meta.json").write_text(json.dumps({
        "started_at": started, "robot": robot, "model": "openai:test", "mode": "serve",
        "pid": 0, "version": "0.3.1"}), encoding="utf-8")
    (directory / "transcript.jsonl").write_text(
        '{"type":"session_start"}\n{"type":"session_end"}\n', encoding="utf-8")
    return directory


def test_sessions_dialog_lists_filters_deletes_and_prunes(qapp, tmp_path):
    from pymybot.gui.dialogs import SessionsDialog

    root = tmp_path / "sessions"
    _fake_session(root, "20261028-090000-12345678", "robots/a.sql", "2026-10-28T09:00:00")
    _fake_session(root, "20261029-120000-abcdef12", "robots/b.sql", "2026-10-29T12:00:00")
    dialog = SessionsDialog(None, root=root, confirm=lambda *_: True)
    try:
        assert dialog.table.rowCount() == 2
        dialog.filter.setText("b.sql")
        assert dialog.table.isRowHidden(0) is True or dialog.table.isRowHidden(1) is True
        dialog.filter.clear()
        dialog.table.selectRow(0)
        dialog.delete()
        assert len(list(root.iterdir())) == 1
        dialog.keep.setValue(1)
        dialog.prune(True)
        assert "预览" in dialog.status.text()
        dialog.prune(False)
        assert "没有可清理" in dialog.status.text()
    finally:
        dialog.deleteLater()


def test_doctor_dialog_renders_injected_payload(qapp):
    from pymybot.gui.dialogs import DoctorDialog

    payload = {"version": "0.3.1", "python": "3.14", "platform": "linux", "healthy": True,
               "checks": [{"name": "mcp", "label": "MCP", "status": "ok", "version": "1.30"}]}
    dialog = DoctorDialog(None, doctor=lambda: payload)
    try:
        assert dialog.table.rowCount() == 1
        assert "健康" in dialog.summary.text()
        assert dialog.table.item(0, 1).text() == "ok"
    finally:
        dialog.deleteLater()


def test_command_dialog_builds_argv_and_renders_contract(qapp, tmp_path):
    from pymybot.gui.dialogs import CommandDialog

    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "a.mt").write_text("@Action\n@\n", encoding="utf-8")
    dialog = CommandDialog(None, python=sys.executable, cwd=str(tmp_path),
                           robot=str(tmp_path / "robot.sql"),
                           scripts_dir=str(scripts), timeout=30)
    try:
        dialog.command.setCurrentIndex(dialog.command.findData("run"))
        dialog.script.setCurrentText("a.mt")
        dialog.timeout.setValue(5)
        argv = dialog.build_argv()
        assert argv[:3] == ["-m", "pymybot", "run"]
        assert f"--robot={tmp_path / 'robot.sql'}" in argv
        assert "--input=a.mt" in argv and "--timeout=5.0" in argv
        assert not any(a.startswith("--parallel-") for a in argv)
        dialog.parallel.timer.setChecked(True)
        assert "--parallel-wait=timer" in dialog.preview.text()
        assert "--parallel-depth" not in dialog.preview.text()
        dialog.command.setCurrentIndex(dialog.command.findData("check"))
        assert dialog.parallel.isHidden() and "--parallel-" not in dialog.preview.text()
        dialog.command.setCurrentIndex(dialog.command.findData("run"))
        assert "--parallel-wait=timer" in dialog.build_argv()

        dialog._done({"code": 0, "json": {"ok": True, "command": "run", "outputs": [1]},
                      "duration_ms": 12})
        assert "outputs" in dialog.output.toPlainText()
        assert "退出码 0" in dialog.status.text()

        dialog.command.setCurrentIndex(dialog.command.findData("doctor"))
        assert dialog.build_argv() == ["-m", "pymybot", "doctor"]

        calls = []
        dialog.command.setCurrentIndex(dialog.command.findData("sample"))
        dialog.variable.setText("v0")
        dialog.hardware.setChecked(True)
        dialog.runner = lambda argv, cwd: calls.append(argv) or {"code": 0, "json": {"ok": True}}
        dialog.confirm = lambda title, text: False
        dialog.run()
        assert calls == [] and dialog.run_button.isEnabled()

        dialog.command.setCurrentIndex(dialog.command.findData("sample"))
        dialog.hardware.setChecked(False)
        dialog.runner = lambda argv, cwd: (calls.append(argv) or
                                          {"code": 0, "json": {"ok": True}, "duration_ms": 1})
        dialog.run()
        for _ in range(100):
            qapp.processEvents()
            if calls:
                break
        assert calls and "--name=v0" in calls[0]
    finally:
        dialog.deleteLater()


# -- script editor ----------------------------------------------------------
def test_editor_opens_saves_and_tracks_dirty(qapp, tmp_path, monkeypatch):
    from pymybot.gui.editor import ScriptEditorPanel

    scripts = tmp_path / "scripts"
    scripts.mkdir()
    path = scripts / "demo.mt"
    path.write_text("@Action\n@\n", encoding="utf-8")
    panel = ScriptEditorPanel(python=sys.executable, cwd=str(tmp_path),
                              robot=str(tmp_path / "robot.sql"), scripts_root=str(scripts))
    try:
        panel.refresh_files()
        assert panel.files.count() == 2
        events = []
        panel.dirty_changed.connect(events.append)

        assert panel.open_path(str(path))
        assert panel.current_path == str(path)
        assert panel.files.currentData() == str(path)
        assert not panel.dirty and "@Action" in panel.editor.toPlainText()
        assert events == []

        panel.editor.setPlainText("@Action\nrelay0.test;\n1;\n@\n")
        assert panel.dirty and events[-1] is True and True in events
        assert panel.save()
        assert path.read_text(encoding="utf-8").startswith("@Action\nrelay0")
        assert not panel.dirty and events[-1] is False
        assert panel.status.text().startswith("已保存")

        assert panel.new_file()
        assert panel.current_path is None and not panel.dirty
        panel.editor.setPlainText("@Action\n@\n")
        target = scripts / "saved-as.mt"
        monkeypatch.setattr("pymybot.gui.editor.QFileDialog.getSaveFileName",
                            lambda *args, **kwargs: (str(target), ""))
        assert panel.save()
        assert target.read_text(encoding="utf-8") == "@Action\n@\n"
        assert panel.current_path == str(target) and not panel.dirty
    finally:
        panel.deleteLater()


def test_editor_normalizes_crlf_without_dirty_events(qapp, tmp_path):
    from pymybot.gui.editor import ScriptEditorPanel

    scripts = tmp_path / "scripts"
    scripts.mkdir()
    path = scripts / "crlf.mt"
    path.write_bytes(b"@Action\r\n@\r\n")
    panel = ScriptEditorPanel(python=sys.executable, cwd=str(tmp_path),
                              robot=str(tmp_path / "robot.sql"), scripts_root=str(scripts))
    try:
        events = []
        panel.dirty_changed.connect(events.append)
        assert panel.open_path(str(path))
        assert panel.editor.toPlainText() == "@Action\n@\n"
        panel._on_text_changed()  # simulate Qt delivering a deferred notification
        assert not panel.dirty and events == []
        assert panel.save()
        assert path.read_bytes() == b"@Action\n@\n"
    finally:
        panel.deleteLater()


def test_editor_run_check_and_argv_gates(qapp, tmp_path):
    from pymybot.gui.editor import ScriptEditorPanel

    scripts = tmp_path / "scripts"
    scripts.mkdir()
    path = scripts / "demo.mt"
    path.write_text("@Action\n@\n", encoding="utf-8")
    panel = ScriptEditorPanel(python=sys.executable, cwd=str(tmp_path),
                              robot=str(tmp_path / "robot.sql"), scripts_root=str(scripts))
    try:
        assert panel.open_path(str(path))
        panel.hardware.setChecked(True)
        check = panel.build_argv("check")
        assert check[2] == "check" and "--allow-hardware" not in check
        assert f"--input={path}" in check

        run = panel.build_argv("run")
        assert run[2] == "run" and "--allow-hardware" in run and "--timeout=180.0" in run
        assert not any(a.startswith("--parallel-") for a in run)
        panel.parallel.depth.setChecked(True)
        panel.parallel.yield_action.setChecked(True)
        panel.parallel.timer.setChecked(True)
        assert {"--parallel-depth=path", "--parallel-yield=action", "--parallel-wait=timer"} <= set(panel.build_argv("run"))
        assert panel.build_argv("check") == check

        calls = []
        panel.runner = lambda argv, cwd: (
            calls.append(argv) or
            {"code": 0, "json": {"ok": True, "command": "run", "outputs": [{"result": "OK"}]},
             "duration_ms": 3})
        panel.confirm = lambda title, text: False
        panel.run()
        assert calls == [] and panel.run_button.isEnabled() and not panel.stop_button.isEnabled()

        panel.confirm = lambda title, text: True
        panel.hardware.setChecked(False)
        panel.run()
        assert qt_wait(qapp, lambda: bool(calls) and not panel.running)
        assert calls and calls[0][2] == "run" and "--allow-hardware" not in calls[0]
        assert '"result": "OK"' in panel.output.toPlainText()
        assert "退出码 0" in panel.status.text()

        panel.runner = lambda argv, cwd: (
            calls.append(argv) or {"code": 0, "json": {"ok": True}, "duration_ms": 1})
        panel.editor.setPlainText("@Action\nrelay0.test;\n2;\n@\n")
        panel.check()
        assert qt_wait(qapp, lambda: len(calls) == 2 and not panel.running)
        assert calls[1][2] == "check"
        assert "relay0.test;\n2;" in path.read_text(encoding="utf-8")
    finally:
        panel.deleteLater()


def test_editor_reports_bad_files_and_missing_inputs(qapp, tmp_path):
    from pymybot.gui.editor import ScriptEditorPanel

    scripts = tmp_path / "scripts"
    scripts.mkdir()
    bad = scripts / "bad.mt"
    bad.write_bytes(b"\xff\xfe\x00")
    panel = ScriptEditorPanel(python=sys.executable, cwd=str(tmp_path),
                              robot=str(tmp_path / "robot.sql"), scripts_root=str(scripts))
    try:
        assert not panel.open_path(str(bad))
        assert panel.status.text().startswith("无法打开")

        assert panel.new_file()
        with pytest.raises(ValueError):
            panel.build_argv("run")
        panel.editor.setPlainText("@Action\n@\n")
        panel.current_path = str(tmp_path / "out.mt")
        panel.writer = lambda path, text: (_ for _ in ()).throw(OSError("disk full"))
        panel.set_context(robot=str(tmp_path / "robot.sql"))
        assert not panel.save()
        assert panel.status.text().startswith("保存失败")
    finally:
        panel.deleteLater()


def test_editor_tab_tracks_context_and_dirty_marker(ui, tmp_path):
    gui, app = ui
    index = app.notebook.indexOf(app.editor)
    assert index >= 0
    assert [app.notebook.tabText(i) for i in range(2)] == ["对话", "日志"]
    assert app.notebook.tabText(index) == "编辑器"
    assert app.editor.robot == app._robot_path()

    app.show_editor()
    assert app.notebook.currentWidget() is app.editor

    path = tmp_path / "edit.mt"
    path.write_text("@Action\n@\n", encoding="utf-8")
    assert app.editor.open_path(str(path))
    app.editor.editor.setPlainText("@Action\nrelay0.test;\n1;\n@\n")
    assert app.notebook.tabText(index) == "编辑器 •"
    assert app.editor.save()
    assert app.notebook.tabText(index) == "编辑器"

    other = str(ROOT / "robots" / "relay-test.sql")
    app.cfg.robot = other
    app.sync_editor()
    assert app.editor.robot == other


def test_editor_run_targets_live_scene_and_stop_cancels_request(app_factory, qapp, tmp_path):
    robot = tmp_path / "robot.sql"
    robot.write_text("CREATE TABLE Timer (name String);", encoding="utf-8")
    _gui, app = app_factory(config=GuiConfig(workspace=str(tmp_path), robot=str(robot)))
    script = tmp_path / "turn.mt"
    script.write_text("@Action\ns1.A;\n60;\n@\n", encoding="utf-8")
    assert app.editor.open_path(str(script))
    assert app.scene3d.activity.text() == "脚本已加载：turn.mt"
    app.editor.run()
    assert "后端未就绪" in app.editor.output.toPlainText()
    client = app.serve = FakeClient()
    app._gui_load = app._robot_active = True
    app._preview_id = 7
    app.center_tabs.setCurrentWidget(app.udp_preview)
    app.editor.parallel.depth.setChecked(True)
    app.editor.run()
    assert app.center_tabs.currentWidget() is app.scene_tab
    assert app.scene3d.activity.text() == "正在加载并运行脚本：turn.mt"
    assert client.requests == [("gui.run", {"input": str(script), "generation": 7,
                                "timeout": app.editor.timeout.value(), "parallelDepth": "path",
                                "parallelYield": "row", "parallelWait": "blocking"})]
    app.editor.stop()
    assert client.cancelled == [1]
    client.futures[0].set_exception(RpcError("cancelled", code=gui_protocol.CANCELLED))
    assert qt_wait(qapp, lambda: not app.editor.running)
    assert "已停止模拟器动作" in app.editor.output.toPlainText()
    app.editor.run()
    client.futures[1].set_result({"outputs": [42]})
    assert qt_wait(qapp, lambda: not app.editor.running)
    assert json.loads(app.editor.output.toPlainText()) == {"ok": True, "outputs": [42]}
    assert app.scene3d.activity.text() == "脚本运行完成：turn.mt"

    app._load_structure()
    assert app.scene3d.activity.text() == "正在激活结构：robot.sql"
    assert app.scene3d.activity.isVisible()
    app._load_structure()
    client.futures[2].set_exception(RpcError("outdated reply"))
    client.futures[3].set_result({"state": "Active", "hardware": []})
    assert qt_wait(qapp, lambda: app._robot_active)
    assert app.scene3d.activity.text() == "结构已激活：robot.sql"
    app._load_structure()
    client.futures[4].set_exception(RpcError("bad structure"))
    assert qt_wait(qapp, lambda: app._loading_robot is None)
    assert "bad structure" in app.scene3d.activity.text()


def test_editor_follows_robot_and_context_changes(ui, tmp_path):
    _gui, app = ui
    target = str(ROOT / "robots" / "time.sql")
    index = app.robot_box.findData(target)
    assert index >= 0
    app.robot_box.setCurrentIndex(index)
    app.on_robot_changed()
    assert app.editor.robot == target
    assert "time.sql" in app.editor.robot_label.text()

    scripts = tmp_path / "scripts"
    scripts.mkdir()
    action = scripts / "only.mt"
    action.write_text("@Action\n@\n", encoding="utf-8")
    app.context_entries["scripts_dir"].setText(str(scripts))
    app._sync_config()
    assert app.editor.scripts_root == scripts.absolute()
    assert app.editor.robots_root == Path(app._robots_root()).absolute()
    data = [app.editor.files.itemData(i) for i in range(app.editor.files.count())]
    assert str(action) in data
    assert any(item and Path(item).suffix == ".sql" for item in data)


def test_editor_edits_structure_sql_and_runs_action(qapp, tmp_path):
    from pymybot.gui.editor import ScriptEditorPanel

    robots = tmp_path / "robots"
    robots.mkdir()
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    sql = robots / "board.sql"
    sql.write_text("CREATE TABLE Time (name String);\n"
                   "INSERT INTO Time (name) VALUES ('clock');\n", encoding="utf-8")
    action = scripts / "clock.mt"
    action.write_text("@Action\nclock.now;\n1;\n@\n", encoding="utf-8")

    panel = ScriptEditorPanel(python=sys.executable, cwd=str(tmp_path),
                              robot=str(tmp_path / "other.sql"), scripts_root=str(scripts),
                              robots_root=str(robots))
    try:
        panel.refresh_files()
        labels = {panel.files.itemText(i): panel.files.itemData(i)
                  for i in range(panel.files.count())}
        assert labels["结构/board.sql"] == str(sql)
        assert labels["脚本/clock.mt"] == str(action)

        assert panel.open_path(str(sql))
        assert "board.sql" in panel.robot_label.text()
        assert panel.run_script.isEnabled()
        assert panel.build_argv("check") == ["-m", "pymybot", "check", f"--robot={sql}"]

        panel.editor.setPlainText(sql.read_text(encoding="utf-8") + "\n")
        assert panel.save() and sql.read_text(encoding="utf-8").endswith("\n\n")

        calls = []
        panel.runner = lambda argv, cwd: (
            calls.append(argv) or {"code": 0, "json": {"ok": True}, "duration_ms": 1})
        panel.run()
        assert calls == [] and "请选择运行脚本" in panel.status.text()

        index = panel.run_script.findData(str(action))
        assert index > 0
        panel.run_script.setCurrentIndex(index)
        panel.run()
        assert qt_wait(qapp, lambda: bool(calls) and not panel.running)
        assert calls[0][:3] == ["-m", "pymybot", "run"]
        assert f"--robot={sql}" in calls[0] and f"--input={action}" in calls[0]
    finally:
        panel.deleteLater()


def test_editor_starts_with_the_loaded_structure(app_factory):
    config = GuiConfig(workspace=str(ROOT), robot="")
    _gui, app = app_factory(config=config)
    assert app.cfg.robot and app.editor.robot == app.cfg.robot


def test_editor_close_is_blocked_by_unsaved_changes(ui):
    _gui, app = ui
    app.editor.editor.setPlainText("@Action\n@\n")
    assert app.editor.dirty
    app.editor.maybe_save = lambda: False

    class Event:
        ignored = False
        accepted = False

        def ignore(self):
            self.ignored = True

        def accept(self):
            self.accepted = True

    event = Event()
    app.closeEvent(event)
    assert event.ignored and not event.accepted


def test_editor_runs_virtual_script_end_to_end(qapp):
    from pymybot.gui.editor import ScriptEditorPanel

    panel = ScriptEditorPanel(
        python=sys.executable, cwd=str(ROOT), robot=str(ROOT / "robots" / "relay-test.sql"),
        scripts_root=str(ROOT / "scripts"), robots_root=str(ROOT / "robots"), timeout=20)
    try:
        assert panel.open_path(str(ROOT / "scripts" / "relay-test.mt"))
        panel.hardware.setChecked(False)
        panel.run()
        assert qt_wait(qapp, lambda: not panel.running and "退出码" in panel.status.text(),
                       timeout=30000)
        assert "退出码 0" in panel.status.text()
        assert '"result": "OK"' in panel.output.toPlainText()

        assert panel.open_path(str(ROOT / "robots" / "relay-test.sql"))
        index = panel.run_script.findData(str(ROOT / "scripts" / "relay-test.mt"))
        assert index > 0
        panel.run_script.setCurrentIndex(index)
        panel.run()
        assert qt_wait(qapp, lambda: not panel.running and "退出码" in panel.status.text(),
                       timeout=30000)
        assert "退出码 0" in panel.status.text()
        assert '"result": "OK"' in panel.output.toPlainText()
    finally:
        panel.shutdown()
        panel.deleteLater()


# -- entry screen and branding ---------------------------------------------
def test_logo_renders_from_svg(qapp):
    from pymybot.gui.branding import logo_icon, logo_pixmap

    pixmap = logo_pixmap(64)
    assert not pixmap.isNull() and pixmap.width() == 64
    assert not logo_icon().isNull()


def test_splash_shows_real_status_and_waits_for_entry(qapp):
    from pymybot.gui.splash import SplashScreen

    events = []
    splash = SplashScreen(lambda: ("初始化：启动中", "提示文字"))
    splash.entered.connect(lambda: events.append("entered"))
    splash.cancelled.connect(lambda: events.append("cancelled"))
    try:
        assert not splash.logo.pixmap().isNull()
        assert "启动中" in splash.status.text()
        splash.refresh_status()
        assert splash.hint.text() == "提示文字"
        splash.enter()
        splash.enter()
        assert events == ["entered"]
    finally:
        splash.close()

    cancelled = []
    splash = SplashScreen()
    splash.cancelled.connect(lambda: cancelled.append(True))
    try:
        splash.close()
        assert cancelled == [True]
    finally:
        splash.deleteLater()


def test_splash_can_be_disabled(monkeypatch):
    from types import SimpleNamespace

    pytest.importorskip("PySide6")
    from pymybot.gui import app as gui_app

    monkeypatch.delenv("MYBOT_GUI_SPLASH", raising=False)
    assert gui_app._splash_enabled(SimpleNamespace()) is True
    assert gui_app._splash_enabled(SimpleNamespace(no_splash=True)) is False
    monkeypatch.setenv("MYBOT_GUI_SPLASH", "0")
    assert gui_app._splash_enabled(SimpleNamespace()) is False


def test_sidebars_start_collapsed_and_expand_independently(ui, qapp):
    from PySide6.QtWidgets import QToolButton

    _gui, app = ui
    splitter = app.sim_pages.parentWidget()
    left, right = splitter.widget(0), splitter.widget(2)
    settings, chat = (column.findChild(QToolButton) for column in (left, right))
    assert (settings.text(), chat.text()) == ("展开设置", "展开对话")
    assert settings.isChecked() and chat.isChecked()
    assert not app.hardware_tree.isVisible() and not app.task_box.isVisible()
    initial = splitter.sizes()
    assert initial[1] > sum(initial[::2])

    for index, toggle, content, other in ((0, settings, app.hardware_tree, app.task_box),
                                         (2, chat, app.task_box, app.hardware_tree)):
        toggle.click()
        qapp.processEvents()
        assert content.isVisible() and not other.isVisible()
        assert splitter.sizes()[index] > initial[index]
        assert splitter.sizes()[1] < initial[1]
        toggle.click()
        qapp.processEvents()
        assert not content.isVisible()
        assert splitter.sizes() == initial

    app.show_editor()
    assert app.editor.isVisible() and not app.hardware_tree.isVisible()


def test_bindings_menu_tracks_configure(ui, tmp_path, interact):
    """The Tools action opens a live report of the current robot's bindings."""
    _gui, app = ui
    (tmp_path / "a.mt").write_text("@Action\na.p;\n1;\n@\n", encoding="utf-8")
    path = tmp_path / "bindings.toml"
    path.write_text('spec_version = 1\n[[binding]]\nevent = "key"\nkey = "Ctrl+Alt+Shift+9"\n'
                    'script = "a.mt"\nvars = {SPEED = "30"}\n'
                    '[[binding]]\nevent = "camera_orbit"\nscript = "a.mt"\n'
                    'throttle_ms = 120\nyaw_var = "H"\npitch_var = "V"\n', encoding="utf-8")
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QDialogButtonBox

    tools = next(action.menu() for action in app.menuBar().actions() if action.text() == "工具")
    open_bindings = next(action for action in tools.actions() if action.text() == "事件绑定…")
    assert app.bindings_panel is None
    app.bindings.configure(path, tmp_path)

    def check_rules(dialog, _qtest):
        assert dialog.windowTitle() == "事件绑定"
        panel = app.bindings_panel
        assert panel.isVisible()
        assert panel.list.count() == 2
        assert panel.list.item(0).text() == "Ctrl+Alt+Shift+9 → a.mt · SPEED=30"
        assert panel.list.item(1).text() == "视角转动 → a.mt · H,V · 120ms · 1°"
        assert panel.note.text() == "按键 1 条、视角 1 条"
        assert panel.bindings_path == str(path)
        assert panel.copy_button.isEnabled()
        key = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_9,
                        Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
                        | Qt.KeyboardModifier.ShiftModifier)
        assert not app.bindings.eventFilter(dialog, key)
        app.bindings.shutdown()
        assert panel.list.count() == 0
        assert not panel.copy_button.isEnabled()
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Close).click()

    interact(check_rules)
    open_bindings.trigger()
    assert app.bindings_panel is None

    def check_empty(dialog, _qtest):
        assert "没有事件绑定" in app.bindings_panel.note.text()
        dialog.reject()

    interact(check_empty)
    open_bindings.trigger()
    assert app.bindings_panel is None


def test_binding_selection_routes_only_current_instance(ui, monkeypatch):
    from pymybot.bindings import BindingRule

    _gui, app = ui
    client = FakeClient()
    monkeypatch.setattr(app, "serve", client)
    monkeypatch.setattr(app, "_gui_load", True)
    monkeypatch.setattr(app, "_robot_active", True)
    completions = []
    monkeypatch.setattr(app, "_background", lambda fn, done=None, **kw: completions.append(done))
    rule = BindingRule(event="key", key="Ctrl+1", script="pose.mt", mode="keep", final="rest.mt")
    orbit = BindingRule(event="camera_orbit", script="look.mt")
    direction = [0.0, 0.0]
    monkeypatch.setattr(app.scene3d, "camera_direction", lambda: tuple(direction))
    app._set_binding_instances({"instances": [
        {"id": "left", "model": "fuxi.toml", "runnable": True, "rules": [rule.as_dict(), orbit.as_dict()]},
        {"id": "right", "model": "fuxi.toml", "runnable": True, "rules": [rule.as_dict(), orbit.as_dict()]},
        {"id": "planter", "runnable": False, "skipped": ["无结构"]},
    ]})
    app.bindings._press(rule.key, app.bindings.rules[0])
    app.bindings._release(rule.key)
    direction[:] = [15.0, 2.0]
    app.binding_instances.setCurrentIndex(1)
    completions.pop()(None, None)
    app.bindings._poll()  # taking over a view angle is not an orbit event
    assert [(params["instance"], params["input"]) for _, params in client.requests] == [("left", "pose.mt")]
    app.bindings._press(rule.key, app.bindings.rules[0])
    direction[:] = [18.0, 2.0]
    app.bindings._poll()
    assert [(params["instance"], params["input"]) for _, params in client.requests[1:]] == [
        ("right", "pose.mt"), ("right", "look.mt")]
    app.binding_instances.setCurrentIndex(2)
    assert not app.bindings.rules and app.bindings.skipped == ("无结构",)
    for done in completions:
        done(None, None)
    assert len(client.requests) == 3


def test_instance_binding_buffers_second_half_press_after_current_action(ui, tmp_path, monkeypatch):
    from pymybot.bindings import BindingRule

    _gui, app = ui
    client = FakeClient()
    monkeypatch.setattr(app, "serve", client)
    monkeypatch.setattr(app, "_gui_load", True)
    monkeypatch.setattr(app, "_robot_active", True)
    monkeypatch.setattr(app, "busy", False)
    app._preview_id = 7
    (tmp_path / "attack.mt").write_text(
        "@Action\na.p beat.delay;\n1 100;\n2 100;\n@\n", encoding="utf-8")
    rule = BindingRule(event="mouse", button="right", script="attack.mt")
    app._set_binding_instances({
        "scriptsDir": str(tmp_path),
        "instances": [{"id": "hero", "model": "hero.toml", "runnable": True,
                       "rules": [rule.as_dict()]}],
    })
    completions = []
    monkeypatch.setattr(app, "_background", lambda fn, done=None, **kw: completions.append(done))
    now = [1.0]
    monkeypatch.setattr("pymybot.gui.bindings.monotonic", lambda: now[0])
    active_rule = app.bindings.rules[0]
    app.bindings._press("mouse:right", active_rule)
    assert [method for method, _params in client.requests] == ["gui.run"]
    now[0] += 0.05  # first half: ignored
    app.bindings._press("mouse:right", active_rule)
    assert len(client.requests) == 1
    now[0] += 0.06  # second half: buffered
    app.bindings._press("mouse:right", active_rule)
    assert len(client.requests) == 1
    completions.pop(0)(None, None)
    assert [method for method, _params in client.requests] == ["gui.run", "gui.run"]
    assert client.requests[1][1]["input"] == "attack.mt"
    completions.pop(0)(None, None)
    assert len(client.requests) == 2


def test_camera_follow_binding_dispatches_while_action_or_agent_busy(ui, monkeypatch):
    from pymybot.bindings import BindingRule

    _gui, app = ui
    client = FakeClient()
    monkeypatch.setattr(app, "serve", client)
    monkeypatch.setattr(app, "_gui_load", True)
    monkeypatch.setattr(app, "_robot_active", True)
    app._preview_id = 7
    app.busy = True
    app._editor_run = object()
    direction = [0.0, -8.0]
    monkeypatch.setattr(app.scene3d, "camera_direction", lambda: tuple(direction))
    follow = BindingRule(event="camera_orbit", follow=True, throttle_ms=20,
                         deadzone_deg=0.5).as_dict()
    app._set_binding_instances({"instances": [
        {"id": "hero", "model": "hero.toml", "runnable": True, "rules": [follow]},
    ]})
    direction[:] = [30.0, -8.0]
    app.bindings._poll()
    assert client.requests == [("gui.camera", {"generation": 7, "yaw": 30.0, "pitch": -8.0,
                                                "instance": "hero"})]
    client.futures[-1].set_result({"ok": True, "yaw": -0.5236})
    app.busy = False
    app._editor_run = None


def test_move_binding_dispatches_gui_move_and_stops_original_instance(ui, monkeypatch):
    from pymybot.bindings import BindingRule

    _gui, app = ui
    client = FakeClient()
    monkeypatch.setattr(app, "serve", client)
    monkeypatch.setattr(app, "_gui_load", True)
    monkeypatch.setattr(app, "_robot_active", True)
    monkeypatch.setattr(app, "busy", False)
    app._preview_id = 7
    move = BindingRule(event="key", key="w", script="hero/walk.mt", mode="keep",
                       final="hero/stand.mt", move={"forward": 0.6})
    app._set_binding_instances({"instances": [
        {"id": "hero", "model": "hero.toml", "runnable": True, "rules": [move.as_dict()]},
    ]})
    completions = []
    monkeypatch.setattr(app, "_background", lambda fn, done=None, **kw: completions.append(done))
    sequence = next(iter(app.bindings._keys))
    app.bindings._press(sequence, app.bindings.rules[0])
    assert [method for method, _params in client.requests] == ["gui.run", "gui.move"]
    assert client.requests[1] == ("gui.move", {
        "generation": 7, "source": "key:w", "active": True,
        "instance": "hero", "forward": 0.6})
    # Switching the event target while the key is still down releases motion
    # against the original instance, not the newly selected one.
    app.binding_instances.addItem("other")
    app._instance_bindings.append({"id": "other", "model": "hero.toml",
                                   "runnable": True, "rules": []})
    app.binding_instances.setCurrentIndex(1)
    assert client.requests[-1] == ("gui.move", {
        "generation": 7, "source": "key:w", "instance": "hero", "active": False})
    for done in completions:
        done(None, None)


def test_keep_binding_refires_only_after_its_run_completes(ui, tmp_path, monkeypatch):
    """A keep rule is driven by run completion, so the app must return its token."""
    _gui, app = ui
    for name in ("a.mt", "b.mt"):
        (tmp_path / name).write_text("@Action\na.p;\n1;\n@\n", encoding="utf-8")
    path = tmp_path / "bindings.toml"
    path.write_text('spec_version = 1\n[[binding]]\nevent = "key"\nkey = "Ctrl+Alt+Shift+9"\n'
                    'script = "a.mt"\nmode = "keep"\nfinal = "b.mt"\nvars = {SPEED = "30"}\n',
                    encoding="utf-8")
    client = FakeClient()
    monkeypatch.setattr(app, "serve", client)
    monkeypatch.setattr(app, "_gui_load", True)
    monkeypatch.setattr(app, "_robot_active", True)
    monkeypatch.setattr(app, "busy", False)
    completions = []
    # Keep the run's completion under test control instead of a background thread.
    monkeypatch.setattr(app, "_background", lambda fn, done=None, **kw: completions.append(done))
    app.bindings.configure(path, tmp_path)
    rule = app.bindings.rules[0]

    def started():
        return [Path(params["input"]).name for _method, params in client.requests]

    app.bindings._press("Ctrl+Alt+Shift+9", rule)
    assert started() == ["a.mt"]
    assert client.requests[0][1]["vars"] == {"SPEED": "30"}
    completions.pop()(None, None)  # the run ended, the key is still held
    assert started() == ["a.mt", "a.mt"]
    app.bindings._release("Ctrl+Alt+Shift+9")
    assert client.cancelled == [2]  # release cancels the in-flight repetition
    assert started() == ["a.mt", "a.mt"]
    completions.pop()(None, None)  # the cancelled run returns, so the final runs
    assert started() == ["a.mt", "a.mt", "b.mt"]
    completions.pop()(None, None)
    assert started() == ["a.mt", "a.mt", "b.mt"]
