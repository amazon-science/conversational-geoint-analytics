"""Shared streaming infrastructure for event-driven agent responses.

This module provides the event model, serialization, protocols, and registry
shared between entmoot (producer) and fangorn-api (SSE consumer).

EventBuffer lives in entmoot (fangorn.entmoot.application.buffer) since it is only
used by the orchestration layer.
"""

from fangorn.heartwood.streaming.activity import ActivityPublisher
from fangorn.heartwood.streaming.events import (
    ArtifactEvent,
    BaseEvent,
    CitationEvent,
    ContentEvent,
    DocumentEvent,
    ErrorEvent,
    MetadataEvent,
    NoteEvent,
    ReasoningEvent,
    ResponseEndEvent,
    ResponseStartEvent,
    StatusEvent,
    ToolCallEvent,
    ToolReturnEvent,
    UIActionEvent,
    WorkerEndEvent,
    WorkerStartEvent,
)
from fangorn.heartwood.streaming.protocols import IEventStore, IStreamClient
from fangorn.heartwood.streaming.registry import EventRegistry, get_event_registry
from fangorn.heartwood.streaming.taxonomy import (
    ContentSegmentingEventType,
    StreamingEventType,
)

__all__ = [
    # Events
    "BaseEvent",
    "ResponseStartEvent",
    "ResponseEndEvent",
    "ContentEvent",
    "ToolCallEvent",
    "ToolReturnEvent",
    "MetadataEvent",
    "DocumentEvent",
    "CitationEvent",
    "StatusEvent",
    "ErrorEvent",
    "ReasoningEvent",
    "ArtifactEvent",
    "UIActionEvent",
    "WorkerStartEvent",
    "WorkerEndEvent",
    "NoteEvent",
    # Infrastructure
    "ActivityPublisher",
    "IEventStore",
    "IStreamClient",
    "EventRegistry",
    "get_event_registry",
    # Wire contract
    "StreamingEventType",
    "ContentSegmentingEventType",
]
