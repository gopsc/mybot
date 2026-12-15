"""One operator-owned configuration file shared by every entry point.

``$MYBOT_HOME/config.toml`` (override with ``MYBOT_CONFIG``) holds the settings
that the GUI, CLI, ``serve`` and ``mcp`` would otherwise keep separately: model
and endpoint, the *name* of the API-key variable, workspace paths, per-robot
presets and per-machine device bindings.

Without ``MYBOT_HOME``, a ``.mybot`` directory beside the executable/script is
preferred over ``~/.mybot``, so a portable bundle keeps its configuration and
runtime state next to the program.

Resolution order is always: CLI flag > environment variable > this file >
built-in default. ``MYBOT_HOME`` and ``MYBOT_CONFIG`` themselves cannot live in
the file because they locate it; every other ``MYBOT_*`` variable keeps working
as an override.

Secrets: the file normally stores ``api_key_env``, the name of an environment
variable. A literal ``api_key`` is an explicit opt-in for single-user machines;
``config show`` redacts it and ``config export`` strips it, and a world-readable
file holding one produces a warning. Approval decisions and action-variable
values are never stored here, matching the GUI's existing rule.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import re
import sys
import tomllib

from .paths import mybot_home
from .robot import MAX_BINDING_BYTES
from .security import SecurityError, checked_text

CONFIG_NAME = "config.toml"
MAX_CONFIG_BYTES = 256 * 1024
DEVICE_ENV_PREFIX = "MYBOT_DEVICE_"

__all__ = [
    "ConfigError", "Settings", "agent_fallbacks", "canonical", "default_path", "flatten",
    "home", "load", "parse_value", "redacted", "restrict", "set_values", "template",
    "update", "validate_key",
]

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*\Z")
_ROBOT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*\Z")
_HEADER = re.compile(r"^\s*\[([^\[\]]+)\]\s*(?:#.*)?$")
_KEY = re.compile(r"^\s*([A-Za-z0-9_-]+)\s*=")
_WINDOWS_PATH = re.compile(r"^[A-Za-z]:[\\/]")

# type tags: "str" | "bool" | "int" | "number" | "list" | "table"
_SCHEMA = {
    "agent": {
        "model": "str", "base_url": "str", "api_key_env": "str", "api_key": "str",
        "timeout": "number", "max_requests": "int", "max_tool_calls": "int",
        "history_turns": "int", "max_history_bytes": "int",
        "max_context_tokens": "int", "context_reserve_tokens": "int",
        "summarize_context": "bool", "summary_target_tokens": "int",
        "summary_keep_recent_turns": "int", "prompt_file": "str",
        "context_bytes": "int", "intent": "str", "sandbox": "str",
        "web": "bool", "search_endpoint": "str", "auto_stats": "bool",
        "enable_dnfs": "bool", "dnfs_prompts": "str", "debug_tool_errors": "bool",
        "session_log": "bool", "enable_file_tools": "bool", "enable_shell": "bool",
        "workspace_dir": "str",
    },
    "paths": {
        "workspace": "str", "python": "str", "scripts_dir": "str", "skills_dir": "str",
        "camera_src_dir": "str", "mcp_config": "str", "module_path": "list",
    },
    "defaults": {
        "robot": "str", "input": "str", "source": "str", "role": "str",
        "dnfs_config": "str", "dnfs_robot": "str", "timeout": "number",
        "read_var": "list", "camera_var": "list", "vars": "table",
    },
}
_ROBOT_SCHEMA = {
    **_SCHEMA["defaults"],
    "module_path": "list", "scripts_dir": "str", "skills_dir": "str",
    "camera_src_dir": "str", "mcp_config": "str", "devices": "table",
}
_SECRETS = {("agent", "api_key")}


class ConfigError(ValueError):
    """The configuration file is unreadable or invalid."""


def home() -> Path:
    """Runtime root shared with prompts, roles, sessions and the dnfs cache.

    ``$MYBOT_HOME`` wins; otherwise a ``.mybot`` directory beside the executable
    or script makes the installation portable; otherwise ``~/.mybot``.
    """
    return mybot_home()


def default_path() -> Path:
    override = os.environ.get("MYBOT_CONFIG", "").strip()
    return Path(override).expanduser() if override else home() / CONFIG_NAME


def _is_pathish(value: str) -> bool:
    return (value.startswith(("~", "/", "./", "../", ".\\", "..\\", "\\\\"))
            or bool(_WINDOWS_PATH.match(value)) or "/" in value or "\\" in value)


def _matches(kind: str, value) -> bool:
    if kind == "str":
        return isinstance(value, str)
    if kind == "bool":
        return type(value) is bool
    if kind == "int":
        return type(value) is int
    if kind == "number":
        return type(value) in (int, float)
    if kind == "list":
        return isinstance(value, list) and all(isinstance(item, str) for item in value)
    if kind == "table":
        return isinstance(value, dict) and all(
            isinstance(key, str) and isinstance(item, str) for key, item in value.items())
    return False


class Settings:
    """Parsed file plus the warnings load() collected for it."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.data: dict = {}
        self.warnings: list[str] = []

    @property
    def exists(self) -> bool:
        return self.path.is_file()

    def get(self, dotted: str, default=None):
        node = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def section(self, name: str) -> dict:
        value = self.data.get(name)
        return dict(value) if isinstance(value, dict) else {}

    def preset(self, name) -> dict:
        """``[defaults]`` overlaid by ``[robots.<name>]``; unknown names are fine."""
        merged = self.section("defaults")
        table = self.data.get("robots")
        if name and isinstance(table, dict) and isinstance(table.get(name), dict):
            merged.update(table[name])
        return merged

    def base_dir(self) -> Path:
        """Relative paths resolve under ``paths.workspace`` when set."""
        workspace = self.get("paths.workspace")
        if isinstance(workspace, str) and workspace.strip():
            base = Path(workspace).expanduser()
            return base if base.is_absolute() else self.path.parent / base
        return self.path.parent

    def resolve(self, value: str) -> str:
        """Expand ``~`` and anchor a relative path at the workspace or config dir."""
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = self.base_dir() / path
        return str(path)

    def resolve_or_keep(self, value: str) -> str:
        """Resolve only when the value looks like a path (dnfs names stay names)."""
        return self.resolve(value) if _is_pathish(value) else value

    def devices(self, preset=None) -> dict:
        """Device bindings with ``MYBOT_DEVICE_<NAME>`` taking precedence."""
        merged = dict(self.section("devices"))
        extra = (preset or {}).get("devices")
        if isinstance(extra, dict):
            merged.update(extra)
        for name in list(merged):
            override = os.environ.get(DEVICE_ENV_PREFIX + name.upper().replace("-", "_"))
            if override is not None:
                merged[name] = override
        return merged

    def bindings(self, preset=None) -> dict:
        """Session alias bindings: devices, then per-robot ``vars`` on top."""
        merged = self.devices(preset)
        extra = (preset or {}).get("vars")
        if isinstance(extra, dict):
            merged.update(extra)
        checked = {}
        for name, value in merged.items():
            if not _IDENT.fullmatch(name):
                raise ConfigError(f"Binding name is not a safe identifier: {name!r}")
            try:
                checked[name] = checked_text(value, MAX_BINDING_BYTES)
            except SecurityError as exc:
                raise ConfigError(f"Binding {name!r}: {exc}") from None
        return checked

    def has_secret(self) -> bool:
        return any(self.get(".".join(parts)) is not None for parts in _SECRETS)


