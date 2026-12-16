"""Regression tests: the Agent has no built-in dnfs operation tools.

dnfs access for the Agent now goes through the operator-provided
``pymybot-dnfs`` skill (documentation plus executable ``scripts/`` helpers);
the scripts themselves are covered by ``test_dnfs_skill_scripts.py``.
"""
from __future__ import annotations

import dataclasses
import inspect
from pathlib import Path

import pytest

pytest.importorskip("pydantic_ai")

from pymybot import agent  # noqa: E402
from pymybot.agent import AgentConfig, AgentSession, make_agent  # noqa: E402


def test_no_direct_dnfs_tool_constants_or_methods():
    assert not hasattr(agent, "DNFS_TOOLS")
    assert not hasattr(agent, "DNFS_WRITE_TOOLS")
    assert not hasattr(agent, "_dnfs_check_text")
    for name in ("_dnfs_client", "_dnfs_invoke", "_dnfs_call"):
        assert not hasattr(AgentSession, name)
    assert "enable_dnfs" not in {field.name for field in dataclasses.fields(AgentConfig)}
    assert "enable_dnfs" not in inspect.signature(make_agent).parameters


def test_cli_rejects_enable_dnfs_flag():
    from pymybot.cli import UsageError, parse_args

    with pytest.raises(UsageError, match="--enable-dnfs"):
        parse_args(["agent", "--robot", "x.sql", "--task", "hi", "--enable-dnfs"])


def test_dnfs_operations_live_in_skill_scripts():
    scripts = Path(__file__).resolve().parents[1] / "skills" / "pymybot-dnfs" / "scripts"
    for name in ("dnfs_inspect.py", "dnfs_pull.py", "dnfs_push.py", "dnfs_prepare.py", "dnfs_prompts.py"):
        assert (scripts / name).is_file()
