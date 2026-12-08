"""Tests for EventPersistence — event accumulation and flush logic."""

from unittest.mock import AsyncMock

import pytest

from fangorn.entmoot.application.persistence import EventPersistence, is_failure_status
from fangorn.heartwood.streaming.events import (
    ContentEvent,
    ResponseEndEvent,
    ResponseStartEvent,
    UserMessageEvent,
)

_UNSET = object()


class TestFailureStatusClassification:
    """A non-clean terminal status must classify as a failure."""

    @pytest.mark.parametrize("status", ["failed", "error"])
    def test_failure_statuses(self, status: str) -> None:
        assert is_failure_status(status) is True

    @pytest.mark.parametrize("status", ["completed", "awaiting_training", "cancelled"])
    def test_non_failure_statuses(self, status: str) -> None:
        assert is_failure_status(status) is False


class TestDurableScriptOutputs:
    @pytest.mark.asyncio
    async def test_terminal_output_refs_are_stored_in_output_message(self):
        agent_store = AsyncMock()
        agent_store.log_execution = AsyncMock()
        persistence = _make_persistence(
            agent_store=agent_store,
            session_store=None,
            execution_mode="script",
            script_id="script-1",
            user_id="user-1",
            workspace_id="ws-1",
        )

        await persistence.handle(
            ResponseStartEvent(
                response_id="exec-1",
                request_id="",
                chat_id="exec-1",
                task="script",
                model_id="script",
            )
        )
        await persistence.handle(
            ResponseEndEvent(
                response_id="exec-1",
                status="completed",
                metadata={
                    "output_refs": [
                        {"id": "ds-raw"},
                        {"id": "ds-final", "title": "result"},
                    ]
                },
            )
        )

        record = agent_store.log_execution.await_args.args[0]
        assert record.script_id == "script-1"
        assert record.output_message == {
            "output_refs": [
                {"id": "ds-raw"},
                {"id": "ds-final", "title": "result"},
            ]
        }


def _make_persistence(
    agent_store=_UNSET,
    session_store=_UNSET,
    **kwargs,
) -> EventPersistence:
    if agent_store is _UNSET:
        agent_store = AsyncMock()
        agent_store.log_execution = AsyncMock()
    if session_store is _UNSET:
        session_store = AsyncMock()
        session_store.create_message = AsyncMock()
    return EventPersistence(
        agent_store=agent_store,
        session_store=session_store,
        **kwargs,
    )


class TestParentIdLinkage:
    @pytest.mark.asyncio
    async def test_response_links_to_user_message(self):
        session_store = AsyncMock()
        session_store.create_message = AsyncMock()
        agent_store = AsyncMock()
        agent_store.log_execution = AsyncMock()

        persistence = _make_persistence(
            agent_store=agent_store,
            session_store=session_store,
        )

        await persistence.handle(
            UserMessageEvent(
                response_id="msg-1",
                sequence=0,
                chat_id="chat-1",
                parent_id="prev-resp",
                parts=[{"part_kind": "text", "content": "Hello"}],
            )
        )

        await persistence.handle(
            ResponseStartEvent(
                response_id="resp-1",
                sequence=1,
                request_id="msg-1",
                chat_id="chat-1",
                task="chat",
                model_id="test-model",
            )
        )

        await persistence.handle(
            ContentEvent(response_id="resp-1", sequence=2, content="World")
        )

        await persistence.handle(
            ResponseEndEvent(
                response_id="resp-1",
                sequence=3,
                status="complete",
                metadata={},
            )
        )

        assert session_store.create_message.await_count == 2
        response_msg = session_store.create_message.call_args_list[1].args[0]
        assert response_msg.parent_id == "msg-1"
        assert response_msg.kind == "response"

    @pytest.mark.asyncio
    async def test_response_uses_terminal_fallback_model_attribution(self):
        session_store = AsyncMock()
        session_store.create_message = AsyncMock()
        persistence = _make_persistence(session_store=session_store)

        await persistence.handle(
            UserMessageEvent(
                response_id="msg-1",
                chat_id="chat-1",
                parts=[{"part_kind": "text", "content": "Hello"}],
            )
        )
        await persistence.handle(
            ResponseStartEvent(
                response_id="resp-1",
                request_id="msg-1",
                chat_id="chat-1",
                task="chat",
                model_id="primary-model",
            )
        )
        await persistence.handle(
            ContentEvent(response_id="resp-1", content="Fallback answered")
        )
        await persistence.handle(
            ResponseEndEvent(
                response_id="resp-1",
                status="complete",
                metadata={"model_id": "fallback-model"},
            )
        )

        response = session_store.create_message.call_args_list[1].args[0]
        assert response.model_name == "fallback-model"

    @pytest.mark.asyncio
    async def test_parent_id_not_overwritten_by_duplicate(self):
        session_store = AsyncMock()
        session_store.create_message = AsyncMock()

        persistence = _make_persistence(session_store=session_store)

        await persistence.handle(
            UserMessageEvent(
                response_id="msg-1",
                sequence=0,
                chat_id="chat-1",
                parent_id="prev-resp",
                parts=[{"part_kind": "text", "content": "First"}],
            )
        )
        assert persistence._parent_id == "msg-1"

        await persistence.handle(
            UserMessageEvent(
                response_id="msg-2",
                sequence=0,
                chat_id="chat-1",
                parent_id="prev-resp",
                parts=[{"part_kind": "text", "content": "Duplicate"}],
            )
        )
        assert persistence._parent_id == "msg-1"

    @pytest.mark.asyncio
    async def test_user_message_parent_id_passed_through(self):
        session_store = AsyncMock()
        session_store.create_message = AsyncMock()

        persistence = _make_persistence(session_store=session_store)

        await persistence.handle(
            UserMessageEvent(
                response_id="msg-1",
                sequence=0,
                chat_id="chat-1",
                parent_id="prev-resp-id",
                parts=[{"part_kind": "text", "content": "Hello"}],
            )
        )

        session_store.create_message.assert_awaited_once()
        created_msg = session_store.create_message.call_args.args[0]
        assert created_msg.message_id == "msg-1"
        assert created_msg.chat_id == "chat-1"
        assert created_msg.parent_id == "prev-resp-id"


