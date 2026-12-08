"""FastAPI dependencies for authorization.

This module provides dependency injection functions for extracting
the current user from JWT and verifying workspace membership/ownership.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import Depends, Header, HTTPException, Request, status

from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.heartwood.logging import logger
from fangorn.heartwood.utils.bearer import extract_bearer_token
from fangorn.heartwood.utils.context import grants_scope
from fangorn.warden.auth.exceptions import JWTValidationError
from fangorn.warden.auth.jwt_validator import (
    JWTClaims,
    JWTValidator,
    is_service_principal,
)
from fangorn.warden.auth.permissions import action_allowed
from fangorn.warden.auth.role_mapper import is_interactive_platform_eligible
from fangorn.warden.auth.signing import WARDEN_ISSUER
from fangorn.warden.config import WardenConfig
from fangorn.warden.infrastructure.encryption import TokenEncryption
from fangorn.warden.permissions.store import PostgresPermissionStore
from fangorn.warden.workspace.store import PostgresWorkspaceStore


def _get_jwt_validator(request: Request) -> JWTValidator | None:
    """Get JWT validator from app state."""
    if hasattr(request.app.state, "jwt_validator"):
        return request.app.state.jwt_validator
    return None


def _get_workspace_store(request: Request) -> PostgresWorkspaceStore | None:
    """Get workspace store from app state."""
    if hasattr(request.app.state, "workspace_store"):
        return request.app.state.workspace_store
    return None


def get_config(request: Request) -> WardenConfig | None:
    """Get Warden config from app state."""
    if hasattr(request.app.state, "config"):
        return request.app.state.config
    return None


async def _validate_token(request: Request, authorization: str) -> JWTClaims:
    """Validate Bearer token and return full claims.

    Raises:
        HTTPException: 401 if token is missing, invalid, or expired
        HTTPException: 503 if JWT validator is not available
    """
    jwt_validator = _get_jwt_validator(request)
    if jwt_validator is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Identity provider unavailable",
        )

    if not getattr(request.app.state, "jwks_ready", False):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Identity provider not ready",
            headers={"Retry-After": str(TIMEOUTS.retry_after_transient)},
        )

    token = extract_bearer_token(authorization)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Try execution token first (ES256, Warden-signed) — fast, no network
    token_signer = getattr(request.app.state, "token_signer", None)
    if token_signer:
        try:
            payload = token_signer.verify(token)
            # An execution token carries warden: claims, not realm roles, so its
            # platform authority cannot be read off the token. We record only
            # whether the token is ELIGIBLE for re-resolution here; the role
            # itself is read from users.role lazily, at whichever gate needs it,
            # so the common request path never pays for a users-table read it
            # does not use.
            return JWTClaims(
                sub=payload["sub"],
                exp=payload.get("exp", 0),
                iss=WARDEN_ISSUER,
                preferred_username=payload.get("sub"),
                scopes=payload.get("warden:scopes", []),
                interactive_platform_eligible=is_interactive_platform_eligible(payload),
            )  # nosec B110
        except Exception:  # nosec B110
            pass  # Not an execution token — fall through to JWT

    try:
        return await jwt_validator.validate_async(token)
    except JWTValidationError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )


async def get_current_user(
    request: Request,
    authorization: str = Header(...),
) -> str:
    """Extract and validate user from JWT.

    Returns:
        User ID (subject claim from JWT)
    """
    claims = await _validate_token(request, authorization)
    return claims.sub


async def get_current_user_claims(
    request: Request,
    authorization: str = Header(...),
) -> JWTClaims:
    """Extract and validate full JWT claims.

    Returns full JWTClaims, used by routes that need role-based access
    decisions (e.g., platform admin gating). For a raw identity token these
    include the resolved ``platform_roles``; an execution token instead carries
    ``interactive_platform_eligible`` — its platform role is re-resolved from
    ``users.role`` at the gate that needs it, never read off the token.
    """
    return await _validate_token(request, authorization)


async def require_service_principal(
    request: Request,
    authorization: str | None = Header(default=None),
) -> JWTClaims:
    """Admit only the UI's own IdP client as the bearer.

    Better-Auth's store — users, sessions, accounts, verifications — belongs to
    the UI: its adapter, calling with a client_credentials token for the UI's
    service client, is the only legitimate caller. The bearer must be a service
    principal (:func:`is_service_principal`) *and* named, exactly, in
    ``identity_store_principals`` — Keycloak ``service-account-<client>``, or a
    Cognito client id. Every other identity is refused: interactive users, and
    every other machine identity too (other IdP clients, Kubernetes
    ServiceAccount execution tokens from ``/token/service``), so no caller but
    the UI can write a ``users.role``, a session for someone else, or read
    another user's tokens. That client is shared with whoever holds its secret
    — operator scripts, evals and integration tests stand in for the UI with it.

    Returns:
        The admitted principal's claims.

    Raises:
        HTTPException: 401 no bearer, or one that does not verify; 403 any
            other principal, or every principal when the allowlist is empty;
            503 the token or the caller cannot be checked now.
    """
    if not authorization:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    claims = await _validate_token(request, authorization)
    config = get_config(request)
    if config is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Service configuration unavailable",
        )
    principal = claims.preferred_username or claims.azp or claims.sub
    if principal not in config.identity_store_principals or not is_service_principal(
        claims, config.system_workspace_subject_prefixes
    ):
        logger.warning(
            f"Identity-store route refused for {claims.sub}: not the UI's client"
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the platform's auth service may call this route",
        )
    return claims


def require_scope(scope: str) -> Callable[..., Awaitable[None]]:
    """FastAPI dependency factory that refuses a token lacking ``scope``.

    An identity token, or a live browser session, is the person: what they may
    change is their role in the workspace the route names, which the route
    checks. A browser token's scopes describe the workspace it is bound to, not
    the one the route changes, so they are not read here. Every other execution
    token (a scheduled run's, a delegated or a service one) carries the scopes it
    was minted with and must carry ``scope``.

    Args:
        scope: The scope the token must carry.

    Returns:
        A FastAPI dependency raising 403 when the token lacks ``scope``.
    """

    async def check_scope(
        request: Request, claims: JWTClaims = Depends(get_current_user_claims)
    ) -> None:
        if claims.iss != WARDEN_ISSUER or claims.interactive_platform_eligible:
            return
        if not grants_scope(claims.scopes, scope):
            logger.warning(
                f"{request.method} {request.url.path}: {scope} scope missing for "
                f"{claims.sub}",
                principal_id=claims.sub,
                scope=scope,
                path=request.url.path,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing required scope: {scope}",
            )

    return check_scope


async def get_workspace_store(request: Request) -> PostgresWorkspaceStore:
    """Get workspace store from app state.

    Args:
        request: FastAPI request object

    Returns:
        PostgresWorkspaceStore instance

    Raises:
        HTTPException: 503 if workspace store is not available
    """
    store = _get_workspace_store(request)
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Workspace service unavailable",
        )
    return store


async def require_workspace_member(
    workspace_id: str,
    user_id: str = Depends(get_current_user),
    store: PostgresWorkspaceStore = Depends(get_workspace_store),
) -> str:
    """Verify user is a member of the workspace, viewers included.

    Only members have a role: a workspace is readable by its members alone.

    Args:
        workspace_id: The workspace ID to check
        user_id: Current user ID (from JWT)
        store: Workspace store instance

    Returns:
        User's role in the workspace

    Raises:
        HTTPException: 403 if user is not a member
        HTTPException: 404 if workspace doesn't exist or is archived
    """
    workspace = await store.get_workspace(workspace_id)
    if workspace is None or workspace.archived_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workspace not found: {workspace_id}",
        )

    role = await store.get_user_role(workspace_id, user_id)
    if role is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not a member of this workspace",
        )
    return role


async def require_workspace_owner(
    workspace_id: str,
    user_id: str = Depends(get_current_user),
    store: PostgresWorkspaceStore = Depends(get_workspace_store),
) -> None:
    """Verify user is an owner of the workspace.

    Args:
        workspace_id: The workspace ID to check
        user_id: Current user ID (from JWT)
        store: Workspace store instance

    Raises:
        HTTPException: 403 if user is not an owner
        HTTPException: 404 if workspace doesn't exist
    """
    workspace = await store.get_workspace(workspace_id)
    if workspace is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workspace not found: {workspace_id}",
        )

    if workspace.archived_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workspace not found: {workspace_id}",
        )

    role = await store.get_user_role(workspace_id, user_id)
    if role != "owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Owner access required",
        )


async def require_workspace_manager(
    workspace_id: str,
    user_id: str = Depends(get_current_user),
    store: PostgresWorkspaceStore = Depends(get_workspace_store),
) -> str:
    """Verify user has manage permission on the workspace.

    Both 'owner' and 'admin' roles have manage permission.

    Returns:
        User's role in the workspace.

    Raises:
        HTTPException: 403 if user lacks manage permission.
        HTTPException: 404 if workspace doesn't exist.
    """
    workspace = await store.get_workspace(workspace_id)
    if workspace is None or workspace.archived_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workspace not found: {workspace_id}",
        )

    role = await store.get_user_role(workspace_id, user_id)
    if role is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not a member of this workspace",
        )

    if not action_allowed(role, "manage"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Manage access required",
        )
    return role


async def get_permission_store(
    request: Request,
) -> PostgresPermissionStore:
    """Get permission store from app state.

    Args:
        request: FastAPI request object.

    Returns:
        PostgresPermissionStore instance.

    Raises:
        HTTPException: 503 if permission store is not available.
    """
    if hasattr(request.app.state, "permission_store"):
        return request.app.state.permission_store
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Permission service unavailable",
    )


def get_db_pool(request: Request):
    """Get the asyncpg connection pool from app state.

    Raises:
        HTTPException: 503 if pool is not available.
    """
    pool = getattr(request.app.state, "db_pool", None)
    if pool is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database not available",
        )
    return pool


def get_token_encryption(request: Request) -> TokenEncryption | None:
    """Get the token encryption instance from app state."""
    return getattr(request.app.state, "token_encryption", None)


def build_patch_query(
    table: str,
    allowed_columns: frozenset[str],
    id_column: str,
    id_value,
    fields: dict,
) -> tuple[str, list]:
    """Build a parameterized UPDATE query from a dict of field changes.

    Only columns in `allowed_columns` are accepted — any other field name
    raises ValueError, eliminating SQL injection via field name manipulation.

    Returns:
        (query_string, params_list) ready for asyncpg fetchrow/execute.
    """
    updates: list[str] = []
    params: list = []
    idx = 1

    for col, value in fields.items():
        if col not in allowed_columns:
            raise ValueError(f"Column '{col}' not in allowed set for {table}")
        updates.append(f"{col} = ${idx}")
        params.append(value)
        idx += 1

    if not updates:
        return "", []

    updates.append("updated_at = NOW()")
    params.append(id_value)

    query = (
        f"UPDATE {table} SET {', '.join(updates)} "  # nosec B608 -- table/columns from frozen allowlist
        f"WHERE {id_column} = ${idx} RETURNING *"
    )
    return query, params
