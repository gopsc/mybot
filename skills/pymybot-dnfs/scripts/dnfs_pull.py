#!/usr/bin/env python3
"""Mirror a remote dnfs subtree into a local directory (QsontNotesClient.pull_tree).

This is the generic tree mirror, not the robot runtime cache. For a configured
robot's materialized runtime cache use dnfs_prepare.py instead.

Examples:
    python dnfs_pull.py --robot sim-spider --dest ./pulled --dry-run
    python dnfs_pull.py --robot sim-spider --dest ./pulled
    python dnfs_pull.py --pid 1044 --path H1 --dest ./pulled --no-overwrite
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
from pymybot.qsont_notes import _safe_name  # noqa: E402


def _preview(client, pid, dest, overwrite, actions):
    """Walk like pull_tree without creating directories or fetching content."""
    for node in client.iter_children(pid):
        name = _safe_name(node.get("title") or "")
        target = dest / name
        if int(node.get("child_count") or 0) > 0:
            actions.append({"action": "mkdir", "path": str(target), "node_id": node["id"]})
            _preview(client, int(node["id"]), target, overwrite, actions)
        elif target.exists() and not overwrite:
            actions.append({"action": "skip", "path": str(target), "node_id": node["id"]})
        else:
            actions.append({"action": "write", "path": str(target), "node_id": node["id"]})


def cmd_pull(args):
    config = load_config(args)
    client = build_client(args, config)
    node_id = resolve_node_id(client, config, pid=args.pid, path=args.path, robot=args.robot,
                              from_pid=args.from_pid, robot_default_root=True)
    dest = Path(args.dest).expanduser()
    if dest.exists() and not dest.is_dir():
        raise CliError(f"destination exists and is not a directory: {dest}")
    actions = []
    if args.dry_run:
        _preview(client, node_id, dest, args.overwrite, actions)
    else:
        actions = client.pull_tree(node_id, dest, overwrite=args.overwrite)
    summary = dict(Counter(item.get("action") for item in actions))
    return {
        "pid": node_id,
        "dest": str(dest),
        "dry_run": args.dry_run,
        "overwrite": args.overwrite,
        "summary": summary,
        "actions": actions,
    }


def build_parser():
    parser = argparse.ArgumentParser(
        prog="dnfs_pull.py",
        description="Mirror a remote dnfs subtree to a local directory (one node = directory or file).")
    add_server_args(parser)
    parser.add_argument("--pid", type=int, default=None, help="subtree root node id")
    parser.add_argument("--path", metavar="PATH", help="'/'-separated child-title path to the subtree root")
    parser.add_argument("--robot", metavar="NAME", help="use this robot's root (with optional --path relative to it)")
    parser.add_argument("--from-pid", type=int, default=0, help="start pid for --path without --robot (default: 0)")
    parser.add_argument("--dest", required=True, metavar="DIR", help="local destination directory")
    parser.add_argument("--no-overwrite", action="store_false", dest="overwrite",
                        help="skip files that already exist instead of overwriting them")
    parser.add_argument("--dry-run", action="store_true", help="list planned mkdir/write/skip actions without writing")
    return parser


def main(argv=None):
    return cli_entry(build_parser(), cmd_pull, argv)


if __name__ == "__main__":
    sys.exit(main())