class TestUserMessagePersistence:
    @pytest.mark.asyncio
    async def test_persisted_with_all_fields(self):
        session_store = AsyncMock()
        session_store.create_message = AsyncMock()

        persistence = _make_persistence(session_store=session_store)

        await persistence.handle(
            UserMessageEvent(
                response_id="msg-1",
                sequence=0,
                chat_id="chat-1",
                parent_id="prev-resp",
                parts=[{"part_kind": "text", "content": "Hello"}],
                model_name="test-model",
            )
        )

        session_store.create_message.assert_awaited_once()
        msg = session_store.create_message.call_args.args[0]
        assert msg.message_id == "msg-1"
        assert msg.chat_id == "chat-1"
        assert msg.parent_id == "prev-resp"
        assert msg.kind == "request"
        assert msg.status == "complete"
        assert msg.model_name == "test-model"

    @pytest.mark.asyncio
    async def test_skipped_without_session_store(self):
        persistence = _make_persistence(session_store=None)

        await persistence.handle(
            UserMessageEvent(
                response_id="msg-1",
                sequence=0,
                chat_id="chat-1",
                parts=[],
            )
        )

        assert persistence._parent_id is None


class TestSessionEnsuredBeforeResponseFlush:
    """Regression: flows without a UserMessageEvent must still create the
    session row before persisting the response message, or create_message
    violates the messages_chat_id_fkey foreign key (a regenerate emits
    ResponseStartEvent but no UserMessageEvent)."""

    @pytest.mark.asyncio
    async def test_response_flush_ensures_session_without_user_message(self):
        session_store = AsyncMock()
        session_store.ensure_session = AsyncMock()
        session_store.create_message = AsyncMock()

        persistence = _make_persistence(
            agent_store=None,
            session_store=session_store,
            user_id="user-1",
            workspace_id="ws-1",
        )

        # No UserMessageEvent — chat_id is set from ResponseStartEvent only.
        await persistence.handle(
            ResponseStartEvent(
                response_id="resp-1",
                sequence=0,
                request_id="req-1",
                chat_id="chat-noseed",
                task="chat",
                model_id="test-model",
            )
        )
        await persistence.handle(
            ContentEvent(response_id="resp-1", sequence=1, content="hi")
        )
        await persistence.handle(
            ResponseEndEvent(
                response_id="resp-1",
                sequence=2,
                status="complete",
                metadata={},
            )
        )

        # The session must be ensured before the response message is written.
        session_store.ensure_session.assert_awaited_once()
        ensure_args = session_store.ensure_session.call_args.args
        assert ensure_args[0] == "chat-noseed"
        session_store.create_message.assert_awaited_once()
        msg = session_store.create_message.call_args.args[0]
        assert msg.chat_id == "chat-noseed"
        assert msg.kind == "response"


