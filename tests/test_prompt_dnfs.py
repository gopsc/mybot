"""Tests for the dnfs-backed Agent prompt library (in-memory, no hash checks)."""
from __future__ import annotations

import json

import pytest

from pymybot.prompt_dnfs import DnfsPromptLibrary
from pymybot.security import SecurityError


def _code(text):
    return json.dumps({"_sp": "code", "code": text}, ensure_ascii=False)


class _Stub:
    def __init__(self):
        self.token = "tok"
        self.calls = []
        self.children = [
            (1, 0, "000_safety_prefix.md", _code("SAFETY PREFIX")),
            (2, 0, "010_core.md", _code("CORE")),
            (3, 0, "097_soul.md", "SOUL PLAIN"),
            (4, 0, "098_user.md", _code("USER")),
            (5, 0, "099_stats.md", _code("STATS")),
            (6, 0, "100_safety_suffix.md", _code("SAFETY SUFFIX")),
        ]

    def iter_children(self, pid=0):
        return [{"id": i, "pid": p, "title": t, "child_count": 0, "sp_type": None}
                for (i, p, t, _c) in self.children]

    def get_note_content(self, node_id):
        for (i, _p, _t, content) in self.children:
            if i == node_id:
                return content
        raise KeyError(node_id)

    def update_note(self, node_id, pid, title, content):
        self.calls.append((node_id, pid, title, content))
        return {"success": True}


def test_loads_and_orders_by_number():
    lib = DnfsPromptLibrary("999", client=_Stub())
    assert [layer["id"] for layer in lib.layers] == ["0", "10", "97", "98", "99", "100"]
    text = lib.compose().text
    positions = [text.index(f"PROMPT LAYER {i}") for i in ("0", "10", "97", "98", "99", "100")]
    assert positions == sorted(positions)
    assert "SOUL PLAIN" in text  # a plain (non-envelope) layer renders too


def test_update_is_in_memory_then_flushed():
    stub = _Stub()
    lib = DnfsPromptLibrary("999", client=stub)
    result = lib.update("97", "NEW SOUL", actor="agent", reason="test")
    assert result["new_hash"] != result["old_hash"]
    assert "NEW SOUL" in lib.compose().text
    assert stub.calls == []  # nothing written to the cloud during the run
    results = lib.flush()
    assert results == [{"layer": "97", "ok": True}]
    assert stub.calls == [(3, 0, "097_soul.md", "NEW SOUL")]


def test_flush_preserves_code_envelope():
    stub = _Stub()
    lib = DnfsPromptLibrary("999", client=stub)
    lib.update("10", "NEW CORE", actor="operator", reason="test")
    lib.flush()
    node_id, pid, title, body = stub.calls[-1]
    assert (node_id, pid, title) == (2, 0, "010_core.md")
    assert json.loads(body) == {"_sp": "code", "code": "NEW CORE"}


def test_flush_without_login_reports_error():
    stub = _Stub()
    stub.token = None  # not logged in and no username configured
    lib = DnfsPromptLibrary("999", client=stub)
    lib.update("97", "NEW", actor="agent", reason="test")
    results = lib.flush()
    assert results and not results[0]["ok"] and stub.calls == []


def test_stale_expected_hash_rejected():
    lib = DnfsPromptLibrary("999", client=_Stub())
    with pytest.raises(SecurityError, match="stale"):
        lib.update("97", "X", actor="agent", reason="test", expected_hash="0" * 64)


def test_actor_permissions():
    lib = DnfsPromptLibrary("999", client=_Stub())
    with pytest.raises(SecurityError, match="not permitted"):
        lib.update("0", "X", actor="agent", reason="test")

class _TreeStub:
    def __init__(self):
        self.token = "tok"
        self.calls = []
        self.by_pid = {0: [(1, "mybot"), (2, "mybot")], 1: [], 2: [(3, "qing")],
                       3: [(4, "spider_prompts")], 4: [(10, "010_core.md")]}

    def iter_children(self, pid=0):
        return [{"id": i, "pid": pid, "title": t, "child_count": len(self.by_pid.get(i, []))}
                for (i, t) in self.by_pid.get(pid, [])]

    def get_note_content(self, node_id):
        if node_id == 10:
            return _code("CORE")
        raise KeyError(node_id)

    def update_note(self, *args):
        self.calls.append(args)
        return {"success": True}


def test_duplicate_title_backtracks_to_qing_branch():
    lib = DnfsPromptLibrary("mybot -> qing -> spider_prompts", client=_TreeStub())
    assert lib.node_id == 4
    assert [layer["id"] for layer in lib.layers] == ["10"]

class _NodesStub:
    """Two nodes under one root, each holding the layers it is given."""

    def __init__(self, nodes):
        self.token = "tok"
        self.by_pid = {0: [(1, "shared"), (2, "own")]}
        self.content = {}
        self._next = 10
        for pid, layers in ((1, nodes[0]), (2, nodes[1])):
            self.by_pid[pid] = []
            for title, text in layers:
                self.by_pid[pid].append((self._next, title))
                self.content[self._next] = text
                self._next += 1

    def iter_children(self, pid=0):
        return [{"id": i, "pid": pid, "title": t, "child_count": len(self.by_pid.get(i, []))}
                for (i, t) in self.by_pid.get(pid, [])]

    def get_note_content(self, node_id):
        return self.content[node_id]

    def update_note(self, *args):
        return {"success": True}


def test_a_node_numbered_outside_the_order_composes_every_layer():
    """A dnfs node owns its numbering, so 001..006 is a valid set of layers.

    The order names the slots a bundled manifest uses; a node written against
    its own numbering used to contribute nothing because none of its numbers
    happened to be a slot name.
    """
    stub = _NodesStub([[("001-identity.md", "first")], [("002-attention.md", "second")]])
    lib = DnfsPromptLibrary(["shared", "own"], client=stub)
    # The second node's copy is namespaced, as for any shared layer.
    assert [layer["id"] for layer in lib.layers] == ["1", "1:2"]
    out = lib.compose()
    assert out.sections == ["1", "2"]
    assert out.text.index("first") < out.text.index("second")


def test_a_number_between_named_slots_lands_between_them():
    """A number the order does not name sits by value among the ones it does,
    so 11..13 follow 10 rather than trailing every named slot."""
    stub = _NodesStub([[("10-core.md", "core"), ("11-extra.md", "extra"),
                        ("97-style.md", "style")], [("12-more.md", "more")]])
    lib = DnfsPromptLibrary(["shared", "own"], client=stub)
    assert lib.compose().sections == ["10", "11", "12", "97"]


def test_two_nodes_holding_the_same_layer_both_contribute():
    stub = _NodesStub([[("10-identity.md", "shared text")], [("10-identity.md", "own text")]])
    lib = DnfsPromptLibrary(["shared", "own"], client=stub)
    # The second node's copy is namespaced, so neither is rejected as duplicate.
    assert [layer["id"] for layer in lib.layers] == ["10", "1:10"]
    text = lib.compose().text
    assert text.index("shared text") < text.index("own text")
