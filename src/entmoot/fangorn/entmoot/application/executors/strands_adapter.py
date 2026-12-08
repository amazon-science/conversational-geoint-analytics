"""Strands agent streaming adapter.

Converts raw Strands/Bedrock stream events into heartwood BaseEvent
subclasses for SSE delivery and persistence. This is the bridge between
the Strands SDK's event format and the shared streaming contract.
"""

import asyncio
import json
from collections.abc import AsyncGenerator
from typing import Any

from fangorn.heartwood.logging import logger
from fangorn.heartwood.streaming.events import (
    BaseEvent,
    ContentEvent,
    MetadataEvent,
    ReasoningEvent,
    ResponseEndEvent,
    ToolCallEvent,
    ToolReturnEvent,
)

# Bedrock Converse stop reasons that represent a clean end to the final model
# turn. Anything else as the *last* stop reason means the turn ended abnormally
# (truncated, filtered, or the event loop broke right after a tool_use) and must
# NOT be reported as a successful completion — that swallowing is what made
# context-collapse failures look like normal responses.
_CLEAN_STOP_REASONS = frozenset({"end_turn", "stop_sequence"})


class StreamContext:
    """Tracks state across streaming events for a single response."""

    def __init__(self, response_id: str, chat_id: str) -> None:
        self.response_id = response_id
        self.chat_id = chat_id
        self.tool_id_mapping: dict[str, str] = {}
        self.tool_info_by_block: dict[int, dict[str, Any]] = {}
        # Stop reason of the most recent model turn. In a healthy multi-turn
        # run the last value is end_turn/stop_sequence; a trailing tool_use or
        # max_tokens means the loop terminated abnormally.
        self.last_stop_reason: str | None = None


def is_init_event(event: Any) -> bool:
    """Check if event is a Strands initialization event to skip."""
    if not isinstance(event, dict):
        return False
    return any(key in event for key in ["init_event_loop", "start", "start_event_loop"])


def is_enriched_event(event: Any) -> bool:
    """Check if event contains Strands internal metadata to skip.

    IMPORTANT: toolResult events from Strands also carry an 'agent' field,
    but they must NOT be skipped — they contain tool execution results.
    """
    if not isinstance(event, dict):
        return False
    if "event" in event and isinstance(event["event"], dict):
        if "toolResult" in event["event"]:
            return False
    if "data" in event and "delta" in event:
        return True
    return any(
        field in event
        for field in [
            "agent",
            "event_loop_metrics",
            "event_loop_cycle_id",
            "reasoning",
            "reasoningText",
        ]
    )


def _parse_usage_metrics(data: dict) -> dict:
    """Parse Strands metrics into standardized usage format."""
    if not isinstance(data, dict):
        return {"usage": {}, "metrics": {}}

    result: dict[str, dict] = {"usage": {}, "metrics": {}}

    for usage_key in ("usage", "accumulated_usage"):
        u = data.get(usage_key)
        if isinstance(u, dict):
            if "inputTokens" in u:
                result["usage"]["input_tokens"] = u["inputTokens"]
            if "outputTokens" in u:
                result["usage"]["output_tokens"] = u["outputTokens"]
            if "totalTokens" in u:
                result["usage"]["total_tokens"] = u["totalTokens"]
            # Prompt-cache accounting (present when Bedrock caching is on) —
            # surface it so cache effectiveness is observable in audit/metrics.
            if "cacheReadInputTokens" in u:
                result["usage"]["cache_read_input_tokens"] = u["cacheReadInputTokens"]
            if "cacheWriteInputTokens" in u:
                result["usage"]["cache_write_input_tokens"] = u["cacheWriteInputTokens"]

    for metrics_key in ("metrics", "accumulated_metrics"):
        m = data.get(metrics_key)
        if isinstance(m, dict):
            if "latencyMs" in m:
                result["metrics"]["latency_ms"] = m["latencyMs"]

    return result


