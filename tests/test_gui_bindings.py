import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QMainWindow, QPlainTextEdit  # noqa: E402

from pymybot.gui.bindings import BindingController  # noqa: E402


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
    start = controller._last_fired
    controller._poll()  # baseline
    scene.direction = (10.0, -20.0)
    monkeypatch.setattr("time.monotonic", lambda: start + 1.0)
    controller._poll()
    assert fired == [{"H": "10.000", "V": "-20.000"}]
    scene.direction = (11.0, -20.0)
    controller._poll()  # within throttle
    assert len(fired) == 1
    monkeypatch.setattr("time.monotonic", lambda: start + 2.0)
    scene.direction = (20.0, -30.0)
    controller._poll()
    assert fired[-1] == {"H": "20.000", "V": "-30.000"}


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


def test_camera_binding_merges_rule_vars_with_direction(app, tmp_path, monkeypatch):
    window = QMainWindow()
    fired = []
    scene = FakeScene((0.0, -24.0))
    path = config(tmp_path, 'spec_version = 1\n[[binding]]\nevent = "camera_orbit"\nscript = "a.mt"\n'
                            'throttle_ms = 20\ndeadzone_deg = 2.0\nyaw_var = "H"\npitch_var = "V"\n'
                            'vars = {SPEED = "30"}\n')
    controller = BindingController(window, scene, lambda rule, vars: fired.append(vars) or True)
    controller.configure(path, tmp_path)
    start = controller._last_fired
    monkeypatch.setattr("time.monotonic", lambda: start + 1.0)
    scene.direction = (1.0, -24.0)
    controller._poll()  # inside the dead zone
    assert fired == []
    scene.direction = (8.0, -20.0)
    controller._poll()
    # Literal variables survive; the live direction fills H/V.
    assert fired == [{"SPEED": "30", "H": "8.000", "V": "-20.000"}]


def test_configure_without_scripts_dir_disables_everything(app, tmp_path):
    window = QMainWindow()
    path = config(tmp_path, 'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "Ctrl+1"\nscript = "a.mt"\n')
    controller = BindingController(window, FakeScene(), lambda rule, vars: True)
    controller.configure(path, tmp_path)
    assert controller.rules
    controller.configure(path, None)
    assert controller.rules == () and controller._keys == {}
    assert controller.scripts_dir is None
