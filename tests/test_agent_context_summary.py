"""Offline tests for provider-agnostic context summarization (方案 C).

Uses a FunctionModel so summarization is deterministic and needs no provider.
The summary turn carries a ``CompactionPart`` in a ``ModelRequest`` and the
existing turn-based prune remains the fallback when summarization fails.
"""
import asyncio
from dataclasses import replace
from io import BytesIO
import json
import random
from types import SimpleNamespace
import threading

import pytest

pytest.importorskip("pydantic_ai")

from PIL import Image
from pydantic_ai import models
from pydantic_ai.messages import (BinaryContent, CompactionPart, ModelRequest, ModelResponse, TextPart,
                                  ToolCallPart, ToolReturnPart, UserPromptPart)
from pydantic_ai.models.function import DeltaToolCall, FunctionModel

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


def _receipt_tokens(request_context):
    return sum(len(part.content) for message in request_context.messages
               for part in getattr(message, "parts", ())
               if isinstance(part, ToolReturnPart) and isinstance(part.content, str))


def _inflight_context(sizes=(3000, 3000, 3000)):
    message = ModelRequest(parts=[
        ToolReturnPart(tool_name=f"tool{index}", content="x" * size, tool_call_id=str(index))
        for index, size in enumerate(sizes)])
    ctx = SimpleNamespace(messages=[message])
    request_context = SimpleNamespace(messages=[message], model_settings={"max_tokens": 4096})
    return ctx, request_context


def test_compacts_inflight_tool_receipts(monkeypatch):
    monkeypatch.setattr(agent_module, "estimate_request_tokens", _receipt_tokens)
    config = AgentConfig(max_context_tokens=12000, context_reserve_tokens=0,
                         context_summarize=True)
    session = AgentSession(FakeExecutor(), _Model().model(), config)
    ctx, request_context = _inflight_context()

    fitted = asyncio.run(session._fit_context(ctx, request_context))

    assert _receipt_tokens(fitted) <= 7904
    assert "omitted to fit context budget" in ctx.messages[0].parts[0].content
    assert ctx.messages[0].parts[1].content == "x" * 3000
    assert ctx.messages[0].parts[2].content == "x" * 3000


def test_compacts_detached_tool_attachment_without_removing_user_photo():
    config = AgentConfig(max_context_tokens=64000, context_reserve_tokens=4096,
                         context_summarize=True)
    session = AgentSession(FakeExecutor(), _Model().model(), config)
    original = BinaryContent(data=b"user-photo", media_type="image/png")
    frame = agent_module._attachments([{"data": b"x" * 140_000, "media_type": "image/png"}])[0]
    mixed = ModelRequest(parts=[UserPromptPart(["inspect this", original, frame])])
    request = SimpleNamespace(messages=[mixed], model_settings={"max_tokens": 4096},
                              model_request_parameters=SimpleNamespace(
                                  instruction_parts=[], function_tools=[], output_tools=[],
                                  native_tools=[], prompted_output_template=None))
    assert agent_module.estimate_request_tokens(request) > 55808
    fitted = asyncio.run(session._fit_context(SimpleNamespace(messages=[]), request))
    assert agent_module.estimate_request_tokens(fitted) <= 55808
    assert fitted.messages[0].parts[0].content[:2] == ["inspect this", original]
    assert frame not in fitted.messages[0].parts[0].content


