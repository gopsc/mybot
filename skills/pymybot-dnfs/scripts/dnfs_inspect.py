#!/usr/bin/env python3
"""Read-only dnfs inspection: configured robots, cache status, remote children and node content.

Examples:
    python dnfs_inspect.py robots --dnfs-config ~/.mybot/dnfs.toml
    python dnfs_inspect.py status --robot sim-spider
    python dnfs_inspect.py groups --robot sim-spider
    python dnfs_inspect.py read --robot sim-spider --path "H1/hero.sql"
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
if (_REPO_ROOT / "pymybot").is_dir():
    sys.path.insert(0, str(_REPO_ROOT))

from _dnfs_common import (  # noqa: E402
    CliError,
    add_server_args,
    build_client,
    cli_entry,
    config_path,
    load_config,
    resolve_node_id,
)
from pymybot.source import DnfsSource  # noqa: E402


def cmd_robots(args):
    config = load_config(args, required=True)
    robots = []
    for spec in config.robots.values():
        prompts = list(spec.prompts) if isinstance(spec.prompts, tuple) else spec.prompts
        robots.append({
            "name": spec.name,
            "root": spec.root,
            "structure": spec.structure,
            "modules": list(spec.modules),
            "scripts": [{"group": item.group, "subdir": item.subdir} for item in spec.scripts],
            "prompts": prompts,
            "world": spec.world,
            "bindings": spec.bindings,
        })
    return {
        "config": str(config_path(args)),
        "base_url": config.base_url,
        "target_url": config.target_url,
        "username": config.username,
        "cache_root": str(config.cache_root),
        "robots": robots,
    }


def cmd_status(args):
    config = load_config(args, required=True)
    source = DnfsSource(config, cached_only=True)  # disk-only checks; never contacts the server
    rows = []
    names = [args.robot] if args.robot else sorted(config.robots)
    for name in names:
        if name not in config.robots:
            known = ", ".join(sorted(config.robots)) or "(none)"
            raise CliError(f"robot {name!r} is not in dnfs config; known: {known}")
        cache = source._robot_cache_dir(name)
        marker = cache / ".fingerprint"
        fingerprint = marker.read_text(encoding="utf-8").strip() if marker.is_file() else None
        rows.append({
            "name": name,
            "cache_dir": str(cache),
            "complete_cache": source.has_complete_cache(name),
            "fingerprint": fingerprint or None,
        })
    return {"config": str(config_path(args)), "cache_root": str(config.cache_root), "robots": rows}


def _selected_pid(args, client, config):
    if args.pid is not None and (args.path is not None or args.robot):
        raise CliError("choose one of --pid, --path or --robot")
    if args.pid is not None:
        if args.pid < 0:
            raise CliError("pid must be >= 0")
        return args.pid
    if args.robot or args.path is not None:
        return resolve_node_id(client, config, path=args.path, robot=args.robot,
                               from_pid=args.from_pid, robot_default_root=True)
    return 0


def cmd_groups(args):
    config = load_config(args)
    client = build_client(args, config)
    pid = _selected_pid(args, client, config)
    children = []
    for node in client.iter_children(pid):
        children.append({
            "id": node.get("id"),
            "title": node.get("title"),
            "child_count": node.get("child_count"),
            "sp_type": node.get("sp_type"),
            "is_public": node.get("is_public"),
            "everyone_editable": node.get("everyone_editable"),
            "can_operate": node.get("can_operate"),
        })
    return {"base_url": client.base_url, "pid": pid, "children": children}


def cmd_read(args):
    if args.id is None and args.path is None:
        raise CliError("one of --id or --path is required")
    if args.id is not None and (args.path is not None or args.robot):
        raise CliError("choose either --id or --path/--robot, not both")
    config = load_config(args)
    client = build_client(args, config)
    if args.id is not None:
        if args.id <= 0:
            raise CliError("id must be a positive integer")
        node_id = args.id
    else:
        node_id = resolve_node_id(client, config, path=args.path, robot=args.robot,
                                  from_pid=args.from_pid)
    content = client.get_note_content(node_id)
    if args.raw:
        return {"id": node_id, "raw": content}
    sp_type, payload = client.decode_payload(content)
    if sp_type is None:
        return {"id": node_id, "sp_type": None, "content": payload}
    if sp_type == "code" and isinstance(payload, dict):
        return {"id": node_id, "sp_type": sp_type, "content": payload.get("code", "")}
    return {"id": node_id, "sp_type": sp_type, "payload": payload}


def build_parser():
    parser = argparse.ArgumentParser(
        prog="dnfs_inspect.py",
        description="Read-only inspection of dnfs configuration, cache status and remote tree nodes.")
    sub = parser.add_subparsers(dest="action", required=True)

    robots = sub.add_parser("robots", help="list robots defined in dnfs.toml")
    add_server_args(robots)
    robots.set_defaults(handler=cmd_robots)

    status = sub.add_parser("status", help="show cache completeness without contacting the server")
    add_server_args(status)
    status.add_argument("--robot", metavar="NAME", help="limit to one configured robot")
    status.set_defaults(handler=cmd_status)

    groups = sub.add_parser("groups", help="list remote child nodes under a pid/path/robot root")
    add_server_args(groups)
    groups.add_argument("--pid", type=int, default=None, help="parent node id (default: 0)")
    groups.add_argument("--path", metavar="PATH", help="'/'-separated child-title path")
    groups.add_argument("--robot", metavar="NAME", help="resolve --path from this robot's root (or list its root)")
    groups.add_argument("--from-pid", type=int, default=0, help="start pid for --path (default: 0)")
    groups.set_defaults(handler=cmd_groups)

    read = sub.add_parser("read", help="read one node's decoded content")
    add_server_args(read)
    read.add_argument("--id", type=int, default=None, help="node id")
    read.add_argument("--path", metavar="PATH", help="'/'-separated child-title path")
    read.add_argument("--robot", metavar="NAME", help="resolve --path from this robot's root")
    read.add_argument("--from-pid", type=int, default=0, help="start pid for --path (default: 0)")
    read.add_argument("--raw", action="store_true", help="return the raw note content string")
    read.set_defaults(handler=cmd_read)
    return parser


def main(argv=None):
    return cli_entry(build_parser(), lambda args: args.handler(args), argv)


if __name__ == "__main__":
    sys.exit(main())
