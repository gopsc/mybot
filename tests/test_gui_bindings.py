import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QEvent, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QMainWindow, QPlainTextEdit, QWidget  # noqa: E402

from pymybot.bindings import BindingRule  # noqa: E402
from pymybot.gui.bindings import BindingController, BindingPanel, ROLE_KIND  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def config(tmp_path, document):
    (tmp_path / "a.mt").write_text("@Action\na.p;\n1;\n@\n", encoding="utf-8")
    (tmp_path / "bindings.toml").write_text(document, encoding="utf-8")
    return tmp_path / "bindings.toml"


class FakeScene:
    def __init__(self, direction=(0.0, -24.0)):
        self.direction = direction

    def camera_direction(self):
        return self.direction


def test_key_binding_fires_without_typing(app, tmp_path, monkeypatch):
    window = QMainWindow()
    window.menuBar()
    fired = []
    text = QPlainTextEdit(window)
    window.setCentralWidget(text)
    path = config(tmp_path, 'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "Ctrl+1"\nscript = "a.mt"\n')
    controller = BindingController(window, FakeScene(), lambda rule, vars: fired.append((rule, vars)) or True)
    controller.configure(path, tmp_path)
    assert list(controller._keys) == ["Ctrl+1"]
    event = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_1, Qt.KeyboardModifier.ControlModifier)
    # The filter passes keys through while the operator is typing.
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.focusWidget", lambda: text)
    assert controller.eventFilter(text, event) is False
    assert fired == []
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.focusWidget", lambda: None)
    assert controller.eventFilter(window, event) is True
    assert fired[0][1] == {}
    assert fired[0][0].script == "a.mt"


def test_key_binding_skips_reserved_shortcuts(app, tmp_path):
    from PySide6.QtGui import QAction, QKeySequence
    window = QMainWindow()
    action = QAction("do", window)
    action.setShortcut(QKeySequence("Ctrl+1"))
    window.menuBar().addAction(action)
    path = config(tmp_path, 'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "Ctrl+1"\nscript = "a.mt"\n')
    controller = BindingController(window, FakeScene(), lambda rule, vars: True)
    controller.configure(path, tmp_path)
    assert controller.rules == ()
    assert controller._keys == {}
    assert any("already used" in item for item in controller._skipped)


def test_camera_binding_is_throttled_and_injects_direction(app, tmp_path, monkeypatch):
    window = QMainWindow()
    fired = []
    scene = FakeScene()
    path = config(tmp_path,
                  'spec_version = 1\n[[binding]]\nevent = "camera_orbit"\nscript = "a.mt"\n'
                  'throttle_ms = 120\ndeadzone_deg = 1.0\nyaw_var = "H"\npitch_var = "V"\n')
    controller = BindingController(window, scene,
                                   lambda rule, vars: fired.append(vars) or True)
    controller.configure(path, tmp_path)
    assert controller._timer.isActive()
    controller._poll()  # unchanged baseline
    scene.direction = (10.0, -20.0)
    monkeypatch.setattr("pymybot.gui.bindings.monotonic", lambda: 1.0)
    controller._poll()
    assert fired == [{"H": "10.000", "V": "-20.000"}]
    scene.direction = (11.5, -20.0)
    controller._poll()  # within throttle
    assert len(fired) == 1
    scene.direction = (11.75, -20.0)
    controller._poll()  # a newer angle replaces the one we did not send
    monkeypatch.setattr("pymybot.gui.bindings.monotonic", lambda: 1.2)
    controller._poll()  # send the latest angle even though rotation stopped
    assert fired == [{"H": "10.000", "V": "-20.000"}, {"H": "11.750", "V": "-20.000"}]


def test_camera_binding_accumulates_small_movements_from_last_dispatch(app, tmp_path, monkeypatch):
    window = QMainWindow()
    scene = FakeScene((0.0, 0.0))
    runner = Runner()
    path = config(tmp_path, 'spec_version = 1\n[[binding]]\nevent = "camera_orbit"\nscript = "a.mt"\n'
                            'throttle_ms = 120\ndeadzone_deg = 1.0\n')
    controller = BindingController(window, scene, runner)
    controller.configure(path, tmp_path)
    now = 1.0
    monkeypatch.setattr("pymybot.gui.bindings.monotonic", lambda: now)

    scene.direction = (0.5, 0.0)
    controller._poll()
    assert not runner.runs
    scene.direction = (1.0, 0.0)
    runner.accept = False
    controller._poll()
    assert controller.take_notes() == ("a.mt: skipped while busy",)
    assert not runner.runs
    runner.accept = True
    now += 0.04
    controller._poll()  # a rejected dispatch consumes neither the baseline nor throttle
    assert [vars["CAM_YAW"] for _, _, vars in runner.runs] == ["1.000"]
    now += 0.2
    scene.direction = (1.5, 0.0)
    controller._poll()
    assert len(runner.runs) == 1
    scene.direction = (2.0, 0.0)
    controller._poll()
    assert [vars["CAM_YAW"] for _, _, vars in runner.runs] == ["1.000", "2.000"]


def test_camera_binding_zero_deadzone_does_not_dispatch_at_rest(app, tmp_path, monkeypatch):
    window = QMainWindow()
    scene = FakeScene(None)  # The 3D view is not ready at configuration time.
    fired = []
    path = config(tmp_path, 'spec_version = 1\n[[binding]]\nevent = "camera_orbit"\nscript = "a.mt"\n'
                            'deadzone_deg = 0\n')
    controller = BindingController(window, scene, lambda rule, vars: fired.append(vars) or True)
    controller.configure(path, tmp_path)
    now = 0.01
    monkeypatch.setattr("pymybot.gui.bindings.monotonic", lambda: now)
    controller._poll()
    scene.direction = (0.0, 0.0)
    controller._poll()
    controller._poll()
    assert fired == []
    scene.direction = (0.25, 0.0)
    controller._poll()  # No previous dispatch to throttle the first movement.
    assert len(fired) == 1
    now = 1.0
    controller._poll()
    assert len(fired) == 1


