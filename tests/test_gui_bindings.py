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


def test_binding_fire_rejection_skips(app, tmp_path):
    window = QMainWindow()
    scene = FakeScene()
    path = config(tmp_path, 'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "F5"\nscript = "a.mt"\n')
    controller = BindingController(window, scene, lambda rule, vars: False)
    controller.configure(path, tmp_path)
    assert controller._dispatch(controller.rules[0], {}) is False
    assert any("skipped while busy" in item for item in controller._skipped)
