"""Workspace member management API routes.

This module provides endpoints for managing workspace members. Adding,
removing and changing a member is a person's change and needs ``write``.
"""

import base64

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status

from fangorn.heartwood.models import PaginatedResponse
from fangorn.warden.api.dependencies import (
    get_current_user,
    get_workspace_store,
    require_scope,
    require_workspace_manager,
    require_workspace_member,
)
from fangorn.warden.models.workspace import (
    AddMemberRequest,
    MemberResponse,
    UpdateMemberRoleRequest,
    WorkspaceMember,
)
from fangorn.warden.workspace.store import PostgresWorkspaceStore

router = APIRouter(prefix="/workspaces/{workspace_id}/members", tags=["members"])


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
        return 0


@router.get("", response_model=PaginatedResponse[WorkspaceMember])
async def list_members(
    workspace_id: str = Path(..., description="Workspace ID"),
    cursor: str | None = Query(
        default=None, description="Cursor for pagination (opaque string)"
    ),
    limit: int = Query(default=50, ge=1, le=100, description="Max results per page"),
    role: str = Depends(require_workspace_member),
    store: PostgresWorkspaceStore = Depends(get_workspace_store),
) -> PaginatedResponse[WorkspaceMember]:
    """List all members of a workspace.

    Requires membership in the workspace. Supports cursor-based pagination.
    """
    offset = _decode_cursor(cursor)
    members, total = await store.list_members(
        workspace_id,
        limit=limit + 1,
        offset=offset,  # Fetch one extra to check has_more
    )

    has_more = len(members) > limit
    paginated = members[:limit]
    next_cursor = _encode_cursor(offset + limit) if has_more else None

    return PaginatedResponse[WorkspaceMember](
        items=paginated,
        next_cursor=next_cursor,
        has_more=has_more,
    )


@router.post(
    "",
    response_model=MemberResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("write"))],
)
async def add_member(
    body: AddMemberRequest,
    workspace_id: str = Path(..., description="Workspace ID"),
    user_id: str = Depends(get_current_user),
    _: str = Depends(require_workspace_manager),
    store: PostgresWorkspaceStore = Depends(get_workspace_store),
) -> MemberResponse:
    """Add a member to the workspace.

    Requires manage permission (owner or admin role). The new member cannot be assigned owner role via API.
    Personal workspaces cannot have members added.
    """
    member, error = await store.add_member_atomic(
        workspace_id=workspace_id,
        user_id=body.user_id,
        role=body.role,
        invited_by=user_id,
    )
    if error == "not_found":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workspace not found: {workspace_id}",
        )
    if error == "personal":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Personal workspaces cannot have additional members",
        )
    if error == "conflict":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"User {body.user_id} is already a member of this workspace",
        )
    return MemberResponse(
        user_id=member.user_id,
        role=member.role,
        joined_at=member.joined_at,
        invited_by=member.invited_by,
    )


@router.delete(
    "/{member_user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_scope("write"))],
)
async def remove_member(
    workspace_id: str = Path(..., description="Workspace ID"),
    member_user_id: str = Path(..., description="User ID to remove"),
    user_id: str = Depends(get_current_user),
    _: str = Depends(require_workspace_manager),
    store: PostgresWorkspaceStore = Depends(get_workspace_store),
) -> None:
    """Remove a member from the workspace.

    Requires manage permission (owner or admin role). Owners cannot remove themselves.
    """
    if member_user_id == user_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot remove yourself. Add another owner first, then have them remove you.",
        )

    success, error = await store.remove_member_atomic(workspace_id, member_user_id)

    if not success:
        if error:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=error,
            )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Member not found: {member_user_id}",
        )


@router.patch(
    "/{member_user_id}",
    response_model=MemberResponse,
    dependencies=[Depends(require_scope("write"))],
)
async def update_member_role(
    body: UpdateMemberRoleRequest,
    workspace_id: str = Path(..., description="Workspace ID"),
    member_user_id: str = Path(..., description="User ID to update"),
    user_id: str = Depends(get_current_user),
    _: str = Depends(require_workspace_manager),
    store: PostgresWorkspaceStore = Depends(get_workspace_store),
) -> MemberResponse:
    """Update a member's role.

    Requires manage permission (owner or admin role). Cannot demote the last owner.
    Note: Owner role cannot be assigned via API.
    """
    member, error = await store.update_member_role_atomic(
        workspace_id, member_user_id, body.role
    )

    if member is None:
        if error:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=error,
            )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Member not found: {member_user_id}",
        )

    return MemberResponse(
        user_id=member.user_id,
        role=member.role,
        joined_at=member.joined_at,
        invited_by=member.invited_by,
    )