def test_camera_follow_binding_uses_native_callback_instead_of_script(app, tmp_path, monkeypatch):
    window = QMainWindow()
    fired, applied = [], []
    scene = FakeScene((0.0, -24.0))
    path = config(tmp_path, 'spec_version = 1\n[[binding]]\nevent = "camera_orbit"\n'
                            'follow = true\nthrottle_ms = 20\ndeadzone_deg = 2.0\n')
    controller = BindingController(
        window, scene, lambda rule, vars: fired.append(vars) or True,
        follow=lambda rule, yaw, pitch: applied.append((rule.follow, yaw, pitch)) or True)
    controller.configure(path, tmp_path)
    now = 1.0
    monkeypatch.setattr("pymybot.gui.bindings.monotonic", lambda: now)
    controller._poll()  # unchanged baseline
    assert fired == [] and applied == []
    scene.direction = (1.0, -24.0)
    controller._poll()  # inside the dead zone
    assert applied == []
    scene.direction = (8.0, -20.0)
    controller._poll()
    assert fired == []
    assert applied == [(True, 8.0, -20.0)]
    # The follow callback consumes the camera event and advances the baseline.
    now = 1.1
    scene.direction = (10.0, -20.0)
    controller._poll()
    assert applied[-1] == (True, 10.0, -20.0)
    assert len(applied) == 2


def test_panel_shows_camera_follow_rule(app):
    panel = BindingPanel()
    panel.set_rules((BindingRule(event="camera_orbit", follow=True,
                                 throttle_ms=40, deadzone_deg=0.5),))
    assert _rows(panel) == ["视角转动 → 跟随镜头 · 40ms · 0.5°"]
    assert _kinds(panel) == ["camera"]


def test_binding_fire_rejection_is_noted_once(app, tmp_path):
    window = QMainWindow()
    scene = FakeScene()
    lines = []
    path = config(tmp_path, 'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "F5"\nscript = "a.mt"\n')
    controller = BindingController(window, scene, lambda rule, vars: False, log=lines.append)
    controller.configure(path, tmp_path)
    assert controller._dispatch(controller.rules[0], {}) is False
    assert controller._dispatch(controller.rules[0], {}) is False
    assert controller.take_notes() == ("a.mt: skipped while busy",)
    assert controller.take_notes() == ()
    # The operator sees one line, not one per dropped trigger.
    assert sum("本次触发已跳过" in line for line in lines) == 1


def test_configure_reports_skipped_rules(app, tmp_path):
    from PySide6.QtGui import QAction, QKeySequence
    window = QMainWindow()
    action = QAction("run", window)
    action.setShortcut(QKeySequence("Ctrl+1"))
    window.menuBar().addAction(action)
    lines = []
    path = config(tmp_path, 'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "Ctrl+1"\nscript = "a.mt"\n'
                            '[[binding]]\nevent = "key"\nkey = "Ctrl+2"\nscript = "a.mt"\n')
    controller = BindingController(window, FakeScene(), lambda rule, vars: True, log=lines.append)
    controller.configure(path, tmp_path)
    assert [rule.key for rule in controller.rules] == ["Ctrl+2"]
    assert controller.skipped == ("key Ctrl+1: already used or invalid",)
    assert controller.skipped == tuple(controller._skipped)
    joined = "".join(lines)
    assert "已跳过绑定：key Ctrl+1" in joined
    assert "按键 1 条、相机 0 条" in joined


def test_shortcut_widgets_are_reserved(app, tmp_path):
    from PySide6.QtGui import QKeySequence, QShortcut
    window = QMainWindow()
    QShortcut(QKeySequence("F6"), window)
    controller = BindingController(window, FakeScene(), lambda rule, vars: True)
    path = config(tmp_path, 'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "F6"\nscript = "a.mt"\n')
    controller.configure(path, tmp_path)
    assert controller.rules == ()
    assert any("F6" in item for item in controller.skipped)


def test_held_key_fires_once(app, tmp_path, monkeypatch):
    window = QMainWindow()
    fired = []
    controller = BindingController(window, FakeScene(), lambda rule, vars: fired.append(vars) or True)
    path = config(tmp_path, 'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "Ctrl+1"\nscript = "a.mt"\n')
    controller.configure(path, tmp_path)
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.focusWidget", lambda: None)
    press = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_1, Qt.KeyboardModifier.ControlModifier)
    repeat = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_1, Qt.KeyboardModifier.ControlModifier, "", True)
    assert controller.eventFilter(window, press) is True
    # Auto-repeat is consumed but never starts a second run.
    assert repeat.isAutoRepeat()
    assert controller.eventFilter(window, repeat) is True
    assert controller.eventFilter(window, repeat) is True
    assert fired == [{}]
    assert controller.eventFilter(window, press) is True
    assert len(fired) == 2


class Runner:
    """A fire callback handing out unique tokens, so completions are testable."""

    def __init__(self):
        self.runs = []
        self.accept = True
        self.token = 0

    def __call__(self, rule, vars):
        if not self.accept:
            return False
        self.token += 1
        self.runs.append((self.token, rule.script, dict(vars)))
        return self.token

    def scripts(self):
        return [script for _token, script, _vars in self.runs]

    def last_token(self):
        return self.runs[-1][0]


def keep_config(tmp_path, extra=""):
    """A hold-to-repeat rule on Ctrl+1 that ends with a.mt / b.mt."""
    for name in ("a.mt", "b.mt"):
        (tmp_path / name).write_text("@Action\na.p;\n1;\n@\n", encoding="utf-8")
    (tmp_path / "bindings.toml").write_text(
        'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "Ctrl+1"\nscript = "a.mt"\n'
        'mode = "keep"\nvars = {SPEED = "30"}\n' + extra, encoding="utf-8")
    return tmp_path / "bindings.toml"


