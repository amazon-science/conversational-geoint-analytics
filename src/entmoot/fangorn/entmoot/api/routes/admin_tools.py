"""Platform tool-control endpoints — how fast agents may call tools.

One revisioned document governs every tenant, so the router gates on
``require_platform_admin`` rather than a workspace grant, like ``admin_llm``.
Enforcement is not here: the sandbox invoker applies the stored controls to each
tool call (``application/tool_policy.py``).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status

from fangorn.entmoot.api.admin_errors import revision_conflict
from fangorn.entmoot.api.dependencies import RequestContextDep, ToolControlServiceDep
from fangorn.entmoot.domain.models.tool_controls import (
    ToolControlHistoryEntry,
    ToolControlSettings,
    ToolControlUpdateRequest,
)
from fangorn.entmoot.domain.revisions import RevisionConflictError
from fangorn.entmoot.utils import decode_cursor, encode_cursor
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import PaginatedResponse
from fangorn.warden.client.fastapi import require_platform_admin

router = APIRouter(dependencies=[Depends(require_platform_admin())])


@router.get("/admin/tools/settings")
async def get_tool_settings(
    context: RequestContextDep,
    service: ToolControlServiceDep = None,
) -> ToolControlSettings:
    """Return the platform tool controls at their stored revision."""
    try:
        return await service.get()
    except Exception:
        logger.exception("Failed to read tool settings")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to read tool settings",
        )


@router.put("/admin/tools/settings")
async def update_tool_settings(
    context: RequestContextDep,
    request: ToolControlUpdateRequest,
    service: ToolControlServiceDep = None,
) -> ToolControlSettings:
    """Replace the tool controls under optimistic concurrency.

    A stale ``expected_revision`` means another admin changed the controls first
    and is a 409, so the caller re-reads rather than clobbers. Running executions
    pick the change up within a few seconds.
    """
    try:
        return await service.update(request, changed_by=context.principal_id)
    except RevisionConflictError as conflict:
        logger.warning(
            "Platform tool controls update conflicted",
            expected_revision=conflict.expected,
            actual_revision=conflict.actual,
            principal_id=context.principal_id,
        )
        raise revision_conflict(conflict) from conflict
    except Exception:
        logger.exception("Failed to update tool settings")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update tool settings",
        )


@router.get("/admin/tools/settings/history")
async def list_tool_settings_history(
    context: RequestContextDep,
    service: ToolControlServiceDep = None,
    cursor: str | None = Query(default=None, description="Opaque pagination cursor"),
    limit: int = Query(default=50, ge=1, le=100),
) -> PaginatedResponse[ToolControlHistoryEntry]:
    """Return the append-only audit history, newest-first."""
    try:
        offset = decode_cursor(cursor)
        rows = await service.history(limit=limit + 1, offset=offset)
    except Exception:
        logger.exception("Failed to list tool settings history")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list tool settings history",
        )
    has_more = len(rows) > limit
    return PaginatedResponse[ToolControlHistoryEntry](
        items=rows[:limit],
        next_cursor=encode_cursor(offset + limit) if has_more else None,
        has_more=has_more,
    )
