import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QColor, QKeyEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QMainWindow, QPlainTextEdit  # noqa: E402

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