def key_event(kind, key=Qt.Key.Key_1, modifier=Qt.KeyboardModifier.ControlModifier, repeat=False):
    return QKeyEvent(kind, key, modifier, "", repeat)


def mouse_event(kind, button=Qt.MouseButton.RightButton, pos=(10.0, 10.0)):
    point = QPointF(*pos)
    return QMouseEvent(kind, point, point, button, button, Qt.KeyboardModifier.NoModifier)


def test_keep_repeats_only_after_the_run_ends(app, tmp_path, monkeypatch):
    window = QMainWindow()
    runner = Runner()
    controller = BindingController(window, FakeScene(), runner)
    controller.configure(keep_config(tmp_path, 'final = "b.mt"\n'), tmp_path)
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.focusWidget", lambda: None)

    assert controller.eventFilter(window, key_event(QKeyEvent.Type.KeyPress)) is True
    assert runner.scripts() == ["a.mt"]
    assert runner.runs[0][2] == {"SPEED": "30"}

    # An OS auto-repeat can include a synthetic release as well as a press.
    # Neither can end the hold or queue more work.
    assert controller.eventFilter(window, key_event(QKeyEvent.Type.KeyRelease, repeat=True)) is True
    assert controller.eventFilter(window, key_event(QKeyEvent.Type.KeyPress, repeat=True)) is True
    assert runner.scripts() == ["a.mt"]
    controller.completed(runner.last_token())
    assert runner.scripts() == ["a.mt", "a.mt"]
    controller.eventFilter(window, key_event(QKeyEvent.Type.KeyPress))
    assert runner.scripts() == ["a.mt", "a.mt"]

    # Without a cancel callback, release still queues the final until the
    # current repetition returns (production callers pass a cancel callback).
    assert controller.eventFilter(window, key_event(QKeyEvent.Type.KeyRelease)) is True
    assert runner.scripts() == ["a.mt", "a.mt"]
    controller.completed(runner.last_token())
    assert runner.scripts() == ["a.mt", "a.mt", "b.mt"]
    # The final run is not itself a repetition.
    controller.completed(runner.last_token())
    assert runner.scripts() == ["a.mt", "a.mt", "b.mt"]


def test_keep_runs_final_once_when_nothing_is_in_flight(app, tmp_path, monkeypatch):
    window = QMainWindow()
    runner = Runner()
    controller = BindingController(window, FakeScene(), runner)
    controller.configure(keep_config(tmp_path, 'final = "b.mt"\n'), tmp_path)
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.focusWidget", lambda: None)

    # The press was dropped by the busy gate, so the release has nothing to
    # wait for and the final action runs straight away.
    runner.accept = False
    controller.eventFilter(window, key_event(QKeyEvent.Type.KeyPress))
    assert runner.scripts() == []
    runner.accept = True
    controller.eventFilter(window, key_event(QKeyEvent.Type.KeyRelease))
    assert runner.scripts() == ["b.mt"]


def test_keep_press_during_final_resumes_the_loop(app, tmp_path, monkeypatch):
    window = QMainWindow()
    runner = Runner()
    controller = BindingController(window, FakeScene(), runner)
    controller.configure(keep_config(tmp_path, 'final = "b.mt"\n'), tmp_path)
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.focusWidget", lambda: None)

    controller.eventFilter(window, key_event(QKeyEvent.Type.KeyPress))
    controller.eventFilter(window, key_event(QKeyEvent.Type.KeyRelease))
    controller.completed(runner.last_token())
    assert runner.scripts() == ["a.mt", "b.mt"]
    # Pressed again while the final action runs: no queue, then the loop
    # continues as soon as that action ends.
    controller.eventFilter(window, key_event(QKeyEvent.Type.KeyPress))
    assert runner.scripts() == ["a.mt", "b.mt"]
    controller.completed(runner.last_token())
    assert runner.scripts() == ["a.mt", "b.mt", "a.mt"]


def test_keep_without_final_just_stops(app, tmp_path, monkeypatch):
    window = QMainWindow()
    runner = Runner()
    cancelled = []
    controller = BindingController(window, FakeScene(), runner, cancel=cancelled.append)
    controller.configure(keep_config(tmp_path), tmp_path)
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.focusWidget", lambda: None)

    controller.eventFilter(window, key_event(QKeyEvent.Type.KeyPress))
    token = runner.last_token()
    controller.eventFilter(window, key_event(QKeyEvent.Type.KeyRelease))
    assert cancelled == [token]
    controller.completed(token)
    assert runner.scripts() == ["a.mt"]


def test_keep_release_cancels_inflight_immediately_and_runs_final(app, tmp_path, monkeypatch):
    window = QMainWindow()
    runner = Runner()
    cancelled = []
    controller = BindingController(window, FakeScene(), runner, cancel=cancelled.append)
    controller.configure(keep_config(tmp_path, 'final = "b.mt"\n'), tmp_path)
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.focusWidget", lambda: None)

    controller.eventFilter(window, key_event(QKeyEvent.Type.KeyPress))
    first = runner.last_token()
    assert runner.scripts() == ["a.mt"]
    assert controller.eventFilter(window, key_event(QKeyEvent.Type.KeyRelease)) is True
    # Release immediately cancels the in-flight continuous action; final runs
    # as soon as the cancelled run returns, not after it finishes naturally.
    assert cancelled == [first]
    assert runner.scripts() == ["a.mt"]
    controller.completed(first)
    assert runner.scripts() == ["a.mt", "b.mt"]
    final = runner.last_token()
    # Releasing during the final action does not cancel the final itself.
    controller.completed(final)
    assert cancelled == [first]
    assert runner.scripts() == ["a.mt", "b.mt"]


