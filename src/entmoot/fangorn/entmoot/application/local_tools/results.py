"""Result shapes a local tool returns, identical to a gateway round-trip.

Shared by every suite so the invoker's handling cannot depend on which suite
served a call.
"""

from __future__ import annotations

import json
from typing import Any

from fangorn.heartwood.models import ToolInvocationResult
from fangorn.heartwood.models.gateway import ToolContent


def ok(payload: Any) -> ToolInvocationResult:
    """A successful result carrying JSON text, as the gateway would return it."""
    return ToolInvocationResult(
        content=[ToolContent(type="text", text=json.dumps(payload, default=str))]
    )


def err(message: str, code: str = "INVOCATION_ERROR") -> ToolInvocationResult:
    """An error result the invoker's phase-2 error handling can read.

    Shaped like a tool that ran and failed (is_error on a 200), NOT a raised
    exception — a raise is a transport failure and would be reported to the agent
    as an opaque internal error instead of an actionable message.
    """
    return ToolInvocationResult(
        content=[ToolContent(type="text", text=message)],
        is_error=True,
        error_message=message,
        error_code=code,
    )


__all__ = ["err", "ok"]