def test_compacts_recent_receipt_when_request_and_history_differ():
    config = AgentConfig(max_context_tokens=64000, context_reserve_tokens=4096,
                         context_summarize=True)
    session = AgentSession(FakeExecutor(), _Model().model(), config)
    status = {"ok": True, "executed": True, "state": "completed"}
    receipt = ToolReturnPart(tool_name="run_action_script", tool_call_id="action",
                             content={**status, "data": "x" * 174_000})
    action = ModelRequest(parts=[receipt])
    prompt = ModelRequest(parts=[UserPromptPart("continue without replaying the action")])
    live = SimpleNamespace(messages=[action])
    request = SimpleNamespace(messages=[prompt, ModelRequest(parts=[receipt])],
                              model_settings={"max_tokens": 4096},
                              model_request_parameters=SimpleNamespace(
                                  instruction_parts=[], function_tools=[], output_tools=[],
                                  native_tools=[], prompted_output_template=None))
    assert agent_module.estimate_request_tokens(request) > 55808

    fitted = asyncio.run(session._fit_context(live, request))

    assert agent_module.estimate_request_tokens(fitted) <= 55808
    assert fitted.messages[0] is prompt
    compact = fitted.messages[1].parts[0]
    assert compact.tool_call_id == "action"
    assert {key: compact.content[key] for key in status} == status
    assert "data" not in compact.content
    assert action.parts[0] is compact


def test_small_receipts_cover_remaining_budget_after_image_compaction():
    config = AgentConfig(max_context_tokens=64000, context_reserve_tokens=4096,
                         context_summarize=True)
    session = AgentSession(FakeExecutor(), _Model().model(), config)
    status = {"ok": True, "executed": True, "state": "completed"}
    returns = [ToolReturnPart(tool_name="run_action_script", tool_call_id=str(i),
                              content={**status, "data": "x" * 530}) for i in range(4)]
    frame = agent_module._attachments([{"data": b"x" * 10_000, "media_type": "image/png"}])[0]
    attachment = UserPromptPart([frame])
    message = ModelRequest(parts=[*returns, attachment])
    params = SimpleNamespace(instruction_parts=[SimpleNamespace(content="")], function_tools=[],
                             output_tools=[], native_tools=[], prompted_output_template=None)
    request = SimpleNamespace(messages=[message], model_settings={"max_tokens": 4096},
                              model_request_parameters=params)
    message.parts[-1] = UserPromptPart([
        "[tool result omitted to fit context budget: tool_attachment, 10000 bytes; image attachment omitted]"])
    params.instruction_parts[0].content = "x" * (3 * (56068 - agent_module.estimate_request_tokens(request)))
    assert agent_module.estimate_request_tokens(request) == 56068
    message.parts[-1] = attachment

    fitted = asyncio.run(session._fit_context(SimpleNamespace(messages=[message]), request))

    assert agent_module.estimate_request_tokens(fitted) <= 55808
    assert frame not in message.parts[-1].content
    assert [part.tool_call_id for part in message.parts[:-1]] == ["0", "1", "2", "3"]
    assert all({key: part.content[key] for key in status} == status for part in message.parts[:-1])
    assert any("context_compaction" in part.content for part in message.parts[:-1])


def test_tool_receipt_compaction_respects_opt_out(monkeypatch):
    monkeypatch.setattr(agent_module, "estimate_request_tokens", _receipt_tokens)
    config = AgentConfig(max_context_tokens=12000, context_reserve_tokens=0)
    session = AgentSession(FakeExecutor(), _Model().model(), config)
    ctx, request_context = _inflight_context()

    assert session._compact_tool_returns(ctx, request_context, 100) is request_context
    assert all(len(part.content) == size for part, size in
               zip(ctx.messages[0].parts, (3000, 3000, 3000)))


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


