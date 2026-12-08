"""Chat base prompt administration (platform admin only).

With no override the shipped template is returned at revision 0. Saving stores
an override; reset removes it. It applies from the next message in every chat,
since each execution resolves the base prompt when it is submitted.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from fangorn.entmoot.api.admin_errors import http_errors, log_admin_write
from fangorn.entmoot.api.dependencies import RequestContextDep, SystemPromptServiceDep
from fangorn.entmoot.domain.models.system_prompt import (
    SystemPrompt,
    SystemPromptReset,
    SystemPromptUpdate,
)
from fangorn.warden.client.fastapi import require_platform_admin

router = APIRouter(
    prefix="/admin/system-prompt", dependencies=[Depends(require_platform_admin())]
)


@router.get("")
async def get_system_prompt(service: SystemPromptServiceDep) -> SystemPrompt:
    """The effective chat base prompt template."""
    return await service.get()


@router.put("")
async def update_system_prompt(
    request: SystemPromptUpdate,
    context: RequestContextDep,
    service: SystemPromptServiceDep,
) -> SystemPrompt:
    """Override the template; refused if it cannot render or is too large."""
    actor = context.principal_id
    with http_errors("system_prompt.update", actor):
        updated = await service.update(request, actor=actor)
    log_admin_write("system_prompt.update", actor, revision=updated.revision)
    return updated


@router.post("/reset")
async def reset_system_prompt(
    request: SystemPromptReset,
    context: RequestContextDep,
    service: SystemPromptServiceDep,
) -> SystemPrompt:
    """Restore the shipped template; a stale revision is a 409."""
    actor = context.principal_id
    with http_errors("system_prompt.reset", actor):
        shipped = await service.reset(request)
    log_admin_write(
        "system_prompt.reset", actor, reset_revision=request.expected_revision
    )
    return shipped
