"""Port for admin overrides of built-in agent base prompts.

A row exists only while an override is in force; deleting it restores the
shipped prompt.
"""

from __future__ import annotations

from typing import Protocol

from fangorn.entmoot.domain.models.system_prompt import SystemPromptOverride


class ISystemPromptStore(Protocol):
    """Stores base prompt overrides keyed by built-in agent id."""

    async def get(self, agent_id: str) -> SystemPromptOverride | None:
        """The override, or ``None`` while the shipped prompt is in use."""
        ...

    async def put(
        self,
        agent_id: str,
        template: str,
        *,
        based_on_sha256: str,
        expected_revision: int,
        updated_by: str | None,
    ) -> SystemPromptOverride:
        """Create (revision 0 expected) or replace the override.

        Raises:
            RevisionConflictError: If the stored revision is not the expected one.
        """
        ...

    async def delete(self, agent_id: str, *, expected_revision: int) -> None:
        """Remove the override.

        Raises:
            RevisionConflictError: If the stored revision is not the expected one.
        """
        ...


__all__ = ["ISystemPromptStore"]