def _validate(data: dict, warnings: list[str], path: Path) -> None:
    unknown = sorted(set(data) - {"agent", "paths", "defaults", "devices", "robots"})
    for name in unknown:
        warnings.append(f"{path}: ignoring unknown section [{name}]")
    for section in ("agent", "paths", "defaults"):
        table = data.get(section)
        if table is None:
            continue
        if not isinstance(table, dict):
            raise ConfigError(f"{path}: [{section}] must be a table")
        for key, value in table.items():
            kind = _SCHEMA[section].get(key)
            if kind is None:
                warnings.append(f"{path}: ignoring unknown key {section}.{key}")
                continue
            if not _matches(kind, value):
                raise ConfigError(f"{path}: {section}.{key} must be {_describe(kind)}")
    devices = data.get("devices")
    if devices is not None:
        if not isinstance(devices, dict):
            raise ConfigError(f"{path}: [devices] must be a table")
        for name, value in devices.items():
            if not _IDENT.fullmatch(name):
                raise ConfigError(f"{path}: devices.{name} is not a safe identifier")
            if not isinstance(value, str):
                raise ConfigError(f"{path}: devices.{name} must be text")
    robots = data.get("robots")
    if robots is not None:
        if not isinstance(robots, dict):
            raise ConfigError(f"{path}: [robots] must be a table of robot presets")
        for name, table in robots.items():
            if not _ROBOT_NAME.fullmatch(name):
                raise ConfigError(
                    f"{path}: robot preset name {name!r} must use letters, digits, '_' or '-'")
            if not isinstance(table, dict):
                raise ConfigError(f"{path}: [robots.{name}] must be a table")
            for key, value in table.items():
                kind = _ROBOT_SCHEMA.get(key)
                if kind is None:
                    warnings.append(f"{path}: ignoring unknown key robots.{name}.{key}")
                    continue
                if not _matches(kind, value):
                    raise ConfigError(f"{path}: robots.{name}.{key} must be {_describe(kind)}")