def test_saved_instructions_do_not_accumulate_in_tool_loop_budget():
    from pydantic_ai.messages import ModelMessagesTypeAdapter

    instruction = "Operator instructions. " * 1300
    history = [ModelRequest(parts=[UserPromptPart("inspect")], instructions=instruction)]
    for index in range(6):
        call_id = str(index)
        history.extend([
            ModelResponse(parts=[ToolCallPart("capture_image", {"name": "camera"}, call_id)]),
            ModelRequest(parts=[ToolReturnPart("capture_image", {"ok": True}, call_id)],
                         instructions=instruction),
        ])
    parameters = SimpleNamespace(instruction_parts=[SimpleNamespace(content=instruction)],
                                 function_tools=[], output_tools=[], native_tools=[],
                                 prompted_output_template=None)
    request = SimpleNamespace(messages=history, model_settings={"max_tokens": 4096},
                              model_request_parameters=parameters)
    assert agent_module.estimate_tokens(ModelMessagesTypeAdapter.dump_json(history)) > 55808
    messages, active = agent_module.estimate_request_breakdown(request)
    stripped = [replace(msg, instructions=None) if isinstance(msg, ModelRequest) else msg
                for msg in history]
    assert (messages, active) == agent_module.estimate_request_breakdown(
        SimpleNamespace(messages=stripped, model_request_parameters=parameters))
    assert messages + active <= 55808
    assert active >= agent_module.estimate_tokens(instruction)
    assert all(msg.instructions == instruction for msg in history if isinstance(msg, ModelRequest))

    parameters.instruction_parts = None
    assert agent_module.estimate_request_breakdown(request) == (messages, active)


def test_real_large_png_reaches_streaming_model_without_base64_overcount():
    pixels = random.Random(0).randbytes(640 * 480 * 3)
    buffer = BytesIO()
    Image.frombytes("RGB", (640, 480), pixels).save(buffer, format="PNG")
    frame = buffer.getvalue()
    assert len(frame) > 900_000  # Base64 accounting would exhaust the window.
    executor = FakeExecutor()
    calls = []

    async def call(name, arguments, *, timeout):
        calls.append(name)
        return {"ok": True, "executed": True, "state": "completed", "data": {},
                "image": {"data": frame, "media_type": "image/png"}}

    executor.call = call

    async def stream(messages, info):
        parts = [part for message in messages for part in message.parts]
        receipts = [part for part in parts if isinstance(part, ToolReturnPart)]
        if not receipts:
            yield {0: DeltaToolCall(name="capture_image", json_args='{"name":"camera"}',
                                    tool_call_id="photo")}
            return
        assert receipts[-1].content["executed"] is True
        assert any(isinstance(item, BinaryContent) and item.data == frame
                   for part in parts if isinstance(part, UserPromptPart)
                   and isinstance(part.content, (list, tuple)) for item in part.content)
        yield "image received intact"

    async def scenario():
        config = AgentConfig(max_context_tokens=64000, context_reserve_tokens=4096,
                             context_summarize=True, allow_actions=True, intent_mode="off")
        session = AgentSession(executor, FunctionModel(stream_function=stream), config,
                               camera_vars=("camera",), on_event=lambda event: None)
        try:
            assert (await session.ask("look"))["output"] == "image received intact"
        finally:
            await session.close()

    asyncio.run(scenario())
    assert calls == ["capture_image"]


