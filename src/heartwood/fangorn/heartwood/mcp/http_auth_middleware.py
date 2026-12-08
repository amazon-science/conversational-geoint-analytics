"""HTTP authentication middleware for MCP servers.

This module provides Starlette middleware that extracts authentication
from HTTP requests and resolves workspace context for MCP tools.

The middleware validates JWT tokens via Warden and stores the complete
RequestContext in a context variable for downstream access.

Usage:
    from fangorn.heartwood.mcp import MCPHttpAuthMiddleware

    # Create resolver function using Warden client
    resolver = create_warden_resolver(warden_client)

    # Add middleware to Starlette app
    app.add_middleware(MCPHttpAuthMiddleware, resolver=resolver)

    # In tool handlers, get the authenticated context
    from fangorn.heartwood.mcp import get_request_context
    ctx = get_request_context()  # Returns RequestContext or None
"""

import os
from collections.abc import Iterable
from contextvars import ContextVar
from typing import Awaitable, Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.heartwood.exceptions.auth import (
    AuthorizationError,
    WardenThrottledError,
    WardenUnavailableError,
)
from fangorn.heartwood.logging import logger
from fangorn.heartwood.utils.bearer import extract_bearer_token
from fangorn.heartwood.utils.constants import HEADER_WORKSPACE_ID
from fangorn.heartwood.utils.context import RequestContext

# Single context variable for the complete RequestContext
# Set by HTTP auth middleware, read by MCP tools via get_request_context()
_request_context: ContextVar[RequestContext | None] = ContextVar(
    "request_context", default=None
)


def set_request_context(ctx: RequestContext | None) -> None:
    """Set the authenticated RequestContext.

    Called by HTTP auth middleware after validating JWT via Warden.
    The complete RequestContext is stored for downstream access.

    Args:
        ctx: The validated RequestContext, or None to clear
    """
    _request_context.set(ctx)


def get_request_context() -> RequestContext | None:
    """Get the authenticated RequestContext.

    Returns the complete RequestContext if authentication succeeded,
    or None if no valid authentication was provided.

    Returns:
        RequestContext if authenticated, None otherwise
    """
    return _request_context.get()


# Type alias for resolver function
# Returns a RequestContext directly from Warden
# Parameters: token, optional workspace_id
RequestContextResolver = Callable[[str, str | None], Awaitable[RequestContext]]


