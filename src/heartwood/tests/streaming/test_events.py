"""Tests for heartwood streaming event model."""

from fangorn.heartwood.streaming import (
    ArtifactEvent,
    ContentEvent,
    ErrorEvent,
    ResponseEndEvent,
    ResponseStartEvent,
    StatusEvent,
    ToolCallEvent,
    UIActionEvent,
    get_event_registry,
)
from fangorn.heartwood.streaming.serialization import (
    deserialize_event,
    format_event_for_sse,
    get_event_type,
    is_completion_event,
    is_error_event,
    serialize_event,
)


class TestEventTypeNames:
    """Test event type name mapping."""

    def test_content_event_type(self):
        event = ContentEvent(response_id="r1", content="hello")
        assert event.get_event_type_name() == "content"

    def test_tool_call_event_type(self):
        event = ToolCallEvent(
            response_id="r1", tool_name="calc", tool_args={}, tool_id="t1"
        )
        assert event.get_event_type_name() == "tool_call"

    def test_response_start_event_type(self):
        event = ResponseStartEvent(
            response_id="r1",
            request_id="req1",
            chat_id="c1",
            task="chat",
            model_id="m1",
        )
        assert event.get_event_type_name() == "response_start"

    def test_ui_action_event_type(self):
        event = UIActionEvent(response_id="r1", action="filter_dataset")
        assert event.get_event_type_name() == "ui_action"


class TestEventSerialization:
    """Test serialize/deserialize roundtrip."""

    def test_content_event_roundtrip(self):
        original = ContentEvent(response_id="r1", sequence=5, content="hello world")
        json_str = serialize_event(original)
        restored = deserialize_event(json_str)
        assert isinstance(restored, ContentEvent)
        assert restored.content == "hello world"
        assert restored.sequence == 5

    def test_tool_call_roundtrip(self):
        original = ToolCallEvent(
            response_id="r1",
            tool_name="calculator",
            tool_args={"expression": "2+2"},
            tool_id="tc1",
        )
        json_str = serialize_event(original)
        restored = deserialize_event(json_str)
        assert isinstance(restored, ToolCallEvent)
        assert restored.tool_name == "calculator"

    def test_error_event_roundtrip(self):
        original = ErrorEvent(response_id="r1", error_type="runtime", message="oops")
        json_str = serialize_event(original)
        restored = deserialize_event(json_str)
        assert isinstance(restored, ErrorEvent)
        assert restored.message == "oops"

    def test_artifact_event_roundtrip(self):
        original = ArtifactEvent(
            response_id="r1",
            artifact_id="a1",
            title="Report",
            content="# Hello",
            artifact_type="markdown",
        )
        json_str = serialize_event(original)
        restored = deserialize_event(json_str)
        assert isinstance(restored, ArtifactEvent)
        assert restored.artifact_type == "markdown"


class TestEventFormatting:
    """Test SSE formatting."""

    def test_sse_format(self):
        event = ContentEvent(response_id="r1", content="hello")
        sse = format_event_for_sse(event)
        assert sse.startswith("event: content\n")
        assert "hello" in sse

    def test_to_sse_dict(self):
        event = StatusEvent(response_id="r1", status="thinking")
        sse = event.to_sse()
        assert sse["event_type"] == "status"
        assert sse["data"]["status"] == "thinking"


class TestEventTypeDetection:
    """Test dict-based event type detection."""

    def test_content_dict(self):
        assert get_event_type({"content": "hello"}) == "ContentEvent"

    def test_tool_call_dict(self):
        assert (
            get_event_type({"tool_name": "calc", "tool_id": "t1", "tool_args": {}})
            == "ToolCallEvent"
        )

    def test_tool_return_dict(self):
        assert (
            get_event_type({"tool_name": "calc", "tool_id": "t1", "result": "4"})
            == "ToolReturnEvent"
        )

    def test_error_dict(self):
        assert get_event_type({"error_type": "runtime"}) == "ErrorEvent"

    def test_base_event_instance(self):
        event = ContentEvent(response_id="r1", content="hi")
        assert get_event_type(event) == "ContentEvent"


class TestCompletionErrorDetection:
    """Test completion and error detection utilities."""

    def test_response_end_is_completion(self):
        event = ResponseEndEvent(response_id="r1", metadata={}, status="completed")
        assert is_completion_event(event)

    def test_content_is_not_completion(self):
        event = ContentEvent(response_id="r1", content="hi")
        assert not is_completion_event(event)

    def test_error_event_detected(self):
        event = ErrorEvent(response_id="r1", error_type="runtime", message="fail")
        assert is_error_event(event)

    def test_content_is_not_error(self):
        event = ContentEvent(response_id="r1", content="hi")
        assert not is_error_event(event)


