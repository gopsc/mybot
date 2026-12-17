"""GUI-side event bindings: shortcuts, mouse buttons and live camera orbit.

The controller is a thin dispatcher: it reads the validated rules from
``pymybot.bindings``, matches key presses and mouse-button presses through an
application event filter and polls the 3D scene's orbit angle. Every trigger
goes through the caller's ``fire(rule, vars)`` callback, which owns the RPC
and the busy/permission checks. Keys pressed in text/edit controls are never
stolen, and mouse-button rules only fire over the 3D scene so context menus
and editor clicks keep working.

Two key/mouse modes are dispatched here, because both need the run's lifetime:

``press``
    A run per press. Auto-repeat key presses are swallowed instead of starting
    runs that the busy gate would drop one by one.
``keep``
    The action repeats for as long as the key/button is held, but the next run
    only starts once the previous one finished — the hold never queues runs.
    When the key/button is released, an in-flight repetition is cancelled
    immediately (so a continuous walking loop stops at once) and the optional
    ``final`` action runs as soon as the cancelled run returns. A run is
    therefore a token the controller tracks, and the caller hands it back
    through :meth:`BindingController.completed`.

``BindingPanel`` is the read-only report of what the controller installed. The
rule list is otherwise invisible: the log only prints how many rules loaded.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import (QAction, QBrush, QColor, QKeySequence, QKeyEvent, QMouseEvent,
                           QShortcut)
from PySide6.QtWidgets import (QAbstractSpinBox, QApplication, QComboBox, QGroupBox,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QPlainTextEdit, QPushButton,
                               QTextEdit, QVBoxLayout, QWidget)

from ..bindings import estimate_script_duration_ms, load_bindings, resolve_binding_script

#: Item data role carrying "key" / "mouse" / "camera" / "skipped" for each rendered rule.
ROLE_KIND = Qt.ItemDataRole.UserRole + 1

_SKIPPED_COLOR = QColor("#b42318")
_CAMERA_LABEL = "视角转动"
_MOUSE_BUTTONS = {
    Qt.MouseButton.LeftButton: "left",
    Qt.MouseButton.MiddleButton: "middle",
    Qt.MouseButton.RightButton: "right",
}
_MOUSE_LABELS = {"left": "鼠标左键", "middle": "鼠标中键", "right": "鼠标右键"}


@dataclass
class _Hold:
    """The live state of one ``keep`` rule, from press through release."""

    rule: object
    held: bool = False
    running: bool = False
    running_final: bool = False
    token: object | None = None
    cancelled: bool = False
    want_final: bool = False
    moving: bool = False
    pending_script: str = ""
    pending_final: bool = False


@dataclass
class _PressRun:
    """The live state of one finite ``press`` action for input buffering."""

    rule: object
    started: float
    duration_ms: float = 0.0


def _typing(widget):
    """True when a key press belongs to a text/edit control, not the scene."""
    return isinstance(widget, (QPlainTextEdit, QTextEdit, QLineEdit,
                               QAbstractSpinBox, QComboBox))


def _var_text(values):
    """Render one rule's literal variables as ``NAME=value`` pairs."""
    return ", ".join(f"{name}={text}" for name, text in values.items())


def _move_text(move):
    """Render a rule's system movement vector for the binding panel."""
    return "系统移动 " + ", ".join(f"{name}={value:g}" for name, value in move.items())


def _rule_label(rule):
    """Short label for a rule's action in log notes."""
    if rule.script:
        return rule.script
    if getattr(rule, "move", None):
        return _move_text(rule.move)
    return "binding"


def _target_text(rule):
    """The script a rule runs, plus the variables and limits it carries.

    Kept in one wrapped column: the settings column is about 280 px wide, so a
    three-column table elides the script name — the one part worth reading.
    """
    if rule.event == "camera_orbit":
        if rule.follow:
            return f"跟随镜头 · {rule.throttle_ms}ms · {rule.deadzone_deg:g}°"
        detail = f"{rule.yaw_var},{rule.pitch_var} · {rule.throttle_ms}ms · {rule.deadzone_deg:g}°"
        literal = _var_text(rule.vars)
        return f"{rule.script} · {detail}" + (f" · {literal}" if literal else "")
    parts = [rule.script] if rule.script else []
    if rule.move:
        parts.append(_move_text(rule.move))
    if rule.mode == "keep":
        parts.append("按住重复")
        if rule.final:
            parts.append(f"松开后 {rule.final}")
    literal = _var_text(rule.vars)
    if literal:
        parts.append(literal)
    return " · ".join(parts)


