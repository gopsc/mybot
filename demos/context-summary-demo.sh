#!/bin/sh
# Demo: provider-agnostic context summarization (方案 C).
#
# It drives a lightweight AgentSession with an offline FunctionModel so no API
# key or network is needed. When the estimated request would exceed
# --max-context-tokens, the oldest complete turns are summarized into a single
# CompactionPart (readable text) instead of being dropped outright; plain
# turn-pruning remains the fallback.
#
# Run from the repo root:   sh demos/context-summary-demo.sh
set -e

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
PY=${PYTHON:-python3}
command -v "$PY" >/dev/null 2>&1 || PY=python

# This checkout may not ship the runtime prompt bundle at the repo root (it was
# migrated to dnfs); fall back to the test fixture bundle, exactly like conftest.
if [ ! -f "$ROOT/prompts/000_safety_prefix.md" ] && [ -d "$ROOT/tests/fixtures/prompts" ]; then
    export PYMB_PROMPTS_BUNDLE="$ROOT/tests/fixtures/prompts"
fi
export MYBOT_HOME="${MYBOT_HOME:-$(mktemp -d)}"
export MYBOT_SESSION_LOG=0

PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}" "$PY" - <<'PY'
import asyncio
import threading

from pydantic_ai import models
from pydantic_ai.messages import CompactionPart, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.function import FunctionModel

models.ALLOW_MODEL_REQUESTS = False
import os
os.environ["MYBOT_SESSION_LOG"] = "0"

import pymybot.agent as agent_module
from pymybot.agent import AgentConfig, AgentSession

# Estimate 1000 tokens per message so the third request overflows a 4096 budget.
agent_module.estimate_request_tokens = lambda request_context: 1000 * len(request_context.messages)


class FakeExecutor:
    def __init__(self):
        self.stop_event = threading.Event()

    async def start(self, *, deadline=None):
        return {"robot": "demo", "hardware": [{"name": "led", "type": "Relay"}]}

    async def call(self, name, arguments, *, timeout):
        return {"ok": True, "executed": False, "state": "completed", "data": {}}

    def cancel(self):
        self.stop_event.set()

    async def close(self):
        pass


class DemoModel:
    def __init__(self):
        self.summaries = 0
        self.mains = 0

    @staticmethod
    def _is_summary(messages):
        for message in messages:
            for part in getattr(message, "parts", ()):
                if isinstance(part, UserPromptPart) and "--- TRANSCRIPT ---" in str(part.content):
                    return True
        return False

    def build(self):
        async def respond(messages, info):
            if self._is_summary(messages):
                self.summaries += 1
                return ModelResponse(parts=[TextPart(
                    "Summary: operator asked for status; LED relay reported OK.")])
            self.mains += 1
            return ModelResponse(parts=[TextPart(f"done-{self.mains}")])

        return FunctionModel(respond)


def describe(turns):
    for index, turn in enumerate(turns):
        kinds = []
        for message in turn:
            for part in getattr(message, "parts", ()):
                kind = getattr(part, "part_kind", type(part).__name__)
                extra = ""
                if isinstance(part, CompactionPart):
                    extra = f" -> {part.content!r}"
                elif isinstance(part, UserPromptPart):
                    extra = f" -> {part.content!r}"
                kinds.append(kind + extra)
        print(f"  turn[{index}] ({len(turn)} msgs): " + " | ".join(kinds))


async def main():
    harness = DemoModel()
    config = AgentConfig(
        max_context_tokens=8192,
        context_reserve_tokens=0,
        context_summarize=True,
        summary_keep_recent_turns=1,
    )
    session = AgentSession(FakeExecutor(), harness.build(), config)
    try:
        for prompt in ("old1", "old2", "old3"):
            result = await session.ask(prompt)
            print(f"ask({prompt!r}) -> {result['output']}   "
                  f"(summaries={harness.summaries}, turns={len(session.turns)})")
        print("\nFinal retained history:")
        describe(session.turns)
        print(f"\nsummary requests issued: {harness.summaries}")
    finally:
        await session.close()


asyncio.run(main())
PY