class TestEventRegistry:
    """Test event registry."""

    def test_discovers_all_events(self):
        registry = get_event_registry()
        # +2 WorkerStart/End (spawned-subagent brackets) + NoteEvent (notes board
        # mirrored onto the stream). The DAG-plan events (PlanCreatedEvent,
        # DagUpdatedEvent) were removed with the plans-as-code rework, and
        # AlertTriggeredEvent with the declared-state alerts rework (a monitor's
        # state is a xylem row + derived feed, not a stream event).
        assert len(registry.get_all()) == 20

    def test_get_content_event(self):
        registry = get_event_registry()
        config = registry.get("content")
        assert config is not None
        assert config["event_class"] is ContentEvent
        assert config["creates_message_part"] is True

    def test_status_not_persisted(self):
        registry = get_event_registry()
        config = registry.get("status")
        assert config is not None
        assert config["persist_default"] is False

    def test_ui_action_not_persisted(self):
        registry = get_event_registry()
        config = registry.get("ui_action")
        assert config is not None
        assert config["persist_default"] is False


class TestEventDefaults:
    """Test event emit/persist defaults."""

    def test_content_defaults(self):
        evt = ContentEvent(response_id="t", content="x")
        assert evt.persist is True
        assert evt.emit is True
        assert evt.message_part is True

    def test_status_not_persisted(self):
        evt = StatusEvent(response_id="t", status="ok")
        assert evt.persist is False
        assert evt.message_part is False

    def test_ui_action_not_persisted(self):
        evt = UIActionEvent(response_id="t", action="zoom")
        assert evt.persist is False
        assert evt.message_part is False

    def test_artifact_no_message_part(self):
        evt = ArtifactEvent(response_id="t", artifact_id="a", title="t")
        assert evt.message_part is False


class TestScheduledExecutionEvents:
    """Test new scheduled execution and alert events."""

    def test_scheduled_execution_started_type_name(self):
        from fangorn.heartwood.streaming.events import ScheduledExecutionStartedEvent

        evt = ScheduledExecutionStartedEvent(
            response_id="exec-1",
            execution_type="plan",
            source_id="plan-abc",
            workspace_id="ws-1",
        )
        assert evt.get_event_type_name() == "scheduled_execution_started"
        assert evt.execution_id == "exec-1"

    def test_scheduled_execution_progress_type_name(self):
        from fangorn.heartwood.streaming.events import ScheduledExecutionProgressEvent

        evt = ScheduledExecutionProgressEvent(
            response_id="exec-1",
            execution_type="capability",
            source_id="build-xyz",
            step_id="fetch_data",
            status="running",
        )
        assert evt.get_event_type_name() == "scheduled_execution_progress"
        assert evt.persist is False

    def test_scheduled_execution_completed_type_name(self):
        from fangorn.heartwood.streaming.events import ScheduledExecutionCompletedEvent

        evt = ScheduledExecutionCompletedEvent(
            response_id="exec-1",
            execution_type="plan",
            source_id="plan-abc",
            status="completed",
            duration_ms=4500,
        )
        assert evt.get_event_type_name() == "scheduled_execution_completed"
        assert evt.duration_ms == 4500

    def test_scheduled_execution_started_roundtrip(self):
        from fangorn.heartwood.streaming.events import ScheduledExecutionStartedEvent

        original = ScheduledExecutionStartedEvent(
            response_id="exec-1",
            execution_type="plan",
            source_id="plan-abc",
            workspace_id="ws-1",
        )
        json_str = serialize_event(original)
        restored = deserialize_event(json_str)
        assert isinstance(restored, ScheduledExecutionStartedEvent)
        assert restored.execution_type == "plan"
        assert restored.source_id == "plan-abc"


