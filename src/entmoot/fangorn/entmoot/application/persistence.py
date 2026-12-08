"""Unified event persistence for all execution paths.

Accumulates events during execution and flushes to Postgres on
ResponseEndEvent. Handles both chat message persistence (parts
from message_part events) and execution record persistence
uniformly — behavior is driven by event content, not execution type.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from fangorn.entmoot.domain.models.agent import (
    ExecutionRecord,
    ExecutionStatus,
)
from fangorn.entmoot.domain.models.chat import (
    CitationPart,
    DocumentPart,
    ErrorPart,
    Message,
    ReasoningPart,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    chat_title,
)
from fangorn.heartwood.logging import logger
from fangorn.heartwood.streaming.events import (
    BaseEvent,
    CitationEvent,
    ContentEvent,
    DocumentEvent,
    ErrorEvent,
    MetadataEvent,
    ReasoningEvent,
    ResponseEndEvent,
    ResponseStartEvent,
    ToolCallEvent,
    ToolReturnEvent,
    UserMessageEvent,
)

if TYPE_CHECKING:
    from fangorn.entmoot.domain.interfaces.agent_store import IAgentStore
    from fangorn.entmoot.domain.interfaces.session_store import ISessionStore


_FAILURE_STATUSES = frozenset({"error", "failed"})


def is_failure_status(status: str) -> bool:
    """Whether a terminal executor status represents a non-clean run.

    Single source of truth for that classification across persistence and the
    worker's terminal-status handling: a non-clean run must not be reported as
    completed or trigger alerts.
    """
    return status in _FAILURE_STATUSES


def _title_from_parts(parts: list[dict[str, Any]]) -> str:
    """Title a chat from the first non-empty text part of its first message."""
    texts = (
        part.get("content", "") for part in parts if part.get("part_kind") == "text"
    )
    return chat_title(next((text for text in texts if text.strip()), ""))


def _resolve_execution_status(status: str) -> ExecutionStatus:
    if status == "cancelled":
        return ExecutionStatus.CANCELLED
    if is_failure_status(status):
        return ExecutionStatus.FAILED
    return ExecutionStatus.COMPLETED


def _resolve_chat_message_status(status: str) -> str:
    if status in ("cancelled", "incomplete"):
        return status
    if is_failure_status(status):
        return "error"
    return "complete"


def _log_persist_failure(operation: str, error: Exception, **context: object) -> None:
    """Report a message-store write failure at ERROR with actionable context.

    Logged at ERROR, not WARNING: now that the server is the source of truth for
    cross-turn history, a silent write failure is total loss of conversation
    state while the turn still streams a normal 200. Callers name the ids and
    their lengths: the ids (nanoids / workspace ids, already logged elsewhere in
    entmoot) point at the affected session, and a length pins a column-width
    overflow, the likely cause.
    """
    logger.error(
        "Message-store write failed",
        operation=operation,
        error=str(error),
        error_type=type(error).__name__,
        **context,
    )


class EventPersistence:
    """Accumulates events during execution, flushes to Postgres on completion.

    Handles all event types uniformly. If ``message_part`` events
    arrive, they are accumulated as chat message parts and flushed as a
    ``Message`` on ``ResponseEndEvent``. An ``ExecutionRecord`` is
    always written on ``ResponseEndEvent``.
    """

    def __init__(
        self,
        agent_store: "IAgentStore | None",
        session_store: "ISessionStore | None",
        *,
        user_id: str = "",
        workspace_id: str = "",
        execution_mode: str = "",
        script_id: str | None = None,
    ) -> None:
        self._agent_store = agent_store
        self._session_store = session_store

        self._parts: list[dict[str, Any]] = []
        self._tool_calls: list[dict[str, Any]] = []
        self._usage: dict[str, int] = {}
        self._final_content: str = ""
        self._error: str | None = None
        self._terminal_metadata: dict[str, Any] = {}
        self._terminal_status: str = ""

        self._chat_id: str | None = None
        self._parent_id: str | None = None
        self._response_id: str | None = None
        self._user_id: str = user_id
        self._workspace_id: str = workspace_id
        self._execution_mode: str = execution_mode
        self._script_id: str | None = script_id
        self._model_name: str = ""
        self._started_at: datetime = datetime.now(UTC)

    @property
    def terminal_metadata(self) -> dict[str, Any]:
        """Terminal event metadata captured from ResponseEndEvent."""
        return self._terminal_metadata

    @property
    def terminal_status(self) -> str:
        """Terminal status from the ResponseEndEvent (e.g. 'completed', 'failed')."""
        return self._terminal_status

    async def handle(self, event: BaseEvent) -> None:
        """Process an event — accumulate parts or flush on completion."""
        if isinstance(event, UserMessageEvent):
            await self._persist_user_message(event)
            return

        if isinstance(event, ResponseStartEvent):
            self._response_id = event.response_id
            self._chat_id = event.chat_id or None
            self._model_name = event.model_id
            return

        if event.message_part:
            self._parts.append(self._event_to_part(event))

        if isinstance(event, ToolCallEvent):
            self._tool_calls.append({
                "tool_name": event.tool_name,
                "tool_args": event.tool_args,
                "tool_id": event.tool_id,
            })

        if isinstance(event, MetadataEvent):
            self._usage = event.metadata.get("usage", self._usage)

        if isinstance(event, ErrorEvent):
            self._error = event.message

        if isinstance(event, ResponseEndEvent):
            await self._flush(event)

    @staticmethod
    def _origin_metadata(event: BaseEvent) -> dict[str, Any]:
        """Origin identity persisted on every durable message part.

        ``source`` is the originating agent role for worker events, or the
        parent step's tool id for SDK calls nested inside an execute_python
        step (clients nest by it on reload). ``source_id`` is the unique
        worker instance ("role#ordinal") so a reload reconstructs the same
        per-worker grouping as the live stream. Both omitted for the lead.
        """
        metadata: dict[str, Any] = {}
        if event.source:
            metadata["source"] = event.source
        if event.source_id:
            metadata["source_id"] = event.source_id
        return metadata

    @classmethod
    def _event_to_part(cls, event: BaseEvent) -> dict[str, Any]:
        """Convert a message_part event to a chat message part dict."""
        metadata = cls._origin_metadata(event)

        if isinstance(event, ContentEvent):
            return TextPart(
                content=event.content,
                metadata=metadata,
            ).model_dump(mode="json")

        if isinstance(event, ToolCallEvent):
            return ToolCallPart(
                tool_name=event.tool_name,
                tool_args=event.tool_args,
                tool_id=event.tool_id,
                metadata=metadata,
            ).model_dump(mode="json")

        if isinstance(event, ToolReturnEvent):
            return ToolReturnPart(
                tool_name=event.tool_name,
                tool_id=event.tool_id,
                result=event.result,
                metadata=metadata,
            ).model_dump(mode="json")

        if isinstance(event, ReasoningEvent):
            return ReasoningPart(
                content=event.text or "",
                signature=event.signature,
                metadata=metadata,
            ).model_dump(mode="json")

        if isinstance(event, ErrorEvent):
            return ErrorPart(
                error_type=event.error_type,
                error_message=event.message,
                error_details=event.details,
                error_code=event.error_code,
                metadata=metadata,
            ).model_dump(mode="json")

        if isinstance(event, DocumentEvent):
            return DocumentPart(
                file_id=event.document_id,
                title=event.title,
                pointer=event.pointer,
                mime_type=event.mime_type,
                metadata=metadata,
            ).model_dump(mode="json")

        if isinstance(event, CitationEvent):
            return CitationPart(
                document_id=event.document_id,
                text=event.text,
                page=event.page,
                section=event.section,
                citation_id=event.citation_id,
                reference_number=event.reference_number,
                document_title=event.document_title,
                document_pointer=event.document_pointer,
                dataset_id=event.dataset_id,
                block_id=event.block_id,
                bbox=event.bbox,
                metadata=metadata,
            ).model_dump(mode="json")

        return TextPart(
            content=f"[{event.get_event_type_name()}]",
            metadata=metadata,
        ).model_dump(mode="json")

    async def _persist_user_message(self, event: UserMessageEvent) -> None:
        """Write the inbound user message to session_store."""
        if not self._session_store:
            return

        self._chat_id = event.chat_id
        if self._parent_id is None:
            self._parent_id = event.response_id

        title = _title_from_parts(event.parts)
        try:
            await self._session_store.ensure_session(
                event.chat_id, self._user_id, self._workspace_id, title=title
            )
        except Exception as e:
            _log_persist_failure(
                "ensure_session",
                e,
                chat_id=event.chat_id or "",
                chat_id_length=len(event.chat_id or ""),
                workspace_id=self._workspace_id,
            )

        msg = Message(
            message_id=event.response_id,
            chat_id=event.chat_id,
            parent_id=event.parent_id,
            kind="request",
            parts=event.parts,
            status="complete",
            model_name=event.model_name,
        )
        try:
            await self._session_store.create_message(msg)
        except Exception as e:
            _log_persist_failure(
                "create_message(user)",
                e,
                chat_id=event.chat_id or "",
                chat_id_length=len(event.chat_id or ""),
                message_id=event.response_id or "",
                message_id_length=len(event.response_id or ""),
                workspace_id=self._workspace_id,
            )

    async def _flush(self, end: ResponseEndEvent) -> None:
        """Write Message (if parts) and ExecutionRecord on completion."""
        meta = end.metadata or {}
        self._usage = meta.get("usage", self._usage)
        self._final_content = meta.get("final_content", self._final_content)
        self._model_name = str(meta.get("model_id") or self._model_name)
        duration_ms = meta.get("duration_ms", 0)
        status = end.status or "completed"
        self._terminal_status = status
        if not self._response_id:
            self._response_id = end.response_id

        self._terminal_metadata = meta

        if self._session_store and self._parts and self._chat_id:
            await self._flush_chat_message(end, status)

        if self._agent_store:
            await self._flush_execution_record(status, duration_ms)

    async def _flush_chat_message(self, end: ResponseEndEvent, status: str) -> None:
        """Write the accumulated response message to session_store."""
        metadata: dict[str, Any] = {}
        if self._error:
            metadata["error"] = self._error
        for key in ("call_log", "references"):
            value = (end.metadata or {}).get(key)
            if value is not None:
                metadata[key] = value

        # Ensure the session row exists first: a regenerate emits no
        # UserMessageEvent, so without this the response insert violates the
        # messages_chat_id_fkey. ensure_session is idempotent.
        try:
            await self._session_store.ensure_session(
                self._chat_id or "", self._user_id, self._workspace_id
            )
        except Exception as e:
            _log_persist_failure(
                "ensure_session(before flush)",
                e,
                chat_id=self._chat_id or "",
                chat_id_length=len(self._chat_id or ""),
                workspace_id=self._workspace_id,
            )

        msg = Message(
            message_id=self._response_id or end.response_id,
            chat_id=self._chat_id or "",
            parent_id=self._parent_id,
            kind="response",
            parts=self._parts,
            status=_resolve_chat_message_status(status),
            model_name=self._model_name,
            usage=self._usage,
            metadata=metadata,
        )
        try:
            await self._session_store.create_message(msg)
        except Exception as e:
            _log_persist_failure(
                "create_message(assistant)",
                e,
                chat_id=self._chat_id or "",
                chat_id_length=len(self._chat_id or ""),
                message_id=msg.message_id or "",
                message_id_length=len(msg.message_id or ""),
                workspace_id=self._workspace_id,
            )

    def _build_output_message(self) -> dict[str, Any] | None:
        """Compose the ExecutionRecord.output_message payload.

        Combines the chat-style ``content`` (if any text accumulated)
        with executor-specific keys from the terminal event metadata
        (``endpoint_ref``, ``dataset_ids``, ``notes``, ``output_refs``, and the
        ``had_tool_errors``/``tool_errors`` summary so a turn whose tools errored
        stays visible once the live event buffer has TTL'd).  Returns ``None``
        when there's nothing worth persisting.
        """
        payload: dict[str, Any] = {}
        if self._final_content:
            payload["content"] = self._final_content
        for key in (
            "endpoint_ref",
            "dataset_ids",
            "notes",
            "output_refs",
            "had_tool_errors",
            "tool_errors",
        ):
            value = self._terminal_metadata.get(key)
            if value is not None:
                payload[key] = value
        return payload or None

    async def _flush_execution_record(self, status: str, duration_ms: int) -> None:
        """Write the execution record to agent_store.

        Executor-specific terminal metadata is merged into ``output_message``
        so the state endpoint can project it back out once the live event buffer
        has TTL'd.
        """
        output_message = self._build_output_message()
        record = ExecutionRecord(
            id=self._response_id or "",
            user_id=self._user_id or "",
            workspace_id=self._workspace_id or "",
            script_id=self._script_id,
            started_at=self._started_at,
            completed_at=datetime.now(UTC),
            status=_resolve_execution_status(status),
            execution_mode=self._execution_mode,
            input_messages=[],
            output_message=output_message,
            tool_calls=self._tool_calls,
            token_usage=self._usage,
            duration_ms=duration_ms,
            tool_call_count=len(self._tool_calls),
            error=self._error,
        )
        try:
            await self._agent_store.log_execution(record)
        except Exception as e:
            _log_persist_failure(
                "log_execution",
                e,
                execution_id=record.id,
                chat_id=self._chat_id or "",
                workspace_id=self._workspace_id,
            )
