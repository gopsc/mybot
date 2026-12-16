#!/usr/bin/env python3
"""Diff or push a local directory to a dnfs subtree (code notes).

Dry-run by default: without --apply the script only calls plan_push and never
mutates the server. Applying writes requires a logged-in operator and the
configured Target-Url write relay.

Examples:
    python dnfs_push.py --pid 1044 --src ./local-tree
    python dnfs_push.py --pid 1044 --src ./local-tree --apply
    python dnfs_push.py --robot sim-spider --path H1 --src ./H1 --delete-missing --apply
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
if (_REPO_ROOT / "pymybot").is_dir():
    sys.path.insert(0, str(_REPO_ROOT))

from _dnfs_common import (  # noqa: E402
    CliError,
    add_server_args,
    build_client,
    cli_entry,
    load_config,
    resolve_node_id,
)

_CHANGES = frozenset({"add-group", "add", "update", "delete"})


def cmd_push(args):
    config = load_config(args)
    client = build_client(args, config, require_login=args.apply)
    pid = resolve_node_id(client, config, pid=args.pid, path=args.path, robot=args.robot,
                          from_pid=args.from_pid, robot_default_root=True)
    src = Path(args.src).expanduser()
    if not src.is_dir():
        raise CliError(f"push source is not a directory: {src}")
    if args.apply:
        actions = client.push_tree(pid, src, delete_missing=args.delete_missing)
    else:
        actions = client.plan_push(pid, src, delete_missing=args.delete_missing)
    summary = dict(Counter(item.get("action") for item in actions))
    changed = sum(1 for item in actions if item.get("action") in _CHANGES)
    return {
        "pid": pid,
        "src": str(src),
        "dry_run": not args.apply,
        "delete_missing": args.delete_missing,
        "changed": changed,
        "summary": summary,
        "actions": actions,
    }


def build_parser():
    parser = argparse.ArgumentParser(
        prog="dnfs_push.py",
        description="Push a local UTF-8 text directory to dnfs as code nodes; dry-run unless --apply.")
    add_server_args(parser)
    parser.add_argument("--pid", type=int, default=None, help="target parent node id")
    parser.add_argument("--path", metavar="PATH", help="'/'-separated child-title path to the target node")
    parser.add_argument("--robot", metavar="NAME", help="use this robot's root (with optional --path relative to it)")
    parser.add_argument("--from-pid", type=int, default=0, help="start pid for --path without --robot (default: 0)")
    parser.add_argument("--src", required=True, metavar="DIR", help="local source directory")
    parser.add_argument("--delete-missing", action="store_true",
                        help="also delete childless remote nodes absent locally (nodes with children are skipped)")
    parser.add_argument("--apply", action="store_true", help="execute the plan; without it only plan_push runs")
    return parser


def main(argv=None):
    return cli_entry(build_parser(), cmd_push, argv)


if __name__ == "__main__":
    sys.exit(main())
