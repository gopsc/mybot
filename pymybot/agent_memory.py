"""Provider-independent, conservative request-token estimation.

This is a guardrail rather than a provider tokenizer: serialized UTF-8 bytes are
rounded up at three bytes per token, with per-message overhead. Decodable visual
attachments use a dimension-based allowance instead of Base64 transport size.
The explicit reserve covers provider formatting and estimation differences.
"""
from __future__ import annotations

from dataclasses import asdict, is_dataclass, replace
from io import BytesIO
import json

from PIL import Image
from pydantic_ai.messages import BinaryContent, ModelMessagesTypeAdapter, ModelRequest, ToolReturnPart, UserPromptPart

MESSAGE_TOKEN_OVERHEAD = 4


def estimate_tokens(data):
    """Conservatively estimate tokens in text or its UTF-8 JSON representation."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    return (len(data) + 2) // 3


def _json_default(value):
    if is_dataclass(value):
        return asdict(value)
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return str(value)


def estimate_request_tokens(request_context):
    """Estimate input messages, instructions and tool schemas for one request."""
    return sum(estimate_request_breakdown(request_context))


def estimate_request_breakdown(request_context):
    """Return estimated tokens for (messages, instructions and tool schemas)."""
    parameters = request_context.model_request_parameters
    metadata = {
        "instructions": _active_instructions(request_context.messages, parameters.instruction_parts),
        "function_tools": parameters.function_tools,
        "output_tools": parameters.output_tools,
        "native_tools": parameters.native_tools,
        "prompted_output_template": parameters.prompted_output_template,
    }
    messages, visual_tokens = _estimate_message_payload(request_context.messages)
    metadata_json = json.dumps(metadata, ensure_ascii=False, default=_json_default,
                               separators=(",", ":")).encode("utf-8")
    return (estimate_tokens(messages) + MESSAGE_TOKEN_OVERHEAD * len(request_context.messages) + visual_tokens,
            estimate_tokens(metadata_json))


def _active_instructions(messages, instruction_parts):
    if instruction_parts is not None:
        return [part.content for part in instruction_parts]
    # Agent requests carry structured instructions. For direct requests without
    # them, PydanticAI can fall back to one of the last two request snapshots.
    # Count both distinct candidates conservatively, not the entire history.
    recent = [message for message in messages if isinstance(message, ModelRequest)][-2:]
    return list(dict.fromkeys(message.instructions for message in recent if message.instructions))


def _estimate_message_payload(messages):
    """Serialize a metering-only copy; keep all actual request images intact."""
    metered = []
    visual_tokens = 0

    def meter(item):
        nonlocal visual_tokens
        if not isinstance(item, BinaryContent) or not item.media_type.startswith("image/"):
            return item
        try:
            with Image.open(BytesIO(item.data)) as image:
                width, height = image.size
                frames = image.n_frames if getattr(image, "is_animated", False) else 1
        except (OSError, ValueError, Image.DecompressionBombError):
            return item  # unknown payload retains the conservative byte estimate
        # A provider-independent allowance: base overhead plus 512px tiles,
        # with no provider-specific downscaling assumptions.
        visual_tokens += frames * (256 + 256 * ((width + 511) // 512) * ((height + 511) // 512))
        return "[visual attachment]"

    for message in messages:
        if not isinstance(message, ModelRequest):
            metered.append(message)
            continue
        parts = []
        changed = False
        for part in message.parts:
            if isinstance(part, (ToolReturnPart, UserPromptPart)):
                original = part.content
                if isinstance(original, (list, tuple)):
                    content = [meter(item) for item in original]
                    if all(item is prior for item, prior in zip(content, original)):
                        content = original
                else:
                    content = meter(original)
                if content is not original:
                    part = replace(part, content=content)
                    changed = True
            parts.append(part)
        # Per-message instructions are stored history snapshots, not replayed
        # system messages. The active instructions are counted once above.
        if changed or message.instructions is not None:
            metered.append(replace(message, parts=parts, instructions=None))
        else:
            metered.append(message)
    return ModelMessagesTypeAdapter.dump_json(metered), visual_tokens