class TestEndStatusPersistence:
    @pytest.mark.parametrize(
        ("end_status", "stored"),
        [
            ("completed", "complete"),
            ("cancelled", "cancelled"),
            ("incomplete", "incomplete"),
            ("error", "error"),
        ],
    )
    @pytest.mark.asyncio
    async def test_end_status_reaches_the_replayed_marker(self, end_status, stored):
        from fangorn.entmoot.utils import chat_parts_to_messages

        session_store = AsyncMock()
        persistence = _make_persistence(agent_store=None, session_store=session_store)
        await persistence.handle(
            ResponseStartEvent(
                response_id="resp-1",
                sequence=0,
                request_id="req-1",
                chat_id="chat-1",
                task="chat",
                model_id="test-model",
            )
        )
        await persistence.handle(
            ContentEvent(response_id="resp-1", sequence=1, content="partial")
        )
        await persistence.handle(
            ResponseEndEvent(
                response_id="resp-1", sequence=2, status=end_status, metadata={}
            )
        )

        msg = session_store.create_message.call_args.args[0]
        assert msg.status == stored
        (replayed,) = chat_parts_to_messages([msg.model_dump(mode="json")])
        assert replayed.content.startswith("partial")
        assert (replayed.content != "partial") == (stored != "complete")


class TestToolEventLineagePersistence:
    """Tool call/return parts persist the parent-step lineage (``source``)
    so clients can rebuild the execute_python nesting on reload."""

    def test_source_persisted_in_part_metadata(self):
        from fangorn.entmoot.application.persistence import EventPersistence
        from fangorn.heartwood.streaming.events import ToolCallEvent, ToolReturnEvent

        call = ToolCallEvent(
            response_id="r1",
            tool_name="roots-platform-analytics_RunSQLQuery",
            tool_args={"sql": "SELECT 1"},
            tool_id="cedar-abc",
            source="tooluse_STEP1",
        )
        ret = ToolReturnEvent(
            response_id="r1",
            tool_name="roots-platform-analytics_RunSQLQuery",
            tool_id="cedar-abc",
            result={"id": "ds-1"},
            source="tooluse_STEP1",
        )
        call_part = EventPersistence._event_to_part(call)
        ret_part = EventPersistence._event_to_part(ret)
        assert call_part["metadata"] == {"source": "tooluse_STEP1"}
        assert ret_part["metadata"] == {"source": "tooluse_STEP1"}

    def test_unparented_events_have_empty_metadata(self):
        from fangorn.entmoot.application.persistence import EventPersistence
        from fangorn.heartwood.streaming.events import ToolCallEvent

        call = ToolCallEvent(
            response_id="r1",
            tool_name="execute_python",
            tool_args={"code": "x=1"},
            tool_id="tooluse_STEP1",
        )
        part = EventPersistence._event_to_part(call)
        assert part["metadata"] == {}


class TestCitationPersistence:
    """A persisted CitationPart keeps the block and bbox, so a reload can draw
    the box without re-resolving the citation."""

    def test_block_fields_round_trip_to_the_part(self):
        from fangorn.entmoot.application.persistence import EventPersistence
        from fangorn.entmoot.domain.models.chat import CitationPart
        from fangorn.heartwood.models import BoundingBox
        from fangorn.heartwood.streaming.events import CitationEvent

        event = CitationEvent(
            response_id="r1",
            document_id="d1",
            text="quote",
            page=4,
            dataset_id="ds1",
            block_id="b-17",
            reference_number=2,
            bbox=BoundingBox(left=0.1, top=0.2, width=0.5, height=0.05),
        )
        part = CitationPart.model_validate(EventPersistence._event_to_part(event))
        assert part.reference_number == 2
        assert part.dataset_id == "ds1"
        assert part.block_id == "b-17"
        assert part.bbox == event.bbox

    def test_old_parts_without_the_fields_still_load(self):
        from fangorn.entmoot.domain.models.chat import CitationPart

        part = CitationPart.model_validate({
            "part_kind": "citation",
            "document_id": "d1",
            "text": "quote",
        })
        assert part.dataset_id is None
        assert part.block_id is None
        assert part.bbox is None


