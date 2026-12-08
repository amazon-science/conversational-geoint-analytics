"""Tests for the Strands streaming adapter.

Covers two regression areas:

* Reasoning: Bedrock nests extended-thinking text under
  ``contentBlockDelta.delta.reasoningContent.text``; the adapter must emit
  exactly one ReasoningEvent per delta that carries text and none for a
  signature-only delta.
* Stop reason (swallowed-error guard): a turn that ends on a non-clean stop
  reason (max_tokens, content_filtered, or a trailing tool_use because the
  event loop broke mid-pipeline) must be reported ``incomplete`` with the
  reason surfaced — not silently as ``completed``.
"""

from __future__ import annotations

import pytest

from fangorn.entmoot.application.executors.strands_adapter import stream_agent_response
from fangorn.heartwood.streaming.events import (
    ContentEvent,
    ReasoningEvent,
    ResponseEndEvent,
)


class _FakeAgent:
    """Minimal Strands-agent stand-in that replays scripted stream events."""

    def __init__(self, events: list[dict]) -> None:
        self._events = events
        self.event_loop_metrics = None

    async def stream_async(self, user_text: str):
        for event in self._events:
            yield event


def _reasoning_delta(text: str) -> dict:
    return {
        "event": {
            "contentBlockDelta": {
                "contentBlockIndex": 0,
                "delta": {"reasoningContent": {"text": text}},
            }
        }
    }


def _text_delta(text: str) -> dict:
    return {
        "event": {
            "contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": text}}
        }
    }


def _message_stop(stop_reason: str) -> dict:
    return {"event": {"messageStop": {"stopReason": stop_reason}}}


async def _collect(events: list[dict]) -> list:
    agent = _FakeAgent(events)
    return [e async for e in stream_agent_response(agent, "hi", "chat-1", "resp-1")]


def _response_end(emitted: list) -> ResponseEndEvent:
    ends = [e for e in emitted if isinstance(e, ResponseEndEvent)]
    assert len(ends) == 1, f"expected exactly one ResponseEndEvent, got {len(ends)}"
    return ends[0]


# ── Reasoning handling ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_reasoning_content_delta_emits_reasoning_event():
    """A contentBlockDelta carrying reasoningContent.text yields one ReasoningEvent."""
    emitted = await _collect([_reasoning_delta("thinking about the plan")])
    reasoning = [e for e in emitted if isinstance(e, ReasoningEvent)]
    assert len(reasoning) == 1
    assert reasoning[0].text == "thinking about the plan"


@pytest.mark.asyncio
async def test_reasoning_content_without_text_emits_no_reasoning_event():
    """A reasoningContent block with no 'text' key must not yield a ReasoningEvent."""
    emitted = await _collect([
        {
            "event": {
                "contentBlockDelta": {
                    "contentBlockIndex": 0,
                    "delta": {"reasoningContent": {"signature": "sig-only"}},
                }
            }
        }
    ])
    assert not [e for e in emitted if isinstance(e, ReasoningEvent)]


# ── Stop-reason handling ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_clean_end_turn_is_completed():
    emitted = await _collect([_text_delta("done"), _message_stop("end_turn")])
    end = _response_end(emitted)
    assert end.status == "completed"
    assert end.metadata["stop_reason"] == "end_turn"


@pytest.mark.asyncio
async def test_stop_sequence_is_completed():
    emitted = await _collect([_text_delta("done"), _message_stop("stop_sequence")])
    assert _response_end(emitted).status == "completed"


@pytest.mark.asyncio
async def test_max_tokens_is_incomplete():
    emitted = await _collect([_text_delta("truncat"), _message_stop("max_tokens")])
    end = _response_end(emitted)
    assert end.status == "incomplete"
    assert end.metadata["stop_reason"] == "max_tokens"


@pytest.mark.asyncio
async def test_content_filtered_is_incomplete():
    emitted = await _collect([_message_stop("content_filtered")])
    assert _response_end(emitted).status == "incomplete"


@pytest.mark.asyncio
async def test_trailing_tool_use_is_incomplete():
    # Healthy runs end on end_turn; a final tool_use means the loop broke
    # right after a tool call (the "STOP right after discover_tools" family).
    emitted = await _collect([
        _text_delta("starting pipeline"),
        _message_stop("tool_use"),
    ])
    end = _response_end(emitted)
    assert end.status == "incomplete"
    assert end.metadata["stop_reason"] == "tool_use"


@pytest.mark.asyncio
async def test_multi_turn_ending_clean_is_completed():
    # Intermediate tool_use stop followed by a clean end_turn = healthy.
    emitted = await _collect([
        _text_delta("thinking"),
        _message_stop("tool_use"),
        _text_delta("final answer"),
        _message_stop("end_turn"),
    ])
    assert _response_end(emitted).status == "completed"


@pytest.mark.asyncio
async def test_no_stop_reason_defaults_completed():
    # No messageStop observed (e.g. pure content stream) preserves prior behavior.
    emitted = await _collect([_text_delta("hello")])
    end = _response_end(emitted)
    assert end.status == "completed"
    assert end.metadata["stop_reason"] is None
    assert any(isinstance(e, ContentEvent) for e in emitted)
