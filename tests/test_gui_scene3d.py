"""Qt-only checks for the middle-pane 3D scene (no robot assets needed)."""
import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication


def _app():
    return QApplication.instance() or QApplication([])


def test_scene3d_falls_back_offscreen(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.delenv("MYBOT_GUI_3D", raising=False)
    from pymybot.gui.scene3d import RobotScene3D, _use_3d
    _app()
    assert _use_3d() is False
    widget = RobotScene3D()
    assert widget.canvas is None  # placeholder, never a QQuickWidget, in headless
    assert widget.set_joints([10, 20, 30, 40]) is False
    assert widget.set_gimbal(15, -5) is False
    assert widget.set_spider([0] * 4, [0] * 4, [0] * 4, 0, 0) is False
    widget.close()


def test_scene3d_can_be_disabled_by_env(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "windows")
    monkeypatch.setenv("MYBOT_GUI_3D", "0")
    from pymybot.gui.scene3d import _use_3d
    assert _use_3d() is False


class _Recorder:
    """Records the properties the scene pushes, without a real Qt canvas."""

    def __init__(self):
        self.values = {}


def _patched_scene(monkeypatch):
    """A RobotScene3D whose _set() records instead of touching Qt.

    set_scene() also re-frames the view and touches other Qt properties, which
    a headless test has no canvas for; only the pushed values matter here.
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.delenv("MYBOT_GUI_3D", raising=False)
    from pymybot.gui.scene3d import RobotScene3D

    widget = RobotScene3D()
    recorder = _Recorder()

    def fake_set(name, value):
        recorder.values[name] = value
        return True

    monkeypatch.setattr(widget, "_set", fake_set)
    monkeypatch.setattr(widget, "_reset_view", lambda *a, **k: None)
    monkeypatch.setattr(widget, "_push_floor", lambda *a, **k: True)
    return widget, recorder


def test_set_scene_drives_the_gimbal(monkeypatch):
    """A world snapshot must move the camera head, not just the legs.

    The window calls set_scene() and returns early when it succeeds, so the
    legacy set_spider() path that used to feed the gimbal never runs.
    """
    widget, recorder = _patched_scene(monkeypatch)
    try:
        assert widget.set_scene(_scene_snapshot(yaw=120.0, pitch=60.0)) is True
        assert recorder.values["gimbalYaw"] == pytest.approx(30.0)
        assert recorder.values["gimbalPitch"] == pytest.approx(-30.0)
    finally:
        widget.close()


def test_set_scene_keeps_gimbal_when_snapshot_omits_it(monkeypatch):
    widget, recorder = _patched_scene(monkeypatch)
    try:
        assert widget.set_scene(_scene_snapshot()) is True
        assert "gimbalYaw" not in recorder.values
        assert "gimbalPitch" not in recorder.values
    finally:
        widget.close()


def _scene_snapshot(**gimbal):
    return {
        "pose": {"x": 0.0, "y": 0.0, "z": 0.0, "yaw": 0.0, "roll": 0.0, "pitch": 0.0},
        "joints": [90.0] * 14,
        "gimbal": gimbal,
        "objects": [],
        "scene": {"legs": [{"id": "lf", "x": 0.1, "z": 0.1, "yaw": 0.0}],
                  "parts": {"floor": {}}, "order": []},
    }


def test_set_scene_drives_the_gimbal(monkeypatch):
    """A world snapshot must move the camera head, not just the legs.

    The window calls set_scene() and returns early when it succeeds, so the
    legacy set_spider() path that used to feed the gimbal never runs.
    """
    widget, recorder = _patched_scene(monkeypatch)
    try:
        assert widget.set_scene(_scene_snapshot(yaw=120.0, pitch=60.0)) is True
        assert recorder.values["gimbalYaw"] == pytest.approx(30.0)
        assert recorder.values["gimbalPitch"] == pytest.approx(-30.0)
    finally:
        widget.close()


def test_set_scene_keeps_gimbal_when_snapshot_omits_it(monkeypatch):
    widget, recorder = _patched_scene(monkeypatch)
    try:
        assert widget.set_scene(_scene_snapshot()) is True
        assert "gimbalYaw" not in recorder.values
        assert "gimbalPitch" not in recorder.values
    finally:
        widget.close()
