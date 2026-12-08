"""Platform tool-control administration use cases.

Reads and replaces the revisioned tool controls. Enforcement lives in
``tool_policy``.
"""

from __future__ import annotations

from fangorn.entmoot.domain.interfaces.tool_settings_store import IToolSettingsStore
from fangorn.entmoot.domain.models.tool_controls import (
    ToolControlHistoryEntry,
    ToolControlSettings,
    ToolControlUpdateRequest,
)
from fangorn.heartwood.logging import logger


class ToolControlService:
    """Read and replace the platform tool controls."""

    def __init__(self, settings_store: IToolSettingsStore) -> None:
        self._settings = settings_store

    async def get(self) -> ToolControlSettings:
        """Return the current tool controls at their stored revision."""
        return await self._settings.get()

    async def update(
        self, request: ToolControlUpdateRequest, *, changed_by: str
    ) -> ToolControlSettings:
        """Replace the tool controls under optimistic concurrency.

        Raises:
            RevisionConflictError: If ``request.expected_revision`` is stale.
        """
        updated = await self._settings.update(request, changed_by=changed_by)
        logger.info(
            "Platform tool controls updated",
            revision=updated.revision,
            principal_id=changed_by,
            calls_per_minute=updated.rate_limit.calls_per_minute,
            server_limits=len(updated.server_rate_limits),
            tool_limits=len(updated.tool_rate_limits),
        )
        return updated

    async def history(
        self, *, limit: int, offset: int
    ) -> list[ToolControlHistoryEntry]:
        """Return the append-only audit history, newest-first."""
        return await self._settings.history(limit=limit, offset=offset)


__all__ = ["ToolControlService"]