def test_keep_release_during_final_does_not_cancel_final(app, tmp_path, monkeypatch):
    window = QMainWindow()
    runner = Runner()
    cancelled = []
    controller = BindingController(window, FakeScene(), runner, cancel=cancelled.append)
    controller.configure(keep_config(tmp_path, 'final = "b.mt"\n'), tmp_path)
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.focusWidget", lambda: None)

    controller.eventFilter(window, key_event(QKeyEvent.Type.KeyPress))
    first = runner.last_token()
    controller.eventFilter(window, key_event(QKeyEvent.Type.KeyRelease))
    controller.completed(first)
    final = runner.last_token()
    assert runner.scripts() == ["a.mt", "b.mt"]
    # Press and release again while the final run is still in flight: the
    # final is already the finish action, so it is not cancelled.
    controller.eventFilter(window, key_event(QKeyEvent.Type.KeyPress))
    controller.eventFilter(window, key_event(QKeyEvent.Type.KeyRelease))
    assert cancelled == [first]
    controller.completed(final)
    assert runner.scripts() == ["a.mt", "b.mt"]


def test_release_is_recognised_when_a_modifier_goes_up_first(app, tmp_path, monkeypatch):
    window = QMainWindow()
    runner = Runner()
    controller = BindingController(window, FakeScene(), runner)
    controller.configure(keep_config(tmp_path, 'final = "b.mt"\n'), tmp_path)
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.focusWidget", lambda: None)

    controller.eventFilter(window, key_event(QKeyEvent.Type.KeyPress))
    # Ctrl released before 1: the bare Ctrl release matches nothing, and the
    # following bare "1" still has to end the hold.
    controller.eventFilter(window, key_event(QKeyEvent.Type.KeyRelease, Qt.Key.Key_Control,
                                             Qt.KeyboardModifier.NoModifier))
    assert controller.eventFilter(window, key_event(QKeyEvent.Type.KeyRelease, Qt.Key.Key_1,
                                                   Qt.KeyboardModifier.NoModifier)) is True
    controller.completed(runner.last_token())
    assert runner.scripts() == ["a.mt", "b.mt"]


def test_losing_focus_drops_the_hold_without_a_final_run(app, tmp_path, monkeypatch):
    window = QMainWindow()
    runner = Runner()
    cancelled = []
    controller = BindingController(window, FakeScene(), runner, cancel=cancelled.append)
    controller.configure(keep_config(tmp_path, 'final = "b.mt"\n'), tmp_path)
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.focusWidget", lambda: None)

    controller.eventFilter(window, key_event(QKeyEvent.Type.KeyPress))
    token = runner.last_token()
    # Qt never delivers the release for a key held across an alt-tab, so the
    # hold has to be cancelled without running a motion script behind the
    # operator's back.
    assert controller.eventFilter(window, QEvent(QEvent.Type.ApplicationDeactivate)) is False
    assert cancelled == [token]
    controller.completed(token)
    assert runner.scripts() == ["a.mt"]


def test_completion_of_a_forgotten_run_is_ignored(app, tmp_path, monkeypatch):
    window = QMainWindow()
    runner = Runner()
    controller = BindingController(window, FakeScene(), runner)
    controller.configure(keep_config(tmp_path, 'final = "b.mt"\n'), tmp_path)
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.focusWidget", lambda: None)

    controller.eventFilter(window, key_event(QKeyEvent.Type.KeyPress))
    token = runner.last_token()
    controller.configure(keep_config(tmp_path, 'final = "b.mt"\n'), tmp_path)
    controller.completed(token)  # a run that outlived its rules
    assert runner.scripts() == ["a.mt"]


def test_panel_shows_the_hold_and_its_final_action(app, tmp_path):
    from pymybot.gui.bindings import BindingPanel
    from pymybot.bindings import parse_bindings
    rules = parse_bindings('spec_version = 1\n[[binding]]\nevent = "key"\nkey = "Ctrl+1"\n'
                           'script = "a.mt"\nmode = "keep"\nfinal = "b.mt"\nvars = {SPEED = "30"}')
    panel = BindingPanel()
    panel.set_rules(rules, (), tmp_path / "bindings.toml")
    assert panel.list.item(0).text() == "Ctrl+1 → a.mt · 按住重复 · 松开后 b.mt · SPEED=30"
    assert panel.note.text() == "按键 1 条、其中按住 1 条"


def test_camera_binding_merges_rule_vars_with_direction(app, tmp_path):
    window = QMainWindow()
    fired = []
    scene = FakeScene((0.0, -24.0))
    path = config(tmp_path, 'spec_version = 1\n[[binding]]\nevent = "camera_orbit"\nscript = "a.mt"\n'
                            'throttle_ms = 20\ndeadzone_deg = 2.0\nyaw_var = "H"\npitch_var = "V"\n'
                            'vars = {SPEED = "30"}\n')
    controller = BindingController(window, scene, lambda rule, vars: fired.append(vars) or True)
    controller.configure(path, tmp_path)
    scene.direction = (1.0, -24.0)
    controller._poll()  # inside the dead zone
    assert fired == []
    scene.direction = (8.0, -20.0)
    controller._poll()
    # Literal variables survive; the live direction fills H/V.
    assert fired == [{"SPEED": "30", "H": "8.000", "V": "-20.000"}]


