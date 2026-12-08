"""Platform skill administration.

One catalogue serves every workspace, so the router gates on
``require_platform_admin``. Built-ins are seeded when Entmoot starts; the agent
runtime reads skills in-process, not through these routes.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Path, status

from fangorn.entmoot.api.admin_errors import http_errors, log_admin_write
from fangorn.entmoot.api.dependencies import RequestContextDep, SkillServiceDep
from fangorn.entmoot.domain.models.skill import (
    SKILL_NAME_PATTERN,
    Skill,
    SkillCreate,
    SkillPatch,
    SkillReset,
)
from fangorn.warden.client.fastapi import require_platform_admin

router = APIRouter(
    prefix="/admin/skills", dependencies=[Depends(require_platform_admin())]
)

_Name = Path(pattern=SKILL_NAME_PATTERN, max_length=64)


@router.get("")
async def list_skills(service: SkillServiceDep) -> list[Skill]:
    """Every skill, enabled or not, ordered by name."""
    return await service.list_all()


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_skill(
    skill: SkillCreate, context: RequestContextDep, service: SkillServiceDep
) -> Skill:
    """Create a custom skill."""
    actor = context.principal_id
    with http_errors("skill.create", actor, name=skill.name):
        created = await service.create(skill, actor=actor)
    log_admin_write("skill.create", actor, name=created.name, revision=created.revision)
    return created


@router.patch("/{name}")
async def update_skill(
    patch: SkillPatch,
    context: RequestContextDep,
    service: SkillServiceDep,
    name: str = _Name,
) -> Skill:
    """Edit or enable/disable a skill; a stale ``expected_revision`` is a 409."""
    actor = context.principal_id
    with http_errors("skill.update", actor, name=name):
        updated = await service.update(name, patch, actor=actor)
    log_admin_write("skill.update", actor, name=name, revision=updated.revision)
    return updated


@router.post("/{name}/reset")
async def reset_skill(
    request: SkillReset,
    context: RequestContextDep,
    service: SkillServiceDep,
    name: str = _Name,
) -> Skill:
    """Restore a built-in skill to its seeded version; stale is a 409."""
    actor = context.principal_id
    with http_errors("skill.reset", actor, name=name):
        reset = await service.reset(
            name, expected_revision=request.expected_revision, actor=actor
        )
    log_admin_write("skill.reset", actor, name=name, revision=reset.revision)
    return reset


@router.delete("/{name}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_skill(
    context: RequestContextDep, service: SkillServiceDep, name: str = _Name
) -> None:
    """Delete a custom skill; built-ins can only be disabled."""
    actor = context.principal_id
    with http_errors("skill.delete", actor, name=name):
        await service.delete(name)
    log_admin_write("skill.delete", actor, name=name)