class TestWorkerIdentityPersistence:
    """Every durable part kind persists ``{source, source_id}`` so a database
    reload reconstructs the same worker grouping as the live stream (#609)."""

    _ORIGIN = {"source": "researcher", "source_id": "researcher#2"}

    def _events(self):
        from fangorn.heartwood.streaming.events import (
            CitationEvent,
            ContentEvent,
            DocumentEvent,
            ErrorEvent,
            ReasoningEvent,
            ToolCallEvent,
            ToolReturnEvent,
        )

        return [
            ContentEvent(response_id="r1", content="hello", **self._ORIGIN),
            ToolCallEvent(
                response_id="r1",
                tool_name="execute_python",
                tool_args={},
                tool_id="t1",
                **self._ORIGIN,
            ),
            ToolReturnEvent(
                response_id="r1",
                tool_name="execute_python",
                tool_id="t1",
                result={},
                **self._ORIGIN,
            ),
            ReasoningEvent(response_id="r1", text="hmm", **self._ORIGIN),
            ErrorEvent(
                response_id="r1",
                error_type="Boom",
                message="bad",
                **self._ORIGIN,
            ),
            DocumentEvent(
                response_id="r1",
                document_id="d1",
                title="Doc",
                pointer="s3://b/k",
                mime_type="application/pdf",
                **self._ORIGIN,
            ),
            CitationEvent(
                response_id="r1",
                document_id="d1",
                text="quote",
                **self._ORIGIN,
            ),
        ]

    def test_every_part_kind_round_trips_worker_identity(self):
        from fangorn.entmoot.application.persistence import EventPersistence

        for event in self._events():
            part = EventPersistence._event_to_part(event)
            assert part["metadata"]["source"] == "researcher", part["part_kind"]
            assert part["metadata"]["source_id"] == "researcher#2", part["part_kind"]

    def test_nested_sdk_lineage_survives_alongside_source_id(self):
        """A worker's nested SDK call keeps its parent tool id as source while
        gaining the worker's source_id."""
        from fangorn.entmoot.application.persistence import EventPersistence
        from fangorn.heartwood.streaming.events import ToolCallEvent

        call = ToolCallEvent(
            response_id="r1",
            tool_name="xylem_Query",
            tool_args={},
            tool_id="cedar-1",
            source="tooluse_STEP1",
            source_id="researcher#2",
        )
        part = EventPersistence._event_to_part(call)
        assert part["metadata"] == {
            "source": "tooluse_STEP1",
            "source_id": "researcher#2",
        }

    def test_lead_events_persist_no_origin_metadata(self):
        from fangorn.entmoot.application.persistence import EventPersistence
        from fangorn.heartwood.streaming.events import ContentEvent

        part = EventPersistence._event_to_part(
            ContentEvent(response_id="r1", content="lead text")
        )
        assert part["metadata"] == {}


class TestTerminalDurationIsPersisted:
    """`duration_ms` must reach the ExecutionRecord from the terminal event.

    `_flush` reads the persisted duration from the TERMINAL event's metadata
    (`meta.get("duration_ms", 0)`) — it never measures anything itself. So an
    executor that publishes a terminal without stamping `duration_ms` silently
    records EVERY run as 0ms, which is exactly what run history then shows.
    That shipped for chat: all 82 chat records in one live cluster read 0ms
    while their real wall-clock p50 was 27s.

    These pin the contract at the layer that consumes it; the per-executor tests
    assert that each executor actually stamps it.
    """

    @pytest.mark.asyncio
    async def test_duration_from_terminal_metadata_is_recorded(self):
        agent_store = AsyncMock()
        agent_store.log_execution = AsyncMock()
        p = _make_persistence(agent_store=agent_store, session_store=None)

        await p.handle(
            ResponseStartEvent(
                response_id="r1",
                sequence=0,
                request_id="",
                chat_id="c1",
                task="chat",
                model_id="test-model",
            )
        )
        await p.handle(
            ResponseEndEvent(
                response_id="r1",
                status="completed",
                metadata={"duration_ms": 12345, "final_content": "done"},
                chat_id="c1",
            )
        )

        agent_store.log_execution.assert_awaited_once()
        assert agent_store.log_execution.await_args.args[0].duration_ms == 12345

    @pytest.mark.asyncio
    async def test_terminal_without_duration_records_zero(self):
        """Documents the failure mode: no stamp → 0ms, silently.

        This is why the invariant needs per-executor tests — the persistence
        layer cannot detect a missing stamp, it just writes 0.
        """
        agent_store = AsyncMock()
        agent_store.log_execution = AsyncMock()
        p = _make_persistence(agent_store=agent_store, session_store=None)

        await p.handle(
            ResponseStartEvent(
                response_id="r1",
                sequence=0,
                request_id="",
                chat_id="c1",
                task="chat",
                model_id="test-model",
            )
        )
        await p.handle(
            ResponseEndEvent(
                response_id="r1",
                status="completed",
                metadata={"final_content": "done"},
                chat_id="c1",
            )
        )

        assert agent_store.log_execution.await_args.args[0].duration_ms == 0


