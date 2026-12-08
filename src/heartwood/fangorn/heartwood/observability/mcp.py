"""MCP call tracing for OpenTelemetry.

This module provides a context manager for tracing MCP tool invocations,
capturing server, tool, and Fangorn context as span attributes.

Note on transport types:
    For HTTP-based transports (SSE, streamable-http), trace context is
    automatically propagated via the W3C traceparent header when using
    instrument_http_clients().

    For stdio transport, trace context CANNOT be propagated to the child
    process. The subprocess will start a new trace. If full distributed
    tracing is required, use HTTP-based transports instead.

Example:
    from fangorn.heartwood.observability import trace_mcp_call
    from fangorn.heartwood.utils.context import RequestContext

    with trace_mcp_call("esri", "query_features", context=request_context):
        result = await mcp_client.call_tool("query_features", args)
"""

from contextlib import contextmanager
from typing import Iterator

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from fangorn.heartwood.observability.constants import (
    ATTR_EXECUTION_ID,
    ATTR_MCP_SERVER,
    ATTR_MCP_TOOL,
    ATTR_RPC_SYSTEM,
    ATTR_WORKSPACE_ID,
)
from fangorn.heartwood.utils.context import RequestContext


@contextmanager
def trace_mcp_call(
    server: str,
    tool: str,
    context: RequestContext,
) -> Iterator[None]:
    """Context manager for tracing MCP tool invocations.

    Creates a span with MCP-specific attributes and records any exceptions
    that occur during the tool call. Sets explicit OK status on success.

    This is a synchronous context manager that works in both sync and async
    code. The span context is thread-local and will be properly maintained
    across await points.

    Args:
        server: MCP server name (e.g., "esri", "ogc")
        tool: Tool name being invoked
        context: RequestContext for Fangorn identity/workspace attributes

    Yields:
        None - use as context manager

    Example:
        with trace_mcp_call("esri", "query_features", context=ctx):
            result = await call_tool()
    """
    tracer = trace.get_tracer(__name__)
    span_name = f"mcp.{server}.{tool}"

    with tracer.start_as_current_span(span_name) as span:
        span.set_attribute(ATTR_MCP_SERVER, server)
        span.set_attribute(ATTR_MCP_TOOL, tool)
        span.set_attribute(ATTR_RPC_SYSTEM, "mcp")

        span.set_attribute(ATTR_WORKSPACE_ID, context.workspace_id)
        if context.execution_id:
            span.set_attribute(ATTR_EXECUTION_ID, context.execution_id)

        try:
            yield
            # Explicit OK status on success for clearer traces
            span.set_status(Status(StatusCode.OK))
        except Exception as exc:
            span.record_exception(exc)
            span.set_status(Status(StatusCode.ERROR, str(exc)))
            raise
