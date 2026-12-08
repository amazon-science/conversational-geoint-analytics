"""Response helpers for MCP tool handlers.

Tool handlers return ``list[TextContent]``. This module provides the
shared helper so every server doesn't reinvent the same wrapping.
"""

from __future__ import annotations

from mcp.types import Annotations, TextContent


def text_response(text: str, audience: str = "assistant") -> list[TextContent]:
    """Wrap ``text`` as the single-element MCP response tools return.

    Almost every tool handler ends with returning text to the assistant.
    This helper avoids repeating the ``TextContent`` + ``Annotations``
    boilerplate at every call site.
    """
    return [
        TextContent(
            type="text",
            text=text,
            annotations=Annotations(audience=[audience]),
        )
    ]


__all__ = ["text_response"]
