"""Port for the chat skills a workspace owner saves for one workspace.

Every call names its workspace; a store never reads or writes another
workspace's rows. A missing skill raises the platform store's
``SkillNotFoundError`` and a taken name its ``SkillAlreadyExistsError``, so
both map to HTTP the same way.
"""

from __future__ import annotations

from typing import Protocol

from fangorn.entmoot.domain.models.workspace_skill import (
    WorkspaceSkill,
    WorkspaceSkillCreate,
)


class WorkspaceSkillLimitError(ValueError):
    """The workspace already holds the maximum number of skills."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        super().__init__(f"A workspace can hold at most {limit} skills")


class IWorkspaceSkillStore(Protocol):
    """Stores workspace skills keyed by (workspace, name)."""

    async def list_all(self, workspace_id: str) -> list[WorkspaceSkill]:
        """Every skill of the workspace, ordered by name."""
        ...

    async def list_enabled(self, workspace_id: str) -> list[WorkspaceSkill]:
        """The workspace's enabled skills, ordered by name."""
        ...

    async def get(self, workspace_id: str, name: str) -> WorkspaceSkill | None:
        """One skill, or ``None``."""
        ...

    async def create(
        self,
        workspace_id: str,
        skill: WorkspaceSkillCreate,
        *,
        actor: str | None,
        max_skills: int,
    ) -> WorkspaceSkill:
        """Insert a skill at a fresh revision, iff the workspace is under the cap.

        The count and the insert are atomic, so concurrent creates cannot pass
        the cap together.

        Raises:
            SkillAlreadyExistsError: If the workspace already has the name.
            WorkspaceSkillLimitError: If the workspace holds ``max_skills``.
        """
        ...

    async def update(
        self,
        workspace_id: str,
        name: str,
        fields: dict[str, object],
        *,
        expected_revision: int,
        actor: str | None,
    ) -> WorkspaceSkill:
        """Apply ``fields`` and bump the revision, iff it is still current.

        Raises:
            SkillNotFoundError: If the workspace has no such skill.
            RevisionConflictError: If the stored revision moved on.
        """
        ...

    async def delete(self, workspace_id: str, name: str) -> bool:
        """Delete a skill; ``False`` if the workspace had none by that name."""
        ...


__all__ = ["IWorkspaceSkillStore", "WorkspaceSkillLimitError"]
