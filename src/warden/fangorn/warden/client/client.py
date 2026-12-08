"""Warden client for authorization checks.

This client is used by other services (Entmoot, Xylem) to check authorization
before performing operations. It validates JWT tokens via Warden and resolves
workspace context for workspace-scoped data isolation.

Basic Usage:
    ```python
    from fangorn.warden.client import WardenClient

    async with WardenClient() as client:
        result = await client.authorize(
            subject="user-123",
            action="invoke",
            resource="tool:esri/QueryFeatures",
            token="eyJ...",  # JWT from Authorization header
        )
        if result.authorized:
            # Access RequestContext for workspace-scoped operations
            workspace_id = result.principal.workspace_id
    ```

Workspace Resolution:
    ```python
    from fangorn.warden.client import WardenClient, AuthorizationError

    async with WardenClient() as client:
        try:
            context = await client.get_workspace_for_token(token)
            # Use context.workspace_id for data isolation
            # context.auth_token contains the original JWT for propagation
        except AuthorizationError as e:
            # Handle authorization failure
            print(f"Authorization denied: {e.reason}")
    ```

FastAPI Lifespan Integration:
    Initialize the Warden client in your FastAPI lifespan and store it in
    app.state for access by request handlers:

    ```python
    from contextlib import asynccontextmanager
    from typing import AsyncGenerator
    from fastapi import FastAPI
    from fangorn.warden.client import WardenClient

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        # Initialize Warden client on startup
        warden = WardenClient(base_url="http://warden:8010")
        app.state.warden = warden

        yield

        # Cleanup on shutdown
        await app.state.warden.close()

    app = FastAPI(lifespan=lifespan)
    ```

FastAPI Integration with AuthMiddleware:
    Use the AuthMiddleware for automatic JWT validation and RequestContext
    injection:

    ```python
    from fastapi import Depends
    from fangorn.warden.client import get_request_context, install_warden_auth
    from fangorn.heartwood import RequestContext

    # Token check on every request, plus 403/429/503 for Warden calls in routes
    install_warden_auth(app, exclude_paths=["/health", "/docs"])

    @app.get("/api/v1/data")
    async def get_data(context: RequestContext = Depends(get_request_context)):
        workspace_id = context.workspace_id
        ...
    ```

See Also:
    - fangorn.warden.client.fastapi: AuthMiddleware and get_request_context
    - docs/architecture/workspace-identity-design.md: Full design documentation
"""

import asyncio
from pathlib import Path

import httpx
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from fangorn.heartwood import RequestContext
from fangorn.heartwood.exceptions.auth import (
    AuthenticationExpiredError,
    AuthenticationInvalidError,
    AuthenticationRequiredError,
    AuthorizationError,
    WardenThrottledError,
    WardenUnavailableError,
    WorkspaceAccessDeniedError,
    WorkspaceRequiredError,
)
from fangorn.heartwood.exceptions.base import FangornError
from fangorn.heartwood.exceptions.codes import ErrorCode
from fangorn.warden.models.authorization import AuthzRequest, AuthzResponse

# Standard mount path for a pod's projected ServiceAccount token bound to the
# "warden" audience. The Entmoot worker and script scheduler templates project the
# token here so acquire_service_token can read it without per-call config.
SERVICE_ACCOUNT_TOKEN_PATH = "/var/run/secrets/warden/token"  # nosec B105 -- file path, not a secret

# Longest slice of an error response body quoted in an exception message.
_MAX_ERROR_DETAIL_CHARS = 200


class WardenClientConfig(BaseSettings):
    """Configuration for Warden client."""

    model_config = SettingsConfigDict(
        env_prefix="WARDEN_",
        case_sensitive=False,
    )

    url: str = Field(
        default="http://localhost:8010",
        alias="WARDEN_URL",
        description="Warden service URL",
    )
    timeout: float = Field(
        default=5.0,
        description="Request timeout in seconds",
    )