class TestTerminalToolErrorsPersisted:
    """A turn whose tools errored must stay visible after the live buffer TTLs.

    The chat executor stamps ``had_tool_errors``/``tool_errors`` onto the
    terminal event; ``_build_output_message`` must carry both into the persisted
    ExecutionRecord, not just the live SSE stream (#522 wants a failed turn
    visible afterwards). Without the whitelist the record reads as a clean
    success once the buffer expires.
    """

    @pytest.mark.asyncio
    async def test_tool_errors_reach_output_message(self):
        agent_store = AsyncMock()
        agent_store.log_execution = AsyncMock()
        p = _make_persistence(agent_store=agent_store, session_store=None)

        await p.handle(
            ResponseStartEvent(
                response_id="r1",
                sequence=0,
                request_id="",
                chat_id="c1",
                task="chat",
                model_id="test-model",
            )
        )
        await p.handle(
            ResponseEndEvent(
                response_id="r1",
                status="completed",
                metadata={
                    "final_content": "done",
                    "had_tool_errors": True,
                    "tool_errors": {
                        "count": 2,
                        "tools": ["fangorn.roots.geospatial.esri.query"],
                        "first_error": "upstream 504",
                    },
                },
                chat_id="c1",
            )
        )

        output_message = agent_store.log_execution.await_args.args[0].output_message
        assert output_message["had_tool_errors"] is True
        assert output_message["tool_errors"] == {
            "count": 2,
            "tools": ["fangorn.roots.geospatial.esri.query"],
            "first_error": "upstream 504",
        }


class TestTerminalMetadataPersisted:
    """call_log + references ride the persisted message, not just the stream.

    The chat renders the 'what ran' disclosure and reference chips from these;
    without persisting them the features are empty after a page reload.
    """

    @pytest.mark.asyncio
    async def test_call_log_and_references_persist_to_message_metadata(self):
        session_store = AsyncMock()
        session_store.create_message = AsyncMock()
        session_store.ensure_session = AsyncMock()
        p = _make_persistence(
            session_store=session_store, agent_store=None, user_id="u", workspace_id="w"
        )

        await p.handle(
            ResponseStartEvent(
                response_id="r1",
                request_id="",
                chat_id="c1",
                task="chat",
                model_id="test-model",
            )
        )
        await p.handle(ContentEvent(response_id="r1", sequence=1, content="done"))
        await p.handle(
            ResponseEndEvent(
                response_id="r1",
                status="completed",
                chat_id="c1",
                metadata={
                    "call_log": [
                        {"tool_name": "roots-mlops-training_Deploy", "result": "{}"}
                    ],
                    "references": [
                        {"kind": "capability", "label": "quake", "ref": "quake"}
                    ],
                },
            )
        )

        msg = session_store.create_message.await_args.args[0]
        assert msg.metadata["references"][0]["ref"] == "quake"
        assert msg.metadata["call_log"][0]["tool_name"] == "roots-mlops-training_Deploy"


class TestErrorCodePersisted:
    """An error part carries the originating ``FangornError``'s code.

    The live stream already hands ``error_code`` to the client, which uses it to
    tell an unrecoverable session (``SESSION_UNRECOVERABLE``, from the
    history-load guards) from a retryable turn failure. Dropping it here would
    restore the generic "please try again" dead end on the next page reload,
    since the reloaded card is rebuilt from this part.
    """

    def test_error_code_reaches_the_persisted_part(self):
        from fangorn.entmoot.application.persistence import EventPersistence
        from fangorn.heartwood.streaming.events import ErrorEvent

        part = EventPersistence._event_to_part(
            ErrorEvent(
                response_id="r1",
                error_type="SessionError",
                message="I encountered an error processing your request.",
                error_code="SESSION_UNRECOVERABLE",
            )
        )

        assert part["error_type"] == "SessionError"
        assert part["error_code"] == "SESSION_UNRECOVERABLE"

    def test_error_without_a_code_persists_none(self):
        from fangorn.entmoot.application.persistence import EventPersistence
        from fangorn.heartwood.streaming.events import ErrorEvent

        part = EventPersistence._event_to_part(
            ErrorEvent(response_id="r1", error_type="Boom", message="bad")
        )

        assert part["error_code"] is None