def test_mouse_binding_fires_only_over_the_scene(app, tmp_path):
    window = QMainWindow()
    scene = QWidget(window)
    window.setCentralWidget(scene)
    other = QWidget(window)
    fired = []
    path = config(tmp_path, 'spec_version = 1\n[[binding]]\nevent = "mouse"\n'
                            'button = "right"\nscript = "a.mt"\n')
    controller = BindingController(window, scene,
                                   lambda rule, vars: fired.append((rule.button, vars)) or True)
    controller.configure(path, tmp_path)
    assert list(controller._buttons) == ["right"]
    # Chrome outside the 3D scene keeps its clicks and context menus.
    assert controller.eventFilter(other, mouse_event(QEvent.Type.MouseButtonPress)) is False
    assert fired == []
    # Another button does not match the right-button rule.
    left = mouse_event(QEvent.Type.MouseButtonPress, Qt.MouseButton.LeftButton)
    assert controller.eventFilter(scene, left) is False
    assert controller.eventFilter(scene, mouse_event(QEvent.Type.MouseButtonPress)) is True
    assert fired == [("right", {})]
    # The matching release is consumed too so no orphan reaches the orbit drag.
    assert controller.eventFilter(scene, mouse_event(QEvent.Type.MouseButtonRelease)) is True
    assert fired == [("right", {})]
    controller.shutdown()


def test_mouse_keep_binding_cancels_on_release_and_runs_final(app, tmp_path):
    window = QMainWindow()
    scene = QWidget(window)
    window.setCentralWidget(scene)
    other = QWidget(window)
    for name in ("a.mt", "b.mt"):
        (tmp_path / name).write_text("@Action\na.p;\n1;\n@\n", encoding="utf-8")
    path = tmp_path / "bindings.toml"
    path.write_text('spec_version = 1\n[[binding]]\nevent = "mouse"\nbutton = "right"\n'
                    'script = "a.mt"\nmode = "keep"\nfinal = "b.mt"\n', encoding="utf-8")
    runner = Runner()
    cancelled = []
    controller = BindingController(window, scene, runner, cancel=cancelled.append)
    controller.configure(path, tmp_path)
    assert controller.eventFilter(scene, mouse_event(QEvent.Type.MouseButtonPress)) is True
    first = runner.last_token()
    assert runner.scripts() == ["a.mt"]
    # Qt may deliver the release to the grabbed widget even outside the scene.
    assert controller.eventFilter(other, mouse_event(QEvent.Type.MouseButtonRelease)) is True
    assert cancelled == [first]
    controller.completed(first)
    assert runner.scripts() == ["a.mt", "b.mt"]
    controller.shutdown()


def test_keep_move_binding_starts_and_stops_system_motion_with_script(app, tmp_path, monkeypatch):
    window = QMainWindow()
    runner = Runner()
    moves = []

    def move(rule, active):
        moves.append((rule.key, active))
        return True

    controller = BindingController(window, FakeScene(), runner, cancel=[].append, move=move)
    path = tmp_path / "bindings.toml"
    for name in ("a.mt", "b.mt"):
        (tmp_path / name).write_text("@Action\na.p;\n1;\n@\n", encoding="utf-8")
    path.write_text('spec_version = 1\n[[binding]]\nevent = "key"\nkey = "w"\nscript = "a.mt"\n'
                    'mode = "keep"\nfinal = "b.mt"\nmove = { forward = 0.6 }\n', encoding="utf-8")
    controller.configure(path, tmp_path)
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.focusWidget", lambda: None)

    assert controller.eventFilter(window, key_event(QKeyEvent.Type.KeyPress, Qt.Key.Key_W,
                                                    Qt.KeyboardModifier.NoModifier)) is True
    assert runner.scripts() == ["a.mt"]
    assert moves == [("w", True)]
    token = runner.last_token()
    assert controller.eventFilter(window, key_event(QKeyEvent.Type.KeyRelease, Qt.Key.Key_W,
                                                    Qt.KeyboardModifier.NoModifier)) is True
    assert moves == [("w", True), ("w", False)]
    controller.completed(token)
    assert runner.scripts() == ["a.mt", "b.mt"]
    # A new press during the final animation starts movement immediately; the
    # gait script resumes when the final run returns.
    assert controller.eventFilter(window, key_event(QKeyEvent.Type.KeyPress, Qt.Key.Key_W,
                                                    Qt.KeyboardModifier.NoModifier)) is True
    assert moves == [("w", True), ("w", False), ("w", True)]
    assert runner.scripts() == ["a.mt", "b.mt"]
    controller.completed(runner.last_token())
    assert runner.scripts() == ["a.mt", "b.mt", "a.mt"]
    controller.shutdown()
    assert moves[-1] == ("w", False)


def test_move_only_keep_binding_skips_scripts_and_clears_on_focus_loss(app, tmp_path, monkeypatch):
    window = QMainWindow()
    fired, moves = [], []
    controller = BindingController(window, FakeScene(), lambda rule, vars: fired.append(vars) or True,
                                   move=lambda rule, active: moves.append((rule.button, active)) or True)
    path = tmp_path / "bindings.toml"
    path.write_text('spec_version = 1\n[[binding]]\nevent = "mouse"\nbutton = "middle"\n'
                    'mode = "keep"\nmove = { right = 0.3 }\n', encoding="utf-8")
    controller.configure(path, tmp_path)
    scene = FakeScene()

    assert controller.eventFilter(scene, mouse_event(QEvent.Type.MouseButtonPress,
                                                     Qt.MouseButton.MiddleButton)) is True
    assert fired == [] and moves == [("middle", True)]
    assert controller.eventFilter(scene, QEvent(QEvent.Type.ApplicationDeactivate)) is False
    assert moves == [("middle", True), ("middle", False)]
    controller.shutdown()
    assert moves == [("middle", True), ("middle", False)]


def test_reconfigure_clears_active_system_motion(app, tmp_path, monkeypatch):
    window = QMainWindow()
    runner = Runner()
    moves = []
    controller = BindingController(window, FakeScene(), runner,
                                   move=lambda rule, active: moves.append((rule.key, active)) or True)
    path = tmp_path / "bindings.toml"
    path.write_text('spec_version = 1\n[[binding]]\nevent = "key"\nkey = "Ctrl+1"\n'
                    'mode = "keep"\nmove = { forward = 0.6 }\n', encoding="utf-8")
    controller.configure(path, tmp_path)
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.focusWidget", lambda: None)
    assert controller.eventFilter(window, key_event(QKeyEvent.Type.KeyPress)) is True
    assert moves == [("Ctrl+1", True)]
    controller.configure(path, tmp_path)
    assert moves == [("Ctrl+1", True), ("Ctrl+1", False)]
    controller.completed(999)  # stale token is ignored