def _describe(kind: str) -> str:
    return {"str": "text", "bool": "true or false", "int": "an integer",
            "number": "a number", "list": "a list of strings",
            "table": "a table of text values"}.get(kind, kind)


def load(path=None) -> Settings:
    """Read the file; a missing file is an empty configuration, not an error."""
    settings = Settings(Path(path).expanduser() if path is not None else default_path())
    if not settings.path.exists():
        return settings
    if not settings.path.is_file():
        raise ConfigError(f"{settings.path} is not a regular file")
    try:
        raw = settings.path.read_bytes()
    except OSError as exc:
        raise ConfigError(f"cannot read {settings.path}: {exc}") from None
    if len(raw) > MAX_CONFIG_BYTES:
        raise ConfigError(f"{settings.path} exceeds the {MAX_CONFIG_BYTES} byte limit")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ConfigError(f"{settings.path} must be UTF-8") from None
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{settings.path}: {exc}") from None
    _validate(data, settings.warnings, settings.path)
    settings.data = data
    if settings.has_secret() and sys.platform != "win32":
        mode = settings.path.stat().st_mode & 0o777
        if mode & 0o077:
            settings.warnings.append(
                f"{settings.path} holds a plaintext API key but is readable by other users "
                f"(mode {mode:03o}); run: chmod 600 {settings.path}")
    return settings


def agent_fallbacks(settings: Settings | None = None) -> dict:
    """Model settings with ``MYBOT_MODEL``/``MYBOT_BASE_URL`` winning over the file."""
    settings = settings if settings is not None else load()
    agent = settings.section("agent")
    model = os.environ.get("MYBOT_MODEL", "").strip() or agent.get("model", "")
    base_url = os.environ.get("MYBOT_BASE_URL", "").strip() or agent.get("base_url", "")
    return {"model": model, "base_url": base_url or None,
            "api_key_env": agent.get("api_key_env") or None,
            "api_key": agent.get("api_key") or None}


def parse_value(text: str):
    """Parse a ``config set`` value as TOML, falling back to plain text."""
    try:
        return tomllib.loads("value = " + text)["value"]
    except tomllib.TOMLDecodeError:
        return text