@pytest.mark.parametrize("streaming", [False, True])
def test_real_tool_loop_compacts_camera_attachments_and_keeps_receipts(streaming):
    executor = FakeExecutor()
    calls = []

    async def call(name, arguments, *, timeout):
        calls.append(name)
        result = {"ok": True, "executed": True, "state": "completed", "data": {}}
        if name == "capture_image":
            result["image"] = {"data": bytes([len(calls)]) * 80_000, "media_type": "image/png"}
        return result

    executor.call = call

    async def respond(messages, info):
        parts = [part for message in messages for part in message.parts]
        receipts = [part for part in parts if isinstance(part, ToolReturnPart)]
        photos = [item.data[0] for part in parts if isinstance(part, UserPromptPart)
                  and not isinstance(part.content, str) for item in part.content
                  if isinstance(item, BinaryContent)]
        assert all(part.content["executed"] and part.content["state"] == "completed"
                   for part in receipts)
        if not receipts:
            return ModelResponse(parts=[ToolCallPart("capture_image", {"name": "camera"})])
        if len(receipts) == 1:
            assert photos == [1]  # a frame that fits reaches the model unchanged
            return ModelResponse(parts=[ToolCallPart("capture_image", {"name": "camera"})])
        if len(receipts) < 4:
            assert photos == [2]  # only the older frame needs to be removed
            if len(receipts) == 2:
                return ModelResponse(parts=[ToolCallPart("run_action_script", {"script": "test.mt"})])
            return ModelResponse(parts=[ToolCallPart("capture_image", {"name": "camera"})])
        assert photos == [4]  # the post-action photo reaches the model
        return ModelResponse(parts=[TextPart("completed after compaction")])

    async def stream(messages, info):
        for part in (await respond(messages, info)).parts:
            if isinstance(part, ToolCallPart):
                yield {0: DeltaToolCall(name=part.tool_name, json_args=json.dumps(part.args),
                                        tool_call_id=part.tool_call_id)}
            else:
                yield part.content

    async def scenario():
        config = AgentConfig(max_context_tokens=64000, context_reserve_tokens=4096,
                             context_summarize=True, allow_actions=True, intent_mode="off")
        session = AgentSession(executor, FunctionModel(respond, stream_function=stream), config,
                               camera_vars=("camera",), on_event=(lambda event: None) if streaming else None)
        try:
            assert (await session.ask("look"))["output"] == "completed after compaction"
        finally:
            await session.close()

    asyncio.run(scenario())
    assert calls == ["capture_image", "capture_image", "run_action_script", "capture_image"]


def _binary_tokens(request_context):
    """Count a captured frame at its base64 size, like the real estimator does."""
    total = 0
    for message in request_context.messages:
        for part in getattr(message, "parts", ()):
            if not isinstance(part, ToolReturnPart):
                continue
            if isinstance(part.content, str):
                total += len(part.content)
            else:
                total += 30000  # one camera frame, well over any text receipt
    return total


def _image_context(text_sizes=(0,)):
    parts = [ToolReturnPart(tool_name="capture_image",
                            content=[BinaryContent(data=b"x" * 200000, media_type="image/png")],
                            tool_call_id="0")]
    parts += [ToolReturnPart(tool_name=f"tool{index}", content="x" * size, tool_call_id=str(index + 1))
              for index, size in enumerate(text_sizes)]
    message = ModelRequest(parts=parts)
    return SimpleNamespace(messages=[message]), SimpleNamespace(messages=[message],
                                                                model_settings={"max_tokens": 4096})


def test_compacts_a_single_camera_frame(monkeypatch):
    """One image is the whole overflow, so the recent-receipt floor must not keep it."""
    monkeypatch.setattr(agent_module, "estimate_request_tokens", _binary_tokens)
    config = AgentConfig(max_context_tokens=20000, context_reserve_tokens=0,
                         context_summarize=True)
    session = AgentSession(FakeExecutor(), _Model().model(), config)
    ctx, request_context = _image_context()

    fitted = asyncio.run(session._fit_context(ctx, request_context))

    assert _binary_tokens(fitted) < 1000  # the 30k-token frame is gone
    assert "image attachment omitted" in ctx.messages[0].parts[0].content


def test_compacts_camera_frame_even_when_most_recent(monkeypatch):
    """A frame stays compacted even with text receipts after it."""
    monkeypatch.setattr(agent_module, "estimate_request_tokens", _binary_tokens)
    config = AgentConfig(max_context_tokens=20000, context_reserve_tokens=0,
                         context_summarize=True)
    session = AgentSession(FakeExecutor(), _Model().model(), config)
    ctx, request_context = _image_context(text_sizes=(100, 200))

    fitted = asyncio.run(session._fit_context(ctx, request_context))

    assert _binary_tokens(fitted) < 1300  # frame dropped, both text receipts kept
    assert "image attachment omitted" in ctx.messages[0].parts[0].content
    assert ctx.messages[0].parts[1].content == "x" * 100
    assert ctx.messages[0].parts[2].content == "x" * 200
