"""Workspace skills: the chat skills a workspace's owners save for it.

The workspace is the caller's request context, as for agents and scripts. Any
member can list and read the workspace's effective set (platform skills without
their instructions); only a holder of ``manage`` (an owner) can write. The agent
runtime reads skills in-process, not through these routes.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Path, status

from fangorn.entmoot.api.admin_errors import (
    http_errors,
    log_admin_write,
    workspace_skill_errors,
)
from fangorn.entmoot.api.dependencies import RequestContextDep, SkillServiceDep
from fangorn.entmoot.domain.models.skill import SKILL_NAME_PATTERN
from fangorn.entmoot.domain.models.workspace_skill import (
    WorkspaceSkillCreate,
    WorkspaceSkillList,
    WorkspaceSkillPatch,
    WorkspaceSkillView,
)
from fangorn.warden.client.fastapi import has_scope, require_scope

_MANAGE = "manage"

router = APIRouter(prefix="/skills")

_Name = Path(pattern=SKILL_NAME_PATTERN, max_length=64)


@router.get("", dependencies=[Depends(require_scope("read"))])
async def list_workspace_skills(
    context: RequestContextDep, service: SkillServiceDep
) -> WorkspaceSkillList:
    """The workspace's effective set: enabled platform skills, then its own."""
    return WorkspaceSkillList(
        items=await service.list_for_workspace(context.workspace_id),
        can_manage=has_scope(context, _MANAGE),
    )


@router.get("/{name}", dependencies=[Depends(require_scope("read"))])
async def get_workspace_skill(
    context: RequestContextDep, service: SkillServiceDep, name: str = _Name
) -> WorkspaceSkillView:
    """A workspace skill, else an enabled platform skill."""
    with http_errors("workspace_skill.get", context.principal_id, name=name):
        return await service.get_for_workspace(context.workspace_id, name)


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope(_MANAGE))],
)
async def create_workspace_skill(
    skill: WorkspaceSkillCreate, context: RequestContextDep, service: SkillServiceDep
) -> WorkspaceSkillView:
    """Save a skill for this workspace; a platform or workspace name is a 409."""
    actor, workspace_id = context.principal_id, context.workspace_id
    with workspace_skill_errors(
        "workspace_skill.create", actor, workspace_id=workspace_id, name=skill.name
    ):
        created = await service.create_workspace_skill(workspace_id, skill, actor=actor)
    log_admin_write(
        "workspace_skill.create",
        actor,
        workspace_id=workspace_id,
        name=created.name,
        revision=created.revision,
    )
    return created


@router.patch("/{name}", dependencies=[Depends(require_scope(_MANAGE))])
async def update_workspace_skill(
    patch: WorkspaceSkillPatch,
    context: RequestContextDep,
    service: SkillServiceDep,
    name: str = _Name,
) -> WorkspaceSkillView:
    """Edit or enable/disable a workspace skill; stale ``expected_revision`` is 409."""
    actor, workspace_id = context.principal_id, context.workspace_id
    with workspace_skill_errors(
        "workspace_skill.update", actor, workspace_id=workspace_id, name=name
    ):
        updated = await service.update_workspace_skill(
            workspace_id, name, patch, actor=actor
        )
    log_admin_write(
        "workspace_skill.update",
        actor,
        workspace_id=workspace_id,
        name=name,
        revision=updated.revision,
    )
    return updated


@router.delete(
    "/{name}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_scope(_MANAGE))],
)
async def delete_workspace_skill(
    context: RequestContextDep, service: SkillServiceDep, name: str = _Name
) -> None:
    """Delete a workspace skill; platform skills are not the workspace's."""
    actor, workspace_id = context.principal_id, context.workspace_id
    with workspace_skill_errors(
        "workspace_skill.delete", actor, workspace_id=workspace_id, name=name
    ):
        await service.delete_workspace_skill(workspace_id, name)
    log_admin_write(
        "workspace_skill.delete", actor, workspace_id=workspace_id, name=name
    )
