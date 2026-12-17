"""Tests for the cache-backed Agent prompt library (in-memory, no hash checks)."""
from __future__ import annotations

import json

import pytest

from pymybot.prompt_dnfs import DnfsPromptLibrary, prompt_cache_path
from pymybot.security import SecurityError
from pymybot.source import DnfsConfig


def _code(text):
    return {"_sp": "code", "content": text}


def _payload(nodes, layers, node_ids=None, root=None):
    return {
        "version": 1,
        "nodes": list(nodes),
        "root": root,
        "node_ids": list(node_ids or [4] * len(nodes)),
        "layers": layers,
    }


def _layer(slot, number, file, content, *, sp_type="code", node_id=10, pid=4):
    return {"slot": slot, "number": str(number), "file": file, "node_id": node_id,
            "pid": pid, "sp_type": sp_type, "content": content}


def write_cache(tmp_path, nodes, payload, *, root=None, config=None):
    config = config or DnfsConfig(cache_root=tmp_path)
    path = prompt_cache_path(config, nodes, root=root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return config, path


def test_loads_and_orders_by_number(tmp_path):
    layers = [
        _layer(0, "0", "000_safety_prefix.md", "SAFETY PREFIX"),
        _layer(0, "10", "010_core.md", "CORE"),
        _layer(0, "97", "097_soul.md", "SOUL PLAIN", sp_type=None),
        _layer(0, "98", "098_user.md", "USER"),
        _layer(0, "99", "099_stats.md", "STATS"),
        _layer(0, "100", "100_safety_suffix.md", "SAFETY SUFFIX"),
    ]
    config, _ = write_cache(tmp_path, "999", _payload(["999"], layers))
    lib = DnfsPromptLibrary("999", config=config)
    assert [layer["id"] for layer in lib.layers] == ["0", "10", "97", "98", "99", "100"]
    text = lib.compose().text
    positions = [text.index(f"PROMPT LAYER {i}") for i in ("0", "10", "97", "98", "99", "100")]
    assert positions == sorted(positions)
    assert "SOUL PLAIN" in text  # a plain (non-envelope) layer renders too


def test_missing_cache_mentions_skill_script(tmp_path):
    config = DnfsConfig(cache_root=tmp_path)
    with pytest.raises(SecurityError, match="dnfs_prompts.py"):
        DnfsPromptLibrary("999", config=config)


def test_update_is_in_memory_only_and_never_writes_cache(tmp_path):
    layers = [_layer(0, "97", "097_soul.md", "OLD SOUL", sp_type=None)]
    config, path = write_cache(tmp_path, "999", _payload(["999"], layers))
    before = path.read_text(encoding="utf-8")
    lib = DnfsPromptLibrary("999", config=config)
    result = lib.update("97", "NEW SOUL", actor="agent", reason="test")
    assert result["new_hash"] != result["old_hash"]
    assert "NEW SOUL" in lib.compose().text
    assert not hasattr(lib, "flush")
    assert path.read_text(encoding="utf-8") == before


def test_stale_expected_hash_rejected(tmp_path):
    layers = [_layer(0, "97", "097_soul.md", "OLD SOUL", sp_type=None)]
    config, _ = write_cache(tmp_path, "999", _payload(["999"], layers))
    lib = DnfsPromptLibrary("999", config=config)
    with pytest.raises(SecurityError, match="stale"):
        lib.update("97", "X", actor="agent", reason="test", expected_hash="0" * 64)


def test_actor_permissions(tmp_path):
    layers = [_layer(0, "0", "000_safety.md", "SAFETY"), _layer(0, "10", "010_core.md", "CORE")]
    config, _ = write_cache(tmp_path, "999", _payload(["999"], layers))
    lib = DnfsPromptLibrary("999", config=config)
    with pytest.raises(SecurityError, match="not permitted"):
        lib.update("0", "X", actor="agent", reason="test")
    with pytest.raises(SecurityError, match="not permitted"):
        lib.update("10", "X", actor="agent", reason="test")
    assert lib.update("10", "Y", actor="operator", reason="test")["new_hash"]


def test_invalid_cache_duplicate_layer_rejected(tmp_path):
    layers = [_layer(0, "10", "010_a.md", "A"), _layer(0, "10", "010_b.md", "B")]
    config, _ = write_cache(tmp_path, "999", _payload(["999"], layers))
    with pytest.raises(SecurityError, match="duplicate prompt layer"):
        DnfsPromptLibrary("999", config=config)


def test_invalid_cache_missing_slot_layers_rejected(tmp_path):
    layers = [_layer(0, "10", "010_a.md", "A")]
    config, _ = write_cache(tmp_path, ["shared", "own"], _payload(["shared", "own"], layers, node_ids=[1, 2]))
    with pytest.raises(SecurityError, match="has no numbered layers"):
        DnfsPromptLibrary(["shared", "own"], config=config)


def test_a_node_numbered_outside_the_order_composes_every_layer(tmp_path):
    layers = [
        _layer(0, "1", "001-identity.md", "first", sp_type=None),
        _layer(1, "2", "002-attention.md", "second", sp_type=None),
    ]
    config, _ = write_cache(tmp_path, ["shared", "own"],
                            _payload(["shared", "own"], layers, node_ids=[1, 2]))
    lib = DnfsPromptLibrary(["shared", "own"], config=config)
    assert [layer["id"] for layer in lib.layers] == ["1", "1:2"]
    out = lib.compose()
    assert out.sections == ["1", "2"]
    assert out.text.index("first") < out.text.index("second")


def test_a_number_between_named_slots_lands_between_them(tmp_path):
    layers = [
        _layer(0, "10", "10-core.md", "core"),
        _layer(0, "11", "11-extra.md", "extra"),
        _layer(0, "97", "97-style.md", "style"),
        _layer(1, "12", "12-more.md", "more"),
    ]
    config, _ = write_cache(tmp_path, ["shared", "own"],
                            _payload(["shared", "own"], layers, node_ids=[1, 2]))
    lib = DnfsPromptLibrary(["shared", "own"], config=config)
    assert lib.compose().sections == ["10", "11", "12", "97"]


def test_two_nodes_holding_the_same_layer_both_contribute(tmp_path):
    layers = [
        _layer(0, "10", "10-identity.md", "shared text"),
        _layer(1, "10", "10-identity.md", "own text"),
    ]
    config, _ = write_cache(tmp_path, ["shared", "own"],
                            _payload(["shared", "own"], layers, node_ids=[1, 2]))
    lib = DnfsPromptLibrary(["shared", "own"], config=config)
    assert [layer["id"] for layer in lib.layers] == ["10", "1:10"]
    text = lib.compose().text
    assert text.index("shared text") < text.index("own text")


def test_cache_key_includes_root(tmp_path):
    config = DnfsConfig(cache_root=tmp_path)
    first = prompt_cache_path(config, "prompts", root=1044)
    second = prompt_cache_path(config, "prompts", root="mybot")
    assert first != second
    assert first.parent == second.parent
    assert first.name.endswith(".json")
