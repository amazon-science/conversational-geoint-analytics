"""Worker context extraction for MCP tools.

This module provides utilities for extracting request context in worker tools,
reducing boilerplate and ensuring consistent context handling across all workers.

Progress Reporting:
    Workers report progress via report_progress(), which sends MCP
    ProgressNotification to the gateway. The gateway persists these updates
    to the metadata store automatically.

    Example:
        ```python
        @app.tool(name="QueryFeatures")
        async def query_features(ctx: Context, ...) -> list[TextContent]:
            worker_ctx = get_worker_context(ctx)

            # Report progress during long operations
            await report_progress(ctx, 0.0, 100.0, "Starting query...")

            for i, batch in enumerate(batches):
                await process_batch(batch)
                await report_progress(ctx, i + 1, len(batches), f"Processed batch {i+1}")

            return WorkspaceObject(...).to_mcp_response("Done")
        ```

Dataset Lifecycle:
    The gateway owns dataset lifecycle, not the worker:
    1. Creates PENDING dataset before invoking the worker
    2. Updates to COMPLETE when worker returns WorkspaceObject
    3. Marks as FAILED if worker returns an error

    Workers just write to S3 and return WorkspaceObject - no HTTP calls needed.
"""

from dataclasses import dataclass, field

from mcp.server.fastmcp import Context

from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp.server import read_client_ctx
from fangorn.heartwood.mcp.warden_middleware import require_request_context
from fangorn.heartwood.models import ToolCallMeta
from fangorn.heartwood.utils.context import RequestContext


async def report_progress(
    ctx: Context,
    progress: float,
    total: float | None = None,
    message: str | None = None,
) -> None:
    """Report progress to the gateway via MCP ProgressNotification.

    This is the preferred way for workers to report progress. The gateway
    receives the notification over the MCP stream and persists it to the
    metadata store automatically.

    Args:
        ctx: MCP Context from tool invocation
        progress: Current progress value (e.g., items processed)
        total: Total expected value (e.g., total items). If None, progress
            is treated as a fraction (0.0 to 1.0)
        message: Optional human-readable progress message

    Example:
        ```python
        # Report as fraction
        await report_progress(ctx, 0.5, message="Halfway done")

        # Report as count
        await report_progress(ctx, 50, 100, "Processed 50 of 100 features")
        ```

    Note:
        Dataset lifecycle (pending/complete/failed) is managed by the gateway.
        Workers should use report_progress() for intermediate status updates
        and return WorkspaceObject for final results.
    """
    try:
        await ctx.report_progress(progress, total, message)
    except Exception as e:
        # Don't fail the operation if progress reporting fails
        logger.debug(f"Failed to report progress: {e}")


@dataclass
class WorkerContext:
    """Extracted context for worker tool execution.

    Combines request context (from Warden) with tool call metadata
    (from gateway) into a single object for convenient access.

    Attributes:
        workspace_id: Workspace scope for data isolation
        tool_call_id: LLM-generated tool use ID, used as dataset ID
        execution_id: Warden-minted execution ID for audit trail
        tool_name: Qualified tool name (server_id.tool_name)
        agent_id: Agent executing the plan (optional)
        plan_id: Entmoot plan ID (optional)
        step_id: Step within the plan (optional)
        request_context: Full RequestContext for downstream HTTP calls
    """

    workspace_id: str
    tool_call_id: str
    execution_id: str | None = None
    tool_name: str | None = None
    agent_id: str | None = None
    plan_id: str | None = None
    step_id: str | None = None
    request_context: RequestContext = field(repr=False, default=None)

    def log_context(self) -> dict:
        """Return dict suitable for logger.contextualize().

        Returns:
            Dict with non-None context fields for structured logging
        """
        ctx = {
            "workspace_id": self.workspace_id,
            "tool_call_id": self.tool_call_id,
        }
        if self.execution_id:
            ctx["execution_id"] = self.execution_id
        if self.tool_name:
            ctx["tool_name"] = self.tool_name
        if self.agent_id:
            ctx["agent_id"] = self.agent_id
        if self.plan_id:
            ctx["plan_id"] = self.plan_id
        return ctx


class WorkerContextError(Exception):
    """Raised when worker context cannot be extracted."""

    pass


def get_worker_context(ctx: Context) -> WorkerContext:
    """Extract worker context from MCP request.

    Combines the request context (workspace_id, execution_id from Warden)
    with tool call metadata (tool_call_id, etc. from gateway) into a
    single WorkerContext object.

    Args:
        ctx: MCP Context from tool invocation

    Returns:
        WorkerContext with all available context fields

    Raises:
        WorkerContextError: If required context (workspace_id) is missing

    Example:
        ```python
        @app.tool(name="Buffer")
        async def buffer_tool(ctx: Context, ...) -> list[TextContent]:
            try:
                worker_ctx = get_worker_context(ctx)
            except WorkerContextError as e:
                return WorkspaceObject.error_response(str(e))

            with logger.contextualize(**worker_ctx.log_context()):
                # ... tool implementation
        ```
    """
    try:
        request_context = require_request_context()
        workspace_id = request_context.workspace_id
        execution_id = getattr(request_context, "execution_id", None)
    except Exception as e:
        logger.warning(f"Failed to get request context: {e}")
        raise WorkerContextError(
            "No workspace context. Authentication required."
        ) from e

    client_meta = read_client_ctx(ctx)
    tool_meta = ToolCallMeta.from_client_meta(client_meta)

    if tool_meta:
        tool_call_id = tool_meta.tool_call_id
        tool_name = tool_meta.tool_name
        agent_id = tool_meta.agent_id
        plan_id = tool_meta.plan_id
        step_id = tool_meta.step_id
    else:
        raise WorkerContextError(
            "Missing tool_call_id in request metadata. "
            "Callers must provide _meta.client.tool_call via ToolCallMeta."
        )

    return WorkerContext(
        workspace_id=workspace_id,
        tool_call_id=tool_call_id,
        execution_id=execution_id,
        tool_name=tool_name,
        agent_id=agent_id,
        plan_id=plan_id,
        step_id=step_id,
        request_context=request_context,
    )


__all__ = [
    "WorkerContext",
    "WorkerContextError",
    "get_worker_context",
    "report_progress",
]
