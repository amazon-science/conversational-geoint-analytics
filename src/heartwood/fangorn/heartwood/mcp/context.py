"""Base tool context for Fangorn MCP handlers.

Every per-server ToolContext inherits from :class:`BaseToolContext` to
get the standard interface: ``workspace_id``, ``tool_call_id``,
``log_context()``, ``raise_error()``, and ``text_response()``.
Servers extend this with their own typed client fields.

This is the ONE object handlers interact with. No additional imports
from ``fangorn.heartwood.mcp`` needed in tool files — everything flows
through ``tc``.
"""

from __future__ import annotations

from typing import Annotated, Any, NoReturn

from mcp.server.fastmcp import Context
from mcp.types import Annotations, TextContent
from pydantic import BaseModel, ConfigDict, Field, SkipValidation

from fangorn.heartwood.exceptions.codes import ErrorCode
from fangorn.heartwood.mcp.errors import raise_tool_error
from fangorn.heartwood.mcp.worker_context import WorkerContext


class BaseToolContext(BaseModel):
    """Base class for all per-server tool contexts.

    Subclasses add server-specific fields (typed clients) and inherit
    the common interface that handlers use.
    """

    model_config = ConfigDict(
        arbitrary_types_allowed=True,
        frozen=True,
    )

    ctx: Annotated[Context, SkipValidation]
    worker: Annotated[WorkerContext, SkipValidation] = Field(repr=False)

    @property
    def workspace_id(self) -> str:
        return self.worker.workspace_id

    @property
    def tool_call_id(self) -> str:
        return self.worker.tool_call_id

    def log_context(self) -> dict[str, Any]:
        return self.worker.log_context()

    def raise_error(self, message: str, error_code: ErrorCode) -> NoReturn:
        """Raise a structured MCP error. This method never returns."""
        raise_tool_error(message, error_code)

    def text_response(
        self, text: str, audience: str = "assistant"
    ) -> list[TextContent]:
        """Wrap text as the standard MCP tool response."""
        return [
            TextContent(
                type="text",
                text=text,
                annotations=Annotations(audience=[audience]),
            )
        ]
