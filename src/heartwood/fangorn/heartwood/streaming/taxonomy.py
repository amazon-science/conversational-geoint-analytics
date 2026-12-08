"""Streaming event taxonomy — the wire contract for SSE event types.

Single source of truth for the event type names entmoot emits over SSE and
for how clients must treat them when rendering a chat transcript. Both enums
are exposed through entmoot's OpenAPI spec (GET /streaming/taxonomy), so the
UI consumes them as generated types instead of hand-maintained string sets.

Rendering contract:
    A chat response is a markdown document streamed as ``content`` deltas,
    interleaved with other events. Only CONTENT-SEGMENTING event types close
    the current content block and start a new one — they render as their own
    visible block inline in the transcript (a tool card, an artifact card, an
    error panel). Every other type (citations, documents, status, reasoning,
    ambient workspace events, and any type added in the future) must NOT
    split a content block: splitting mid-document breaks markdown constructs
    that span the boundary (bold, fences, lists, tables render as literal
    ``**``/```` ``` ```` text). Unknown types default to non-segmenting.
"""

from enum import StrEnum


class StreamingEventType(StrEnum):
    """Every event type name emitted on the SSE wire (snake_case)."""

    RESPONSE_START = "response_start"
    RESPONSE_END = "response_end"
    CONTENT = "content"
    STATUS = "status"
    ERROR = "error"
    METADATA = "metadata"
    TOOL_CALL = "tool_call"
    TOOL_RETURN = "tool_return"
    DOCUMENT = "document"
    REASONING = "reasoning"
    CITATION = "citation"
    ARTIFACT = "artifact"
    UI_ACTION = "ui_action"
    SCHEDULED_EXECUTION_STARTED = "scheduled_execution_started"
    SCHEDULED_EXECUTION_PROGRESS = "scheduled_execution_progress"
    SCHEDULED_EXECUTION_COMPLETED = "scheduled_execution_completed"
    USER_MESSAGE = "user_message"
    WORKER_START = "worker_start"
    WORKER_END = "worker_end"
    NOTE = "note"


class ContentSegmentingEventType(StrEnum):
    """Event types that close the current content block when rendering.

    These render as standalone visible blocks in the transcript, so content
    before and after them is intentionally separate markdown. Everything not
    listed here — including future event types — must be treated as ambient
    and must not interrupt a streaming markdown document.
    """

    TOOL_CALL = "tool_call"
    TOOL_RETURN = "tool_return"
    ARTIFACT = "artifact"
    ERROR = "error"
