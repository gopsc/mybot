"""Middle-pane 3D robot scene (QtQuick3D).

P1 is *visualisation only*: a static, orbit-controllable robot built from
primitives. It never executes robot logic — the GUI stays a front-end over the
``serve`` child. When QML/QtQuick3D rendering is unavailable (headless/offscreen,
no GPU, or ``MYBOT_GUI_3D=0``) it degrades to a plain placeholder so the window
and the test suite keep working.
"""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

_QML = Path(__file__).parent / "assets" / "robot_scene.qml"


def _use_3d() -> bool:
    """Whether to attempt a real QtQuick3D view in this environment."""
    if os.environ.get("MYBOT_GUI_3D", "1").strip().lower() in {"0", "false", "no", "off"}:
        return False
    platform = os.environ.get("QT_QPA_PLATFORM", "").split(":", 1)[0].strip().lower()
    # The offscreen/minimal backends have no usable GPU scene graph for QtQuick3D.
    return platform not in {"offscreen", "minimal"}


class RobotScene3D(QWidget):
    """A QtQuick3D canvas with a graceful text fallback."""

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.canvas = None
        self.reason = None
        if _use_3d():
            try:
                from PySide6.QtQuickWidgets import QQuickWidget
                view = QQuickWidget(self)
                view.setResizeMode(QQuickWidget.ResizeMode.SizeRootObjectToView)
                view.setSource(QUrl.fromLocalFile(str(_QML)))
                if view.status() == QQuickWidget.Status.Error:
                    message = "; ".join(err.toString() for err in view.errors()) or "QML load error"
                    raise RuntimeError(message)
                self.canvas = view
                layout.addWidget(view, 1)
                return
            except Exception as exc:  # pragma: no cover - host GPU/Qt dependent
                self.reason = str(exc)
        text = "3D 机器人场景不可用"
        if self.reason:
            text += f"（{self.reason}）"
        elif not _use_3d():
            text += "（headless/已禁用）"
        label = QLabel(text)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setWordWrap(True)
        layout.addWidget(label, 1)