class TestWorkerBracketEvents:
    """WorkerStart/End bracket a spawned subagent's sub-stream."""

    def test_type_names(self):
        from fangorn.heartwood.streaming.events import WorkerEndEvent, WorkerStartEvent

        start = WorkerStartEvent(response_id="r1", role="ml-trainer", goal="rf")
        end = WorkerEndEvent(response_id="r1", role="ml-trainer", status="completed")
        assert start.get_event_type_name() == "worker_start"
        assert end.get_event_type_name() == "worker_end"

    def test_roundtrip_preserves_identity(self):
        from fangorn.heartwood.streaming.events import WorkerStartEvent

        original = WorkerStartEvent(response_id="r1", role="ml-trainer", goal="rf")
        # spawn() stamps these so the UI can route to the right box.
        original.source = "ml-trainer"
        original.source_id = "ml-trainer#2"
        restored = deserialize_event(serialize_event(original))
        assert isinstance(restored, WorkerStartEvent)
        assert restored.role == "ml-trainer"
        assert restored.goal == "rf"
        assert restored.source == "ml-trainer"
        assert restored.source_id == "ml-trainer#2"

    def test_source_id_reaches_sse_payload(self):
        from fangorn.heartwood.streaming.events import WorkerEndEvent

        event = WorkerEndEvent(response_id="r1", role="ml-trainer", status="failed")
        event.source_id = "ml-trainer#1"
        # to_sse does a full model_dump, so source_id rides the stream for free.
        assert event.to_sse()["data"]["source_id"] == "ml-trainer#1"


class TestUIActionValidatedFlag:
    """``UIActionEvent.validated`` carries the server→browser trust contract.

    Xylem's UIAction tool decides whether a map action is legal, and the browser
    applies validated actions without re-checking them against its own
    ~10s-lagging cache (#529). The flag is what tells the two apart, so both its
    default and its wire presence are load-bearing.
    """

    def test_defaults_to_validated(self):
        from fangorn.heartwood.streaming.events import UIActionEvent

        # Default True keeps a producer that predates the field — and every
        # action the sandbox ``ui`` namespace emits post-validation — on the
        # trusted path. Defaulting False would push all of them through the
        # browser's permissive re-check and reintroduce the veto bug.
        event = UIActionEvent(response_id="r1", action="set_active_dataset")
        assert event.validated is True

    def test_unvalidated_is_explicit(self):
        from fangorn.heartwood.streaming.events import UIActionEvent

        event = UIActionEvent(
            response_id="r1", action="set_active_dataset", validated=False
        )
        assert event.validated is False

    def test_flag_reaches_the_sse_payload(self):
        from fangorn.heartwood.streaming.events import UIActionEvent

        # The browser reads this off the wire; if it never serializes, every
        # action silently looks validated.
        event = UIActionEvent(
            response_id="r1", action="set_active_dataset", validated=False
        )
        assert event.to_sse()["data"]["validated"] is False

    def test_roundtrip_preserves_the_flag(self):
        from fangorn.heartwood.streaming.events import UIActionEvent

        original = UIActionEvent(
            response_id="r1",
            action="set_active_dataset",
            params={"dataset_id": "cedar-1"},
            validated=False,
        )
        restored = deserialize_event(serialize_event(original))
        assert isinstance(restored, UIActionEvent)
        assert restored.validated is False
        assert restored.params == {"dataset_id": "cedar-1"}


class TestCitationEventDocumentFields:
    """CitationEvent carries the block a citation points at, and its bbox."""

    def test_new_fields_default_to_none(self):
        from fangorn.heartwood.streaming.events import CitationEvent

        event = CitationEvent(response_id="r1", document_id="d1", text="quote")
        assert event.dataset_id is None
        assert event.block_id is None
        assert event.bbox is None

    def test_roundtrip_preserves_block_and_bbox(self):
        from fangorn.heartwood.models import BoundingBox
        from fangorn.heartwood.streaming.events import CitationEvent

        original = CitationEvent(
            response_id="r1",
            document_id="d1",
            text="quote",
            page=4,
            dataset_id="ds1",
            block_id="b-17",
            bbox=BoundingBox(left=0.1, top=0.2, width=0.5, height=0.05),
        )
        restored = deserialize_event(serialize_event(original))
        assert isinstance(restored, CitationEvent)
        assert restored.dataset_id == "ds1"
        assert restored.block_id == "b-17"
        assert restored.bbox == original.bbox

    def test_bbox_reaches_the_sse_payload_as_an_object(self):
        from fangorn.heartwood.models import BoundingBox
        from fangorn.heartwood.streaming.events import CitationEvent

        event = CitationEvent(
            response_id="r1",
            document_id="d1",
            text="quote",
            bbox=BoundingBox(left=0.1, top=0.2, width=0.5, height=0.05),
        )
        assert event.to_sse()["data"]["bbox"] == {
            "left": 0.1,
            "top": 0.2,
            "width": 0.5,
            "height": 0.05,
        }