def _format(value) -> str:
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) is int:
        return str(value)
    if type(value) is float:
        return repr(value)
    if isinstance(value, list):
        return "[" + ", ".join(_format(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{key} = {_format(item)}" for key, item in value.items()) + "}"
    # JSON string escaping is a valid TOML basic string for the values we accept.
    return json.dumps(str(value), ensure_ascii=False)


def _blocks(text: str):
    preamble: list[str] = []
    blocks: list[list] = []
    for line in text.splitlines():
        match = _HEADER.match(line)
        if match:
            blocks.append([match.group(1).strip(), line, []])
        elif blocks:
            blocks[-1][2].append(line)
        else:
            preamble.append(line)
    return preamble, blocks


def _render(preamble, blocks) -> str:
    lines = list(preamble)
    for _, header, body in blocks:
        lines.append(header)
        lines.extend(body)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines) + "\n"


def validate_key(dotted: str) -> None:
    if not isinstance(dotted, str) or not dotted.strip():
        raise ConfigError("key must be a non-empty dotted key, for example agent.model")
    section, separator, key = dotted.rpartition(".")
    if not separator:
        raise ConfigError("key must include a section, for example agent.model")
    if section == "devices":
        if not _IDENT.fullmatch(key):
            raise ConfigError(f"device name {key!r} is not a safe identifier")
        return
    if section in _SCHEMA:
        if key not in _SCHEMA[section]:
            raise ConfigError(f"unknown key {dotted}")
        return
    if section.startswith("robots.") and section.count(".") == 1:
        name = section.split(".", 1)[1]
        if not _ROBOT_NAME.fullmatch(name):
            raise ConfigError(f"robot preset name {name!r} is not valid")
        if key not in _ROBOT_SCHEMA:
            raise ConfigError(f"unknown key {dotted}")
        return
    raise ConfigError(f"unknown section in key {dotted}")


def update(path, changes: dict) -> None:
    """Apply dotted keys in place, preserving comments and unknown content.

    ``None`` removes the key. Missing sections are appended to the file.
    """
    target = Path(path).expanduser()
    text = target.read_text(encoding="utf-8") if target.is_file() else ""
    preamble, blocks = _blocks(text)
    index = {block[0]: block for block in blocks}
    for dotted, value in changes.items():
        section, separator, key = dotted.rpartition(".")
        if not separator:
            raise ConfigError(f"key must include a section: {dotted}")
        block = index.get(section)
        if block is None:
            block = [section, f"[{section}]", []]
            blocks.append(block)
            index[section] = block
        body = block[2]
        position = None
        for offset, line in enumerate(body):
            match = _KEY.match(line)
            if match and match.group(1) == key:
                position = offset
                break
        if value is None:
            if position is not None:
                del body[position]
            continue
        rendered = f"{key} = {_format(value)}"
        if position is not None:
            body[position] = rendered
        else:
            insert_at = len(body)
            for offset, line in enumerate(body):
                if _KEY.match(line):
                    insert_at = offset + 1
            body.insert(insert_at, rendered)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(_render(preamble, blocks), encoding="utf-8")
    restrict(target)


def set_values(path, changes: dict) -> None:
    """Write keys and roll back the whole file if the result would not load."""
    target = Path(path).expanduser()
    previous = target.read_text(encoding="utf-8") if target.is_file() else None
    for dotted in changes:
        validate_key(dotted)
    update(target, changes)
    try:
        load(target)
    except ConfigError:
        if previous is None:
            target.unlink(missing_ok=True)
        else:
            target.write_text(previous, encoding="utf-8")
        raise


