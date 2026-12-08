"""Warden client library for authorization and workspace resolution.

This module provides the WardenClient for services to integrate with Warden
for JWT validation and workspace context resolution. All data operations in
Fangorn are scoped to a workspace, and Warden is the authority for resolving
which workspace a user belongs to.

Quick Start:
    ```python
    from fangorn.warden.client import WardenClient, AuthorizationError, WardenUnavailableError

    # In FastAPI lifespan
    warden = WardenClient(base_url="http://warden:8010")
    app.state.warden_client = warden

    # In request handler
    try:
        context = await warden.get_workspace_for_token(jwt_token)
        workspace_id = context.workspace_id
    except AuthorizationError as e:
        # Token invalid or user has no workspace
        ...
    except WardenUnavailableError:
        # Warden service unavailable - fail closed
        ...
    ```

FastAPI Integration:
    ```python
    from fangorn.warden.client import get_request_context, install_warden_auth

    # Token check on every request, plus 403/429/503 for Warden calls in routes
    install_warden_auth(app, exclude_paths=["/health", "/docs"])

    # Use dependency to get validated context
    @app.get("/data")
    async def get_data(context = Depends(get_request_context)):
        workspace_id = context.workspace_id
    ```

See fangorn.warden.client.client module for detailed integration examples including
FastAPI lifespan patterns and dependency injection.
"""

from fangorn.heartwood.exceptions.auth import (
    AuthenticationExpiredError,
    AuthenticationInvalidError,
    AuthenticationRequiredError,
    AuthorizationError,
    WardenUnavailableError,
    WorkspaceAccessDeniedError,
)
from fangorn.warden.client.client import WardenClient
from fangorn.warden.client.fastapi import (
    AuthMiddleware,
    get_request_context,
    install_warden_auth,
    install_warden_error_handlers,
    require_auth,
    require_platform_admin,
    require_scope,
)

__all__ = [
    "WardenClient",
    "AuthorizationError",
    "AuthenticationRequiredError",
    "AuthenticationInvalidError",
    "AuthenticationExpiredError",
    "WorkspaceAccessDeniedError",
    "WardenUnavailableError",
    "AuthMiddleware",
    "get_request_context",
    "install_warden_auth",
    "install_warden_error_handlers",
    "require_auth",
    "require_platform_admin",
    "require_scope",
]
