"""Platform always-on context administration (platform admin only)."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, status

from fangorn.entmoot.api.admin_errors import http_errors, log_admin_write
from fangorn.entmoot.api.dependencies import ContextBlockServiceDep, RequestContextDep
from fangorn.entmoot.domain.models.context_block import (
    ContextBlock,
    ContextBlockCreate,
    ContextBlockPatch,
)
from fangorn.warden.client.fastapi import require_platform_admin

router = APIRouter(
    prefix="/admin/context-blocks", dependencies=[Depends(require_platform_admin())]
)


@router.get("")
async def list_context_blocks(service: ContextBlockServiceDep) -> list[ContextBlock]:
    """Every block, enabled or not, in prompt order."""
    return await service.list_all()


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_context_block(
    block: ContextBlockCreate,
    context: RequestContextDep,
    service: ContextBlockServiceDep,
) -> ContextBlock:
    """Create a block; refused if enabled blocks would exceed the size limit."""
    actor = context.principal_id
    with http_errors("context_block.create", actor, title=block.title):
        created = await service.create(block, actor=actor)
    log_admin_write(
        "context_block.create", actor, block_id=created.id, revision=created.revision
    )
    return created


@router.patch("/{block_id}")
async def update_context_block(
    block_id: UUID,
    patch: ContextBlockPatch,
    context: RequestContextDep,
    service: ContextBlockServiceDep,
) -> ContextBlock:
    """Edit, reorder, or enable/disable a block; a stale revision is a 409."""
    actor = context.principal_id
    with http_errors("context_block.update", actor, block_id=str(block_id)):
        updated = await service.update(str(block_id), patch, actor=actor)
    log_admin_write(
        "context_block.update", actor, block_id=updated.id, revision=updated.revision
    )
    return updated


@router.delete("/{block_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_context_block(
    block_id: UUID, context: RequestContextDep, service: ContextBlockServiceDep
) -> None:
    """Delete a block."""
    actor = context.principal_id
    with http_errors("context_block.delete", actor, block_id=str(block_id)):
        await service.delete(str(block_id))
    log_admin_write("context_block.delete", actor, block_id=str(block_id))
