"""Audit log API routes.

Read-only endpoint for querying authorization audit events.
Requires workspace owner role.
"""

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status

from fangorn.warden.api.dependencies import (
    get_current_user,
    require_workspace_owner,
)
from fangorn.warden.audit.store import PostgresAuditStore
from fangorn.warden.models.audit import AuditQueryResponse

router = APIRouter(
    prefix="/workspaces/{workspace_id}/audit",
    tags=["audit"],
)


def get_audit_store(request: Request) -> PostgresAuditStore | None:
    """Get the audit store from app state."""
    return getattr(request.app.state, "audit_store", None)


@router.get("", response_model=AuditQueryResponse)
async def query_audit_events(
    workspace_id: str = Path(..., description="Workspace ID"),
    principal_id: str | None = Query(
        default=None, description="Filter by principal ID"
    ),
    decision: str | None = Query(
        default=None, description="Filter by decision (allowed/denied)"
    ),
    limit: int = Query(default=50, ge=1, le=100, description="Max results"),
    offset: int = Query(default=0, ge=0, description="Pagination offset"),
    user_id: str = Depends(get_current_user),
    role: str = Depends(require_workspace_owner),
    store: PostgresAuditStore | None = Depends(get_audit_store),
) -> AuditQueryResponse:
    """Query authorization audit events for a workspace.

    Requires workspace owner role. Returns events ordered by most recent first.
    """
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Audit service unavailable",
        )

    events, total = await store.query_events(
        workspace_id=workspace_id,
        principal_id=principal_id,
        decision=decision,
        limit=limit,
        offset=offset,
    )

    return AuditQueryResponse(events=events, total=total)
