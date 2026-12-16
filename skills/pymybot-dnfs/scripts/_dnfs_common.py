"""Shared helpers for the pymybot-dnfs skill scripts.

The scripts in this directory are executable operator/agent helpers around the
public pymybot APIs (``QsontNotesClient``, ``DnfsSource``, ``DnfsPromptLibrary``).
They never accept a password on the command line: login reads
``MYBOT_DNFS_PASSWORD`` from the environment.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
if (_REPO_ROOT / "pymybot").is_dir():
    sys.path.insert(0, str(_REPO_ROOT))

from pymybot.qsont_notes import (  # noqa: E402
    DEFAULT_BASE_URL,
    DEFAULT_TARGET_URL,
    QsontNotesClient,
    QsontNotesError,
)
from pymybot.security import SecurityError  # noqa: E402
from pymybot.source import SourceError, discover_config_path, load_dnfs_config  # noqa: E402

__all__ = [
    "CliError",
    "add_server_args",
    "build_client",
    "cli_entry",
    "config_path",
    "emit",
    "load_config",
    "resolve_node_id",
    "resolve_node_path",
    "resolve_pid",
    "robot_spec",
]


class CliError(Exception):
    """Expected operator-facing failure, reported as JSON with exit code 1."""


def add_server_args(parser):
    """Add the shared server/connection flags to an argparse parser."""
    parser.add_argument(
        "--dnfs-config", metavar="FILE",
        help="dnfs.toml path (default: MYBOT_DNFS_CONFIG, near checkout/executable, or $MYBOT_HOME/dnfs.toml)")
    parser.add_argument("--base-url", metavar="URL", help="override [server].base_url")
    parser.add_argument("--target-url", metavar="URL", help="override [server].target_url (writes only)")
    parser.add_argument("--username", metavar="NAME", help="override [server].username for login")
    parser.add_argument("--timeout", type=float, default=30.0, metavar="SECONDS",
                        help="HTTP timeout in seconds (default: 30)")
    return parser


def config_path(args) -> Path:
    explicit = getattr(args, "dnfs_config", None)
    return Path(explicit).expanduser() if explicit else discover_config_path()


def load_config(args, *, required: bool = False):
    """Load the operator dnfs.toml, or return None when no config exists."""
    target = config_path(args)
    explicit = getattr(args, "dnfs_config", None)
    if not target.is_file():
        if required or explicit:
            raise CliError(f"dnfs config not found: {target}")
        return None
    try:
        return load_dnfs_config(target)
    except SourceError as exc:
        raise CliError(str(exc)) from None


def build_client(args, config, *, require_login: bool = False):
    """Create a QsontNotesClient and log in when a username is configured."""
    base_url = getattr(args, "base_url", None) or (config.base_url if config else DEFAULT_BASE_URL)
    target_url = getattr(args, "target_url", None) or (config.target_url if config else DEFAULT_TARGET_URL)
    timeout = getattr(args, "timeout", 30.0)
    if timeout is None or timeout <= 0:
        raise CliError("timeout must be positive")
    client = QsontNotesClient(base_url, target_url=target_url, timeout=timeout)
    username = getattr(args, "username", None) or (config.username if config else None)
    if username:
        password = os.environ.get("MYBOT_DNFS_PASSWORD")
        if not password:
            raise CliError("dnfs login needs MYBOT_DNFS_PASSWORD in the environment")
        try:
            client.login(username, password)
        except QsontNotesError as exc:
            raise CliError(f"dnfs login failed: {exc}") from None
    elif require_login:
        raise CliError("writing needs [server].username (or --username) in dnfs.toml and MYBOT_DNFS_PASSWORD")
    if require_login and not client.token:
        raise CliError("dnfs writes require a logged-in client")
    return client


def robot_spec(config, name: str):
    if config is None:
        raise CliError("a dnfs.toml mapping is required for --robot")
    spec = config.robots.get(name)
    if spec is None:
        known = ", ".join(sorted(config.robots)) or "(none)"
        raise CliError(f"robot {name!r} is not in dnfs config; known: {known}")
    return spec


def resolve_pid(client, root) -> int:
    """Resolve a robot root given as an integer pid or a title under pid 0."""
    if isinstance(root, bool):
        raise CliError("invalid dnfs root")
    if isinstance(root, int):
        if root < 0:
            raise CliError("pid must be >= 0")
        return root
    title = str(root)
    for node in client.iter_children(0):
        if node.get("title") == title:
            return int(node["id"])
    raise CliError(f"dnfs root title {title!r} not found under pid 0")


def resolve_node_path(client, from_pid: int, path: str) -> int:
    """Resolve a '/'-separated child-title path starting at ``from_pid``."""
    if from_pid < 0:
        raise CliError("pid must be >= 0")
    segments = [part.strip() for part in str(path).split("/") if part.strip()]
    if not segments:
        raise CliError("node path is empty")
    pid = int(from_pid)
    node = None
    for segment in segments:
        node = None
        for child in client.iter_children(pid):
            if child.get("title") == segment:
                node = child
                break
        if node is None:
            raise CliError(f"dnfs path {path!r} not found (segment {segment!r})")
        pid = int(node["id"])
    return int(node["id"])


def resolve_node_id(client, config, *, pid=None, path=None, robot=None,
                    from_pid: int = 0, robot_default_root: bool = False) -> int:
    """Resolve a target node from --pid, --path or --robot selection."""
    if pid is not None and path is not None:
        raise CliError("choose either --pid or --path, not both")
    if pid is not None:
        if robot:
            raise CliError("--pid cannot be combined with --robot")
        if pid < 0:
            raise CliError("pid must be >= 0")
        return int(pid)
    if robot:
        spec = robot_spec(config, robot)
        root_id = resolve_pid(client, spec.root)
        if path is not None:
            return resolve_node_path(client, root_id, path)
        if robot_default_root:
            return root_id
        raise CliError("--robot needs --path")
    if path is not None:
        return resolve_node_path(client, from_pid, path)
    raise CliError("one of --pid, --path or --robot is required")


def emit(payload):
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def cli_entry(parser, handler, argv=None) -> int:
    """Parse arguments, run ``handler`` and print one JSON document."""
    args = parser.parse_args(argv)
    try:
        result = handler(args)
    except (CliError, SourceError, QsontNotesError, SecurityError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - last-resort JSON error for CLI callers
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False),
              file=sys.stderr)
        return 1
    emit({"ok": True, **(result or {})})
    return 0
