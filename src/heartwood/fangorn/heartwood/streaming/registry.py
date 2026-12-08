"""Event registry for auto-discovering and managing streaming events."""

import inspect
import logging
from typing import TypedDict

from fangorn.heartwood.streaming import events
from fangorn.heartwood.streaming.events import BaseEvent

logger = logging.getLogger(__name__)


class EventConfig(TypedDict):
    """Configuration for a registered event type."""

    event_class: type[BaseEvent]
    type_name: str
    persist_default: bool
    emit_default: bool
    creates_message_part: bool


class EventRegistry:
    """Registry for streaming events.

    Automatically discovers all BaseEvent subclasses from the events module
    and registers them with their configuration metadata.
    """

    def __init__(self) -> None:
        self._events: dict[str, EventConfig] = {}
        self._initialized = False

    def discover_and_register_events(self) -> None:
        """Auto-discover all BaseEvent subclasses from the events module."""
        if self._initialized:
            return

        for _name, obj in inspect.getmembers(events, inspect.isclass):
            if not issubclass(obj, BaseEvent) or obj is BaseEvent:
                continue

            class_name = obj.__name__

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

            type_name = type_mapping.get(class_name, class_name.lower())

            def _field_default(cls, name, fallback):
                info = cls.model_fields.get(name)
                return info.default if info and hasattr(info, "default") else fallback

            persist_default = _field_default(obj, "persist", True)
            emit_default = _field_default(obj, "emit", True)
            creates_message_part = _field_default(obj, "message_part", False)

            self._events[type_name] = EventConfig(
                event_class=obj,
                type_name=type_name,
                persist_default=persist_default,
                emit_default=emit_default,
                creates_message_part=creates_message_part,
            )

        self._initialized = True
        logger.debug(f"Event registry initialized with {len(self._events)} event types")

    def get(self, type_name: str) -> EventConfig | None:
        """Get event configuration by type name."""
        return self._events.get(type_name)

    def get_all(self) -> dict[str, EventConfig]:
        """Get all registered events."""
        return self._events.copy()

    def get_event_class(self, type_name: str) -> type[BaseEvent] | None:
        """Get event class by type name."""
        config = self.get(type_name)
        return config["event_class"] if config else None

    def get_all_type_names(self) -> list[str]:
        """Get all registered event type names."""
        return list(self._events.keys())

    def has_event(self, type_name: str) -> bool:
        """Check if an event type is registered."""
        return type_name in self._events

    def get_type_name_mapping(self) -> dict[str, str]:
        """Get mapping of class names to type names."""
        return {
            config["event_class"].__name__: config["type_name"]
            for config in self._events.values()
        }


_event_registry: EventRegistry | None = None


def get_event_registry() -> EventRegistry:
    """Get the global event registry singleton."""
    global _event_registry
    if _event_registry is None:
        _event_registry = EventRegistry()
        _event_registry.discover_and_register_events()
    return _event_registry
