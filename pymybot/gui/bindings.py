"""GUI-side event bindings: shortcuts and live camera orbit to MT scripts.

The controller is a thin dispatcher: it reads the validated rules from
``pymybot.bindings``, matches key presses through an application event filter
and polls the 3D scene's orbit angle. Every trigger goes through the caller's
``fire(rule, vars)`` callback, which owns the RPC and the busy/permission
checks. Keys pressed in text/edit controls are never stolen, and a held key
fires exactly once: auto-repeat presses are swallowed instead of starting
runs that the busy gate would drop one by one.
"""
from __future__ import annotations

import time

from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtGui import QAction, QKeySequence, QKeyEvent, QShortcut
from PySide6.QtWidgets import (QAbstractSpinBox, QApplication, QComboBox,
                               QLineEdit, QPlainTextEdit, QTextEdit)

from ..bindings import load_bindings


def _typing(widget):
    """True when a key press belongs to a text/edit control, not the scene."""
    return isinstance(widget, (QPlainTextEdit, QTextEdit, QLineEdit,
                               QAbstractSpinBox, QComboBox))


def _sequence(event):
    """The portable shortcut text for a key press, or an empty string."""
    if not isinstance(event, QKeyEvent) or event.type() != QEvent.Type.KeyPress:
        return ""
    modifiers = int(event.modifiers().value) if hasattr(event.modifiers(), "value") else int(event.modifiers())
    return QKeySequence(modifiers | int(event.key())).toString(
        QKeySequence.SequenceFormat.PortableText)


class BindingController(QObject):
    def __init__(self, window, scene, fire, *, poll_interval_ms=40, log=None):
        super().__init__(window)
        self.window = window
        self.scene = scene
        self.fire = fire
        self.log = log
        self.rules = ()
        self.scripts_dir = None
        self._keys = {}
        self._camera = None
        self._last_camera = None
        self._last_fired = 0.0
        self._skipped = []
        self._notes = []
        self._timer = QTimer(self)
        self._timer.setInterval(max(20, poll_interval_ms))
        self._timer.timeout.connect(self._poll)
        self._filter_installed = False

    @property
    def skipped(self):
        """Reasons rules were dropped at load time; empty when all installed."""
        return tuple(self._skipped)

    def take_notes(self):
        """Drain runtime notes, such as runs skipped because the robot was busy."""
        notes, self._notes = tuple(self._notes), []
        return notes

    def _note(self, text):
        """Report one line to the operator's log when the caller supplied one."""
        if self.log is not None:
            self.log(f"[binding] {text}\n")

    def eventFilter(self, obj, event):
        sequence = _sequence(event)
        if not sequence:
            return False
        rule = self._keys.get(sequence)
        if rule is None or _typing(QApplication.focusWidget()):
            return False  # let the text control eat it; never dispatch
        if event.isAutoRepeat():
            return True  # swallow the repeat so holding a key runs the script once
        self._dispatch(rule, {})
        return True  # consume the shortcut so it does not reach the widget

    def _clear(self):
        app = QApplication.instance()
        if app is not None and self._filter_installed:
            app.removeEventFilter(self)
        self._filter_installed = False
        self._keys = {}
        self.rules = ()
        self._skipped = []
        self._notes = []
        self._camera = None
        self._last_camera = None
        self._timer.stop()

    def configure(self, path, scripts_dir):
        """Load a robot's bindings file and install its rules. Empty clears."""
        self._clear()
        self.scripts_dir = str(scripts_dir) if scripts_dir else None
        if not path or not scripts_dir:
            return
        try:
            rules = load_bindings(path, scripts_dir=scripts_dir)
        except Exception as exc:  # remote content: a bad file disables bindings only
            self._skipped = [str(exc)]
            self._note(f"绑定未启用：{exc}")
            return
        reserved = self._reserved_sequences()
        self._skipped = []
        installed, keys, camera = [], {}, None
        for rule in rules:
            if rule.event == "key":
                sequence = QKeySequence(rule.key).toString(QKeySequence.SequenceFormat.PortableText)
                if not sequence or sequence in reserved or sequence in keys:
                    self._skipped.append(f"key {rule.key}: already used or invalid")
                    continue
                keys[sequence] = rule
                installed.append(rule)
            elif camera is None:
                camera = rule
            else:
                self._skipped.append("camera_orbit: only one camera binding is supported")
        self.rules = tuple(installed)
        self._keys = keys
        self._camera = camera
        for reason in self._skipped:
            self._note(f"已跳过绑定：{reason}")
        if keys or camera is not None:
            self._note(f"事件绑定已加载：按键 {len(keys)} 条、相机 {1 if camera else 0} 条")
        if keys:
            app = QApplication.instance()
            if app is not None:
                app.installEventFilter(self)
                self._filter_installed = True
        if camera is not None:
            self._last_camera = self.scene.camera_direction() if self.scene else None
            self._last_fired = 0.0
            self._timer.start()

    def _reserved_sequences(self):
        """Keys already owned by menus, controls or the composer stay untouched."""
        reserved = {"Ctrl+Return", "Ctrl+Enter"}
        for action in self.window.findChildren(QAction):
            text = action.shortcut().toString(QKeySequence.SequenceFormat.PortableText)
            if text:
                reserved.add(text)
        for shortcut in self.window.findChildren(QShortcut):
            text = shortcut.key().toString(QKeySequence.SequenceFormat.PortableText)
            if text:
                reserved.add(text)
        return reserved

    def _poll(self):
        rule = self._camera
        if rule is None or self.scene is None:
            return
        current = self.scene.camera_direction()
        if current is None:
            return
        previous = self._last_camera
        self._last_camera = current
        if previous is None:
            return
        changed = max(abs(current[0] - previous[0]), abs(current[1] - previous[1]))
        if changed < rule.deadzone_deg:
            return
        now = time.monotonic()
        if (now - self._last_fired) * 1000 < rule.throttle_ms:
            return
        vars = {rule.yaw_var: f"{current[0]:.3f}", rule.pitch_var: f"{current[1]:.3f}"}
        if self._dispatch(rule, vars):
            self._last_fired = now

    def _dispatch(self, rule, event_vars):
        vars = {**rule.vars, **event_vars}
        accepted = self.fire(rule, vars)
        if not accepted:
            note = f"{rule.script}: skipped while busy"
            if note not in self._notes:
                self._notes.append(note)
                self._note(f"{rule.script}：机器人忙或结构未激活，本次触发已跳过")
        return bool(accepted)

    def shutdown(self):
        self._clear()
        self.scripts_dir = None
        self.rules = ()