def test_script_failure_stops_held_system_motion(app, tmp_path, monkeypatch):
    window = QMainWindow()
    runner = Runner()
    moves = []
    controller = BindingController(window, FakeScene(), runner,
                                   move=lambda rule, active: moves.append(active) or True)
    path = tmp_path / "bindings.toml"
    path.write_text('spec_version = 1\n[[binding]]\nevent = "key"\nkey = "Ctrl+1"\nscript = "a.mt"\n'
                    'mode = "keep"\nmove = { forward = 0.6 }\n', encoding="utf-8")
    (tmp_path / "a.mt").write_text("@Action\na.p;\n1;\n@\n", encoding="utf-8")
    controller.configure(path, tmp_path)
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.focusWidget", lambda: None)
    assert controller.eventFilter(window, key_event(QKeyEvent.Type.KeyPress)) is True
    token = runner.last_token()
    assert moves == [True]
    controller.completed(token, failed=True)
    assert moves == [True, False]
    controller.completed(token)  # already completed; ignored


def combo_config(tmp_path):
    for name in ("w.mt", "a.mt", "combo.mt", "final.mt"):
        (tmp_path / name).write_text("@Action\na.p;\n1;\n@\n", encoding="utf-8")
    (tmp_path / "bindings.toml").write_text('''
spec_version = 1
[[binding]]
event = "key"
key = "w"
script = "w.mt"
mode = "keep"
final = "final.mt"
move = { forward = 0.6 }

[[binding]]
event = "key"
key = "a"
script = "a.mt"
mode = "keep"
final = "final.mt"
move = { right = -0.3 }

[[binding]]
event = "combo"
keys = ["w", "a"]
script = "combo.mt"
mode = "keep"
final = "final.mt"
move = { forward = 0.6, right = -0.3 }
''', encoding="utf-8")
    return tmp_path / "bindings.toml"


def combo_label(rule):
    if rule.event == "combo":
        return "+".join(rule.keys)
    return rule.key


def press_w(event, **kw):
    return key_event(event, Qt.Key.Key_W, Qt.KeyboardModifier.NoModifier, **kw)


def press_a(event, **kw):
    return key_event(event, Qt.Key.Key_A, Qt.KeyboardModifier.NoModifier, **kw)


def test_combo_binding_overrides_individual_keys_and_returns_on_release(app, tmp_path, monkeypatch):
    window = QMainWindow()
    runner = Runner()
    cancelled, moves = [], []
    controller = BindingController(window, FakeScene(), runner, cancel=cancelled.append,
                                   move=lambda rule, active: moves.append(
                                       (combo_label(rule), active)) or True)
    controller.configure(combo_config(tmp_path), tmp_path)
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.focusWidget", lambda: None)

    assert controller.eventFilter(window, press_w(QKeyEvent.Type.KeyPress)) is True
    assert runner.scripts() == ["w.mt"]
    assert moves == [("w", True)]
    first = runner.last_token()

    # Pressing the second key switches to the combo event at once: the move
    # vector changes before the old animation has finished cancelling.
    assert controller.eventFilter(window, press_a(QKeyEvent.Type.KeyPress)) is True
    assert moves == [("w", True), ("w", False), ("w+a", True)]
    assert runner.scripts() == ["w.mt"]
    assert cancelled == [first]
    controller.completed(first)
    assert runner.scripts() == ["w.mt", "combo.mt"]
    combo_token = runner.last_token()

    # Releasing a while w stays down hands control back to the forward event.
    assert controller.eventFilter(window, press_a(QKeyEvent.Type.KeyRelease)) is True
    assert moves[-2:] == [("w+a", False), ("w", True)]
    assert cancelled[-1] == combo_token
    assert runner.scripts() == ["w.mt", "combo.mt"]  # new script waits for cancel
    controller.completed(combo_token)
    assert runner.scripts() == ["w.mt", "combo.mt", "w.mt"]
    forward = runner.last_token()

    assert controller.eventFilter(window, press_w(QKeyEvent.Type.KeyRelease)) is True
    assert moves[-1] == ("w", False)
    controller.completed(forward)
    assert runner.scripts() == ["w.mt", "combo.mt", "w.mt", "final.mt"]
    combo_final = runner.last_token()
    controller.completed(combo_final)
    controller.shutdown()


def test_combo_binding_release_before_transition_completion_runs_final_once(
        app, tmp_path, monkeypatch):
    window = QMainWindow()
    runner = Runner()
    cancelled, moves = [], []
    controller = BindingController(window, FakeScene(), runner, cancel=cancelled.append,
                                   move=lambda rule, active: moves.append(
                                       (combo_label(rule), active)) or True)
    controller.configure(combo_config(tmp_path), tmp_path)
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.focusWidget", lambda: None)

    controller.eventFilter(window, press_w(QKeyEvent.Type.KeyPress))
    token = runner.last_token()
    controller.eventFilter(window, press_a(QKeyEvent.Type.KeyPress))
    assert moves[-2:] == [("w", False), ("w+a", True)]
    controller.eventFilter(window, press_a(QKeyEvent.Type.KeyRelease))
    assert moves[-2:] == [("w+a", False), ("w", True)]
    controller.eventFilter(window, press_w(QKeyEvent.Type.KeyRelease))
    assert moves[-1] == ("w", False)
    # Both transitions happened while the cancelled first script was still in
    # flight; once it returns only the final pose script starts.
    controller.completed(token)
    assert runner.scripts() == ["w.mt", "final.mt"]
    assert cancelled == [token]
    controller.completed(runner.last_token())
    controller.shutdown()


