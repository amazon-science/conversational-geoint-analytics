"""Serialization utilities for streaming events."""

import contextlib
import json
import re
from datetime import datetime, timezone
from typing import Any, Union, cast

from fangorn.heartwood.streaming.events import BaseEvent, StatusEvent
from fangorn.heartwood.streaming.registry import get_event_registry


def get_event_type(event: Union[BaseEvent, dict[str, Any]]) -> str:
    """Get the consistent event type name from any event format."""
    if isinstance(event, dict):
        if "event_type" in event:
            return event["event_type"]

        if (
            "request_id" in event
            and "chat_id" in event
            and "task" in event
            and "model_id" in event
        ):
            return "ResponseStartEvent"

        if "status" in event and "usage" in event:
            return "ResponseEndEvent"

        if "status" in event:
            return "StatusEvent"

        if "error_type" in event or "error" in event:
            return "ErrorEvent"

        if "tool_name" in event and "tool_id" in event:
            if "result" in event:
                return "ToolReturnEvent"
            elif "tool_args" in event:
                return "ToolCallEvent"
            else:
                return "ToolCallEvent"

        if "tool_name" in event or "tool_id" in event:
            return "ToolCallEvent"

        if "document_id" in event and ("title" in event or "pointer" in event):
            return "DocumentEvent"

        if "metadata" in event:
            return "MetadataEvent"

        if (
            "usage" in event
            and len([
                k
                for k in event
                if k
                not in [
                    "response_id",
                    "sequence",
                    "emit",
                    "persist",
                    "timestamp",
                    "usage",
                ]
            ])
            == 0
        ):
            return "MetadataEvent"

        if "text" in event and ("signature" in event or "redacted_content" in event):
            return "ReasoningEvent"

        if "content" in event and isinstance(event["content"], str):
            return "ContentEvent"

        if "event" in event:
            nested_event = event["event"]
            if isinstance(nested_event, dict):
                if "contentBlockDelta" in nested_event:
                    return "ContentEvent"
                elif "messageStart" in nested_event:
                    return "ResponseStartEvent"
                elif "messageStop" in nested_event:
                    return "ResponseEndEvent"

        if "data" in event and isinstance(event["data"], str):
            return "ContentEvent"

        return "dict_event"
    else:
        return type(event).__name__


def is_completion_event(event: Union[BaseEvent, dict[str, Any]]) -> bool:
    """Check if an event represents a completion."""
    event_type = get_event_type(event)

    if event_type == "ResponseEndEvent":
        return True

    if event_type == "StatusEvent":
        if isinstance(event, BaseEvent):
            status = cast(StatusEvent, event).status
        else:
            status = event.get("status", "")
        return status in ["completed", "complete"]

    return False


def is_error_event(event: Union[BaseEvent, dict[str, Any]]) -> bool:
    """Check if an event represents an error."""
    event_type = get_event_type(event)

    if event_type == "ErrorEvent":
        return True

    if event_type == "StatusEvent":
        if isinstance(event, BaseEvent):
            status = cast(StatusEvent, event).status
        else:
            status = event.get("status", "")
        return status == "error"

    if isinstance(event, dict):
        return "error_type" in event or "error" in event

    return False


def get_event_id(event: Union[BaseEvent, dict[str, Any]]) -> str:
    """Generate a unique identifier for an event for deduplication."""
    if isinstance(event, BaseEvent):
        response_id = event.response_id
        sequence = event.sequence
    else:
        response_id = event.get("response_id", "unknown")
        sequence = event.get("sequence", 0)

    event_type = get_event_type(event)
    return f"{response_id}:{sequence}:{event_type}"


def get_event_type_snake_case(event: Union[BaseEvent, dict[str, Any]]) -> str:
    """Get event type in snake_case format for client consumption."""
    pascal_case = get_event_type(event)
    registry = get_event_registry()
    type_mapping = registry.get_type_name_mapping()
    return type_mapping.get(pascal_case, _to_snake_case(pascal_case))


def _to_snake_case(pascal_case: str) -> str:
    return re.sub("([A-Z])", r"_\1", pascal_case).lower().lstrip("_")


def serialize_event(event: BaseEvent) -> str:
    """Serialize a BaseEvent to JSON with type information for reconstruction."""
    event_data = event.model_dump()
    event_data["__event_type__"] = type(event).__name__

    if "timestamp" in event_data and isinstance(event_data["timestamp"], datetime):
        event_data["timestamp"] = event_data["timestamp"].isoformat()

    return json.dumps(event_data)


def deserialize_event(json_str: str) -> BaseEvent:
    """Deserialize JSON back to the correct BaseEvent subclass."""
    try:
        data = json.loads(json_str)
    except json.JSONDecodeError as e:
        raise ValueError(f"Invalid JSON: {e}") from e

    event_type = data.pop("__event_type__", None)
    if not event_type:
        raise ValueError("Missing __event_type__ in serialized event") from None

    if "timestamp" in data and isinstance(data["timestamp"], str):
        with contextlib.suppress(ValueError):
            data["timestamp"] = datetime.fromisoformat(
                data["timestamp"].replace("Z", "+00:00")
            )

    registry = get_event_registry()
    event_class = None
    for _type_name, config in registry.get_all().items():
        if config["event_class"].__name__ == event_type:
            event_class = config["event_class"]
            break

    if not event_class:
        raise ValueError(f"Unknown event type: {event_type}") from None

    try:
        return event_class(**data)
    except Exception as e:
        raise ValueError(f"Failed to reconstruct {event_type}: {e}") from e


def format_event_for_sse(event: BaseEvent) -> str:
    """Format a BaseEvent for SSE delivery."""
    sse_format = event.to_sse()
    return (
        f"event: {sse_format['event_type']}\ndata: {json.dumps(sse_format['data'])}\n\n"
    )


def format_event_for_websocket(event: BaseEvent) -> str:
    """Format a BaseEvent for WebSocket delivery."""
    ws_format = event.to_websocket()
    message = {
        "type": "event",
        "data": ws_format,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    return json.dumps(message, default=str)


def format_event_for_sync(event: BaseEvent) -> dict[str, Any]:
    """Format a BaseEvent for synchronous/invoke API delivery."""
    return event.to_sync()
