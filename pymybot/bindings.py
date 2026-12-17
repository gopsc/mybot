"""Declarative event bindings: keyboard, mouse buttons or camera orbit to MT scripts.

The config is remote content (dnfs), so it is data only: no code, no paths
outside the robot's scripts directory, no URL/exec fields. The GUI turns a
parsed rule into a QShortcut or a throttled camera poll, and passes the rule's
variables plus the live camera direction to ``gui.run`` as one-shot vars.

A key or mouse-button rule runs in one of two modes. ``press`` (the default)
is one run per press: the action runs to completion on its own. ``keep``
repeats the action for as long as the key/button is held, but only after the
previous run finished; when the key/button is released the in-flight
repetition is cancelled immediately and the optional ``final`` action runs
once the cancelled run returns. The rule is still data — the state machine
lives in the GUI dispatcher.

A ``keep`` rule may also carry a ``move`` table (``forward`` / ``right`` in
m/s, ``yaw_rate`` in deg/s). The simulator world applies that velocity hold
while the key/button is held and clears it on release, focus loss or reload;
the optional script then only plays the visual action (for example a gait
loop) and never has to write motion registers itself.

A ``combo`` rule names two or more plain keys that must be held together. The
most recently completed (then most specific) active combo wins over the
individual key rules for its member keys, so a diagonal walk can own both its
movement vector and its dedicated animation script; releasing one key hands
control back to the remaining key rule.

A ``camera_orbit`` rule either runs a script with the live camera yaw/pitch
injected, or sets ``follow = true`` to align the simulated body with the
camera view directly (without a script), keeping the camera behind it. The
follow action is applied by the simulator world, so it keeps working while
another action script is running.
"""
from __future__ import annotations

import math
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .errors import ScriptError
from .security import SecurityError, read_file

SPEC_VERSION = 1
MAX_BINDINGS = 32
MAX_VARS = 16
MAX_SCRIPT = 240
MAX_KEY = 64
MAX_NAME = 64

#: Key/mouse modes: one run per press, or repeat while held with an optional final run.
KEY_MODES = ("press", "keep")
#: Supported mouse buttons for ``event = "mouse"`` rules.
MOUSE_BUTTONS = ("left", "middle", "right")
#: Logical the simulator world accepts from a ``move`` table (abs axes bounds).
MOVE_AXES = {"forward": 100.0, "right": 100.0, "yaw_rate": 3600.0}
#: A combo holds 2..5 distinct unmodified keys together.
COMBO_MIN_KEYS = 2
COMBO_MAX_KEYS = 5

_KEY_PART = re.compile(r"(?:Ctrl|Control|Shift|Alt|Meta|[A-Za-z0-9]|F(?:[1-9]|1[0-9]|2[0-9]|3[0-5])|"
                       r"Return|Enter|Space|Tab|Esc|Escape|Backspace|Delete|Del|Insert|Home|End|"
                       r"PageUp|PageDown|Left|Right|Up|Down)$")


class BindingError(ValueError):
    """A binding config is malformed, inconsistent or tries to escape its root."""


@dataclass(frozen=True)
class BindingRule:
    event: str
    script: str = ""
    key: str = ""
    vars: dict[str, str] = field(default_factory=dict)
    throttle_ms: int = 100
    deadzone_deg: float = 1.0
    yaw_var: str = "CAM_YAW"
    pitch_var: str = "CAM_PITCH"
    mode: str = "press"
    final: str = ""
    follow: bool = False
    button: str = ""
    move: dict[str, float] = field(default_factory=dict)
    keys: tuple[str, ...] = ()

    def as_dict(self):
        return {"event": self.event, "script": self.script, "key": self.key,
                "button": self.button, "keys": list(self.keys), "vars": dict(self.vars),
                "throttle_ms": self.throttle_ms, "deadzone_deg": self.deadzone_deg,
                "yaw_var": self.yaw_var, "pitch_var": self.pitch_var,
                "mode": self.mode, "final": self.final, "follow": self.follow,
                "move": dict(self.move)}


def _table(value, where):
    if not isinstance(value, dict):
        raise BindingError(f"{where} must be a table")
    return value


def _reject_unknown(table, allowed, where):
    unknown = sorted(set(table) - set(allowed))
    if unknown:
        raise BindingError(f"{where} has unknown keys: {', '.join(unknown)}")