def test_focus_loss_clears_combo_keys_without_running_final(app, tmp_path, monkeypatch):
    window = QMainWindow()
    runner = Runner()
    cancelled, moves = [], []
    controller = BindingController(window, FakeScene(), runner, cancel=cancelled.append,
                                   move=lambda rule, active: moves.append(
                                       (combo_label(rule), active)) or True)
    controller.configure(combo_config(tmp_path), tmp_path)
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.focusWidget", lambda: None)
    controller.eventFilter(window, press_w(QKeyEvent.Type.KeyPress))
    first = runner.last_token()
    controller.eventFilter(window, press_a(QKeyEvent.Type.KeyPress))
    assert moves[-1] == ("w+a", True)
    assert controller.eventFilter(window, QEvent(QEvent.Type.ApplicationDeactivate)) is False
    assert moves[-1] == ("w+a", False)
    assert cancelled == [first]
    controller.completed(first)
    assert runner.scripts() == ["w.mt"]
    # After focus returns the first key starts cleanly again.
    controller.eventFilter(window, press_w(QKeyEvent.Type.KeyPress))
    assert runner.scripts() == ["w.mt", "w.mt"]
    controller.shutdown()


def test_panel_shows_combo_rule(app):
    from pymybot.bindings import parse_bindings
    rules = parse_bindings('spec_version = 1\n[[binding]]\nevent = "combo"\nkeys = ["w", "a"]\n'
                           'script = "hero/walk-fl.mt"\nmode = "keep"\nmove = { forward = 0.6, right = -0.3 }')
    panel = BindingPanel()
    panel.set_rules(rules)
    assert _rows(panel) == ["w + a → hero/walk-fl.mt · 系统移动 forward=0.6, right=-0.3 · 按住重复"]
    assert _kinds(panel) == ["combo"]
    assert "按键 1 条" in panel.note.text() and "按住 1 条" in panel.note.text()


def test_panel_shows_move_rule(app):
    from pymybot.bindings import parse_bindings
    rules = parse_bindings('spec_version = 1\n[[binding]]\nevent = "key"\nkey = "w"\n'
                           'script = "hero/walk.mt"\nmode = "keep"\nmove = { forward = 0.6 }')
    panel = BindingPanel()
    panel.set_rules(rules)
    row = _rows(panel)[0]
    assert "hero/walk.mt" in row and "forward=0.6" in row and "按住重复" in row


def test_panel_shows_mouse_rule(app):
    panel = BindingPanel()
    panel.set_rules((BindingRule(event="mouse", button="right", script="hero/attack.mt"),))
    assert _rows(panel) == ["鼠标右键 → hero/attack.mt"]
    assert _kinds(panel) == ["mouse"]
    assert panel.note.text() == "鼠标 1 条"


def test_configure_without_scripts_dir_disables_everything(app, tmp_path):
    window = QMainWindow()
    path = config(tmp_path, 'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "Ctrl+1"\nscript = "a.mt"\n')
    controller = BindingController(window, FakeScene(), lambda rule, vars: True)
    controller.configure(path, tmp_path)
    assert controller.rules
    controller.configure(path, None)
    assert controller.rules == () and controller._keys == {} and controller._buttons == {}
    assert controller.scripts_dir is None


def _rows(panel):
    return [panel.list.item(index).text() for index in range(panel.list.count())]


def _kinds(panel):
    return [panel.list.item(index).data(ROLE_KIND) for index in range(panel.list.count())]


def test_panel_lists_key_and_camera_rules(app):
    rules = (
        BindingRule(event="key", script="spider/std.mt", key="Ctrl+1", vars={"SPEED": "30"}),
        BindingRule(event="camera_orbit", script="PTU_2/head-mv.mt", throttle_ms=120,
                    deadzone_deg=1.5, yaw_var="H", pitch_var="V"),
    )
    panel = BindingPanel()
    panel.set_rules(rules, path="C:/cache/robot/bindings.toml")
    assert _kinds(panel) == ["key", "camera"]
    assert _rows(panel) == [
        "Ctrl+1 → spider/std.mt · SPEED=30",
        "视角转动 → PTU_2/head-mv.mt · H,V · 120ms · 1.5°",
    ]
    assert "按键 1 条" in panel.note.text()
    assert "视角 1 条" in panel.note.text()
    assert panel.bindings_path == "C:/cache/robot/bindings.toml"


def test_panel_marks_skipped_rules(app):
    panel = BindingPanel()
    panel.set_rules((), skipped=("key Ctrl+1: already used or invalid",), path="bindings.toml")
    assert _kinds(panel) == ["skipped"]
    assert _rows(panel) == ["已跳过 · key Ctrl+1: already used or invalid"]
    assert panel.list.item(0).foreground().color() == QColor("#b42318")
    assert "已跳过 1 条" in panel.note.text()


def test_panel_fits_the_settings_column(app):
    """The side column is ~280 px: no horizontal scroll, no elided script name."""
    panel = BindingPanel()
    panel.resize(280, 260)
    panel.set_rules((
        BindingRule(event="key", script="spider/stand.mt", key="Ctrl+Shift+S"),
        BindingRule(event="camera_orbit", script="PTU_2/head-mv.mt", yaw_var="H", pitch_var="V"),
    ))
    try:
        panel.show()
        app.processEvents()
        view = panel.list
        assert view.wordWrap() is True
        assert view.textElideMode() == Qt.TextElideMode.ElideNone
        assert not view.horizontalScrollBar().isVisible()
        # Wrapping must actually happen, or the long camera rule is just clipped.
        assert view.visualItemRect(view.item(1)).height() > view.fontMetrics().height()
    finally:
        panel.close()
        panel.deleteLater()