def restrict(path) -> None:
    """Best-effort owner-only permissions for a file that may hold a secret."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def flatten(data: dict) -> dict:
    """Dotted view of a loaded mapping, used by ``config import``."""
    changes = {}
    for section in ("agent", "paths", "defaults"):
        for key, value in (data.get(section) or {}).items():
            changes[f"{section}.{key}"] = value
    for name, table in (data.get("robots") or {}).items():
        for key, value in table.items():
            changes[f"robots.{name}.{key}"] = value
    for name, value in (data.get("devices") or {}).items():
        changes[f"devices.{name}"] = value
    return changes


def redacted(settings: Settings) -> dict:
    data = copy.deepcopy(settings.data)
    agent = data.get("agent")
    if isinstance(agent, dict) and "api_key" in agent:
        agent["api_key"] = "***"
    return data


def _portable(value):
    if not isinstance(value, str):
        return value
    home = str(Path.home())
    if value.startswith(home + os.sep):
        # Forward slashes keep an exported file usable on another OS; pathlib
        # expands "~/" the same way on Windows.
        return "~/" + value[len(home) + 1:].replace(os.sep, "/")
    return value


def canonical(settings: Settings) -> str:
    """Portable, comment-free copy: no literal API key, ``~`` for home paths."""
    data = copy.deepcopy(settings.data)
    agent = data.get("agent")
    if isinstance(agent, dict):
        agent.pop("api_key", None)
    lines = ["# Exported by `pymybot config export`: API keys are omitted.",
             "# Reference the key by name with api_key_env and export that variable."]
    for section in ("agent", "paths", "defaults"):
        table = data.get(section) or {}
        if not table:
            continue
        lines.extend(["", f"[{section}]"])
        for key in sorted(table):
            lines.append(f"{key} = {_format(_portable(table[key]))}")
    for name in sorted(data.get("robots") or {}):
        table = data["robots"][name] or {}
        if not table:
            continue
        lines.extend(["", f"[robots.{name}]"])
        for key in sorted(table):
            value = {k: _portable(v) for k, v in table[key].items()} if key == "devices" else table[key]
            lines.append(f"{key} = {_format(value)}")
    devices = data.get("devices") or {}
    if devices:
        lines.extend(["", "[devices]"])
        for key in sorted(devices):
            lines.append(f"{key} = {_format(devices[key])}")
    return "\n".join(lines) + "\n"


_TEMPLATE = """\
# pymybot operator configuration.
#
# Precedence: CLI flag > environment variable > this file > built-in default.
# Runtime root: $MYBOT_HOME; else a .mybot directory beside the executable or
# script (portable install); else ~/.mybot. MYBOT_HOME and MYBOT_CONFIG cannot
# live here: they locate this file.
# Device paths may be overridden per machine with MYBOT_DEVICE_<NAME>
# (a '-' in the name becomes '_').
#
# Keep the API key itself in an environment variable and reference its NAME
# here. `api_key` is an opt-in plaintext alternative: this file is created
# 0600, `config show` redacts it and `config export` strips it.

[agent]
# model = "deepseek:deepseek-chat"
# base_url = ""
# api_key_env = "DEEPSEEK_API_KEY"
# timeout = 180
# intent = "auto"
# sandbox = "auto"

[paths]
# workspace = "~/mybot-work"
# module_path = ["~/mybot-work/modules"]
# scripts_dir = "~/mybot-work/scripts"
# skills_dir = ""

[defaults]
# robot = "spider"
# source = "filesystem"       # or "dnfs"
# dnfs_config = ""            # default: dnfs.toml in the runtime root
# timeout = 180

# Per-robot preset selected by `defaults.robot`. Under [robots.<name>],
# `robot` is the structure SQL path (or the dnfs robot name).
# [robots.spider]
# robot = "~/mybot-work/robots/spider.sql"
# input = "~/mybot-work/scripts/walk.mt"
# module_path = ["~/mybot-work/modules"]
# read_var = ["battery"]

# Per-machine device bindings referenced from structure SQL as $name.
# [devices]
# uart_arm = "/dev/ttyUSB0"
# i2c_bus = "/dev/i2c-1"
"""


def template() -> str:
    return _TEMPLATE