def _text(value, where, cap, *, allow_empty=False):
    if not isinstance(value, str) or "\x00" in value or len(value) > cap:
        raise BindingError(f"{where} must be text of at most {cap} characters")
    if not value and not allow_empty:
        raise BindingError(f"{where} must not be empty")
    return value


def _identifier(value, where):
    name = _text(value, where, MAX_NAME)
    if not name.isidentifier():
        raise BindingError(f"{where} must be a Python-style identifier")
    return name


def _script(value, where, scripts_dir=None):
    name = _text(value, where, MAX_SCRIPT)
    path = Path(name)
    if (path.anchor or "\\" in name or ":" in name or not name.lower().endswith(".mt")
            or any(part in {"", ".", ".."} for part in name.split("/"))):
        raise BindingError(f"{where} must be a relative .mt file inside the scripts directory")
    candidate = path if path.suffix == ".mt" else path.with_suffix(".mt")
    if scripts_dir is not None:
        _resolve_script(scripts_dir, candidate, where)
    return candidate.as_posix()


def _resolve_script(root, relative, where):
    try:
        root = Path(root).resolve()
        target = (root / relative).resolve()
        if target.is_relative_to(root) and target.is_file():
            return target
    except (OSError, RuntimeError, ValueError):
        pass
    raise BindingError(f"{where} points to a missing script: {relative}")


def resolve_binding_script(root, value):
    """Resolve a declared action in the operator's script root, not the CWD."""
    return _resolve_script(root, _script(value, "binding.script"), "binding.script")


def estimate_script_duration_ms(text):
    """Best-effort planned duration of a plain sequential MT action.

    Sums numeric ``<timer>.delay`` cells (with ``-`` inheritance) of an
    ``@Action`` that has no control-flow children. Loops, branches and
    expression delays return 0.0 so the GUI can fall back to timing a
    completed run instead of guessing a buffer window.
    """
    from .matrix import parse_matrices
    try:
        matrices = parse_matrices(text)
    except Exception:
        return 0.0
    action = next((matrix for matrix in matrices if matrix.name == "Action"), None)
    if action is None or not action.rows or action.children:
        return 0.0
    columns = [index for index, name in enumerate(action.header)
               if isinstance(name, str) and name.endswith(".delay")]
    if not columns:
        return 0.0
    total = 0.0
    for row in range(1, len(action.rows)):
        for column in columns:
            try:
                value = float(action.inherited(row, column))
            except (ScriptError, TypeError, ValueError):
                return 0.0
            if not math.isfinite(value) or value < 0:
                return 0.0
            total += value
    return total


def _button(value, where):
    if not isinstance(value, str) or value not in MOUSE_BUTTONS:
        raise BindingError(f"{where} must be one of: {', '.join(MOUSE_BUTTONS)}")
    return value


def _key(value, where):
    text = _text(value, where, MAX_KEY)
    parts = [item for item in re.split(r"[+\s]+", text.strip()) if item]
    if not parts or len(parts) > 5:
        raise BindingError(f"{where} is not a valid key sequence")
    for part in parts:
        if not _KEY_PART.fullmatch(part):
            raise BindingError(f"{where} has unsupported key: {part!r}")
    return "+".join(parts)


def _vars(value, where, *, cap=MAX_VARS):
    table = _table(value, where)
    if len(table) > cap:
        raise BindingError(f"{where} allows at most {cap} entries")
    checked = {}
    for name, text in table.items():
        checked[_identifier(name, f"{where} name")] = _text(text, f"{where}.{name}", 4096,
                                                            allow_empty=True)
    return checked


def _move(value, where):
    table = _table(value, where)
    _reject_unknown(table, MOVE_AXES, where)
    if not 1 <= len(table) <= len(MOVE_AXES):
        raise BindingError(f"{where} requires 1..{len(MOVE_AXES)} entries")
    checked = {}
    for name, number in table.items():
        if isinstance(number, bool) or not isinstance(number, (int, float)):
            raise BindingError(f"{where}.{name} must be a finite number")
        number = float(number)
        if not math.isfinite(number) or abs(number) > MOVE_AXES[name]:
            raise BindingError(f"{where}.{name} must be finite and within ±{MOVE_AXES[name]:g}")
        checked[name] = number
    if not any(checked.values()):
        raise BindingError(f"{where} requires at least one nonzero axis")
    return checked


