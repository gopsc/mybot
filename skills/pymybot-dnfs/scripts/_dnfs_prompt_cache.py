"""Fetch dnfs Agent prompt layers and write the local read-only prompt cache."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets

from _dnfs_client import QsontNotesClient, QsontNotesError
from pymybot.prompt_dnfs import MAX_LAYER_BYTES, prompt_cache_path

_PREFIX = re.compile(r"^\s*(\d{1,6})")


def _normalise_specs(node_spec) -> list[str]:
    specs = [node_spec] if isinstance(node_spec, str) else list(node_spec or [])
    specs = [str(spec).strip() for spec in specs if str(spec).strip()]
    if not specs:
        raise QsontNotesError("dnfs prompt node is empty")
    return specs


def _normalise_root(root):
    if root is None:
        return None
    if isinstance(root, bool):
        return root
    if isinstance(root, int):
        return root
    text = str(root).strip()
    if not text:
        return None
    return int(text) if text.isdigit() else text


def _root_id(client, root):
    root = _normalise_root(root)
    if root is None:
        return None
    if isinstance(root, int):
        return root
    for node in client.iter_children(0):
        if node.get("title") == root:
            return int(node["id"])
    raise QsontNotesError(f"dnfs root title {root!r} not found under pid 0")


def _resolve_node(client, spec, root_id):
    text = str(spec).strip()
    if not text:
        raise QsontNotesError("dnfs prompt node is empty")
    if text.isdigit():
        return int(text)
    segments = [part for part in re.split(r"\s*->\s*|/", text) if part]
    if not segments:
        raise QsontNotesError("dnfs prompt node is empty")

    def walk(pid, index):
        if index == len(segments):
            return pid
        for node in client.iter_children(pid):
            if node.get("title") != segments[index]:
                continue
            try:
                return walk(int(node["id"]), index + 1)
            except LookupError:
                continue
        raise LookupError(segments[index])

    starts = [root_id] if root_id else []
    starts.append(0)
    first = None
    for start in starts:
        try:
            return walk(start, 0)
        except LookupError as exc:
            first = first or exc
    if first is not None:
        raise QsontNotesError(f"dnfs prompt path {text!r}: segment {first.args[0]!r} not found")
    raise QsontNotesError(f"dnfs prompt path {text!r} not found")


def fetch_prompt_cache(client: QsontNotesClient, node_spec, root=None) -> dict:
    """Read the numbered prompt layers under each node into a cache payload."""
    specs = _normalise_specs(node_spec)
    root_id = _root_id(client, root)
    node_ids = [_resolve_node(client, spec, root_id) for spec in specs]
    layers = []
    for slot, node_id in enumerate(node_ids):
        seen = set()
        found = False
        for child in client.iter_children(node_id):
            title = child.get("title") or ""
            match = _PREFIX.match(title)
            if match is None:
                continue
            found = True
            number = str(int(match.group(1)))
            identity = number if slot == 0 else f"{slot}:{number}"
            if identity in seen:
                raise QsontNotesError(f"duplicate prompt layer id {identity} in dnfs node {node_id}")
            seen.add(identity)
            raw = client.get_note_content(int(child["id"]))
            sp_type, payload = QsontNotesClient.decode_payload(raw)
            if sp_type is None:
                text = payload
            elif sp_type == "code" and isinstance(payload, dict):
                text = payload.get("code", "")
            else:
                raise QsontNotesError(f"prompt node {title!r} must be plain text or a code envelope")
            if len(text.encode("utf-8")) > MAX_LAYER_BYTES:
                raise QsontNotesError(f"prompt node {title!r} exceeds {MAX_LAYER_BYTES} bytes")
            layers.append({
                "slot": slot, "number": number, "file": title,
                "node_id": int(child["id"]), "pid": int(child["pid"]),
                "sp_type": sp_type, "content": text,
            })
        if not found:
            raise QsontNotesError(f"dnfs prompt node {node_id} has no numbered layer children")
    return {
        "version": 1,
        "nodes": specs,
        "root": _normalise_root(root),
        "node_ids": node_ids,
        "layers": layers,
    }


def store_prompt_cache(config, node_spec, root, payload: dict) -> Path:
    """Atomically write one prompt cache file expected by DnfsPromptLibrary."""
    path = prompt_cache_path(config, node_spec, root=root)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    try:
        with temporary.open("wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
    return path