class MCPHttpAuthMiddleware(BaseHTTPMiddleware):
    """Starlette middleware that validates JWT and stores RequestContext.

    This middleware:
    1. Extracts the Authorization header from incoming requests
    2. Calls the resolver function to validate token via Warden
    3. Stores the complete RequestContext in a context variable
    4. Makes context available to MCP tools via get_request_context()

    If no Authorization header is present, the request proceeds without
    context (tools should check and fail appropriately).

    Example:
        from fangorn.heartwood.mcp import MCPHttpAuthMiddleware, create_warden_resolver

        resolver = create_warden_resolver(warden_client)
        app.add_middleware(MCPHttpAuthMiddleware, resolver=resolver)
    """

    def __init__(
        self,
        app,
        resolver: RequestContextResolver | None = None,
        fail_on_auth_error: bool = True,
        exclude_paths: Iterable[str] | None = None,
    ):
        """Initialize the middleware.

        Args:
            app: The Starlette application
            resolver: Async function that takes a token and returns RequestContext.
                If not provided, middleware will look for app.state.context_resolver.
            fail_on_auth_error: If True, return 403 on auth errors (default).
                If False, proceed without context (use only in test environments).
            exclude_paths: Request paths that bypass auth entirely (e.g. the
                unauthenticated ``/health`` readiness route probed by the kubelet,
                which sends no Bearer token). Defaults to ``{"/health"}``.
        """
        super().__init__(app)
        self._resolver = resolver
        self._fail_on_auth_error = fail_on_auth_error
        self._exclude_paths = (
            {"/health"} if exclude_paths is None else set(exclude_paths)
        )

        if not fail_on_auth_error:
            env = os.environ.get("FANGORN_ENV", "")
            if env not in ("test", "development", "dev", ""):
                logger.warning(
                    "MCPHttpAuthMiddleware initialized with fail_on_auth_error=False "
                    "in non-development environment. Auth failures will be silently "
                    "ignored."
                )

    async def dispatch(self, request: Request, call_next):
        """Process the request and resolve RequestContext from auth token.

        Args:
            request: The incoming Starlette request
            call_next: The next middleware/handler in the chain

        Returns:
            The response from the next handler
        """
        # Unauthenticated paths (e.g. the /health readiness route) bypass auth
        # entirely: the kubelet probes them with no Bearer token, so running the
        # resolver would 401 a healthy pod and it would never report Ready.
        if request.url.path in self._exclude_paths:
            return await call_next(request)

        # Clear any previous context
        set_request_context(None)

        # Get Authorization header
        authorization = request.headers.get("authorization")

        if not authorization:
            if self._fail_on_auth_error:
                return JSONResponse(
                    status_code=401,
                    content={
                        "error": "unauthorized",
                        "detail": "Authorization required",
                    },
                )
            return await call_next(request)

        # A bare token or another scheme carries no Bearer token
        token = extract_bearer_token(authorization)

        if not token:
            if self._fail_on_auth_error:
                return JSONResponse(
                    status_code=401,
                    content={
                        "error": "unauthorized",
                        "detail": "Authorization required",
                    },
                )
            return await call_next(request)

        # Get resolver function
        resolver = self._resolver
        if resolver is None:
            resolver = getattr(request.app.state, "context_resolver", None)

        if resolver is None:
            logger.warning("No context resolver configured for auth middleware")
            if self._fail_on_auth_error:
                return JSONResponse(
                    status_code=503,
                    content={
                        "error": "service_unavailable",
                        "detail": "Auth not configured",
                    },
                )
            return await call_next(request)

        try:
            # Extract the workspace header to pass to the resolver for validation
            workspace_header = request.headers.get(HEADER_WORKSPACE_ID)

            # Resolver returns complete RequestContext from Warden
            # Warden validates workspace access and returns the validated context
            context = await resolver(token, workspace_header)

            # Store the complete context
            set_request_context(context)

            # Also store in request.state for REST route handlers
            request.state.auth_context = context

            logger.debug(
                f"HTTP auth: authenticated {context.principal_id} "
                f"for workspace {context.workspace_id}",
                principal_id=context.principal_id,
                workspace_id=context.workspace_id,
                execution_id=context.execution_id,
            )

        except AuthorizationError as e:
            logger.warning(f"HTTP auth: authorization failed - {e.reason}")
            if self._fail_on_auth_error:
                return JSONResponse(
                    status_code=403,
                    content={
                        "error": "forbidden",
                        "detail": e.reason,
                        "error_code": e.error_code.value if e.error_code else None,
                    },
                )
        except WardenThrottledError as e:
            logger.warning(f"HTTP auth: Warden throttled - {e}")
            if self._fail_on_auth_error:
                headers = (
                    {"Retry-After": str(int(e.retry_after))} if e.retry_after else {}
                )
                return JSONResponse(
                    status_code=429,
                    content={
                        "error": "rate_limited",
                        "detail": "Rate limited",
                        "error_code": e.error_code.value,
                    },
                    headers=headers,
                )
        except WardenUnavailableError as e:
            logger.warning(f"HTTP auth: Warden unavailable - {e}")
            if self._fail_on_auth_error:
                return JSONResponse(
                    status_code=503,
                    content={
                        "error": "service_unavailable",
                        "detail": str(e),
                        "error_code": e.error_code.value,
                    },
                    headers={"Retry-After": str(TIMEOUTS.retry_after_dependency)},
                )
        except Exception as e:
            logger.exception(f"HTTP auth: unexpected error - {e}")
            if self._fail_on_auth_error:
                return JSONResponse(
                    status_code=500,
                    content={"error": "auth_error", "detail": str(e)},
                )

        return await call_next(request)


def create_warden_resolver(warden_client) -> RequestContextResolver:
    """Create a context resolver using a Warden client.

    This is a convenience function to create a resolver from a WardenClient.
    The resolver calls Warden's get_workspace_for_token which returns a
    complete RequestContext including the auth_token for propagation.

    Args:
        warden_client: A WardenClient instance with get_workspace_for_token method

    Returns:
        Async resolver function compatible with MCPHttpAuthMiddleware

    Example:
        from fangorn.warden.client import WardenClient
        from fangorn.heartwood.mcp import MCPHttpAuthMiddleware, create_warden_resolver

        warden = WardenClient(base_url="http://warden:8010")
        resolver = create_warden_resolver(warden)
        app.add_middleware(MCPHttpAuthMiddleware, resolver=resolver)
    """

    async def resolver(
        token: str,
        workspace_id: str | None = None,
    ) -> RequestContext:
        # Warden returns complete RequestContext with auth_token included
        # Pass the workspace header so Warden can validate access
        return await warden_client.get_workspace_for_token(
            token,
            workspace_id=workspace_id,
        )

    return resolver