def _shortcut_text(event):
    """The portable shortcut text for a key event, or an empty string."""
    if not isinstance(event, QKeyEvent):
        return ""
    modifiers = int(event.modifiers().value) if hasattr(event.modifiers(), "value") else int(event.modifiers())
    return QKeySequence(modifiers | int(event.key())).toString(
        QKeySequence.SequenceFormat.PortableText)


def _mouse_button(event):
    """The configured button name for a mouse event, or an empty string."""
    if not isinstance(event, QMouseEvent):
        return ""
    return _MOUSE_BUTTONS.get(event.button(), "")


class BindingController(QObject):
    #: Emitted after the installed rules change, so a view can redraw.
    changed = Signal()

    def __init__(self, window, scene, fire, *, cancel=None, follow=None, move=None,
                 poll_interval_ms=16, log=None):
        super().__init__(window)
        self.window = window
        self.scene = scene
        self.fire = fire
        self.cancel = cancel
        self.follow = follow
        self.move = move
        self.log = log
        self.rules = ()
        self.scripts_dir = None
        self.path = None
        self._keys = {}
        self._buttons = {}
        self._mouse_down = set()
        self._holds = {}
        self._combo_rules = ()
        self._combo_holds = {}
        self._combo_keys = set()
        self._pressed_keys = []
        self._active_combo_id = None
        self._active_combo_hold = None
        self._inflight = {}
        self._press_runs = {}
        self._buffered_press = None
        self._observed_durations = {}
        self._script_durations = {}
        self._camera = None
        self._camera_baseline = None
        self._last_fired = None
        self._skipped = []
        self._notes = []
        self._timer = QTimer(self)
        self._timer.setInterval(max(10, poll_interval_ms))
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
        if event.type() == QEvent.Type.ApplicationDeactivate:
            self._release_all()
            return False
        if event.type() in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            return self._filter_key(event)
        if event.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease):
            return self._filter_mouse(obj, event)
        return False

    def _filter_key(self, event):
        sequence = _shortcut_text(event)
        if not sequence:
            return False
        combo_key = bool(self._combo_rules) and sequence in self._combo_keys
        rule = self._keys.get(sequence)
        if event.type() == QEvent.Type.KeyRelease:
            if combo_key:
                if event.isAutoRepeat():
                    return True
                if sequence in self._pressed_keys:
                    self._pressed_keys.remove(sequence)
                    self._sync_combo_keys()
                    return True
                return False
            return self._release(sequence, auto_repeat=event.isAutoRepeat())
        if ((rule is None and not combo_key)
                or QApplication.activeModalWidget() is not None
                or _typing(QApplication.focusWidget())):
            return False  # let the dialog or text control handle it
        if event.isAutoRepeat():
            return True  # the run's own completion drives a keep rule, not the OS
        if combo_key:
            if sequence not in self._pressed_keys:
                self._pressed_keys.append(sequence)
                if rule is not None and rule.mode != "keep":
                    self._press(sequence, rule)
            self._sync_combo_keys()
            return True
        self._press(sequence, rule)
        return True  # consume the shortcut so it does not reach the widget

    def _filter_mouse(self, obj, event):
        button = _mouse_button(event)
        if not button:
            return False
        rule = self._buttons.get(button)
        if rule is None:
            return False
        sequence = f"mouse:{button}"
        if event.type() == QEvent.Type.MouseButtonRelease:
            pressed = button in self._mouse_down
            self._mouse_down.discard(button)
            if not pressed and not self._over_scene(obj, event):
                return False
            self._release(sequence)
            return True  # matched press was consumed; hide the orphan release too
        if not self._over_scene(obj, event) or QApplication.activeModalWidget() is not None:
            return False
        self._mouse_down.add(button)
        self._press(sequence, rule)
        return True  # keep the scene's orbit controller from dragging the camera

    def _over_scene(self, obj, event):
        """Whether a mouse event targets the 3D scene, not chrome or editors."""
        scene = self.scene
        if not isinstance(scene, QWidget):
            return True  # non-widget test doubles have no geometry to check
        if isinstance(obj, QWidget):
            target = obj
        else:
            position = event.globalPosition() if isinstance(event, QMouseEvent) else None
            target = QApplication.widgetAt(position.toPoint()) if position is not None else None
        return target is not None and (target is scene or scene.isAncestorOf(target))

    def _activate_move(self, hold, rule):
        """Ask the system to hold this rule's movement; False when dropped."""
        if not rule.move or hold.moving:
            return bool(hold.moving)
        if not callable(self.move):
            return False
        try:
            token = self.move(rule, True)
        except Exception:
            token = False
        if not token:
            label = _rule_label(rule)
            note = f"{label}: movement skipped while busy"
            if note not in self._notes:
                self._notes.append(note)
                self._note(f"{label}：系统移动被跳过")
            return False
        hold.moving = True
        return True

    def _stop_move(self, hold):
        """Release this hold's system movement (idempotent)."""
        if not hold.moving:
            return
        hold.moving = False
        if callable(self.move):
            try:
                self.move(hold.rule, False)
            except Exception:
                pass

    def _all_holds(self):
        return (*self._holds.values(), *self._combo_holds.values())

    def _queue_script(self, hold, script, *, final=False):
        """Start a run now, or wait until the current in-flight run returns.

        Combo transitions cancel the previous animation and immediately hand
        movement to the next event; the server only accepts one action script
        at a time, so the new animation starts from ``completed``.
        """
        if not script:
            return False
        if self._inflight:
            hold.pending_script = script
            hold.pending_final = final
            return True
        return self._start(hold, script, final=final)

    def _flush_pending(self):
        if self._inflight:
            return
        for hold in self._all_holds():
            script = hold.pending_script
            if not script:
                continue
            final = hold.pending_final
            if not final and not hold.held:
                hold.pending_script = ""
                hold.pending_final = False
                continue
            hold.pending_script = ""
            hold.pending_final = False
            if self._start(hold, script, final=final) and self._inflight:
                return

    def _activate_hold(self, hold, rule):
        """Activate one hold (individual key or combo) and its system move."""
        if hold.held:
            return True
        hold.held = True
        hold.want_final = False
        if rule.script and not hold.running and not hold.pending_script:
            if not self._queue_script(hold, rule.script):
                hold.held = False
                return False
        if rule.move:
            self._activate_move(hold, rule)
        return True

    def _suspend_hold(self, hold):
        """Suppress an individual hold while a combo owns its key(s)."""
        hold.held = False
        hold.want_final = False
        hold.pending_script = ""
        hold.pending_final = False
        self._stop_move(hold)
        if hold.running and not hold.running_final:
            self._cancel_hold(hold)

    def _deactivate_combo(self, hold, *, run_final):
        hold.held = False
        self._stop_move(hold)
        if run_final and hold.rule.final:
            if hold.running:
                if hold.running_final:
                    hold.want_final = False
                else:
                    hold.want_final = True
                    self._cancel_hold(hold)
            else:
                hold.pending_script = ""
                hold.pending_final = False
                self._queue_script(hold, hold.rule.final, final=True)
        else:
            hold.want_final = False
            hold.pending_script = ""
            hold.pending_final = False
            if hold.running and not hold.running_final:
                self._cancel_hold(hold)

    def _match_combo(self):
        best = None
        for index, (keys, rule) in enumerate(self._combo_rules):
            if all(key in self._pressed_keys for key in keys):
                latest = max(self._pressed_keys.index(key) for key in keys)
                score = (len(keys), latest, -index)
                if best is None or score > best[0]:
                    best = (score, index, keys, rule)
        return best

    def _sync_combo_keys(self):
        if not self._combo_rules:
            return
        matched = self._match_combo()
        matched_id = matched[1] if matched else None
        matched_hold = self._combo_holds.get(matched_id) if matched is not None else None
        if matched_id != self._active_combo_id:
            previous = self._active_combo_hold
            if previous is not None:
                remaining = any(seq in self._keys for seq in self._pressed_keys)
                transition = matched_hold is not None or remaining
                self._deactivate_combo(previous, run_final=not transition)
            self._active_combo_id = matched_id
            self._active_combo_hold = matched_hold
            if matched_hold is not None:
                for seq, rule in self._keys.items():
                    if seq in self._combo_keys and seq in self._holds:
                        hold = self._holds[seq]
                        if hold.held:
                            self._suspend_hold(hold)
                if not self._activate_hold(matched_hold, matched_hold.rule):
                    self._active_combo_id = None
                    self._active_combo_hold = None
        suppress = (self._active_combo_hold is not None
                    and self._active_combo_hold.held)
        desired = (set() if suppress else
                   {seq for seq in self._pressed_keys
                    if seq in self._keys and self._keys[seq].mode == "keep"})
        for seq in self._combo_keys:
            rule = self._keys.get(seq)
            if rule is None or seq not in self._holds:
                continue
            hold = self._holds[seq]
            if seq in desired:
                if not hold.held:
                    self._activate_hold(hold, rule)
            elif hold.held:
                if seq in self._pressed_keys:
                    self._suspend_hold(hold)
                else:
                    self._release(seq)
        self._flush_pending()

    def _press(self, sequence, rule):
        """Start a press-mode rule, or arm the hold of a keep-mode rule."""
        if rule.mode != "keep":
            if self._press_runs:
                # A finite action is running. Once it is in its second half,
                # remember the newest next press and fire it on completion;
                # earlier presses are dropped instead of racing gui.run.
                run = next(reversed(self._press_runs.values()))
                elapsed_ms = max(0.0, monotonic() - run.started) * 1000.0
                expected = run.duration_ms or self._observed_durations.get(run.rule.script, 0.0)
                if expected <= 0.0 or elapsed_ms >= expected * 0.5:
                    self._buffered_press = rule
                return
            self._start_press(rule)
            return
        hold = self._holds[sequence]
        hold.held = True
        hold.want_final = False
        if not rule.script:
            # A movement-only rule has no animation run to wait for.
            self._activate_move(hold, rule)
            return
        if not hold.running:
            # A press while a run is in flight is not queued: the run's
            # completion is the only thing that starts the next one.
            if self._start(hold, rule.script) and rule.move:
                self._activate_move(hold, rule)
        elif rule.move and not hold.moving:
            # Pressed again while the final action still runs: the animation
            # resumes when it returns, but system movement starts now.
            self._activate_move(hold, rule)

    def _cancel_hold(self, hold):
        """Ask the caller to cancel a hold's in-flight non-final run."""
        if hold.cancelled:
            return
        hold.cancelled = True
        token = hold.token
        if callable(self.cancel) and token is not None and token is not True and token is not False:
            try:
                self.cancel(token)
            except Exception:
                pass

    def _release(self, sequence, *, auto_repeat=False):
        """End a hold on a real release, cancelling the run and running final."""
        hold = self._holds.get(sequence) or self._carried_hold(sequence)
        if hold is None or not (hold.held or hold.want_final):
            return False
        if auto_repeat:
            return True  # Qt can send a synthetic release before a repeated press.
        was_held, hold.held = hold.held, False
        self._stop_move(hold)
        if hold.pending_script and not hold.running:
            hold.pending_script = ""
            hold.pending_final = False
        if hold.running:
            if was_held and not hold.running_final:
                self._cancel_hold(hold)
                hold.want_final = bool(hold.rule.final)
            elif not hold.running_final:
                hold.want_final = bool(hold.rule.final)
            else:
                hold.want_final = False
        elif hold.rule.final:
            self._queue_script(hold, hold.rule.final, final=True)
        else:
            hold.want_final = False
        return True

    def _carried_hold(self, sequence):
        """Find the hold a release belongs to when a modifier was let go first.

        Releasing Ctrl before 1 arrives as a bare "1", which would otherwise
        leave the rule held forever. Only an unambiguous match counts.
        """
        pressed = sequence.split("+")[-1]
        matches = [hold for text, hold in self._holds.items()
                   if text.split("+")[-1] == pressed and (hold.held or hold.want_final)]
        return matches[0] if len(matches) == 1 else None

    def _rule_duration_ms(self, rule):
        """Planned duration of a rule's script from its numeric timer delays."""
        script = rule.script
        if not script:
            return 0.0
        if script in self._script_durations:
            return self._script_durations[script]
        duration = 0.0
        roots = []
        if self.scripts_dir:
            roots.append(Path(self.scripts_dir))
        if self.path:
            roots.append(Path(self.path).parent)
        for root in roots:
            try:
                path = resolve_binding_script(root, script)
                with open(path, "rb") as stream:
                    raw = stream.read(2 * 1024 * 1024 + 1)
                if len(raw) > 2 * 1024 * 1024:
                    continue
                duration = estimate_script_duration_ms(raw.decode("utf-8", errors="replace"))
            except Exception:
                continue
            if duration > 0.0:
                break
        self._script_durations[script] = duration
        return duration

    def _start_press(self, rule):
        """Dispatch one finite press action and arm the next-input buffer."""
        token = self._dispatch(rule, {})
        if token and token is not True:
            self._press_runs[token] = _PressRun(
                rule=rule, started=monotonic(), duration_ms=self._rule_duration_ms(rule))
        return token

    def _start(self, hold, script, *, final=False):
        """Run ``script`` for a hold and track its token; False when dropped."""
        if not script:
            return False
        rule = hold.rule
        target = rule if script == rule.script else replace(rule, script=script)
        token = self._dispatch(target, {})
        if not token:
            return False
        hold.running = True
        hold.running_final = final
        hold.token = token
        hold.cancelled = False
        self._inflight[token] = hold
        return True

    def completed(self, token, *, failed=False, cancelled=False):
        """The run identified by ``token`` finished; advance its hold machine.

        Called by the caller that owns the RPC once the script ended, with the
        token ``fire`` returned. Unknown tokens are ignored, so a run that
        outlives a reload cannot restart a rule that is no longer installed.
        A failed (non-cancelled) run stops the hold and its system movement
        instead of retrying forever. A press action flushes the buffered next
        input when it completes normally.
        """
        run = self._press_runs.pop(token, None)
        if run is not None:
            if not failed and not cancelled:
                elapsed_ms = max(0.0, monotonic() - run.started) * 1000.0
                if elapsed_ms > 0.0:
                    self._observed_durations[run.rule.script] = elapsed_ms
            pending, self._buffered_press = self._buffered_press, None
            if pending is not None and not failed and not cancelled:
                self._start_press(pending)
            return
        hold = self._inflight.pop(token, None)
        if hold is None:
            return
        hold.running = False
        hold.running_final = False
        hold.token = None
        cancelled, hold.cancelled = hold.cancelled, False
        if failed and not cancelled:
            hold.held = False
            hold.want_final = False
            hold.pending_script = ""
            hold.pending_final = False
            self._stop_move(hold)
            if self._active_combo_hold is hold:
                self._active_combo_id = None
                self._active_combo_hold = None
            self._flush_pending()
            return
        if hold.held:
            hold.want_final = False
            if hold.rule.script:
                self._queue_script(hold, hold.rule.script)
        elif hold.want_final:
            hold.want_final = False
            self._queue_script(hold, hold.rule.final, final=True)
        self._flush_pending()

    def _release_all(self):
        """Drop every hold on focus loss, cancelling continuous runs."""
        self._mouse_down.clear()
        self._pressed_keys.clear()
        self._active_combo_id = None
        self._active_combo_hold = None
        self._buffered_press = None
        for hold in self._all_holds():
            if hold.held or hold.want_final or hold.moving or hold.pending_script:
                hold.held = False
                hold.want_final = False
                hold.pending_script = ""
                hold.pending_final = False
                self._stop_move(hold)
                if hold.running and not hold.running_final:
                    self._cancel_hold(hold)
                self._note(f"{_rule_label(hold.rule)}：窗口失去焦点，按住状态已清除")

    def _clear(self):
        # Keep-mode runs may be continuous loops; do not orphan them when the
        # rules or target instance are replaced.
        seen = set()
        for hold in (*self._all_holds(), *self._inflight.values()):
            if id(hold) not in seen:
                seen.add(id(hold))
                hold.pending_script = ""
                hold.pending_final = False
                self._stop_move(hold)
        for token, hold in list(self._inflight.items()):
            if not hold.running_final:
                try:
                    self._cancel_hold(hold)
                except Exception:
                    pass
        self._inflight.clear()
        app = QApplication.instance()
        if app is not None and self._filter_installed:
            app.removeEventFilter(self)
        self._filter_installed = False
        self._keys = {}
        self._buttons = {}
        self._mouse_down.clear()
        self._holds = {}
        self._combo_rules = ()
        self._combo_holds = {}
        self._combo_keys = set()
        self._pressed_keys = []
        self._active_combo_id = None
        self._active_combo_hold = None
        self._inflight = {}
        self._press_runs = {}
        self._buffered_press = None
        self._observed_durations = {}
        self._script_durations = {}
        self.rules = ()
        self.path = None
        self._skipped = []
        self._notes = []
        self._camera = None
        self._camera_baseline = None
        self._last_fired = None
        self._timer.stop()

    def configure(self, path, scripts_dir):
        """Load legacy bindings for the primary robot."""
        if not path or not scripts_dir:
            self.configure_rules(())
            return
        try:
            rules = load_bindings(path, scripts_dir=scripts_dir)
        except Exception as exc:  # remote content: a bad file disables bindings only
            self.configure_rules((), path=path, skipped=(str(exc),))
            return
        self.configure_rules(rules, path=path, scripts_dir=scripts_dir)

    def configure_rules(self, rules, *, path=None, skipped=(), scripts_dir=None):
        """Replace all rules and reset camera and held keys for the new target."""
        self._clear()
        self.path = str(path) if path else None
        self.scripts_dir = str(scripts_dir) if scripts_dir else None
        reserved = self._reserved_sequences()
        self._skipped = list(skipped)
        installed, keys, buttons, holds, camera = [], {}, {}, {}, None
        combo_rules, combo_holds, seen_combos = [], {}, set()
        for rule in rules:
            if rule.event == "key":
                sequence = QKeySequence(rule.key).toString(QKeySequence.SequenceFormat.PortableText)
                if not sequence or sequence in reserved or sequence in keys:
                    self._skipped.append(f"key {rule.key}: already used or invalid")
                    continue
                keys[sequence] = rule
                if rule.mode == "keep":
                    holds[sequence] = _Hold(rule=rule)
            elif rule.event == "mouse":
                if rule.button not in _MOUSE_LABELS or rule.button in buttons:
                    self._skipped.append(f"mouse {rule.button}: already used or invalid")
                    continue
                sequence = f"mouse:{rule.button}"
                buttons[rule.button] = rule
                if rule.mode == "keep":
                    holds[sequence] = _Hold(rule=rule)
            elif rule.event == "combo":
                normalized = []
                valid = 2 <= len(rule.keys) <= 5
                for raw in rule.keys:
                    sequence = (QKeySequence(raw).toString(QKeySequence.SequenceFormat.PortableText)
                                if isinstance(raw, str) else "")
                    if not sequence or "+" in sequence or sequence in reserved or sequence in normalized:
                        valid = False
                        break
                    normalized.append(sequence)
                combo_set = tuple(sorted(normalized))
                if not valid or combo_set in seen_combos:
                    self._skipped.append(f"combo {'+'.join(rule.keys)}: already used or invalid")
                    continue
                seen_combos.add(combo_set)
                combo_id = len(combo_rules)
                combo_rules.append((tuple(normalized), rule))
                combo_holds[combo_id] = _Hold(rule=rule)
            elif camera is None:
                camera = rule
            else:
                self._skipped.append("camera_orbit: only one camera binding is supported")
                continue
            installed.append(rule)
        self.rules = tuple(installed)
        self._keys = keys
        self._buttons = buttons
        self._holds = holds
        self._combo_rules = tuple(combo_rules)
        self._combo_holds = combo_holds
        self._combo_keys = {key for keyset, _rule in combo_rules for key in keyset}
        self._camera = camera
        for reason in self._skipped:
            self._note(f"已跳过绑定：{reason}")
        if keys or buttons or combo_rules or camera is not None:
            mouse = f"鼠标 {len(buttons)} 条、" if buttons else ""
            combos = f"组合 {len(combo_rules)} 条、" if combo_rules else ""
            self._note(f"事件绑定已加载：按键 {len(keys)} 条、{mouse}{combos}相机 {1 if camera else 0} 条")
        if keys or buttons or combo_rules:
            app = QApplication.instance()
            if app is not None:
                app.installEventFilter(self)
                self._filter_installed = True
        if camera is not None:
            self._camera_baseline = self.scene.camera_direction() if self.scene else None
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
        baseline = self._camera_baseline
        if baseline is None:
            self._camera_baseline = current
            return
        changed = max(abs(current[0] - baseline[0]), abs(current[1] - baseline[1]))
        if changed == 0.0 or changed < rule.deadzone_deg:
            return
        now = monotonic()
        if self._last_fired is not None and (now - self._last_fired) * 1000 < rule.throttle_ms:
            return
        if rule.follow:
            applied = self._dispatch_follow(rule, current)
        else:
            vars = {rule.yaw_var: f"{current[0]:.3f}", rule.pitch_var: f"{current[1]:.3f}"}
            applied = self._dispatch(rule, vars)
        if applied:
            # Preserve accumulated movement across throttled or busy polls.
            self._camera_baseline = current
            self._last_fired = now

    def _dispatch_follow(self, rule, current):
        """Apply a native camera-follow rule to the selected simulator body."""
        if not callable(self.follow):
            return False
        try:
            token = self.follow(rule, current[0], current[1])
        except Exception:
            token = False
        if not token:
            note = "camera follow: skipped while busy"
            if note not in self._notes:
                self._notes.append(note)
                self._note(f"视角跟随：机器人忙或结构未激活，本次触发已跳过")
            return False
        return True

    def _dispatch(self, rule, event_vars):
        """Fire one rule; returns the run token, or False when it was dropped.

        The token is what the caller hands back to :meth:`completed`. A caller
        that returns a plain ``True`` still works: the run is simply never
        tracked, which is what press-mode and camera rules need.
        """
        vars = {**rule.vars, **event_vars}
        token = self.fire(rule, vars)
        if not token:
            label = _rule_label(rule)
            note = f"{label}: skipped while busy"
            if note not in self._notes:
                self._notes.append(note)
                self._note(f"{label}：机器人忙或结构未激活，本次触发已跳过")
            return False
        return token

    def shutdown(self):
        self._clear()
        self.scripts_dir = None
        self.rules = ()
        self.changed.emit()


