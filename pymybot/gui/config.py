"""Persisted GUI configuration.

Only operator preferences are stored: no API key, no variable value, no approval
decision and no hardware permission outlives the process, so a saved file can
never pre-authorize a risky run or leak a credential.
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .. import config as userconfig

APP_DIR = "pymybot-gui"
MAX_TEXT = 4096

# GuiConfig field -> dotted config.toml key. Runtime grants and variable values
# (task, allow_*, vars) are deliberately absent: they never outlive the process.
_TO_CONFIG = {
    "workspace": "paths.workspace",
    "python": "paths.python",
    "scripts_dir": "paths.scripts_dir",
    "skills_dir": "paths.skills_dir",
    "camera_src_dir": "paths.camera_src_dir",
    "module_paths": "paths.module_path",
    "mcp_config": "paths.mcp_config",
    "robot": "defaults.robot",
    "source": "defaults.source",
    "dnfs_config": "defaults.dnfs_config",
    "dnfs_robot": "defaults.dnfs_robot",
    "role": "defaults.role",
    "read_vars": "defaults.read_var",
    "camera_vars": "defaults.camera_var",
    "model": "agent.model",
    "base_url": "agent.base_url",
    "api_key_env": "agent.api_key_env",
    "timeout": "agent.timeout",
    "max_requests": "agent.max_requests",
    "max_tool_calls": "agent.max_tool_calls",
    "history_turns": "agent.history_turns",
    "max_history_bytes": "agent.max_history_bytes",
    "max_context_tokens": "agent.max_context_tokens",
    "context_reserve_tokens": "agent.context_reserve_tokens",
    "context_summarize": "agent.summarize_context",
    "summary_target_tokens": "agent.summary_target_tokens",
    "summary_keep_recent_turns": "agent.summary_keep_recent_turns",
    "prompt_file": "agent.prompt_file",
    "auto_stats": "agent.auto_stats",
    "context_bytes": "agent.context_bytes",
    "intent_mode": "agent.intent",
    "sandbox_mode": "agent.sandbox",
    "enable_web": "agent.web",
    "search_endpoint": "agent.search_endpoint",
    # agent.dnfs_prompts stays out of this table on purpose: the GUI takes the
    # prompt node from the robot's own `prompts` entry in dnfs.toml.
    "debug_tool_errors": "agent.debug_tool_errors",
    "session_log": "agent.session_log",
    "enable_file_tools": "agent.enable_file_tools",
    "enable_shell": "agent.enable_shell",
}


def config_home():
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~\\AppData\\Roaming")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(base) / APP_DIR


def _text(value, cap=MAX_TEXT):
    return value if isinstance(value, str) and len(value) <= cap and "\x00" not in value else ""


def _paths(value, cap=32):
    if not isinstance(value, list):
        return []
    return [item for item in (_text(entry) for entry in value) if item][:cap]


def _names(value, cap=64):
    checked = []
    for item in _paths(value, cap):
        if item.isidentifier() and item not in checked:
            checked.append(item)
    return checked


def _key_env(value):
    """Only a variable *name* is ever stored, never the secret it holds."""
    text = _text(value, 256)
    return text if text.isidentifier() else ""


def _bindings(value, cap=64):
    if not isinstance(value, dict):
        return {}
    checked = {}
    for name, text in list(value.items())[:cap]:
        if (isinstance(name, str) and name.isidentifier()
                and isinstance(text, str) and len(text) <= MAX_TEXT and "\x00" not in text):
            checked[name] = text
    return checked


@dataclass
class GuiConfig:
    """Everything the window needs; CLI flags override the stored values."""

    workspace: str = ""
    python: str = ""
    robot: str = ""
    source: str = "filesystem"
    dnfs_config: str = ""
    dnfs_robot: str = ""
    role: str = ""
    task: str = ""
    scripts_dir: str = ""
    skills_dir: str = ""
    module_paths: list[str] = field(default_factory=list)
    camera_src_dir: str = ""
    mcp_config: str = ""
    model: str = ""
    base_url: str = ""
    api_key_env: str = ""
    read_vars: list[str] = field(default_factory=list)
    camera_vars: list[str] = field(default_factory=list)
    vars: dict[str, str] = field(default_factory=dict)
    timeout: float = 180.0
    max_requests: int = 20
    max_tool_calls: int = 40
    history_turns: int = 6
    max_history_bytes: int = 4 * 1024 * 1024
    max_context_tokens: int | None = 64000
    context_reserve_tokens: int = 2048
    context_summarize: bool = True
    summary_target_tokens: int = 1024
    summary_keep_recent_turns: int = 2
    prompt_file: str = ""
    auto_stats: bool = True
    context_bytes: int = 4 * 1024
    intent_mode: str = "auto"
    sandbox_mode: str = "auto"
    enable_web: bool = False
    # Bounded driver reason in tool receipts; operator opt-in, may expose driver text.
    debug_tool_errors: bool = False
    search_endpoint: str = ""
    session_log: bool = True
    # Tool availability is a preference; approval grants stay runtime-only.
    enable_file_tools: bool = False
    enable_shell: bool = False
    # Runtime-only: initial toggle state for this launch, never written to disk.
    allow_hardware: bool = False
    allow_actions: bool = False
    allow_file_writes: bool = False
    allow_shell: bool = False
    allow_web: bool = False
    allow_mcp_tools: bool = False

    def sanitized(self):
        return GuiConfig(
            workspace=_text(self.workspace),
            python=_text(self.python),
            robot=_text(self.robot),
            source=self.source if self.source in {"filesystem", "dnfs"} else "filesystem",
            dnfs_config=_text(self.dnfs_config),
            dnfs_robot=_text(self.dnfs_robot, 256),
            role=_text(self.role, 64),
            task=_text(self.task, 16 * 1024),
            scripts_dir=_text(self.scripts_dir),
            skills_dir=_text(self.skills_dir),
            module_paths=_paths(self.module_paths),
            camera_src_dir=_text(self.camera_src_dir),
            mcp_config=_text(self.mcp_config),
            model=_text(self.model, 1024),
            base_url=_text(self.base_url, 2048),
            api_key_env=_key_env(self.api_key_env),
            read_vars=_names(self.read_vars),
            camera_vars=_names(self.camera_vars),
            vars=_bindings(self.vars),
            timeout=self.timeout if isinstance(self.timeout, (int, float)) and 0 < self.timeout <= 3600 else 180.0,
            max_requests=self.max_requests if isinstance(self.max_requests, int) and 1 <= self.max_requests <= 100 else 20,
            max_tool_calls=self.max_tool_calls if isinstance(self.max_tool_calls, int) and 1 <= self.max_tool_calls <= 1000 else 40,
            history_turns=self.history_turns if isinstance(self.history_turns, int) and 1 <= self.history_turns <= 20 else 6,
            max_history_bytes=(self.max_history_bytes if isinstance(self.max_history_bytes, int)
                               and 64 * 1024 <= self.max_history_bytes <= 64 * 1024 * 1024
                               else 4 * 1024 * 1024),
            max_context_tokens=(self.max_context_tokens if type(self.max_context_tokens) is int
                                and 1024 <= self.max_context_tokens <= 2 * 1024 * 1024 else None),
            context_reserve_tokens=(self.context_reserve_tokens if type(self.context_reserve_tokens) is int
                                    and 0 <= self.context_reserve_tokens <= 64 * 1024 else 2048),
            context_summarize=(self.context_summarize if isinstance(self.context_summarize, bool) else False),
            summary_target_tokens=(self.summary_target_tokens if type(self.summary_target_tokens) is int
                                   and 128 <= self.summary_target_tokens <= 4096 else 1024),
            summary_keep_recent_turns=(self.summary_keep_recent_turns
                                       if type(self.summary_keep_recent_turns) is int
                                       and 0 <= self.summary_keep_recent_turns <= 10 else 2),
            prompt_file=_text(self.prompt_file),
            auto_stats=self.auto_stats if isinstance(self.auto_stats, bool) else True,
            context_bytes=(self.context_bytes if isinstance(self.context_bytes, int)
                           and 0 <= self.context_bytes <= 64 * 1024 else 4 * 1024),
            intent_mode=(self.intent_mode if self.intent_mode in
                         {"auto", "off", "chat", "inspect", "control", "author", "diagnose"}
                         else "auto"),
            sandbox_mode=(self.sandbox_mode if self.sandbox_mode in {"auto", "off", "bwrap"}
                          else "auto"),
            enable_web=bool(self.enable_web),
            debug_tool_errors=bool(self.debug_tool_errors),
            search_endpoint=_text(self.search_endpoint, 2048),
            allow_web=bool(self.allow_web and self.enable_web),
            session_log=self.session_log if isinstance(self.session_log, bool) else True,
            enable_file_tools=bool(self.enable_file_tools or self.enable_shell),
            enable_shell=bool(self.enable_shell),
            allow_hardware=bool(self.allow_hardware),
            allow_actions=bool(self.allow_actions),
            allow_file_writes=bool(self.allow_file_writes and (self.enable_file_tools or self.enable_shell)),
            allow_shell=bool(self.allow_shell and self.enable_shell),
            allow_mcp_tools=bool(self.allow_mcp_tools and (self.mcp_config or self.role)),
        )

    def store(self, path):
        path = Path(path)
        if path.suffix.lower() == ".toml":
            if path.is_file():
                try:
                    userconfig.load(path)
                except userconfig.ConfigError:
                    # Never overwrite hand-written content we could not parse.
                    path.replace(path.with_name(path.name + ".bak"))
            changes = {}
            for name, dotted in _TO_CONFIG.items():
                value = getattr(self, name)
                changes[dotted] = None if value is None or value == "" or value == [] else value
            userconfig.set_values(path, changes)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        data = asdict(self.sanitized())
        # A one-shot prompt hint, per-launch approvals and variable values are not
        # preferences; variable values may hold credentials, so they never reach disk.
        for key in ("task", "allow_hardware", "allow_actions", "allow_file_writes",
                    "allow_shell", "allow_mcp_tools", "allow_web", "vars"):
            data.pop(key, None)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    @classmethod
    def load(cls, path):
        path = Path(path)
        if path.suffix.lower() == ".toml":
            return cls._load_toml(path)
        return cls._load_json(path)

    @classmethod
    def _load_toml(cls, path):
        try:
            settings = userconfig.load(path)
        except userconfig.ConfigError:
            return cls()
        if not settings.exists and path.expanduser() == userconfig.default_path():
            legacy = config_home() / "settings.json"
            if legacy.is_file():
                return cls._load_json(legacy)
        values = {}
        for name, dotted in _TO_CONFIG.items():
            value = settings.get(dotted)
            if value is None:
                continue
            values[name] = cls._expand_toml_value(settings, name, value)
        try:
            return cls(**values).sanitized()
        except TypeError:
            return cls()

    @staticmethod
    def _expand_toml_value(settings, name, value):
        """Resolve paths on load: a GUI cwd must never stay ``~/work`` verbatim."""
        if name == "workspace":
            path = Path(str(value)).expanduser()
            return str(path if path.is_absolute() else settings.path.parent / path)
        if name == "module_paths":
            return [settings.resolve(item) for item in value]
        if name == "python":
            text = str(value).strip()
            # A bare command name is looked up on PATH; only expand real paths.
            if text.startswith(("~", "/", "./", "../")) or "/" in text or "\\" in text:
                return settings.resolve(text)
            return text
        if name in {"scripts_dir", "skills_dir", "camera_src_dir", "mcp_config",
                    "prompt_file"}:
            return settings.resolve(str(value)) if str(value).strip() else value
        if name == "dnfs_config":
            text = str(value).strip()
            if not text:
                return value
            candidate = Path(text).expanduser()
            if candidate.is_absolute():
                return str(candidate)
            anchor = settings.resolve(text)
            if Path(anchor).is_file():
                return anchor
            return str(settings.path.parent / candidate)
        if name == "robot":
            return settings.resolve_or_keep(str(value)) if str(value).strip() else value
        return value

    @classmethod
    def _load_json(cls, path):
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        if not isinstance(raw, dict):
            return cls()
        known = {field.name for field in cls.__dataclass_fields__.values()}
        values = {key: value for key, value in raw.items() if key in known}
        try:
            return cls(**values).sanitized()
        except TypeError:
            return cls()


def default_workspace():
    """The GUI starts in the directory it was launched from."""
    try:
        return str(Path.cwd())
    except OSError:
        return str(Path.home())


def merge_args(cfg, args):
    """Apply explicit CLI flags on top of the stored configuration."""
    overrides = {
        "workspace": getattr(args, "workspace_dir", None),
        "robot": getattr(args, "robot", None),
        "source": getattr(args, "source", None),
        "dnfs_config": getattr(args, "dnfs_config", None),
        "dnfs_robot": getattr(args, "dnfs_robot", None),
        "role": getattr(args, "role", None),
        "task": getattr(args, "task", None),
        "scripts_dir": getattr(args, "scripts_dir", None),
        "skills_dir": getattr(args, "skills_dir", None),
        "camera_src_dir": getattr(args, "camera_src_dir", None),
        "mcp_config": getattr(args, "mcp_config", None),
        "model": getattr(args, "model", None),
        "base_url": getattr(args, "base_url", None),
        "api_key_env": getattr(args, "api_key_env", None),
        "timeout": getattr(args, "timeout", None),
        "max_requests": getattr(args, "max_requests", None),
        "max_tool_calls": getattr(args, "max_tool_calls", None),
        "prompt_file": getattr(args, "prompt_file", None),
        "context_bytes": getattr(args, "context_bytes", None),
        "intent_mode": getattr(args, "intent", None),
        "sandbox_mode": getattr(args, "sandbox", None),
        "enable_web": getattr(args, "web", None) or None,
        "allow_web": getattr(args, "allow_web", None) or None,
        "search_endpoint": getattr(args, "search_endpoint", None),
        "allow_hardware": getattr(args, "allow_hardware", None) or None,
        "allow_actions": getattr(args, "allow_actions", None) or None,
    }
    for name, value in overrides.items():
        if value not in (None, "", []):
            setattr(cfg, name, value)
    for name in ("workspace", "python", "robot", "scripts_dir", "skills_dir",
                 "camera_src_dir", "mcp_config", "dnfs_config", "prompt_file"):
        value = getattr(cfg, name, "")
        if isinstance(value, str) and value.startswith("~"):
            setattr(cfg, name, str(Path(value).expanduser()))
    cfg.module_paths = [str(Path(item).expanduser()) if isinstance(item, str) else item
                        for item in cfg.module_paths]
    if getattr(args, "module_path", None):
        cfg.module_paths = list(args.module_path)
    if getattr(args, "read_var", None):
        cfg.read_vars = _names(args.read_var)
    if getattr(args, "camera_var", None):
        cfg.camera_vars = _names(args.camera_var)
    if getattr(args, "no_prompt_stats", False):
        cfg.auto_stats = False
    if not cfg.workspace:
        cfg.workspace = default_workspace()
    return cfg.sanitized()
