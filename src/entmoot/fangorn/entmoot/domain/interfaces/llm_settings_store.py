"""Port for the singleton platform LLM settings store.

Defines the persistence contract for the platform's single routing policy and
its revisioned, append-only audit history. Implementations provide optimistic
concurrency keyed on a monotonically increasing revision.
"""

from typing import Protocol

from fangorn.entmoot.domain.models.llm import (
    LLMSettings,
    LLMSettingsHistoryEntry,
    LLMSettingsUpdateRequest,
)
from fangorn.entmoot.domain.revisions import RevisionConflictError


class ILLMSettingsStore(Protocol):
    """Port for the singleton platform LLM policy + its revisioned audit history."""

    async def initialize(self) -> None:
        """Prepare the store for use (e.g. open pools, run migrations)."""
        ...

    async def close(self) -> None:
        """Release any resources held by the store."""
        ...

    async def get(self) -> LLMSettings:
        """Return the stored settings.

        Returns:
            The persisted settings, or a default ``LLMSettings()`` at revision 0
            when no policy has been stored yet.
        """
        ...

    async def update(
        self, request: LLMSettingsUpdateRequest, *, changed_by: str
    ) -> LLMSettings:
        """Apply a full-replacement update under optimistic concurrency.

        The update is applied only when ``request.expected_revision`` equals the
        currently stored revision; the revision is then incremented and a
        history entry is appended.

        Args:
            request: The full replacement of the routing policy.
            changed_by: Identity credited with the change in the audit history.

        Returns:
            The newly persisted settings at the incremented revision.

        Raises:
            RevisionConflictError: If ``request.expected_revision`` does not
                match the stored revision.
        """
        ...

    async def history(
        self, *, limit: int, offset: int
    ) -> list[LLMSettingsHistoryEntry]:
        """Return audit history entries newest-first.

        Args:
            limit: Maximum number of entries to return.
            offset: Number of newest entries to skip.

        Returns:
            The requested page of history entries, ordered newest-first.
        """
        ...


__all__ = ["ILLMSettingsStore", "RevisionConflictError"]