class WardenClient:
    """Client for Warden authorization service.

    Provides async methods for checking authorization decisions and
    resolving workspace context from JWT tokens.

    Can be used as an async context manager for automatic cleanup.
    """

    def __init__(
        self,
        base_url: str | None = None,
        timeout: float | None = None,
    ):
        """Initialize the Warden client.

        Args:
            base_url: Warden service URL (defaults to WARDEN_URL env var)
            timeout: Request timeout in seconds
        """
        config = WardenClientConfig()
        self._base_url = (base_url or config.url).rstrip("/")
        self._timeout = timeout or config.timeout
        self._client: httpx.AsyncClient | None = None

    async def _get_client(self) -> httpx.AsyncClient:
        """Get or create the HTTP client."""
        if self._client is None:
            transport = httpx.AsyncHTTPTransport(retries=3)
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout,
                transport=transport,
            )
        return self._client

    def _status_error(self, e: httpx.HTTPStatusError, operation: str) -> FangornError:
        """Map an HTTP error status from Warden to a typed exception.

        429 is throttling, 5xx means Warden cannot answer, and any other status
        is a refusal: retrying a permanent 4xx would never succeed, and
        reporting it as "unavailable" turns a 403 into a 503 for the user.

        Args:
            e: The status error raised by ``raise_for_status``.
            operation: What the call was doing, for the exception message.

        Returns:
            The exception to raise (the caller chains it ``from e``).
        """
        status_code = e.response.status_code
        if status_code == 429:
            return WardenThrottledError(
                f"Warden rate limited {operation}",
                retry_after=_parse_retry_after(e.response.headers.get("Retry-After")),
            )
        if status_code >= 500:
            return WardenUnavailableError(
                f"Warden returned {status_code} for {operation}"
            )
        reason = f"{operation} rejected ({status_code}): {_error_detail(e.response)}"
        if status_code == 401:
            return AuthenticationInvalidError(reason)
        return AuthorizationError(reason=reason)

    async def authorize(
        self,
        subject: str,
        action: str,
        resource: str,
        context: dict[str, str] | None = None,
        token: str | None = None,
        workspace_id: str | None = None,
    ) -> AuthzResponse:
        """Check if an action is authorized.

        Args:
            subject: Entity requesting access
            action: Action being requested
            resource: Resource being accessed
            context: Additional context for policy evaluation
            token: JWT for authentication (passed in Authorization header)
            workspace_id: Requested workspace for write access

        Returns:
            AuthzResponse with the authorization decision and RequestContext

        Raises:
            WardenUnavailableError: If Warden is unreachable or answers 5xx
            WardenThrottledError: If Warden answers 429
            AuthorizationError: If Warden rejects the request with another 4xx
        """
        try:
            client = await self._get_client()

            request = AuthzRequest(
                subject=subject,
                action=action,
                resource=resource,
                context=context or {},
            )

            headers: dict[str, str] = {}
            if token:
                headers["Authorization"] = f"Bearer {token}"
            if workspace_id:
                headers["X-Fangorn-Workspace"] = workspace_id

            response = await client.post(
                "/api/v1/authorize",
                json=request.model_dump(),
                headers=headers,
            )
            response.raise_for_status()

            return AuthzResponse.model_validate(response.json())
        except httpx.HTTPStatusError as e:
            raise self._status_error(e, "authorization") from e
        except httpx.TransportError as e:
            raise _transport_error(e) from e

    _TRANSIENT_ERROR_CODES = frozenset([ErrorCode.SERVICE_UNAVAILABLE])

    async def get_workspace_for_token(
        self,
        token: str,
        workspace_id: str | None = None,
    ) -> RequestContext:
        """Convenience method to resolve workspace from JWT.

        This method calls the authorize endpoint with the provided token
        and returns the RequestContext containing the workspace_id and auth_token.

        Retries up to 2 times (3 total attempts) when Warden denies with a
        reason that indicates transient infrastructure issues (e.g. JWKS cache
        not warmed after pod restart).

        Args:
            token: JWT from Authorization header (without Bearer prefix)
            workspace_id: Requested workspace for write access (optional).
                If provided, Warden validates the user has write access.
                If not provided, Warden returns the user's default workspace.

        Returns:
            RequestContext with workspace_id, principal metadata, and auth_token

        Raises:
            WardenUnavailableError: If Warden service is unreachable
            AuthorizationError: If token is invalid or user has no workspace
        """
        max_attempts = 3
        last_reason = ""
        last_request_id = ""
        last_error_code: ErrorCode | None = None

        for attempt in range(max_attempts):
            response = await self.authorize(
                subject="",
                action="",
                resource="workspace",
                token=token,
                workspace_id=workspace_id,
            )

            if response.authorized:
                if response.principal is None:
                    raise AuthorizationError(
                        reason="No principal context returned",
                        request_id=response.request_id,
                    )
                return response.principal

            last_reason = response.reason or ""
            last_request_id = response.request_id
            last_error_code = response.error_code

            if attempt < max_attempts - 1 and self._is_transient_denial(
                last_error_code
            ):
                await asyncio.sleep(0.5 * (attempt + 1))
                continue

            break

        self._raise_authorization_error(last_error_code, last_reason, last_request_id)

    def _is_transient_denial(self, error_code: ErrorCode | None) -> bool:
        """Check if the error code indicates a transient infrastructure issue."""
        return error_code in self._TRANSIENT_ERROR_CODES

    _ERROR_CODE_TO_EXCEPTION: dict[ErrorCode, type] = {
        ErrorCode.AUTH_EXPIRED: AuthenticationExpiredError,
        ErrorCode.AUTH_INVALID: AuthenticationInvalidError,
        ErrorCode.AUTH_REQUIRED: AuthenticationRequiredError,
        ErrorCode.WORKSPACE_ACCESS_DENIED: WorkspaceAccessDeniedError,
        ErrorCode.WORKSPACE_REQUIRED: WorkspaceRequiredError,
        ErrorCode.SERVICE_UNAVAILABLE: WardenUnavailableError,
    }

    def _raise_authorization_error(
        self,
        error_code: ErrorCode | None,
        reason: str,
        request_id: str,
    ) -> None:
        """Raise the appropriate authorization exception based on error code.

        Args:
            error_code: Structured error code from Warden response
            reason: Human-readable denial reason from Warden
            request_id: Warden request ID for audit trail

        Raises:
            AuthenticationExpiredError: Token has expired
            AuthenticationInvalidError: Token is malformed or invalid
            AuthenticationRequiredError: No token provided
            WorkspaceAccessDeniedError: User lacks workspace access
            WorkspaceRequiredError: Identity token named no workspace
            AuthorizationError: Generic authorization failure
        """
        exc_class = self._ERROR_CODE_TO_EXCEPTION.get(error_code)
        if exc_class is not None:
            if exc_class is WorkspaceAccessDeniedError:
                error = exc_class("", reason)
            else:
                error = exc_class(reason)
            error.request_id = request_id
            raise error

        raise AuthorizationError(
            reason=reason,
            request_id=request_id,
        )

    async def check_resource_permission(
        self,
        token: str,
        action: str,
        resource_type: str,
        resource_id: str,
        workspace_id: str | None = None,
    ) -> AuthzResponse:
        """Check resource-level permission via the authorize endpoint.

        Convenience wrapper that formats resource as 'type:id'.

        Args:
            token: Bearer token for authentication.
            action: Action being checked (read, write, execute, manage,
                write_output).
            resource_type: Type of resource (e.g. 'tool', 'dataset').
            resource_id: Specific resource identifier.
            workspace_id: Workspace context.

        Returns:
            AuthzResponse with authorization decision.
        """
        return await self.authorize(
            subject="",
            action=action,
            resource=f"{resource_type}:{resource_id}",
            token=token,
            workspace_id=workspace_id,
        )

    async def check_resource_permissions_batch(
        self,
        token: str,
        checks: list[dict],
        workspace_id: str,
        subject_roles: list[str] | None = None,
    ) -> list[dict]:
        """Check multiple resource permissions in a single request.

        Args:
            token: Bearer token for authentication.
            checks: List of dicts with subject_id, action, resource_type, resource_id.
            workspace_id: Workspace context.
            subject_roles: Roles for role-level grant evaluation.

        Returns:
            List of result dicts with resource_id, action, allowed, matched_permission_id.

        Raises:
            WardenUnavailableError: If Warden is unreachable or answers 5xx.
            WardenThrottledError: If Warden answers 429.
            AuthorizationError: If Warden rejects the request with another 4xx.
        """
        try:
            client = await self._get_client()
            response = await client.post(
                f"/api/v1/workspaces/{workspace_id}/permissions/check/batch",
                json={
                    "checks": checks,
                    "subject_roles": subject_roles or [],
                },
                headers={"Authorization": f"Bearer {token}"},
            )
            response.raise_for_status()
            return response.json()["results"]
        except httpx.HTTPStatusError as e:
            raise self._status_error(e, "permission check") from e
        except httpx.TransportError as e:
            raise _transport_error(e) from e

    async def health(self) -> bool:
        """Check if Warden service is healthy.

        Returns:
            True if service is healthy, False otherwise
        """
        try:
            client = await self._get_client()
            response = await client.get("/health")
            return response.status_code == 200
        except Exception:
            return False

    async def exchange_token(
        self,
        identity_token: str,
        scopes: list[str] | None = None,
        workspace_id: str = "system",
    ) -> str:
        """Exchange an identity JWT for a Warden execution token.

        Args:
            identity_token: Identity JWT (from Keycloak/Cognito client_credentials).
            scopes: Requested scopes for the execution token.
            workspace_id: Workspace to bind the execution token to.

        Returns:
            ES256-signed execution token string.

        Raises:
            WardenUnavailableError: If Warden is unreachable or answers 5xx.
            WardenThrottledError: If Warden answers 429.
            AuthorizationError: If Warden refuses the exchange (4xx).
        """
        body: dict = {
            "scope": scopes or ["service"],
            "workspace_id": workspace_id,
        }
        try:
            client = await self._get_client()
            response = await client.post(
                "/api/v1/token/exchange",
                json=body,
                headers={"Authorization": f"Bearer {identity_token}"},
            )
            response.raise_for_status()
            return response.json()["access_token"]
        except httpx.HTTPStatusError as e:
            raise self._status_error(e, "token exchange") from e
        except httpx.TransportError as e:
            raise _transport_error(e) from e

    async def acquire_service_token(
        self,
        *,
        scopes: list[str] | None = None,
        workspace_id: str = "system",
        sa_token_path: str = SERVICE_ACCOUNT_TOKEN_PATH,
    ) -> str:
        """Acquire an execution token using the pod's ServiceAccount token.

        Reads the projected ServiceAccount token from ``sa_token_path`` and
        posts it to Warden's ``/token/service`` endpoint, which validates it via
        the Kubernetes TokenReview API and signs a service execution token in
        one call. This is the secret-free alternative to an IdP
        client-credentials grant + ``exchange_token``: the workload no longer
        needs an IdP client secret — its identity is its in-cluster
        ServiceAccount.

        Args:
            scopes: Requested scopes (default ["service"]).
            workspace_id: Workspace to bind the token to (default "system").
            sa_token_path: Path to the projected SA token (overridable for tests).

        Returns:
            ES256-signed Warden execution token string.

        Raises:
            WardenUnavailableError: If the SA token can't be read, or Warden is
                unreachable or answers 5xx.
            WardenThrottledError: If Warden answers 429.
            AuthorizationError: If Warden refuses the request (4xx).
        """
        try:
            sa_token = Path(sa_token_path).read_text().strip()
        except OSError as e:
            raise WardenUnavailableError(
                f"Cannot read projected ServiceAccount token at {sa_token_path}: {e}"
            ) from e

        body: dict = {"scope": scopes or ["service"], "workspace_id": workspace_id}
        try:
            client = await self._get_client()
            response = await client.post(
                "/api/v1/token/service",
                json=body,
                headers={"Authorization": f"Bearer {sa_token}"},
            )
            response.raise_for_status()
            return response.json()["access_token"]
        except httpx.HTTPStatusError as e:
            raise self._status_error(e, "service-token request") from e
        except httpx.TransportError as e:
            raise _transport_error(e) from e

    async def close(self) -> None:
        """Close the underlying HTTP client."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> "WardenClient":
        """Enter the async context manager."""
        return self

    async def __aexit__(self, *args: object) -> None:
        """Exit the async context manager, closing the HTTP client."""
        await self.close()


def _transport_error(e: httpx.TransportError) -> WardenUnavailableError:
    """Map any transport failure (connect, timeout, protocol) to unavailable."""
    if isinstance(e, httpx.TimeoutException):
        return WardenUnavailableError(f"Warden request timed out: {e}")
    if isinstance(e, httpx.ConnectError):
        return WardenUnavailableError(f"Failed to connect to Warden: {e}")
    return WardenUnavailableError(f"Warden is unavailable: {type(e).__name__}: {e}")


def _parse_retry_after(value: str | None) -> float | None:
    """Parse a delta-seconds ``Retry-After``; an HTTP-date or junk yields None."""
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _error_detail(response: httpx.Response) -> str:
    """Extract FastAPI's ``detail`` from an error response, else its raw text."""
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if isinstance(payload, dict) and isinstance(payload.get("detail"), str):
        return payload["detail"]
    return str(response.text)[:_MAX_ERROR_DETAIL_CHARS]
