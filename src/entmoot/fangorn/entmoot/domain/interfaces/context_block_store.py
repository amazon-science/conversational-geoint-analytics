"""Port for platform-managed always-on context blocks."""

from __future__ import annotations

from typing import Protocol

from fangorn.entmoot.domain.models.context_block import ContextBlock, ContextBlockCreate


class ContextBlockNotFoundError(LookupError):
    """No context block with this id."""


class IContextBlockStore(Protocol):
    """Stores context blocks keyed by UUID string."""

    async def list_all(self) -> list[ContextBlock]:
        """Every block, in prompt order (position, then creation time)."""
        ...

    async def list_enabled(self) -> list[ContextBlock]:
        """The enabled blocks, in prompt order."""
        ...

    async def get(self, block_id: str) -> ContextBlock | None:
        """One block, or ``None``."""
        ...

    async def create(
        self,
        block: ContextBlockCreate,
        *,
        updated_by: str | None,
        max_enabled_chars: int,
    ) -> ContextBlock:
        """Insert a block at a fresh revision with a fresh id.

        The budget check and the write are one atomic step.

        Raises:
            ContentTooLargeError: If the block is enabled and the enabled total
                would exceed ``max_enabled_chars``.
        """
        ...

    async def update(
        self,
        block_id: str,
        fields: dict[str, object],
        *,
        expected_revision: int,
        updated_by: str | None,
        max_enabled_chars: int,
    ) -> ContextBlock:
        """Apply ``fields`` and bump the revision, iff it is still current.

        The budget check and the write are one atomic step.

        Raises:
            ContextBlockNotFoundError: If no such block exists.
            RevisionConflictError: If the stored revision moved on.
            ContentTooLargeError: If the block ends up enabled and the enabled
                total would exceed ``max_enabled_chars``.
        """
        ...

    async def delete(self, block_id: str) -> bool:
        """Delete a block; ``False`` if it did not exist."""
        ...


__all__ = ["ContextBlockNotFoundError", "IContextBlockStore"]
