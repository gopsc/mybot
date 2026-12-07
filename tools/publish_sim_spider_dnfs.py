"""Publish ``demos/sim_spider`` into a dnfs node (default ``869/sim_spider``).

Read-only by default (``--dry-run``). Writing needs:

* ``[server].username`` in ``~/.mybot/dnfs.toml`` (or ``--username``),
* ``MYBOT_DNFS_PASSWORD`` in the environment,
* the signed write relay (``[server].target_url``, default 127.0.0.1:8006) up.

The tree mirrors what ``DnfsSource`` expects::

    869/sim_spider/spider_sim.sql
    869/sim_spider/modules/{I2C.py,Servo.py,Timer.py}
    869/sim_spider/scripts/wave.mt
    869/sim_spider/README.md

Exit code 0 means the plan matched or writes succeeded; 2 means the remote
tree differs while ``--dry-run`` was requested.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

# Run from the checkout, not a stale site-packages copy.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pymybot.qsont_notes import QsontNotesClient, QsontNotesError
from pymybot.source import SourceError, load_dnfs_config

DEMO = Path(__file__).resolve().parents[1] / "demos" / "sim_spider"

# Ordered: groups before their children. ``code`` nodes use the {"_sp":"code"}
# envelope; README stays a plain Markdown note.
TREE = (
    ("spider_sim.sql", "code"),
    ("modules", "group"),
    ("modules/I2C.py", "code"),
    ("modules/Servo.py", "code"),
    ("modules/Timer.py", "code"),
    ("modules/Camera.py", "code"),
    ("scripts", "group"),
    ("scripts/wave.mt", "code"),
    ("scripts/head.mt", "code"),
    ("scripts/snap.mt", "code"),
    ("scripts/walk.mt", "code"),
    ("scripts/turn.mt", "code"),
    ("README.md", "note"),
)


def children(client, pid):
    return {node.get("title"): node for node in client.iter_children(pid)}


def find(client, pid, title):
    return children(client, pid).get(title)


def ensure_group(client, pid, title, actions, dry):
    if pid < 0:
        actions.append({"action": "create-group", "title": title, "pid": None, "id": None})
        return -1
    node = find(client, pid, title)
    if node is not None:
        if node.get("sp_type") is not None:
            raise QsontNotesError(f"node {title!r} exists but is not a group")
        return int(node["id"])
    if dry:
        actions.append({"action": "create-group", "title": title, "pid": pid, "id": None})
        return -1
    client.add_note(pid, title, title)
    node = find(client, pid, title)
    if node is None:
        raise QsontNotesError(f"created group {title!r} not visible under {pid}")
    actions.append({"action": "create-group", "title": title, "pid": pid, "id": int(node["id"])})
    return int(node["id"])


def ensure_file(client, pid, title, text, kind, actions, dry):
    if pid < 0:
        actions.append({"action": f"create-{kind}", "title": title, "pid": None, "id": None})
        return
    node = find(client, pid, title)
    if node is None:
        if dry:
            actions.append({"action": f"create-{kind}", "title": title, "pid": pid, "id": None})
            return
        if kind == "code":
            client.add_code(pid, title, text)
        else:
            client.add_note(pid, title, text)
        node = find(client, pid, title)
        if node is None:
            raise QsontNotesError(f"created node {title!r} not visible under {pid}")
        actions.append({"action": f"create-{kind}", "title": title, "pid": pid, "id": int(node["id"])})
        return
    current = client.get_code(int(node["id"])) if kind == "code" else client.get_note_content(int(node["id"]))
    if current == text:
        actions.append({"action": "unchanged", "title": title, "pid": pid, "id": int(node["id"])})
        return
    if dry:
        actions.append({"action": f"update-{kind}", "title": title, "pid": pid, "id": int(node["id"])})
        return
    if kind == "code":
        client.update_code(int(node["id"]), pid, title, text)
    else:
        client.update_note(int(node["id"]), pid, title, text)
    actions.append({"action": f"update-{kind}", "title": title, "pid": pid, "id": int(node["id"])})


def ensure_node(client, root_id, title, actions, dry):
    node = find(client, root_id, title)
    if node is not None:
        if node.get("sp_type") is not None:
            raise QsontNotesError(f"root child {title!r} exists but is not a group")
        actions.append({"action": "reuse", "title": title, "pid": root_id, "id": int(node["id"])})
        return int(node["id"])
    if dry:
        actions.append({"action": "create-group", "title": title, "pid": root_id, "id": None})
        return -1
    client.add_note(root_id, title, title)
    node = find(client, root_id, title)
    if node is None:
        raise QsontNotesError(f"created node {title!r} not visible under {root_id}")
    actions.append({"action": "create-group", "title": title, "pid": root_id, "id": int(node["id"])})
    return int(node["id"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=int, default=869, help="parent node id (default 869)")
    parser.add_argument("--node", default="sim_spider", help="node title to create (default sim_spider)")
    parser.add_argument("--dnfs-config", help="dnfs.toml path (default ~/.mybot/dnfs.toml)")
    parser.add_argument("--username", help="override [server].username")
    parser.add_argument("--target-url", help="override the signed write relay URL")
    parser.add_argument("--dry-run", action="store_true", help="plan only; never write")
    args = parser.parse_args(argv)

    try:
        config = load_dnfs_config(args.dnfs_config)
    except SourceError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1

    username = args.username or config.username
    target = args.target_url or config.target_url
    client = QsontNotesClient(config.base_url, target_url=target, timeout=30.0)
    actions = []
    try:
        if not args.dry_run:
            if not username:
                raise QsontNotesError("writing needs [server].username (or --username) in dnfs.toml")
            password = os.environ.get("MYBOT_DNFS_PASSWORD")
            if not password:
                raise QsontNotesError("writing needs MYBOT_DNFS_PASSWORD in the environment")
            client.login(username, password)
        node_id = ensure_node(client, args.root, args.node, actions, args.dry_run)
        directories = {"": node_id}

        def resolve(path):
            if path not in directories:
                parent, _, title = path.rpartition("/")
                directories[path] = ensure_group(client, resolve(parent), title, actions, args.dry_run)
            return directories[path]

        for path, kind in TREE:
            parent, _, title = path.rpartition("/")
            pid_file = resolve(parent)
            if kind == "group":
                resolve(path)
                continue
            text = (DEMO / path).read_text(encoding="utf-8")
            ensure_file(client, pid_file, title, text, kind, actions, args.dry_run)
    except (QsontNotesError, SourceError, OSError) as exc:
        print(json.dumps({"ok": False, "dryRun": args.dry_run, "actions": actions,
                          "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 1

    changed = [a for a in actions if a["action"] not in {"unchanged", "reuse"}]
    print(json.dumps({"ok": True, "dryRun": args.dry_run, "root": args.root, "node": args.node,
                      "changed": len(changed), "actions": actions}, ensure_ascii=False))
    if args.dry_run and changed:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