def test_panel_bounds_its_height_for_many_rules(app):
    """32 rules must not push the permission toggles out of the side column."""
    panel = BindingPanel()
    panel.resize(300, 600)
    panel.set_rules(tuple(
        BindingRule(event="key", script=f"spider/very-long-script-name-{index}.mt",
                    key=f"Ctrl+{index}")
        for index in range(1, 12)))
    try:
        panel.show()
        app.processEvents()
        assert panel.list.height() <= panel.list.maximumHeight()
        assert panel.list.height() < 600
        assert panel.list.verticalScrollBar().isVisible()
    finally:
        panel.close()
        panel.deleteLater()


def test_panel_empty_state_names_the_gap(app):
    panel = BindingPanel()
    assert panel.list.count() == 0
    assert "没有事件绑定" in panel.note.text()
    assert not panel.copy_button.isEnabled()
    panel.set_rules((BindingRule(event="key", script="a.mt", key="F9"),), path="b.toml")
    assert _rows(panel) == ["F9 → a.mt"]  # no dangling separator
    assert panel.copy_button.isEnabled()
    panel.clear()
    assert panel.list.count() == 0
    assert not panel.copy_button.isEnabled()
    assert panel.bindings_path is None


def test_panel_copies_bindings_path(app):
    panel = BindingPanel()
    panel.set_rules((), path="/tmp/robot/bindings.toml")
    panel.copy_button.click()
    assert QApplication.clipboard().text() == "/tmp/robot/bindings.toml"


def press_buffer_config(tmp_path, *, timed=True):
    (tmp_path / "attack.mt").write_text(
        "@Action\na.p beat.delay;\n1 100;\n2 100;\n@\n" if timed
        else "@Action\na.p;\n1;\n@\n", encoding="utf-8")
    (tmp_path / "burst.mt").write_text(
        "@Action\na.p beat.delay;\n1 150;\n2 -;\n@\n", encoding="utf-8")
    path = tmp_path / "bindings.toml"
    path.write_text(
        'spec_version = 1\n[[binding]]\nevent = "mouse"\nbutton = "right"\nscript = "attack.mt"\n'
        '[[binding]]\nevent = "key"\nkey = "F9"\nscript = "burst.mt"\n', encoding="utf-8")
    return path


def test_press_action_buffers_the_next_input_only_in_its_second_half(app, tmp_path, monkeypatch):
    window = QMainWindow()
    runner = Runner()
    controller = BindingController(window, FakeScene(), runner)
    controller.configure(press_buffer_config(tmp_path), tmp_path)
    now = [1.0]
    monkeypatch.setattr("pymybot.gui.bindings.monotonic", lambda: now[0])
    right = controller._buttons["right"]
    burst = controller._keys["F9"]

    controller._press("mouse:right", right)
    assert runner.scripts() == ["attack.mt"]
    first = runner.last_token()
    now[0] += 0.05  # 50 ms into a 200 ms action: before the halfway point
    controller._press("mouse:right", right)
    assert runner.scripts() == ["attack.mt"]
    now[0] += 0.07  # 120 ms: in the second half, so the input is buffered
    controller._press("mouse:right", right)
    now[0] += 0.01
    controller._press("F9", burst)  # newest buffered press replaces the older one
    assert runner.scripts() == ["attack.mt"]
    controller.completed(first)
    assert runner.scripts() == ["attack.mt", "burst.mt"]
    second = runner.last_token()
    controller.completed(second)
    assert runner.scripts() == ["attack.mt", "burst.mt"]
    controller.shutdown()


def test_failed_or_cancelled_press_drops_the_buffered_input(app, tmp_path, monkeypatch):
    window = QMainWindow()
    runner = Runner()
    controller = BindingController(window, FakeScene(), runner)
    controller.configure(press_buffer_config(tmp_path), tmp_path)
    now = [1.0]
    monkeypatch.setattr("pymybot.gui.bindings.monotonic", lambda: now[0])
    right = controller._buttons["right"]

    controller._press("mouse:right", right)
    first = runner.last_token()
    now[0] += 0.15
    controller._press("mouse:right", right)
    controller.completed(first, failed=True)
    assert runner.scripts() == ["attack.mt"]
    controller._press("mouse:right", right)
    assert runner.scripts() == ["attack.mt", "attack.mt"]
    second = runner.last_token()
    now[0] += 0.15
    controller._press("mouse:right", right)
    controller.completed(second, cancelled=True)
    assert runner.scripts() == ["attack.mt", "attack.mt"]
    controller.shutdown()


def test_press_without_a_known_duration_buffers_immediately(app, tmp_path, monkeypatch):
    window = QMainWindow()
    runner = Runner()
    controller = BindingController(window, FakeScene(), runner)
    controller.configure(press_buffer_config(tmp_path, timed=False), tmp_path)
    now = [1.0]
    monkeypatch.setattr("pymybot.gui.bindings.monotonic", lambda: now[0])
    right = controller._buttons["right"]

    controller._press("mouse:right", right)
    first = runner.last_token()
    now[0] += 0.001
    controller._press("mouse:right", right)
    controller.completed(first)
    assert runner.scripts() == ["attack.mt", "attack.mt"]
    controller.shutdown()


def test_controller_announces_rule_changes(app, tmp_path):
    window = QMainWindow()
    path = config(tmp_path, 'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "Ctrl+1"\nscript = "a.mt"\n')
    controller = BindingController(window, FakeScene(), lambda rule, vars: True)
    seen = []
    controller.changed.connect(lambda: seen.append(tuple(rule.key for rule in controller.rules)))
    controller.configure(path, tmp_path)
    assert seen == [("Ctrl+1",)]
    assert controller.path == str(path)
    controller.configure(path, None)  # no scripts dir: the panel must go empty too
    assert seen[-1] == () and controller.path is None
    controller.configure(path, tmp_path)
    controller.shutdown()
    assert seen[-1] == () and controller.path is None
