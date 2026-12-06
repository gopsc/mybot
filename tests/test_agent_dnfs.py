"""Tests for the Agent-side dnfs tools (routing, validation, CRUD wiring).

Uses an injected stub client so no network is involved; the QsontNotesClient
HTTP behaviour is covered by test_qsont_notes.py.
"""
from __future__ import annotations

import asyncio
import json

import pytest

pytest.importorskip("pydantic_ai")

from pymybot.agent import (
    AgentConfig,
    AgentSession,
    DNFS_WRITE_TOOLS,
    _dnfs_check_text,
)


class _StubClient:
    def __init__(self, token="tok"):
        self.token = token
        self.calls = []

    def iter_children(self, pid=0):
        return [
            {"id": 1, "title": "a.mt", "child_count": 0, "sp_type": "code",
             "is_public": 1, "everyone_editable": 0, "can_operate": True},
            {"id": 2, "title": "grp", "child_count": 3, "sp_type": None},
        ]

    @staticmethod
    def decode_payload(content):
        if isinstance(content, str) and content.lstrip().startswith('{"_sp"'):
            doc = json.loads(content)
            return doc["_sp"], doc
        return None, content

    def get_note_content(self, node_id):
        return '{"_sp":"code","code":"print(1)\\n"}'

    def add_note(self, pid, title, content, **kw):
        self.calls.append(("add", pid, title, kw))
        return {"success": True}

    def update_note(self, node_id, pid, title, content, **kw):
        self.calls.append(("update", node_id, pid, title, kw))
        return {"success": True}

    def delete_note(self, node_id):
        self.calls.append(("delete", node_id))
        return {"success": True}


def make_session(client):
    session = object.__new__(AgentSession)
    session.config = AgentConfig(enable_dnfs=True)
    session._dnfs = client
    return session


def test_dnfs_list_and_read():
    session = make_session(_StubClient())
    listed = session._dnfs_invoke("dnfs_list", {"pid": 0})
    assert {c["title"] for c in listed["children"]} == {"a.mt", "grp"}
    read = session._dnfs_invoke("dnfs_read", {"id": 1})
    assert read == {"id": 1, "sp_type": "code", "content": "print(1)\n"}


def test_dnfs_write_requires_login():
    session = make_session(_StubClient(token=None))
    with pytest.raises(ValueError, match="require login"):
        session._dnfs_invoke("dnfs_add", {"pid": 0, "title": "x", "content": "y"})


def test_dnfs_crud_calls_client():
    client = _StubClient()
    session = make_session(client)
    session._dnfs_invoke("dnfs_add", {"pid": 2, "title": "new.mt", "content": "x", "is_public": True})
    session._dnfs_invoke("dnfs_update", {"id": 1, "pid": 2, "title": "a.mt", "content": "y"})
    session._dnfs_invoke("dnfs_delete", {"id": 1})
    assert [c[0] for c in client.calls] == ["add", "update", "delete"]


def test_dnfs_call_marks_write_executed():
    client = _StubClient()
    session = make_session(client)
    read = asyncio.run(session._dnfs_call("dnfs_read", {"id": 1}))
    assert read["ok"] is True and read["executed"] is False
    write = asyncio.run(session._dnfs_call("dnfs_add", {"pid": 0, "title": "t", "content": "c"}))
    assert write["ok"] is True and write["executed"] is True


def test_dnfs_title_and_body_bounds():
    with pytest.raises(ValueError, match="title"):
        _dnfs_check_text("", "body")
    with pytest.raises(ValueError, match="title"):
        _dnfs_check_text("x" * 256, "body")
    _dnfs_check_text("ok", "body")  # does not raise


def test_write_tools_membership():
    assert DNFS_WRITE_TOOLS == {"dnfs_add", "dnfs_update", "dnfs_delete"}


def test_error_reason_sanitizes_and_truncates():
    from pymybot.agent_executor import _error_reason
    assert _error_reason(ValueError("  a\n\tb  ")) == "a b"
    assert len(_error_reason(Exception("x" * 1000))) <= 300


def test_executor_debug_flag_default_off(tmp_path):
    from pymybot.agent_executor import RobotExecutor
    ex = RobotExecutor(str(tmp_path / "r.sql"), scripts_dir=str(tmp_path))
    assert ex._debug_tool_errors is False
    ex2 = RobotExecutor(str(tmp_path / "r.sql"), scripts_dir=str(tmp_path), debug_tool_errors=True)
    assert ex2._debug_tool_errors is True
