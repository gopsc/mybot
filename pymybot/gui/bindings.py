"""GUI-side event bindings: shortcuts and live camera orbit to MT scripts.

The controller is a thin dispatcher: it reads the validated rules from
``pymybot.bindings``, matches key presses through an application event filter
and polls the 3D scene's orbit angle. Every trigger goes through the caller's
``fire(rule, vars)`` callback, which owns the RPC and the busy/permission
checks. Keys pressed in text/edit controls are never stolen, and a held key
fires exactly once: auto-repeat presses are swallowed instead of starting
runs that the busy gate would drop one by one.

``BindingPanel`` is the read-only report of what the controller installed. The
rule list is otherwise invisible: the log only prints how many rules loaded.
"""
from __future__ import annotations

import time

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QBrush, QColor, QKeySequence, QKeyEvent, QShortcut
from PySide6.QtWidgets import (QAbstractSpinBox, QApplication, QComboBox, QGroupBox,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QPlainTextEdit, QPushButton,
                               QTextEdit, QVBoxLayout)

from ..bindings import load_bindings

#: Item data role carrying "key" / "camera" / "skipped" for each rendered rule.
ROLE_KIND = Qt.ItemDataRole.UserRole + 1

_SKIPPED_COLOR = QColor("#b42318")
_CAMERA_LABEL = "视角转动"


def _typing(widget):
    """True when a key press belongs to a text/edit control, not the scene."""
    return isinstance(widget, (QPlainTextEdit, QTextEdit, QLineEdit,
                               QAbstractSpinBox, QComboBox))


def _var_text(values):
    """Render one rule's literal variables as ``NAME=value`` pairs."""
    return ", ".join(f"{name}={text}" for name, text in values.items())


def _target_text(rule):
    """The script a rule runs, plus the variables and limits it carries.

    Kept in one wrapped column: the settings column is about 280 px wide, so a
    three-column table elides the script name — the one part worth reading.
    """
    if rule.event == "camera_orbit":
        detail = f"{rule.yaw_var},{rule.pitch_var} · {rule.throttle_ms}ms · {rule.deadzone_deg:g}°"
        literal = _var_text(rule.vars)
        return f"{rule.script} · {detail}" + (f" · {literal}" if literal else "")
    literal = _var_text(rule.vars)
    return f"{rule.script} · {literal}" if literal else rule.script


def _sequence(event):
    """The portable shortcut text for a key press, or an empty string."""
    if not isinstance(event, QKeyEvent) or event.type() != QEvent.Type.KeyPress:
        return ""
    modifiers = int(event.modifiers().value) if hasattr(event.modifiers(), "value") else int(event.modifiers())
    return QKeySequence(modifiers | int(event.key())).toString(
        QKeySequence.SequenceFormat.PortableText)


class BindingController(QObject):
    #: Emitted after the installed rules change, so a view can redraw.
    changed = Signal()

    def __init__(self, window, scene, fire, *, poll_interval_ms=40, log=None):
        super().__init__(window)
        self.window = window
        self.scene = scene
        self.fire = fire
        self.log = log
        self.rules = ()
        self.scripts_dir = None
        self.path = None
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
        self.path = None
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
            self.changed.emit()
            return
        self.path = str(path)
        try:
            rules = load_bindings(path, scripts_dir=scripts_dir)
        except Exception as exc:  # remote content: a bad file disables bindings only
            self._skipped = [str(exc)]
            self._note(f"绑定未启用：{exc}")
            self.changed.emit()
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
        self.changed.emit()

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
        self.changed.emit()


class BindingPanel(QGroupBox):
    """Read-only report of the rules the controller installed.

    The controller still owns validation and dispatch; this widget only shows
    what actually took effect, so an operator can see which key runs which
    script, which variables the rule injects, and why a rule was dropped —
    none of which the "按键 N 条" log line reveals.
    """

    def __init__(self, parent=None):
        super().__init__("事件绑定", parent)
        self.bindings_path = None
        layout = QVBoxLayout(self)
        # One wrapped column, not a table: the settings column is ~280 px wide
        # and three columns elided every script name at that width.
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.list.setAlternatingRowColors(True)
        self.list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.list.setMinimumHeight(110)
        # A robot may ship up to 32 rules; without a cap the wrapped rows would
        # push the permission toggles out of the column.
        self.list.setMaximumHeight(220)
        layout.addWidget(self.list)
        bar = QHBoxLayout()
        self.note = QLabel()
        self.note.setObjectName("secondaryText")
        self.note.setWordWrap(True)
        bar.addWidget(self.note, 1)
        self.copy_button = QPushButton("复制路径")
        self.copy_button.setObjectName("copyBindingsPath")
        self.copy_button.clicked.connect(self._copy_path)
        bar.addWidget(self.copy_button)
        layout.addLayout(bar)
        self.clear()

    def clear(self):
        """Show the empty state: no robot, or a robot without bindings."""
        self.set_rules(())

    def set_rules(self, rules, skipped=(), path=None):
        """Render the installed rules, then every rule the loader dropped."""
        self.list.clear()
        self.bindings_path = str(path) if path else None
        keys = cameras = 0
        for rule in rules:
            if rule.event == "camera_orbit":
                cameras += 1
                item = QListWidgetItem(f"{_CAMERA_LABEL} → {_target_text(rule)}")
                item.setData(ROLE_KIND, "camera")
            else:
                keys += 1
                item = QListWidgetItem(f"{rule.key} → {_target_text(rule)}")
                item.setData(ROLE_KIND, "key")
            item.setToolTip(item.text())
            self.list.addItem(item)
        for reason in skipped:
            item = QListWidgetItem(f"已跳过 · {reason}")
            item.setData(ROLE_KIND, "skipped")
            item.setForeground(QBrush(_SKIPPED_COLOR))
            item.setToolTip(str(reason))
            self.list.addItem(item)
        self.note.setText(self._summary(keys, cameras, len(skipped)))
        self.copy_button.setEnabled(self.bindings_path is not None)
        self.copy_button.setToolTip(self.bindings_path or "这个机器人没有 bindings.toml")

    def _summary(self, keys, cameras, dropped):
        if not keys and not cameras and not dropped:
            if self.bindings_path is None:
                return "没有事件绑定：dnfs 机器人在 dnfs.toml 里用 bindings 指定节点"
            return "没有事件绑定"
        parts = []
        if keys:
            parts.append(f"按键 {keys} 条")
        if cameras:
            parts.append(f"视角 {cameras} 条")
        if dropped:
            parts.append(f"已跳过 {dropped} 条")
        return "、".join(parts)

    def _copy_path(self):
        if self.bindings_path:
            QApplication.clipboard().setText(self.bindings_path)
