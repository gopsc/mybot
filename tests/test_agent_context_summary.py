"""Offline tests for provider-agnostic context summarization (方案 C).

Uses a FunctionModel so summarization is deterministic and needs no provider.
The summary turn carries a ``CompactionPart`` in a ``ModelRequest`` and the
existing turn-based prune remains the fallback when summarization fails.
"""
import asyncio
import threading

import pytest

pytest.importorskip("pydantic_ai")

from pydantic_ai import models
from pydantic_ai.messages import CompactionPart, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.function import FunctionModel

import pymybot.agent as agent_module
from pymybot.agent import AgentConfig, AgentSession, AgentConfigurationError


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", False)
    monkeypatch.setenv("MYBOT_SESSION_LOG", "0")


class FakeExecutor:
    def __init__(self):
        self.stop_event = threading.Event()
        self.closed = False

    async def start(self, *, deadline=None):
        return {"robot": "test", "hardware": [{"name": "dev", "type": "dummy"}]}

    async def call(self, name, arguments, *, timeout):
        return {"ok": True, "executed": False, "state": "completed", "data": {}}

    def cancel(self):
        self.stop_event.set()

    async def close(self):
        self.closed = True


class _Model:
    """FunctionModel that distinguishes the summary request from main requests."""

    def __init__(self, summary_text="SUMMARY_TEXT", summary_error=None):
        self.summary_text = summary_text
        self.summary_error = summary_error
        self.summaries = 0
        self.mains = 0

    @staticmethod
    def _is_summary(messages):
        for message in messages:
            for part in getattr(message, "parts", ()):
                if isinstance(part, UserPromptPart) and "--- TRANSCRIPT ---" in str(part.content):
                    return True
        return False

    def model(self):
        async def respond(messages, info):
            if self._is_summary(messages):
                self.summaries += 1
                if self.summary_error is not None:
                    raise self.summary_error
                return ModelResponse(parts=[TextPart(self.summary_text)])
            self.mains += 1
            return ModelResponse(parts=[TextPart(f"done-{self.mains}")])

        return FunctionModel(respond)


def _drive_three_turns(monkeypatch, harness, config):
    """Accumulate two turns, then force summarization on the third request.

    1000 tokens per message with input_limit 4096: the second turn still fits
    (3 messages -> 3000) while the third (5 messages -> 5000) exceeds it, so the
    oldest complete turn is summarized instead of pruned.
    """
    monkeypatch.setattr(agent_module, "estimate_request_tokens",
                        lambda request_context: 1000 * len(request_context.messages))
    session = AgentSession(FakeExecutor(), harness.model(), config)

    async def scenario():
        try:
            await session.ask("old1")
            await session.ask("old2")
            result = await session.ask("old3")
            return result, session.turns
        finally:
            await session.close()

    return asyncio.run(scenario())


def _user_prompts(turns):
    prompts = []
    for turn in turns:
        for message in turn:
            for part in getattr(message, "parts", ()):
                if isinstance(part, UserPromptPart):
                    prompts.append(part.content)
    return prompts


def _compaction_parts(turns):
    return [part for turn in turns for message in turn
            for part in getattr(message, "parts", ()) if isinstance(part, CompactionPart)]


def test_summarizes_oldest_turns_and_keeps_recent(monkeypatch):
    harness = _Model()
    config = AgentConfig(max_context_tokens=8192, context_reserve_tokens=0,
                         context_summarize=True, summary_keep_recent_turns=1)
    result, turns = _drive_three_turns(monkeypatch, harness, config)

    assert result["output"] == "done-3"
    assert harness.summaries == 1
    # [summary turn, retained turn2, current turn3]
    assert len(turns) == 3
    parts = _compaction_parts(turns)
    assert parts and parts[0].content == "SUMMARY_TEXT"
    assert parts[0].metadata["kind"] == "context_summary"


def test_summarized_turns_drop_old_user_text(monkeypatch):
    harness = _Model()
    config = AgentConfig(max_context_tokens=8192, context_reserve_tokens=0,
                         context_summarize=True, summary_keep_recent_turns=1)
    _, turns = _drive_three_turns(monkeypatch, harness, config)

    prompts = _user_prompts(turns)
    assert "old1" not in prompts  # summarized away
    assert "old2" in prompts      # retained verbatim
    assert "old3" in prompts      # current turn
    assert harness.summaries == 1


def test_summary_failure_falls_back_to_prune(monkeypatch):
    harness = _Model(summary_error=RuntimeError("boom"))
    config = AgentConfig(max_context_tokens=8192, context_reserve_tokens=0,
                         context_summarize=True, summary_keep_recent_turns=1)
    result, turns = _drive_three_turns(monkeypatch, harness, config)

    # The turn still completes; no CompactionPart is introduced and prune dropped
    # the older turns instead. No exception escapes.
    assert result["output"] == "done-3"
    assert harness.summaries == 1  # attempted once
    assert _compaction_parts(turns) == []


def test_default_config_never_summarizes(monkeypatch):
    harness = _Model()
    config = AgentConfig(max_context_tokens=8192, context_reserve_tokens=0,
                         summary_keep_recent_turns=1)  # context_summarize defaults False
    result, turns = _drive_three_turns(monkeypatch, harness, config)

    assert result["output"] == "done-3"
    assert harness.summaries == 0
    assert _compaction_parts(turns) == []


def test_summary_configuration_is_validated():
    with pytest.raises(AgentConfigurationError, match="context_summarize requires max_context_tokens"):
        AgentConfig(context_summarize=True)
    with pytest.raises(AgentConfigurationError, match="context_summarize must be a boolean"):
        AgentConfig(max_context_tokens=8192, context_summarize="yes")
    with pytest.raises(AgentConfigurationError, match="summary_target_tokens"):
        AgentConfig(max_context_tokens=8192, context_summarize=True, summary_target_tokens=50)
    with pytest.raises(AgentConfigurationError, match="summary_keep_recent_turns"):
        AgentConfig(max_context_tokens=8192, context_summarize=True, summary_keep_recent_turns=99)
    with pytest.raises(AgentConfigurationError, match="summary_max_per_turn"):
        AgentConfig(max_context_tokens=8192, context_summarize=True, summary_max_per_turn=0)
    assert AgentConfig(max_context_tokens=8192, context_summarize=True).summary_target_tokens == 1024
