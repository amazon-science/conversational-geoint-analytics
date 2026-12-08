"""Port for the singleton platform tool-control settings store."""

from typing import Protocol

from fangorn.entmoot.domain.models.tool_controls import (
    ToolControlHistoryEntry,
    ToolControlSettings,
    ToolControlUpdateRequest,
)
from fangorn.entmoot.domain.revisions import RevisionConflictError


class IToolSettingsStore(Protocol):
    """Port for the platform tool controls and their revisioned audit history."""

    async def get(self) -> ToolControlSettings:
        """Return the stored settings.

        Returns:
            The persisted settings, or defaults at revision 0 when none were
            ever stored.
        """
        ...

    async def update(
        self, request: ToolControlUpdateRequest, *, changed_by: str
    ) -> ToolControlSettings:
        """Replace the settings under optimistic concurrency.

        Args:
            request: The full replacement.
            changed_by: Identity credited with the change in the audit history.

        Returns:
            The persisted settings at the incremented revision.

        Raises:
            RevisionConflictError: If ``request.expected_revision`` does not
                match the stored revision.
        """
        ...

    async def history(
        self, *, limit: int, offset: int
    ) -> list[ToolControlHistoryEntry]:
        """Return audit history entries newest-first.

        Args:
            limit: Maximum number of entries to return.
            offset: Number of newest entries to skip.

        Returns:
            The requested page of history entries.
        """
        ...


__all__ = ["IToolSettingsStore", "RevisionConflictError"]
