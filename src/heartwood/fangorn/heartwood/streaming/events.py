"""Streaming event model for agent responses.

Defines the BaseEvent subclasses that form the wire contract between
agent execution (entmoot) and the SSE consumer (fangorn-api / UI).
"""

import re
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field, computed_field

from fangorn.heartwood.models.document import BoundingBox

_PASCAL_TO_SNAKE_RE = re.compile("([A-Z])")


class BaseEvent(BaseModel):
    """Base for all events with common metadata."""

    response_id: str = Field(
        ...,
        description="Execution identifier. Deprecated: use execution_id instead.",
        deprecated=True,
    )
    sequence: int = Field(default=0, description="For ordering events")
    emit: bool = Field(default=True, description="Whether to emit to clients via SSE")
    persist: bool = Field(
        default=True, description="Whether to persist to durable storage"
    )
    message_part: bool = Field(
        default=False, description="Whether to accumulate as a chat message part"
    )
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Event timestamp",
    )

    source: str | None = Field(
        default=None,
        description="Originating agent role for multi-agent streams (None = lead).",
    )
    # Stable per-instance id (e.g. "ml-trainer#1"). ``source`` (the role) is not
    # unique when a bake-off runs two workers of the same role in parallel;
    # ``source_id`` is, so a UI can keep their interleaved events in distinct boxes.
    source_id: str | None = Field(
        default=None,
        description="Unique subagent instance id for multi-agent streams (None = lead).",
    )

    content_block_index: int | None = Field(
        default=None, description="Content block this event belongs to"
    )
    block_sequence: int | None = Field(
        default=None, description="Sequence within the content block"
    )

    # TODO(id-consolidation): once response_id is removed, make
    # execution_id the real field and drop this computed alias.
    @computed_field  # type: ignore[prop-decorator]
    @property
    def execution_id(self) -> str:
        """Alias for response_id. Preferred over response_id for new code."""
        return self.response_id

    def get_event_type_name(self) -> str:
        """Return the event type name for protocol formatting in snake_case."""
        class_name = self.__class__.__name__

        type_mapping = {
            "ResponseStartEvent": "response_start",
            "ResponseEndEvent": "response_end",
            "ContentEvent": "content",
            "StatusEvent": "status",
            "ErrorEvent": "error",
            "MetadataEvent": "metadata",
            "ToolCallEvent": "tool_call",
            "ToolReturnEvent": "tool_return",
            "DocumentEvent": "document",
            "ReasoningEvent": "reasoning",
            "CitationEvent": "citation",
            "ArtifactEvent": "artifact",
            "UIActionEvent": "ui_action",
            "ScheduledExecutionStartedEvent": "scheduled_execution_started",
            "ScheduledExecutionProgressEvent": "scheduled_execution_progress",
            "ScheduledExecutionCompletedEvent": "scheduled_execution_completed",
            "UserMessageEvent": "user_message",
            "WorkerStartEvent": "worker_start",
            "WorkerEndEvent": "worker_end",
            "NoteEvent": "note",
        }

        if class_name in type_mapping:
            return type_mapping[class_name]

        if class_name.endswith("Event"):
            class_name = class_name[:-5]

        return _PASCAL_TO_SNAKE_RE.sub(r"_\1", class_name).lower().lstrip("_")

    def _filter_internal(self) -> dict[str, Any]:
        """Get event data without internal protocol fields."""
        data = self.model_dump(mode="json")
        internal_fields = {"emit", "persist"}
        for field in internal_fields:
            data.pop(field, None)

        data["type"] = self.get_event_type_name()
        return data

    def to_sse(self) -> dict[str, Any]:
        """Format for SSE protocol."""
        return {
            "event_type": self.get_event_type_name(),
            "data": self._filter_internal(),
        }

    def to_websocket(self) -> dict[str, Any]:
        """Format for WebSocket protocol."""
        return {"type": self.get_event_type_name(), **self._filter_internal()}

    def to_sync(self) -> dict[str, Any]:
        """Format for synchronous/invoke API."""
        return self._filter_internal()


class ResponseStartEvent(BaseEvent):
    """Event for a response start."""

    message_part: bool = False

    request_id: str
    chat_id: str | None = None
    task: str
    model_id: str
    parent_id: str | None = None


class ResponseEndEvent(BaseEvent):
    """Event for a response end."""

    message_part: bool = False

    metadata: dict[str, Any]
    status: str = Field(description="Status: 'completed', 'error', etc.")
    chat_id: str | None = None


class ContentEvent(BaseEvent):
    """Complete content in one event."""

    message_part: bool = True

    content: str


class ToolCallEvent(BaseEvent):
    """Complete tool call in one event."""

    message_part: bool = True

    tool_name: str
    tool_args: dict[str, Any]
    tool_id: str


class ToolReturnEvent(BaseEvent):
    """Event for a tool return."""

    message_part: bool = True

    tool_name: str
    tool_id: str
    result: Any


class MetadataEvent(BaseEvent):
    """Event for metadata."""

    message_part: bool = False

    metadata: dict[str, Any]


class DocumentEvent(BaseEvent):
    """Event for a document."""

    message_part: bool = True

    document_id: str
    title: str
    pointer: str = Field(..., description="s3://<bucket>/<key> or file://<path>")
    mime_type: str
    page_count: int | None = None
    word_count: int | None = None


