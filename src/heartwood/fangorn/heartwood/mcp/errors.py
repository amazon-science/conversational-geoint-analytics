"""Structured error raising for MCP tool handlers.

Every Fangorn MCP server translates internal failures into ``McpError`` with
a JSON-encoded payload carrying the structured ``ErrorCode`` so downstream
consumers (xylem, entmoot, the UI) can classify failures without parsing
prose. ``raise_tool_error`` is the single helper for that translation —
prefer it over hand-rolling ``McpError`` at call sites.
"""

from __future__ import annotations

import json
from typing import NoReturn

from mcp.shared.exceptions import McpError
from mcp.types import ErrorData

from fangorn.heartwood.exceptions.codes import ErrorCode


def raise_tool_error(message: str, error_code: ErrorCode) -> NoReturn:
    """Raise an ``McpError`` carrying a structured error code.

    Args:
        message: Human-readable failure description.
        error_code: Structured ``ErrorCode`` for cross-service classification.

    Raises:
        McpError: Always — this function never returns.
    """
    error_payload = json.dumps({
        "error_code": error_code.value,
        "message": message,
    })
    raise McpError(
        ErrorData(
            code=-1,
            message=error_payload,
            data={"error_code": error_code.value},
        )
    )


__all__ = ["raise_tool_error"]
