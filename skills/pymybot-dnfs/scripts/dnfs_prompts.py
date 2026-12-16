#!/usr/bin/env python3
"""Inspect dnfs Agent prompt layers in memory (read-only; never flushes changes).

Resolves layers with DnfsPromptLibrary using the same numbering/order rules as
the agent. Writes/updates are not performed by this helper.

Examples:
    python dnfs_prompts.py --robot sim-spider --list
    python dnfs_prompts.py --robot sim-spider --read 10
    python dnfs_prompts.py --robot sim-spider --compose
    python dnfs_prompts.py --node "mybot -> prompts" --root 1044 --list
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
    load_config,
    robot_spec,
)
from pymybot.prompt_dnfs import DnfsPromptLibrary  # noqa: E402


def cmd_prompts(args):
    config = load_config(args, required=bool(args.robot))
    if args.robot:
        spec = robot_spec(config, args.robot)
        if not spec.prompts:
            raise CliError(f"robot {args.robot!r} has no 'prompts' entry in dnfs config")
        nodes = spec.prompts
        root = spec.root
    else:
        nodes = args.node
        root = args.root
    client = build_client(args, config)
    library = DnfsPromptLibrary(nodes, client=client, root=root)
    result = {"node_ids": library.node_ids}
    if args.compose:
        snapshot = library.compose()
        result.update({
            "digest": snapshot.digest,
            "sections": snapshot.sections,
            "truncated": snapshot.truncated,
            "layer_hashes": snapshot.layer_hashes,
            "text": snapshot.text,
        })
    elif args.read is not None:
        result["layer"] = library.read(args.read)
    else:
        result["layers"] = library.list_layers()
    return result


def build_parser():
    parser = argparse.ArgumentParser(
        prog="dnfs_prompts.py",
        description="List, read or compose dnfs-backed Agent prompt layers without writing back.")
    add_server_args(parser)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--robot", metavar="NAME", help="use this robot's prompts entry and root from dnfs.toml")
    target.add_argument("--node", action="append", metavar="SPEC",
                        help="prompt node id or '/'/'->' path; repeat to compose several in order")
    parser.add_argument("--root", metavar="PID_OR_TITLE",
                        help="robot root used to resolve --node paths before falling back to pid 0")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true", help="list layers and metadata (default)")
    mode.add_argument("--read", metavar="LAYER", help="print one layer's content by layer id")
    mode.add_argument("--compose", action="store_true", help="print the composed prompt and metadata")
    return parser


def main(argv=None):
    return cli_entry(build_parser(), cmd_prompts, argv)


if __name__ == "__main__":
    sys.exit(main())