class BindingPanel(QGroupBox):
    """Read-only report of the rules the controller installed.

    The controller still owns validation and dispatch; this widget only shows
    what actually took effect, so an operator can see which key or mouse
    button runs which script, which variables the rule injects, and why a
    rule was dropped — none of which the "按键 N 条" log line reveals.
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
        keys = buttons = cameras = holds = 0
        for rule in rules:
            if rule.event == "camera_orbit":
                cameras += 1
                item = QListWidgetItem(f"{_CAMERA_LABEL} → {_target_text(rule)}")
                item.setData(ROLE_KIND, "camera")
            elif rule.event == "combo":
                keys += 1
                holds += 1
                item = QListWidgetItem(f"{' + '.join(rule.keys)} → {_target_text(rule)}")
                item.setData(ROLE_KIND, "combo")
            elif rule.event == "mouse":
                buttons += 1
                if rule.mode == "keep":
                    holds += 1
                label = _MOUSE_LABELS.get(rule.button, rule.button)
                item = QListWidgetItem(f"{label} → {_target_text(rule)}")
                item.setData(ROLE_KIND, "mouse")
            else:
                keys += 1
                if rule.mode == "keep":
                    holds += 1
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
        self.note.setText(self._summary(keys, buttons, cameras, len(skipped), holds))
        self.copy_button.setEnabled(self.bindings_path is not None)
        self.copy_button.setToolTip(self.bindings_path or "当前实例没有事件绑定配置")

    def _summary(self, keys, buttons, cameras, dropped, holds=0):
        if not keys and not buttons and not cameras and not dropped:
            if self.bindings_path is None:
                return "没有事件绑定：可在模型 TOML 中声明 [[events]]"
            return "没有事件绑定"
        parts = []
        if keys:
            parts.append(f"按键 {keys} 条")
        if buttons:
            parts.append(f"鼠标 {buttons} 条")
        if cameras:
            parts.append(f"视角 {cameras} 条")
        if holds:
            parts.append(f"其中按住 {holds} 条")
        if dropped:
            parts.append(f"已跳过 {dropped} 条")
        return "、".join(parts)

    def _copy_path(self):
        if self.bindings_path:
            QApplication.clipboard().setText(self.bindings_path)
