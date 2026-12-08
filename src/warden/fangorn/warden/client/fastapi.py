"""FastAPI authentication middleware and dependencies for Warden.

This module provides a centralized authentication layer for FastAPI applications.
It validates JWT tokens via Warden and injects RequestContext into request state,
making it available to all route handlers.

Usage:
    ```python
    from fastapi import FastAPI
    from fangorn.warden.client import WardenClient, AuthMiddleware, get_request_context

    app = FastAPI()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        warden = WardenClient(base_url="http://warden:8010")
        app.state.warden_client = warden
        yield
        await warden.close()

    app = FastAPI(lifespan=lifespan)

    # Add middleware - validates auth for all routes except excluded paths
    app.add_middleware(
        AuthMiddleware,
        exclude_paths=["/health", "/ready", "/docs", "/openapi.json"],
    )

    # Routes automatically have access to validated context
    @app.get("/api/v1/data")
    async def get_data(context: RequestContext = Depends(get_request_context)):
        workspace_id = context.workspace_id
        ...
    ```
"""

from typing import Callable

from fastapi import FastAPI, HTTPException, Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from fangorn.heartwood import RequestContext
from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.heartwood.exceptions.auth import (
    AuthorizationError,
    WardenThrottledError,
    WardenUnavailableError,
)
from fangorn.heartwood.exceptions.body import ErrorBody
from fangorn.heartwood.logging import logger
from fangorn.heartwood.utils.bearer import extract_bearer_token
from fangorn.heartwood.utils.constants import (
    HEADER_EXECUTION_ID,
    HEADER_WORKSPACE_ID,
)

# Typed errors a WardenClient call raises; each maps to one HTTP response
_WARDEN_ERRORS = (AuthorizationError, WardenThrottledError, WardenUnavailableError)


class AuthMiddleware(BaseHTTPMiddleware):
    """Middleware that validates auth and injects RequestContext.

    This middleware:
    1. Extracts JWT from Authorization header
    2. Validates token via Warden client
    3. Builds RequestContext from Warden response
    4. Stores context in request.state for route handlers

    Excluded paths (health checks, docs) bypass authentication.
    """

    def __init__(
        self,
        app,
        exclude_paths: list[str] | None = None,
    ):
        """Initialize auth middleware.

        Args:
            app: FastAPI/Starlette application
            exclude_paths: Paths that don't require authentication
        """
        super().__init__(app)
        self.exclude_paths = set(exclude_paths or [])

    async def dispatch(self, request: Request, call_next: Callable):
        """Process request through auth validation."""
        if self._is_excluded(request.url.path):
            return await call_next(request)

        auth_header = request.headers.get("Authorization")
        if not auth_header:
            return JSONResponse(
                status_code=401,
                content={"detail": "Authorization required"},
            )

        token = self._extract_token(auth_header)
        if not token:
            return JSONResponse(
                status_code=401,
                content={"detail": "Authorization required"},
            )

        warden = getattr(request.app.state, "warden_client", None)
        if warden is None:
            # Also check for 'warden' (Xylem uses this name)
            warden = getattr(request.app.state, "warden", None)

        if warden is None:
            return JSONResponse(
                status_code=503,
                content={"detail": "Authorization service not configured"},
            )

        try:
            workspace_header = request.headers.get(HEADER_WORKSPACE_ID)

            context = await warden.get_workspace_for_token(
                token,
                workspace_id=workspace_header,
            )

            header_execution_id = request.headers.get(HEADER_EXECUTION_ID)
            if header_execution_id:
                context = context.with_execution_id(header_execution_id)

            request.state.auth_context = context

        except _WARDEN_ERRORS as e:
            return warden_error_response(e)

        return await call_next(request)

    def _is_excluded(self, path: str) -> bool:
        """Check if path is excluded from auth."""
        for excluded in self.exclude_paths:
            if path == excluded or path.startswith(excluded + "/"):
                return True
        return False

    def _extract_token(self, auth_header: str) -> str | None:
        """Extract the Bearer token; another scheme or a bare token yields None."""
        return extract_bearer_token(auth_header) or None


def warden_error_response(
    exc: AuthorizationError | WardenThrottledError | WardenUnavailableError,
) -> JSONResponse:
    """Build the HTTP response for a typed Warden client error.

    Refusals map to 403, throttling to 429 (with ``Retry-After`` when Warden sent
    one) and an outage to 503 with ``Retry-After``.

    Args:
        exc: The error raised by a ``WardenClient`` call.

    Returns:
        A JSON response carrying ``detail`` and ``error_code``.
    """
    if isinstance(exc, AuthorizationError):
        return JSONResponse(
            status_code=403,
            content=ErrorBody(
                detail=exc.reason, error_code=exc.error_code
            ).to_content(),
        )
    if isinstance(exc, WardenThrottledError):
        headers = {"Retry-After": str(int(exc.retry_after))} if exc.retry_after else {}
        return JSONResponse(
            status_code=429,
            content=ErrorBody(
                detail="Rate limited", error_code=exc.error_code
            ).to_content(),
            headers=headers,
        )
    return JSONResponse(
        status_code=503,
        content=ErrorBody(detail=str(exc), error_code=exc.error_code).to_content(),
        headers={"Retry-After": str(TIMEOUTS.retry_after_dependency)},
    )