class CitationEvent(BaseEvent):
    """Event for a citation."""

    message_part: bool = True

    document_id: str
    text: str
    page: int | None = None
    section: str | None = None
    citation_id: str | None = None
    reference_number: int | None = None
    document_title: str | None = None
    document_pointer: str | None = None
    dataset_id: str | None = Field(
        default=None,
        description="Chunk dataset holding the cited block (extracted document text).",
    )
    block_id: str | None = Field(
        default=None,
        description="Id of the cited block within the chunk dataset.",
    )
    bbox: BoundingBox | None = Field(
        default=None,
        description="Region of `page` the citation covers, read from the block row.",
    )


class StatusEvent(BaseEvent):
    """Event for a status."""

    message_part: bool = False
    persist: bool = False

    status: str
    message: str | None = None


class ErrorEvent(BaseEvent):
    """Event for an error."""

    message_part: bool = True

    error_type: str
    message: str
    details: dict[str, Any] | None = None
    chat_id: str | None = None
    error_code: str | None = None


class ReasoningEvent(BaseEvent):
    """Event for reasoning content from models."""

    message_part: bool = True

    text: str | None = None
    signature: str | None = None
    redacted_content: bytes | None = None


class ArtifactEvent(BaseEvent):
    """Event for a chat-generated artifact (report, visualization, code)."""

    message_part: bool = False

    artifact_id: str
    title: str
    content: str = ""
    artifact_type: str = "markdown"  # "markdown" | "html" | "code" | "svg"
    language: str | None = None
    persisted: bool = False  # True when content is in S3 (lazy-load on UI)


class UIActionEvent(BaseEvent):
    """Event for UI control actions emitted by the model."""

    message_part: bool = False
    persist: bool = False

    action: str
    params: dict[str, Any] = Field(default_factory=dict)
    validated: bool = Field(
        default=True,
        description=(
            "Whether Xylem's UIAction tool validated this action (dataset "
            "exists and is spatial) before it was emitted. True for the "
            "workspace changes the sandbox ``ui`` namespace emits. False marks "
            "an action that did not go through that tool: the chat executor's "
            "auto-surface net (the browser applies its own permissive spatial "
            "check first) and ``ui.snapshot()``'s ``capture_map_snapshot`` "
            "read request (answered, never applied)."
        ),
    )


class ScheduledExecutionStartedEvent(BaseEvent):
    """Emitted when a scheduled execution begins.

    Inherits execution_id from BaseEvent (the response_id/execution_id
    that links all events in this execution stream).
    """

    message_part: bool = False

    execution_type: str = Field(
        description="ExecutionType value: 'script', 'agent'",
    )
    source_id: str = Field(
        description="Source object ID (e.g. script_id)",
    )
    workspace_id: str = Field(description="Workspace scope")


class ScheduledExecutionProgressEvent(BaseEvent):
    """Per-step progress during scheduled execution."""

    message_part: bool = False
    persist: bool = False

    execution_type: str
    source_id: str
    step_id: str = Field(description="Node label or pipeline stage ID")
    status: str = Field(description="Step status (e.g., running, completed, failed)")


class ScheduledExecutionCompletedEvent(BaseEvent):
    """Emitted when scheduled execution reaches terminal state."""

    message_part: bool = False

    execution_type: str
    source_id: str
    status: str = Field(description="Terminal status: completed, failed, timed_out")
    duration_ms: int = Field(description="Total wall-clock time in milliseconds")


class UserMessageEvent(BaseEvent):
    """Inbound user message for persistence. Not emitted to clients."""

    message_part: bool = False
    emit: bool = False

    chat_id: str = ""
    parent_id: str | None = None
    parts: list[dict[str, Any]] = Field(default_factory=list)
    model_name: str = ""


class WorkerStartEvent(BaseEvent):
    """A spawned subagent began. Brackets the worker's sub-stream so a UI
    can open a box for it; ``source``/``source_id`` (set by spawn) identify which.
    """

    message_part: bool = False

    role: str = Field(description="Worker role, e.g. 'ml-trainer'.")
    goal: str = Field(default="", description="The worker's goal (may be truncated).")


class WorkerEndEvent(BaseEvent):
    """A spawned subagent finished. Closes the box opened by
    :class:`WorkerStartEvent`. Replaces the worker's own (swallowed)
    ResponseEndEvent — only the lead agent emits the turn's terminal event.
    """

    message_part: bool = False

    role: str = Field(description="Worker role, e.g. 'ml-trainer'.")
    status: str = Field(
        description=(
            "Terminal status: 'completed' | 'incomplete' | 'failed' | 'stopped' "
            "| 'cancelled'."
        )
    )


class NoteEvent(BaseEvent):
    """A note written to the shared research board, mirrored onto the event
    stream so a UI can tail notes live (the durable Valkey ZSET remains the
    source of truth; this is an additive emit).
    """

    message_part: bool = False

    author: str = Field(description="Role that wrote the note, e.g. 'data-explorer'.")
    topic: str = Field(description="Short slug grouping related notes.")
    content: str = Field(description="The observation text.")
    note_seq: int = Field(description="Monotonic note sequence on the board.")
