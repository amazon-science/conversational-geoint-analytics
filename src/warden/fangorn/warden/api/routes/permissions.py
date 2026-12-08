"""Resource permission management API routes.

This module provides endpoints for creating, listing, revoking,
and checking resource-level permissions within a workspace. Creating and
revoking a permission is a person's change and needs ``write``; a check is a
read and needs ``read``.
"""

from __future__ import annotations

import base64

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Path, Query, status

from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import PaginatedResponse
from fangorn.warden.api.dependencies import (
    get_current_user,
    get_permission_store,
    require_scope,
    require_workspace_manager,
)
from fangorn.warden.auth.permissions import action_allowed
from fangorn.warden.models.permissions import (
    BatchPermissionCheckRequest,
    BatchPermissionCheckResponse,
    BatchPermissionCheckResult,
    CreatePermissionRequest,
    CreatePermissionResponse,
    PermissionCheckRequest,
    PermissionCheckResponse,
    ResourcePermission,
)
from fangorn.warden.permissions.store import PostgresPermissionStore

router = APIRouter(
    prefix="/workspaces/{workspace_id}/permissions",
    tags=["permissions"],
)


def _encode_cursor(offset: int) -> str:
    """Encode an offset as a cursor string."""
    return base64.urlsafe_b64encode(str(offset).encode()).decode()


def _decode_cursor(cursor: str | None) -> int:
    """Decode a cursor string to an offset."""
    if cursor is None:
        return 0
    try:
        return int(base64.urlsafe_b64decode(cursor.encode()).decode())
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid pagination cursor",
        )


@router.post(
    "",
    response_model=CreatePermissionResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("write"))],
)
async def create_permission(
    body: CreatePermissionRequest,
    workspace_id: str = Path(..., description="Workspace ID"),
    user_id: str = Depends(get_current_user),
    grantor_role: str = Depends(require_workspace_manager),
    store: PostgresPermissionStore = Depends(get_permission_store),
) -> CreatePermissionResponse:
    """Create a resource permission in this workspace.

    Requires manage permission. The grantor cannot grant actions they
    themselves are not permitted to perform (privilege escalation prevention).
    """
    # Privilege escalation prevention: grantor must have the action
    if not action_allowed(grantor_role, body.action):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Cannot grant '{body.action}' permission: "
                f"your role '{grantor_role}' does not have this action"
            ),
        )

    try:
        permission = await store.create_permission(
            workspace_id=workspace_id,
            subject_id=body.subject_id,
            subject_type=body.subject_type,
            action=body.action,
            resource_type=body.resource_type,
            resource_id=body.resource_id,
            granted_by=user_id,
            expires_at=body.expires_at,
            conditions=body.conditions,
        )
    except asyncpg.UniqueViolationError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An identical active permission already exists",
        )

    logger.info(
        f"Permission created: {permission.id} "
        f"({body.subject_type}:{body.subject_id} -> "
        f"{body.action} on {body.resource_type}:{body.resource_id} "
        f"in workspace {workspace_id} by {user_id})"
    )

    return CreatePermissionResponse(permission=permission)


@router.get("", response_model=PaginatedResponse[ResourcePermission])
async def list_permissions(
    workspace_id: str = Path(..., description="Workspace ID"),
    subject_id: str | None = Query(default=None, description="Filter by subject ID"),
    resource_type: str | None = Query(
        default=None, description="Filter by resource type"
    ),
    cursor: str | None = Query(default=None, description="Cursor for pagination"),
    limit: int = Query(default=50, ge=1, le=100, description="Max results per page"),
    role: str = Depends(require_workspace_manager),
    store: PostgresPermissionStore = Depends(get_permission_store),
) -> PaginatedResponse[ResourcePermission]:
    """List resource permissions in this workspace.

    Requires manage access (owner/admin). Supports filtering by
    subject_id and resource_type.
    """
    offset = _decode_cursor(cursor)
    permissions, total = await store.list_permissions(
        workspace_id=workspace_id,
        subject_id=subject_id,
        resource_type=resource_type,
        limit=limit + 1,
        offset=offset,
    )

    has_more = len(permissions) > limit
    paginated = permissions[:limit]
    next_cursor = _encode_cursor(offset + limit) if has_more else None

    return PaginatedResponse[ResourcePermission](
        items=paginated,
        next_cursor=next_cursor,
        has_more=has_more,
    )


@router.delete(
    "/{permission_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_scope("write"))],
)
async def revoke_permission(
    workspace_id: str = Path(..., description="Workspace ID"),
    permission_id: str = Path(..., description="Permission ID to revoke"),
    user_id: str = Depends(get_current_user),
    _: str = Depends(require_workspace_manager),
    store: PostgresPermissionStore = Depends(get_permission_store),
) -> None:
    """Revoke a resource permission.

    Requires manage permission. Performs soft revocation (sets revoked_at).
    """
    # Verify the permission belongs to this workspace
    permission = await store.get_permission(permission_id)
    if permission is None or permission.workspace_id != workspace_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Permission not found: {permission_id}",
        )

    if permission.revoked_at is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Permission already revoked",
        )

    revoked = await store.revoke_permission(permission_id, user_id)
    if not revoked:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Permission not found: {permission_id}",
        )

    logger.info(
        f"Permission revoked: {permission_id} by {user_id} in workspace {workspace_id}"
    )


@router.post(
    "/check",
    response_model=PermissionCheckResponse,
    dependencies=[Depends(require_scope("read"))],
)
async def check_permission(
    body: PermissionCheckRequest,
    workspace_id: str = Path(..., description="Workspace ID"),
    role: str = Depends(require_workspace_manager),
    store: PostgresPermissionStore = Depends(get_permission_store),
) -> PermissionCheckResponse:
    """Check whether a subject has a specific permission (dry-run).

    Requires manage permission. Useful for workspace managers and UI
    to determine enabled/disabled states without performing the action.
    """
    permission_id = await store.check_permission(
        subject_id=body.subject_id,
        action=body.action,
        resource_type=body.resource_type,
        resource_id=body.resource_id,
        workspace_id=workspace_id,
    )

    if permission_id is not None:
        return PermissionCheckResponse(
            allowed=True,
            reason="Permission granted",
            matched_permission_id=permission_id,
        )

    return PermissionCheckResponse(
        allowed=False,
        reason="No matching permission found",
    )


@router.post(
    "/check/batch",
    response_model=BatchPermissionCheckResponse,
    dependencies=[Depends(require_scope("read"))],
)
async def check_permissions_batch(
    body: BatchPermissionCheckRequest,
    workspace_id: str = Path(..., description="Workspace ID"),
    role: str = Depends(require_workspace_manager),
    store: PostgresPermissionStore = Depends(get_permission_store),
) -> BatchPermissionCheckResponse:
    """Check multiple permissions in a single request.

    Requires manage permission. Useful for filtering lists of resources
    by access (e.g. filtering datasets a user can read).
    Max 100 checks per request.
    """
    checks = [
        {
            "subject_id": c.subject_id,
            "action": c.action,
            "resource_type": c.resource_type,
            "resource_id": c.resource_id,
        }
        for c in body.checks
    ]

    permission_ids = await store.check_permissions_batch(
        checks=checks,
        workspace_id=workspace_id,
        subject_roles=body.subject_roles,
    )

    results = [
        BatchPermissionCheckResult(
            resource_id=c.resource_id,
            resource_type=c.resource_type,
            action=c.action,
            allowed=pid is not None,
            matched_permission_id=pid,
        )
        for c, pid in zip(body.checks, permission_ids)
    ]

    return BatchPermissionCheckResponse(results=results)
