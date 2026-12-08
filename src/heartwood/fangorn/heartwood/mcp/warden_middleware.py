"""Warden authentication middleware for MCP servers.

This module provides MCP-level middleware that bridges the HTTP authentication
layer to MCP tool handlers. It reads the RequestContext set by HTTP middleware
and makes it available to tool handlers via require_request_context().

The middleware runs per CallToolRequest, ensuring each tool invocation has
access to the authenticated context.

Usage:
    from fangorn.heartwood.mcp.warden_middleware import (
        create_warden_middleware,
        require_request_context,
    )

    # Create and add middleware to MCP server
    warden_middleware = create_warden_middleware()
    mcp_app.add_middleware(warden_middleware, types.CallToolRequest)

    # In tool handlers, get the authenticated context
    @mcp_app.tool()
    async def my_tool(ctx: Context):
        request_ctx = require_request_context()  # Raises if not authenticated
        workspace_id = request_ctx.workspace_id
"""

from contextvars import ContextVar
from typing import Callable

import mcp.types as types

from fangorn.heartwood.exceptions import AuthenticationRequiredError
from fangorn.heartwood.logging import logger
from fangorn.heartwood.utils.context import RequestContext

from .http_auth_middleware import get_request_context as get_http_request_context

# MCP-level context variable for tool handlers
# Set by Warden middleware per CallToolRequest, read by require_request_context()
_mcp_request_context: ContextVar[RequestContext | None] = ContextVar(
    "mcp_request_context", default=None
)


def set_mcp_request_context(ctx: RequestContext | None) -> None:
    """Set the RequestContext for MCP tool execution.

    Called by Warden middleware at the start of each tool call.

    Args:
        ctx: The RequestContext from HTTP layer, or None to clear
    """
    _mcp_request_context.set(ctx)


def get_mcp_request_context() -> RequestContext | None:
    """Get the RequestContext for MCP tool execution.

    Returns the context set by Warden middleware, or None if not set.

    Returns:
        RequestContext if available, None otherwise
    """
    return _mcp_request_context.get()


def require_request_context() -> RequestContext:
    """Get the authenticated RequestContext or raise an error.

    This is the primary way for MCP tool handlers to access authentication
    context. It ensures tools fail explicitly when authentication is missing
    rather than proceeding with fake/default values.

    Returns:
        The authenticated RequestContext

    Raises:
        AuthenticationRequiredError: If no valid authentication context exists
    """
    ctx = _mcp_request_context.get()
    if ctx is None:
        raise AuthenticationRequiredError(
            "No authenticated context available - JWT required"
        )
    return ctx


def create_warden_middleware(
    fail_on_missing_context: bool = True,
) -> Callable:
    """Create MCP middleware that bridges HTTP auth context to tool handlers.

    This middleware:
    1. Reads the RequestContext from HTTP layer (set by MCPHttpAuthMiddleware)
    2. Stores it in MCP-level context variable for tool handlers
    3. Optionally fails if no context is available

    Args:
        fail_on_missing_context: If True, raise AuthenticationRequiredError
            when no context is available. If False, proceed without context
            (tools must handle missing auth themselves).

    Returns:
        MCP middleware function

    Example:
        from fangorn.heartwood.mcp.warden_middleware import create_warden_middleware

        middleware = create_warden_middleware()
        mcp_app.add_middleware(middleware, types.CallToolRequest)
    """

    async def warden_middleware(
        request: types.Request,
        call_next: Callable,
    ) -> types.ServerResult:
        """MCP middleware that injects RequestContext for tool handlers."""
        # Clear previous MCP context
        set_mcp_request_context(None)

        # Get complete RequestContext from HTTP layer
        http_context = get_http_request_context()

        if http_context is None:
            if fail_on_missing_context:
                logger.warning("MCP tool invoked without authentication context")
                raise AuthenticationRequiredError(
                    "No authenticated context - JWT required for tool invocation"
                )
            logger.debug("MCP tool invoked without authentication (allowed)")
        else:
            # Store in MCP-level context for tool handlers
            set_mcp_request_context(http_context)
            logger.debug(
                f"MCP middleware: context set for {http_context.principal_id}",
                principal_id=http_context.principal_id,
                workspace_id=http_context.workspace_id,
            )

        try:
            return await call_next(request)
        finally:
            # Clean up context after request
            set_mcp_request_context(None)

    return warden_middleware