def _combo_keys(value, where):
    if not isinstance(value, list) or not COMBO_MIN_KEYS <= len(value) <= COMBO_MAX_KEYS:
        raise BindingError(f"{where} must be a list of {COMBO_MIN_KEYS}..{COMBO_MAX_KEYS} keys")
    keys = []
    for index, raw in enumerate(value, 1):
        key = _key(raw, f"{where}[{index}]")
        if "+" in key:
            raise BindingError(f"{where}[{index}] must be a single unmodified key: {key!r}")
        if key in keys:
            raise BindingError(f"{where} repeats key {key!r}")
        keys.append(key)
    return tuple(keys)


def parse_bindings(text, *, scripts_dir=None):
    """Parse and validate a bindings.toml document.

    ``scripts_dir``, when given, makes the loader also check that every named
    script exists inside that directory.
    """
    if isinstance(text, bytes):
        if text.startswith(b"\xef\xbb\xbf"):
            text = text[3:]
        try:
            text = text.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise BindingError(f"bindings must be UTF-8: {exc}") from None
    if not isinstance(text, str):
        raise BindingError("bindings must be UTF-8 text")
    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise BindingError(f"bindings is not valid TOML: {exc}") from None
    document = _table(document, "bindings")
    _reject_unknown(document, ("spec_version", "name", "binding"), "bindings")
    version = document.get("spec_version")
    if version != SPEC_VERSION or isinstance(version, bool):
        raise BindingError(f"bindings spec_version must be {SPEC_VERSION}")
    if "name" in document:
        _text(document["name"], "bindings.name", 128)
    return parse_binding_rules(document.get("binding", []), scripts_dir=scripts_dir)


