"""Tool scope for Fangorn MCP handlers.

Every tool handler needs auth extraction, structured logging, and
exception translation. ``create_tool_scope`` builds an async context
manager that provides all three, and yields a typed ``ToolContext``
so the handler body has direct access to the server's clients.

Usage in a server::

    from fangorn.heartwood.mcp import create_tool_scope
    tool_scope = create_tool_scope(_build_context)

Usage in a tool handler::

    @app.tool(name="GetRun", description="...")
    async def get_run(ctx: Context, run_id: str = Field(...)):
        async with tool_scope(ctx) as tc:
            run = await tc.mlflow.get_run(run_id)
            return text_response(run.model_dump_json())

There is no decorator, no signature rewriting, no __annotations__
override. FastMCP sees the plain function signature as-is, which means
JSON Schema generation, Context detection, and introspection all work
natively without any intervention.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Callable, Protocol, runtime_checkable

from mcp.server.fastmcp import Context
from mcp.shared.exceptions import McpError

from fangorn.heartwood.exceptions.base import FangornError
from fangorn.heartwood.exceptions.codes import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp.errors import raise_tool_error
from fangorn.heartwood.mcp.warden_middleware import require_request_context
from fangorn.heartwood.mcp.worker_context import (
    WorkerContext,
    WorkerContextError,
    get_worker_context,
)


@runtime_checkable
class ToolContext(Protocol):
    """Minimum surface every tool handler sees.

    Per-server contexts extend this by exposing their own typed clients
    (e.g. ``mlflow``, ``kserve``, ``storage``).
    """

    workspace_id: str
    tool_call_id: str
    ctx: Context

    def log_context(self) -> dict[str, Any]: ...


ContextBuilder = Callable[[Context, WorkerContext], Any]
"""Factory that produces the per-server ToolContext from raw MCP Context
and WorkerContext. Attached to the server via ``create_tool_scope``.
"""


def create_tool_scope(
    builder: ContextBuilder,
    *,
    require_tool_call_meta: bool = True,
) -> Callable[[Context], AsyncIterator[Any]]:
    """Build the async context manager for a specific server.

    The returned ``tool_scope`` handles:
    1. Auth extraction
    2. Building the typed per-server context via ``builder``
    3. Entering ``logger.contextualize`` with workspace/tool metadata
    4. Exception translation (McpError passthrough, FangornError →
       its error_code, anything else → INVOCATION_ERROR)

    Args:
        builder: A callable that takes ``(ctx, worker_context)`` and
            returns the server's typed ToolContext (a Pydantic model
            carrying the server's clients + workspace fields).
        require_tool_call_meta: If ``True`` (default), uses
            ``get_worker_context`` which demands the gateway's
            ``ToolCallMeta`` (workspace_id + tool_call_id). Set to
            ``False`` for read-only/inspection servers whose tools
            don't produce datasets and are called without full gateway
            metadata — falls back to ``require_request_context()``
            which only checks auth (workspace_id from JWT).

    Returns:
        An async context manager factory — call it with ``ctx`` to get
        the typed ToolContext.
    """

    @asynccontextmanager
    async def tool_scope(ctx: Context) -> AsyncIterator[Any]:
        if require_tool_call_meta:
            try:
                worker = get_worker_context(ctx)
            except WorkerContextError as e:
                raise_tool_error(str(e), ErrorCode.AUTH_REQUIRED)
        else:
            try:
                request_context = require_request_context()
            except Exception as e:
                raise_tool_error(
                    f"Authentication required: {e}", ErrorCode.AUTH_REQUIRED
                )
            worker = WorkerContext(
                workspace_id=request_context.workspace_id,
                tool_call_id="",
                execution_id=getattr(request_context, "execution_id", None),
                request_context=request_context,
            )

        tc = builder(ctx, worker)

        with logger.contextualize(**tc.log_context()):
            try:
                yield tc
            except McpError:
                raise
            except FangornError as e:
                code = e.error_code or ErrorCode.INVOCATION_ERROR
                raise_tool_error(str(e), code)
            except Exception as e:
                logger.exception(f"Tool failed: {e}")
                raise_tool_error(f"Tool failed: {e}", ErrorCode.INVOCATION_ERROR)

    return tool_scope


__all__ = [
    "ContextBuilder",
    "ToolContext",
    "create_tool_scope",
]
