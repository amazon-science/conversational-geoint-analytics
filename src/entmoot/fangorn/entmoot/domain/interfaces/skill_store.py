"""Port for platform-managed agent skills.

A built-in row keeps the definition it was last seeded with, so the store can
derive ``origin`` and ``is_modified`` and restore the seeded version on reset.
"""

from __future__ import annotations

from typing import Protocol

from fangorn.entmoot.domain.models.skill import (
    BuiltinSyncReport,
    Skill,
    SkillCreate,
    SkillDefinition,
)


class SkillNotFoundError(LookupError):
    """No skill with this name."""


class SkillAlreadyExistsError(ValueError):
    """A skill with this name already exists."""


class BuiltinSkillError(ValueError):
    """An operation one skill origin supports was asked of the other."""


class ISkillStore(Protocol):
    """Stores skills keyed by name."""

    async def list_all(self) -> list[Skill]:
        """Every skill, ordered by name."""
        ...

    async def list_enabled(self) -> list[Skill]:
        """The enabled skills, ordered by name."""
        ...

    async def get(self, name: str) -> Skill | None:
        """One skill, or ``None``."""
        ...

    async def create(self, skill: SkillCreate, *, updated_by: str | None) -> Skill:
        """Insert a custom skill at a fresh revision.

        Raises:
            SkillAlreadyExistsError: If the name is taken.
        """
        ...

    async def update(
        self,
        name: str,
        fields: dict[str, object],
        *,
        expected_revision: int,
        updated_by: str | None,
    ) -> Skill:
        """Apply ``fields`` and bump the revision, iff it is still current.

        Raises:
            SkillNotFoundError: If no such skill exists.
            RevisionConflictError: If the stored revision moved on.
        """
        ...

    async def reset(
        self, name: str, *, expected_revision: int, updated_by: str | None
    ) -> Skill:
        """Restore a built-in's seeded content; ``enabled`` is kept.

        Raises:
            SkillNotFoundError: If no such skill exists.
            BuiltinSkillError: If the skill is custom.
            RevisionConflictError: If the stored revision moved on.
        """
        ...

    async def delete(self, name: str) -> bool:
        """Delete a skill; ``False`` if it did not exist."""
        ...

    async def seed_builtins(
        self, definitions: list[SkillDefinition]
    ) -> BuiltinSyncReport:
        """Converge built-in rows on the shipped set, atomically.

        Applies ``plan_builtin_sync`` to the rows it reads under a lock, so
        concurrent seeds (several replicas starting at once) are serialized.
        """
        ...


__all__ = [
    "BuiltinSkillError",
    "ISkillStore",
    "SkillAlreadyExistsError",
    "SkillNotFoundError",
]