def parse_binding_rules(raw, *, scripts_dir=None, label="bindings.binding"):
    """Validate event tables shared by robot bindings and simulation models."""
    if not isinstance(raw, list) or not raw or len(raw) > MAX_BINDINGS:
        raise BindingError(f"{label} requires 1..{MAX_BINDINGS} entries")

    rules = []
    seen_keys = set()
    seen_buttons = set()
    seen_combos = set()
    seen_camera = 0
    for index, item in enumerate(raw, 1):
        where = f"{label}[{index}]"
        item = _table(item, where)
        _reject_unknown(item, ("event", "key", "keys", "button", "script", "vars", "throttle_ms",
                               "deadzone_deg", "yaw_var", "pitch_var", "mode",
                               "final", "follow", "move"), where)
        event = item.get("event")
        if event not in ("key", "mouse", "combo", "camera_orbit"):
            raise BindingError(f"{where}.event must be 'key', 'mouse', 'combo' or 'camera_orbit'")
        if event == "combo":
            if ("button" in item or "key" in item or "throttle_ms" in item
                    or "deadzone_deg" in item or "yaw_var" in item or "pitch_var" in item
                    or "follow" in item):
                raise BindingError(f"{where}: combo bindings take keys only, not key/button/camera fields")
            keys = _combo_keys(item.get("keys"), f"{where}.keys")
            normalized = tuple(sorted(keys))
            if normalized in seen_combos:
                raise BindingError(f"{where}.keys duplicates another combo binding")
            seen_combos.add(normalized)
            mode = item.get("mode", "press")
            if mode != "keep":
                raise BindingError(f"{where}: combo requires mode = 'keep'")
            move = _move(item["move"], f"{where}.move") if "move" in item else {}
            if "script" in item:
                script = _script(item["script"], f"{where}.script", scripts_dir)
            elif move:
                script = ""
            else:
                raise BindingError(f"{where} requires 'script' or 'move'")
            static = _vars(item.get("vars", {}), f"{where}.vars")
            final = _script(item["final"], f"{where}.final", scripts_dir) if "final" in item else ""
            rules.append(BindingRule(event=event, script=script, keys=keys,
                                     vars=static, mode=mode, final=final, move=move))
            continue
        if event in ("key", "mouse"):
            if ("throttle_ms" in item or "deadzone_deg" in item or "yaw_var" in item
                    or "pitch_var" in item or "follow" in item):
                raise BindingError(f"{where}: camera fields are not allowed on {event} bindings")
            key = button = ""
            if event == "key":
                if "button" in item:
                    raise BindingError(f"{where}: button is not allowed on key bindings")
                if "keys" in item:
                    raise BindingError(f"{where}: keys is only allowed on combo bindings")
                key = _key(item.get("key"), f"{where}.key")
                if key in seen_keys:
                    raise BindingError(f"{where}.key duplicates another key binding: {key}")
                seen_keys.add(key)
            else:
                if "key" in item:
                    raise BindingError(f"{where}: key is not allowed on mouse bindings")
                if "keys" in item:
                    raise BindingError(f"{where}: keys is only allowed on combo bindings")
                button = _button(item.get("button"), f"{where}.button")
                if button in seen_buttons:
                    raise BindingError(f"{where}.button duplicates another mouse binding: {button}")
                seen_buttons.add(button)
            move = _move(item["move"], f"{where}.move") if "move" in item else {}
            mode = item.get("mode", "press")
            if mode not in KEY_MODES:
                raise BindingError(f"{where}.mode must be one of: {', '.join(KEY_MODES)}")
            if move and mode != "keep":
                raise BindingError(f"{where}: move requires mode = 'keep'")
            if "script" in item:
                script = _script(item["script"], f"{where}.script", scripts_dir)
            elif move:
                script = ""
            else:
                raise BindingError(f"{where} requires 'script' or 'move'")
            static = _vars(item.get("vars", {}), f"{where}.vars")
            final = ""
            if "final" in item:
                if mode != "keep":
                    raise BindingError(f"{where}.final requires mode = 'keep'")
                final = _script(item["final"], f"{where}.final", scripts_dir)
            rules.append(BindingRule(event=event, script=script, key=key, button=button,
                                     vars=static, mode=mode, final=final, move=move))
            continue
        if "key" in item:
            raise BindingError(f"{where}: key is not allowed on camera_orbit bindings")
        if "keys" in item:
            raise BindingError(f"{where}: keys is not allowed on camera_orbit bindings")
        if "button" in item:
            raise BindingError(f"{where}: button is not allowed on camera_orbit bindings")
        if "mode" in item or "final" in item:
            raise BindingError(f"{where}: mode and final are not allowed on camera_orbit bindings")
        if "move" in item:
            raise BindingError(f"{where}: move is not allowed on camera_orbit bindings")
        follow = item.get("follow", False)
        if not isinstance(follow, bool):
            raise BindingError(f"{where}.follow must be true or false")
        if follow:
            if "script" in item:
                raise BindingError(f"{where}: script is not allowed when follow = true")
            if "vars" in item or "yaw_var" in item or "pitch_var" in item:
                raise BindingError(f"{where}: script fields are not allowed when follow = true")
            script, static = "", {}
        else:
            script = _script(item.get("script"), f"{where}.script", scripts_dir)
            static = _vars(item.get("vars", {}), f"{where}.vars")
        seen_camera += 1
        if seen_camera > 1:
            raise BindingError("bindings allows at most one camera_orbit binding")
        throttle = item.get("throttle_ms", 100)
        if isinstance(throttle, bool) or not isinstance(throttle, int) or not 20 <= throttle <= 2000:
            raise BindingError(f"{where}.throttle_ms must be an integer in 20..2000")
        deadzone = item.get("deadzone_deg", 1.0)
        if (isinstance(deadzone, bool) or not isinstance(deadzone, (int, float))
                or not 0 <= deadzone <= 90):
            raise BindingError(f"{where}.deadzone_deg must be a number in 0..90")
        if follow:
            yaw, pitch = "CAM_YAW", "CAM_PITCH"
        else:
            yaw = _identifier(item.get("yaw_var", "CAM_YAW"), f"{where}.yaw_var")
            pitch = _identifier(item.get("pitch_var", "CAM_PITCH"), f"{where}.pitch_var")
            if yaw == pitch or yaw in static or pitch in static:
                raise BindingError(f"{where}: camera variable names must differ and not be literal vars")
        rules.append(BindingRule(event=event, script=script, vars=static,
                                 throttle_ms=throttle, deadzone_deg=float(deadzone),
                                 yaw_var=yaw, pitch_var=pitch, follow=follow))
    return tuple(rules)


def load_bindings(path, *, scripts_dir=None):
    """Read a bounded local bindings.toml from the dnfs cache."""
    try:
        text = read_file(path, cap=64 * 1024)
    except (OSError, SecurityError, ValueError) as exc:
        raise BindingError(f"cannot read bindings: {exc}") from None
    return parse_bindings(text, scripts_dir=scripts_dir)
