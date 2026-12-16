#!/usr/bin/env python3
"""Materialize a configured robot's dnfs content into the runtime cache.

Wraps DnfsSource.prepare() with the same selective driver fetch, fingerprint
reuse, cache repair and offline fallback semantics as --source dnfs.

Examples:
    python dnfs_prepare.py --robot sim-spider
    python dnfs_prepare.py --robot sim-spider --refresh
    python dnfs_prepare.py --robot sim-spider --cached-only
"""
from __future__ import annotations

import argparse
from dataclasses import replace
import sys
import warnings
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
if (_REPO_ROOT / "pymybot").is_dir():
    sys.path.insert(0, str(_REPO_ROOT))

from _dnfs_common import CliError, add_server_args, cli_entry, load_config  # noqa: E402
from pymybot.qsont_notes import QsontNotesClient  # noqa: E402
from pymybot.source import DnfsSource  # noqa: E402


def cmd_prepare(args):
    if args.refresh and args.cached_only:
        raise CliError("--refresh and --cached-only are mutually exclusive")
    if args.timeout is None or args.timeout <= 0:
        raise CliError("timeout must be positive")
    config = load_config(args, required=True)
    overrides = {}
    if args.base_url:
        overrides["base_url"] = args.base_url
    if args.target_url:
        overrides["target_url"] = args.target_url
    if args.username:
        overrides["username"] = args.username
    effective = replace(config, **overrides) if overrides else config
    client = QsontNotesClient(effective.base_url, target_url=effective.target_url, timeout=args.timeout)
    source = DnfsSource(effective, refresh=args.refresh, client=client, cached_only=args.cached_only)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        layout = source.prepare(args.robot)
    spec = effective.robots[args.robot]
    prompts = list(spec.prompts) if isinstance(spec.prompts, tuple) else spec.prompts
    return {
        "robot": args.robot,
        "cache_dir": str(layout.structure.parent.parent),
        "complete_cache": source.has_complete_cache(args.robot),
        "structure": str(layout.structure),
        "module_paths": [str(path) for path in layout.module_paths],
        "scripts_dir": str(layout.scripts_dir),
        "world": str(layout.world) if layout.world else None,
        "model_root": str(layout.model_root) if layout.model_root else None,
        "bindings": str(layout.bindings) if layout.bindings else None,
        "instance_modules": {ident: sorted(files) for ident, files in layout.instance_modules.items()},
        "prompts": prompts,
        "warnings": [str(item.message) for item in caught],
    }


def build_parser():
    parser = argparse.ArgumentParser(
        prog="dnfs_prepare.py",
        description="Materialize one dnfs robot into the runtime cache using DnfsSource.")
    add_server_args(parser)
    parser.add_argument("--robot", required=True, metavar="NAME", help="robot name from [robots.<name>]")
    parser.add_argument("--refresh", action="store_true", help="ignore the fingerprint and re-download")
    parser.add_argument("--cached-only", action="store_true",
                        help="reuse a complete cache without contacting the server")
    return parser


def main(argv=None):
    return cli_entry(build_parser(), cmd_prepare, argv)


if __name__ == "__main__":
    sys.exit(main())