async def stream_agent_response(
    agent: Any,
    user_text: str,
    chat_id: str,
    response_id: str,
) -> AsyncGenerator[BaseEvent, None]:
    """Stream events from a Strands agent, yielding BaseEvents.

    Handles the full Strands/Bedrock event lifecycle:
    - contentBlockStart: captures tool info
    - contentBlockDelta: yields ContentEvent, accumulates tool input
    - contentBlockStop: yields ToolCallEvent for completed tools
    - toolResult: yields ToolReturnEvent
    - messageStop: cleanup
    - Post-stream: MetadataEvent + ResponseEndEvent

    Args:
        agent: Initialized Strands Agent
        user_text: User's message text
        chat_id: Chat session ID
        response_id: Response message ID for event correlation

    Yields:
        BaseEvent subclasses for streaming to the client
    """
    ctx = StreamContext(response_id, chat_id)

    async for event in agent.stream_async(user_text):
        if asyncio.iscoroutine(event):
            event = await event

        if is_init_event(event):
            continue

        if not isinstance(event, dict):
            continue

        if "message" in event:
            msg = event["message"]
            if not isinstance(msg, dict):
                continue
            role = msg.get("role", "")
            content_items = msg.get("content", [])

            # user messages contain tool results
            if role == "user":
                for c in content_items:
                    if isinstance(c, dict) and "toolResult" in c:
                        tr = c["toolResult"]
                        tool_use_id = tr.get("toolUseId", "")
                        tool_name = ctx.tool_id_mapping.get(tool_use_id, "")
                        tr_content = tr.get("content", [])
                        result_text = ""
                        if isinstance(tr_content, list):
                            for item in tr_content:
                                if isinstance(item, dict) and "text" in item:
                                    result_text += item["text"]
                        yield ToolReturnEvent(
                            response_id=response_id,
                            tool_name=tool_name,
                            tool_id=tool_use_id,
                            result=result_text,
                        )
            continue

        if is_enriched_event(event):
            continue

        if "event" not in event:
            continue

        event_data = event["event"]

        if "contentBlockStart" in event_data:
            block_start = event_data["contentBlockStart"]
            block_idx = block_start.get("contentBlockIndex", 0)

            # Strands provides current_tool_use at the event level
            if "current_tool_use" in event and event["current_tool_use"].get("name"):
                tool = event["current_tool_use"]
                tool_id = tool.get("toolUseId", "")
                tool_name = tool.get("name", "")
                if tool_id and tool_name:
                    ctx.tool_id_mapping[tool_id] = tool_name
                ctx.tool_info_by_block[block_idx] = {
                    "name": tool_name,
                    "toolUseId": tool_id,
                    "input": "",
                }
            else:
                start_info = block_start.get("start", {})
                if "toolUse" in start_info:
                    tu = start_info["toolUse"]
                    tool_id = tu.get("toolUseId", "")
                    tool_name = tu.get("name", "")
                    if tool_id and tool_name:
                        ctx.tool_id_mapping[tool_id] = tool_name
                    ctx.tool_info_by_block[block_idx] = {
                        "name": tool_name,
                        "toolUseId": tool_id,
                        "input": "",
                    }

        elif "contentBlockDelta" in event_data:
            delta_evt = event_data["contentBlockDelta"]
            block_idx = delta_evt.get("contentBlockIndex", 0)
            delta = delta_evt.get("delta", {})

            if "text" in delta:
                yield ContentEvent(
                    response_id=response_id,
                    content=delta["text"],
                )

            elif "toolUse" in delta:
                if "current_tool_use" in event:
                    tool = event["current_tool_use"]
                    if block_idx in ctx.tool_info_by_block:
                        ctx.tool_info_by_block[block_idx]["input"] = tool.get(
                            "input", ""
                        )
                    else:
                        ctx.tool_info_by_block[block_idx] = {
                            "name": tool.get("name", ""),
                            "toolUseId": tool.get("toolUseId", ""),
                            "input": tool.get("input", ""),
                        }
                elif block_idx in ctx.tool_info_by_block:
                    if "input" in delta["toolUse"]:
                        ctx.tool_info_by_block[block_idx]["input"] += delta["toolUse"][
                            "input"
                        ]

            elif "reasoningContent" in delta:
                # Bedrock's converse stream nests extended-thinking text under
                # ``delta.reasoningContent.text`` (not a bare ``reasoning`` key),
                # so read the real shape or the reasoning stream is dropped.
                reasoning_text = delta["reasoningContent"].get("text")
                if reasoning_text:
                    yield ReasoningEvent(
                        response_id=response_id,
                        text=reasoning_text,
                    )

        elif "contentBlockStop" in event_data:
            block_stop = event_data["contentBlockStop"]
            block_idx = block_stop.get("contentBlockIndex", 0)

            if block_idx in ctx.tool_info_by_block:
                info = ctx.tool_info_by_block.pop(block_idx)
                if info.get("name") and info.get("toolUseId"):
                    tool_args = info.get("input", "")
                    if isinstance(tool_args, str):
                        try:
                            tool_args = json.loads(tool_args)
                        except (json.JSONDecodeError, TypeError):
                            tool_args = {"raw_input": tool_args}
                    yield ToolCallEvent(
                        response_id=response_id,
                        tool_name=info["name"],
                        tool_id=info["toolUseId"],
                        tool_args=tool_args if isinstance(tool_args, dict) else {},
                    )

                    # SaveArtifact: no event here — it runs through the
                    # sandbox SDK, whose invoker emits the ToolReturnEvent
                    # (compact WorkspaceRef) the client maps to an artifact.

        # Defensive fallback for providers that surface a tool result inside a
        # stream chunk. Bedrock does NOT — its tool results arrive via the
        # ``"message"`` branch above (ToolResultMessageEvent), so this path is
        # dormant on the current provider and kept only for non-Bedrock models.
        elif "toolResult" in event_data:
            result = event_data["toolResult"]
            tool_use_id = result.get("toolUseId", "")
            tool_name = ctx.tool_id_mapping.get(tool_use_id, "")
            content = result.get("content", [])
            result_text = ""
            if content and isinstance(content, list):
                for item in content:
                    if isinstance(item, dict) and "text" in item:
                        result_text += item["text"]

            yield ToolReturnEvent(
                response_id=response_id,
                tool_name=tool_name,
                tool_id=tool_use_id,
                result=result_text,
            )

        elif "messageStop" in event_data:
            stop_reason = event_data["messageStop"].get("stopReason")
            if stop_reason:
                ctx.last_stop_reason = stop_reason
            ctx.tool_info_by_block.clear()

    final_metadata: dict[str, Any] = {}
    if hasattr(agent, "event_loop_metrics") and agent.event_loop_metrics:
        metrics = agent.event_loop_metrics
        metrics_dict = metrics.__dict__ if hasattr(metrics, "__dict__") else {}
        final_metadata = _parse_usage_metrics(metrics_dict)

    # Surface the stop reason so downstream consumers (SSE, persistence, eval
    # harness) can see *why* a turn ended instead of assuming success.
    final_metadata["stop_reason"] = ctx.last_stop_reason

    if final_metadata.get("usage"):
        yield MetadataEvent(
            response_id=response_id,
            metadata=final_metadata,
        )

    # A turn is only "completed" if the final model stop was clean. A trailing
    # tool_use (loop broke mid-pipeline), max_tokens (truncated), or a
    # content_filtered/guardrail stop is reported as "incomplete" with the
    # reason, not silently as success.
    if ctx.last_stop_reason is None or ctx.last_stop_reason in _CLEAN_STOP_REASONS:
        status = "completed"
    else:
        status = "incomplete"
        logger.warning(
            "non-clean stop reason",
            response_id=response_id,
            stop_reason=ctx.last_stop_reason,
        )

    yield ResponseEndEvent(
        response_id=response_id,
        status=status,
        metadata=final_metadata,
        chat_id=chat_id,
    )
