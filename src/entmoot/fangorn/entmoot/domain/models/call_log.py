"""SDK tool-call log entry.

One record per MCP tool invocation made from inside a sandbox via the
``SDKToolInvoker``. The invoker produces these and ``SandboxFactory`` aggregates
them across every agent in a run, so a turn's real tool activity is visible even
though it happened nested inside ``execute_python`` rather than as a top-level
tool call.

Entries round-trip through Valkey as JSON (``model_dump()`` /
``model_validate()`` preserve the wire format exactly), so a call log can be
serialized into event metadata and reloaded later by tooling that inspects a
finished execution.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class CallLogEntry(BaseModel):
    """A single SDK tool invocation record.

    ``result`` holds the tool's ``to_serializable()`` output, which is
    intentionally untyped (``Any``) — its shape is per-tool and dynamic
    (a WorkspaceRef dict, a markdown string, a list, ...). Consumers that
    need fields off it parse defensively.
    """

    id: str = Field(description="Tool call id (e.g. 'cedar-<uuid>').")
    tool_name: str = Field(description="Fully qualified MCP tool name.")
    arguments: dict[str, Any] = Field(
        default_factory=dict, description="Arguments passed to the tool."
    )
    result: Any = Field(
        default=None, description="to_serializable() output: dict | str | list | None."
    )
    is_error: bool = Field(default=False, description="Whether the tool errored.")
    duration_ms: int = Field(default=0, description="Wall-clock duration in ms.")
    datastore_ref: str | None = Field(
        default=None, description="Persisted datastore reference, if any."
    )


__all__ = ["CallLogEntry"]
