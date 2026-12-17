#!/usr/bin/env python3
"""Materialize a configured robot's dnfs content into the runtime cache.

This skill script owns the network pull; the pymybot application itself only
reads the resulting cache under ``$MYBOT_HOME/cache/dnfs``.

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
from _dnfs_client import QsontNotesClient, QsontNotesError  # noqa: E402
from _dnfs_prompt_cache import fetch_prompt_cache, store_prompt_cache  # noqa: E402
from _dnfs_remote import RemoteDnfsSource  # noqa: E402
from pymybot.prompt_dnfs import prompt_cache_path  # noqa: E402
from pymybot.source import SourceError  # noqa: E402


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
    source = RemoteDnfsSource(effective, refresh=args.refresh, client=client, cached_only=args.cached_only)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        layout = source.prepare(args.robot)
    spec = effective.robots[args.robot]
    prompts = list(spec.prompts) if isinstance(spec.prompts, tuple) else spec.prompts
    result = {
        "robot": args.robot,
        "cache_dir": str(layout.structure.parent.parent),
        "complete_cache": True,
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
    if spec.prompts:
        prompt_cache = prompt_cache_path(effective, spec.prompts, root=spec.root)
        result["prompts_cache"] = str(prompt_cache)
        if args.cached_only:
            if not prompt_cache.is_file():
                result["warnings"].append(
                    f"prompt cache missing at {prompt_cache}; rerun without --cached-only to fetch it")
        else:
            try:
                payload = fetch_prompt_cache(client, spec.prompts, root=spec.root)
                store_prompt_cache(effective, spec.prompts, spec.root, payload)
                result["prompts_cache_updated"] = True
            except (QsontNotesError, SourceError, OSError) as exc:
                if prompt_cache.is_file():
                    result["warnings"].append(
                        f"dnfs prompt cache refresh failed ({exc}); using cached copy at {prompt_cache}")
                else:
                    raise SourceError(f"dnfs prompt cache download failed and no cache exists: {exc}") from None
    return result


def build_parser():
    parser = argparse.ArgumentParser(
        prog="dnfs_prepare.py",
        description="Materialize one dnfs robot (and its prompt layers) into the local runtime cache.")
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
