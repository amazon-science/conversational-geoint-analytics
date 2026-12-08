"""Workspace management API routes.

This module provides CRUD endpoints for workspace management. Creating,
updating and deleting a workspace is a person's change and needs ``write``.
"""

import base64

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Path,
    Query,
    Response,
    status,
)

from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import PaginatedResponse
from fangorn.warden.api.dependencies import (
    get_current_user,
    get_current_user_claims,
    get_workspace_store,
    require_scope,
    require_workspace_manager,
    require_workspace_member,
)
from fangorn.warden.auth.jwt_validator import JWTClaims
from fangorn.warden.auth.signing import WARDEN_ISSUER
from fangorn.warden.models.workspace import (
    CreateWorkspaceRequest,
    CreateWorkspaceResponse,
    UpdateWorkspaceRequest,
    Workspace,
    WorkspaceSummary,
)
from fangorn.warden.workspace.store import PostgresWorkspaceStore

router = APIRouter(prefix="/workspaces", tags=["workspaces"])

# ``iss`` that ``_validate_token`` stamps on claims only after ``TokenSigner``
# verifies the token as a Warden-signed execution token.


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


@router.get("", response_model=PaginatedResponse[WorkspaceSummary])
async def list_workspaces(
    cursor: str | None = Query(
        default=None, description="Cursor for pagination (opaque string)"
    ),
    limit: int = Query(default=50, ge=1, le=100, description="Max results per page"),
    workspace_type: str | None = Query(
        default=None,
        description="Filter by workspace type: personal or team. "
        "When omitted, returns all of the user's memberships.",
    ),
    user_id: str = Depends(get_current_user),
    store: PostgresWorkspaceStore = Depends(get_workspace_store),
) -> PaginatedResponse[WorkspaceSummary]:
    """List workspaces for the current user.

    Returns workspaces based on the workspace_type filter:
    - No filter: All workspaces the user is a member of
    - personal: Only the user's personal workspace
    - team: Only team workspaces the user is a member of

    Supports cursor-based pagination.
    """
    valid_types = {"personal", "team"}
    if workspace_type is not None and workspace_type not in valid_types:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid workspace_type. Must be one of: {', '.join(valid_types)}",
        )

    offset = _decode_cursor(cursor)
    listing = await store.list_workspaces_for_user(
        user_id,
        limit=limit + 1,
        offset=offset,  # Fetch one extra to check has_more
        workspace_type=workspace_type,
    )

    has_more = len(listing.workspaces) > limit
    paginated = listing.workspaces[:limit]
    next_cursor = _encode_cursor(offset + limit) if has_more else None

    return PaginatedResponse[WorkspaceSummary](
        items=paginated,
        next_cursor=next_cursor,
        has_more=has_more,
    )


@router.post(
    "",
    response_model=CreateWorkspaceResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("write"))],
)
async def create_workspace(
    body: CreateWorkspaceRequest,
    claims: JWTClaims = Depends(get_current_user_claims),
    store: PostgresWorkspaceStore = Depends(get_workspace_store),
) -> CreateWorkspaceResponse:
    """Create a new workspace.

    The caller automatically becomes the owner of the new workspace.
    """
    if body.workspace_type == "personal":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Personal workspaces cannot be created here; "
                "use POST /workspaces/personal"
            ),
        )

    workspace_id = await store.create_workspace_with_owner(
        name=body.name,
        owner_id=claims.sub,
        workspace_type=body.workspace_type,
    )
    workspace = await store.get_workspace(workspace_id)
    if workspace is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create workspace",
        )
    return CreateWorkspaceResponse(workspace=workspace)


@router.post("/personal", response_model=CreateWorkspaceResponse)
async def ensure_personal_workspace(
    response: Response,
    claims: JWTClaims = Depends(get_current_user_claims),
    store: PostgresWorkspaceStore = Depends(get_workspace_store),
) -> CreateWorkspaceResponse:
    """Return the caller's personal workspace, provisioning it on first call.

    Idempotent: 201 when this call created it, 200 when it already existed.
    The explicit path to a workspace for a principal with none — ``/authorize``
    never provisions or picks one.

    Only an identity token qualifies. A Warden-issued execution token is
    already bound to a workspace, and its subject may be a service principal
    (``service:<name>``) that must never own a personal workspace.

    Raises:
        HTTPException: 403 for a Warden-issued execution token; 500 when the
            provisioned workspace cannot be read back.
    """
    if claims.iss == WARDEN_ISSUER:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Personal workspaces require an identity token",
        )
    workspace_id, created = await store.ensure_personal_workspace(claims.sub)
    if created:
        logger.info(
            f"Auto-provisioned personal workspace {workspace_id} for user {claims.sub}"
        )
    workspace = await store.get_workspace(workspace_id)
    if workspace is None:
        logger.error(
            f"Personal workspace {workspace_id} for user {claims.sub} "
            "not found after provisioning"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to provision personal workspace",
        )
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return CreateWorkspaceResponse(workspace=workspace)


@router.get("/{workspace_id}", response_model=Workspace)
async def get_workspace(
    workspace_id: str = Path(..., description="Workspace ID"),
    role: str = Depends(require_workspace_member),
    user_id: str = Depends(get_current_user),
    store: PostgresWorkspaceStore = Depends(get_workspace_store),
) -> Workspace:
    """Get workspace details.

    Requires membership in the workspace; viewers included.
    """
    workspace = await store.get_workspace(workspace_id)
    if workspace is None or workspace.archived_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workspace not found: {workspace_id}",
        )
    try:
        await store.touch_workspace_access(workspace_id, user_id)
    except Exception:
        pass
    return workspace


@router.patch(
    "/{workspace_id}",
    response_model=Workspace,
    dependencies=[Depends(require_scope("write"))],
)
async def update_workspace(
    body: UpdateWorkspaceRequest,
    workspace_id: str = Path(..., description="Workspace ID"),
    _: str = Depends(require_workspace_manager),
    store: PostgresWorkspaceStore = Depends(get_workspace_store),
) -> Workspace:
    """Update workspace settings.

    Requires manage permission (owner or admin role).
    """
    workspace = await store.get_workspace(workspace_id)
    if workspace is None or workspace.archived_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workspace not found: {workspace_id}",
        )

    updates = body.model_dump(exclude_none=True)
    updated = await store.update_workspace(workspace_id, updates)
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workspace not found: {workspace_id}",
        )
    return updated


@router.delete(
    "/{workspace_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_scope("write"))],
)
async def delete_workspace(
    workspace_id: str = Path(..., description="Workspace ID"),
    _: str = Depends(require_workspace_manager),
    store: PostgresWorkspaceStore = Depends(get_workspace_store),
) -> None:
    """Soft delete a workspace.

    Requires manage permission (owner or admin role). The workspace is archived, not permanently deleted.
    Personal workspaces cannot be deleted.
    """
    workspace = await store.get_workspace(workspace_id)
    if workspace is None or workspace.archived_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workspace not found: {workspace_id}",
        )

    if workspace.workspace_type == "personal":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Personal workspaces cannot be deleted",
        )

    deleted = await store.delete_workspace(workspace_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workspace not found: {workspace_id}",
        )
