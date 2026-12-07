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
