"""Platform always-on context management.

Every enabled context block lands in every chat system prompt, so their
combined size is bounded on write: an edit that would push the enabled total
past the limit is refused rather than silently truncated at prompt time. The
store checks and writes in one step, so concurrent saves cannot both pass.

``effective`` is the read the agent runtime makes; see ``SkillService`` for
why it takes a workspace.
"""

from __future__ import annotations

from fangorn.entmoot.domain.interfaces.context_block_store import (
    ContextBlockNotFoundError,
    IContextBlockStore,
)
from fangorn.entmoot.domain.models.context_block import (
    ContextBlock,
    ContextBlockCreate,
    ContextBlockPatch,
)


class ContextBlockService:
    """Manages platform context blocks over an ``IContextBlockStore``."""

    def __init__(self, store: IContextBlockStore, *, max_chars: int) -> None:
        """Initialize the service.

        Args:
            store: Context block persistence.
            max_chars: Cap on the combined body of all enabled blocks.
        """
        self._store = store
        self._max_chars = max_chars

    async def list_all(self) -> list[ContextBlock]:
        """Every block, in prompt order, enabled or not."""
        return await self._store.list_all()

    async def get(self, block_id: str) -> ContextBlock:
        """One block.

        Raises:
            ContextBlockNotFoundError: If no such block exists.
        """
        block = await self._store.get(block_id)
        if block is None:
            raise ContextBlockNotFoundError(block_id)
        return block

    async def effective(self, workspace_id: str) -> list[ContextBlock]:
        """The blocks to add to the agent's prompt in ``workspace_id``, in order."""
        return await self._store.list_enabled()

    async def create(
        self, block: ContextBlockCreate, *, actor: str | None
    ) -> ContextBlock:
        """Create a block.

        Raises:
            ContentTooLargeError: If enabling it would exceed the budget.
        """
        return await self._store.create(
            block, updated_by=actor, max_enabled_chars=self._max_chars
        )

    async def update(
        self, block_id: str, patch: ContextBlockPatch, *, actor: str | None
    ) -> ContextBlock:
        """Apply a partial edit.

        Raises:
            ContextBlockNotFoundError: If no such block exists.
            RevisionConflictError: If ``patch.expected_revision`` is stale.
            ContentTooLargeError: If the result would exceed the budget.
        """
        return await self._store.update(
            block_id,
            patch.changes(),
            expected_revision=patch.expected_revision,
            updated_by=actor,
            max_enabled_chars=self._max_chars,
        )

    async def delete(self, block_id: str) -> None:
        """Delete a block.

        Raises:
            ContextBlockNotFoundError: If no such block exists.
        """
        if not await self._store.delete(block_id):
            raise ContextBlockNotFoundError(block_id)


__all__ = ["ContextBlockService"]