def install_warden_error_handlers(app: FastAPI) -> None:
    """Answer typed Warden errors raised inside route handlers.

    ``AuthMiddleware`` only covers the token check. A route that calls Warden
    itself (a per-tool or per-dataset grant check) would otherwise let the error
    escape as an unhandled 500; this maps it the same way the middleware does.

    Args:
        app: The FastAPI application to register the handlers on.
    """

    async def handle(request: Request, exc: Exception) -> JSONResponse:
        logger.warning(
            f"Warden call in route {request.url.path} failed: "
            f"{type(exc).__name__} ({exc.error_code.value})",
            path=request.url.path,
            error_type=type(exc).__name__,
            error_code=exc.error_code.value,
        )
        return warden_error_response(exc)

    for error_type in _WARDEN_ERRORS:
        app.add_exception_handler(error_type, handle)


def install_warden_auth(
    app: FastAPI, *, exclude_paths: list[str] | None = None
) -> None:
    """Wire Warden authentication into a FastAPI app in one step.

    Adds ``AuthMiddleware`` (the per-request token check) and the route-level
    Warden error handlers, so a consumer can't add one and forget the other.

    Args:
        app: The FastAPI application to wire.
        exclude_paths: Paths that don't require authentication.
    """
    app.add_middleware(AuthMiddleware, exclude_paths=exclude_paths)
    install_warden_error_handlers(app)


def get_request_context(request: Request) -> RequestContext:
    """FastAPI dependency to get validated RequestContext.

    Use this in route handlers to access the authenticated context.
    The context is populated by AuthMiddleware.

    Args:
        request: FastAPI request object

    Returns:
        RequestContext with workspace_id, principal_id, etc.

    Raises:
        HTTPException: 401 if context not available (middleware not configured)

    Example:
        ```python
        @router.get("/data")
        async def get_data(
            context: RequestContext = Depends(get_request_context),
        ):
            workspace_id = context.workspace_id
            ...
        ```
    """
    context = getattr(request.state, "auth_context", None)
    if context is None:
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
        )
    return context


def require_auth(request: Request) -> None:
    """FastAPI dependency that just validates auth exists.

    Use this as a router-level dependency when you don't need
    the context in the handler but want to enforce auth.

    Example:
        ```python
        router = APIRouter(
            prefix="/admin",
            dependencies=[Depends(require_auth)],
        )
        ```
    """
    if not hasattr(request.state, "auth_context"):
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
        )


def has_scope(context: RequestContext, scope: str) -> bool:
    """Whether ``context`` holds ``scope``, directly or through the ``*`` wildcard.

    The one scope predicate: ``require_scope`` gates on it, and a route that
    only reports a permission (e.g. whether to offer a write in the UI) asks it
    too, so the advertised answer and the enforced one cannot drift.

    Args:
        context: The validated request context.
        scope: The scope to look for.

    Returns:
        True when the context carries ``scope`` or ``*``.
    """
    return context.has_scope(scope)


def require_scope(scope: str) -> Callable:
    """FastAPI dependency factory that enforces a required scope.

    Use as a router or route dependency to gate access by scope.

    Args:
        scope: The scope string that must be present in the request context.

    Returns:
        A FastAPI dependency function.

    Example:
        ```python
        @router.get(
            "/tools",
            dependencies=[Depends(require_scope("read"))],
        )
        async def list_tools():
            ...
        ```
    """

    def check_scope(request: Request) -> None:
        context = getattr(request.state, "auth_context", None)
        if context is None:
            raise HTTPException(
                status_code=401,
                detail="Authentication required",
            )
        if not has_scope(context, scope):
            logger.warning(
                f"{request.method} {request.url.path}: {scope} scope missing for "
                f"{context.principal_id}",
                principal_id=context.principal_id,
                workspace_id=context.workspace_id,
                execution_id=context.execution_id,
                scope=scope,
                path=request.url.path,
            )
            raise HTTPException(
                status_code=403,
                detail=f"Missing required scope: {scope}",
            )

    return check_scope


def require_platform_admin() -> Callable:
    """FastAPI dependency factory that enforces a platform administrator role.

    Use to gate routes whose blast radius is the whole platform rather than one
    workspace — the MCP server registry, for example, where a registration is
    visible to every tenant.

    This is deliberately not a scope check. Scopes are derived from workspace
    role, so ``require_scope("manage")`` is satisfied by any workspace *owner*
    and cannot express "operates the platform". Warden resolves the admin role
    names against its own ``platform_admin_roles`` config and reports the answer
    as ``RequestContext.is_platform_admin``, so consumers hold no copy of the
    mapping.

    Note that delegated executions never carry platform admin, so a scheduled
    script cannot reach a route gated this way even when its grantor is an
    admin.

    Returns:
        A FastAPI dependency function.

    Example:
        ```python
        @router.post(
            "/servers",
            dependencies=[Depends(require_platform_admin())],
        )
        async def register_server():
            ...
        ```
    """

    def check_platform_admin(request: Request) -> None:
        context = getattr(request.state, "auth_context", None)
        if context is None:
            raise HTTPException(
                status_code=401,
                detail="Authentication required",
            )
        if not context.is_platform_admin:
            raise HTTPException(
                status_code=403,
                detail="Platform administrator role required",
            )

    return check_platform_admin
