"""Script store protocol — CRUD for agent-authored plans-as-code."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

from fangorn.entmoot.domain.models.script import Script


class ScriptStore(ABC):
    """Workspace-scoped storage for scripts (plans-as-code).

    Scripts live in a dedicated table, not the dataset catalogue, so CRUD is a
    plain row op and schedule discovery is an indexed query. Implementations
    own no connection lifecycle: the composition root builds and closes
    whatever they run on.
    """

    @abstractmethod
    async def put(self, script: Script) -> None:
        """Insert or replace a script (upsert on (workspace_id, id))."""
        ...

    @abstractmethod
    async def get(self, workspace_id: str, script_id: str) -> Script | None:
        """Return the script, or None if absent in this workspace."""
        ...

    @abstractmethod
    async def get_by_name(self, workspace_id: str, name: str) -> Script | None:
        """Return the script with this name in the workspace, or None.

        Lets a save-by-name flow reuse an existing script's id instead of
        minting a duplicate. Returns the most-recently-run match if names
        collide (the one the user is most likely acting on).
        """
        ...

    @abstractmethod
    async def list(
        self,
        workspace_ids: list[str],
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Script]:
        """Return a page of visible scripts, newest first."""
        ...

    @abstractmethod
    async def list_scheduled(
        self,
        workspace_ids: list[str] | None = None,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Script]:
        """Return schedule-enabled scripts (indexed).

        When ``workspace_ids`` is None, return scheduled scripts across all
        workspaces (the system-scoped scheduler path); otherwise scope to the
        given workspaces.
        """
        ...

    @abstractmethod
    async def update_schedule(
        self,
        workspace_id: str,
        script_id: str,
        *,
        cron_schedule: str | None,
        schedule_timezone: str,
        schedule_enabled: bool,
        schedule_context: dict | None,
        expected_updated_at: datetime | None,
    ) -> bool:
        """Compare-and-swap schedule fields against the row's ``updated_at``.

        The write lands only if the row still carries the ``updated_at`` the
        caller observed; since the statement bumps ``updated_at``, two concurrent
        reconfigurations cannot both succeed. Returns False when the script is
        absent or was changed concurrently.
        """
        ...

    @abstractmethod
    async def mark_run(
        self, workspace_id: str, script_id: str, execution_id: str
    ) -> bool:
        """Record the most recent (successful) run and reset the failure streak.

        Called only on a successful run, so it doubles as the reset point for the
        auto-suspend consecutive-failure counter. Returns False when the script is
        absent.
        """
        ...

    @abstractmethod
    async def record_scheduled_failure(
        self,
        workspace_id: str,
        script_id: str,
        *,
        threshold: int,
        reason: str,
        permanent: bool = False,
    ) -> bool:
        """Count a failed scheduled run and auto-suspend it.

        Increments the consecutive-failure counter and, on the tick the schedule
        transitions into suspension, disables it and stamps the suspension
        reason. Suspension trips when the incremented count reaches ``threshold``
        OR when ``permanent`` is True — a permanent failure (a referenced
        server/tool that no longer resolves) can never succeed on retry, so it
        suspends on the first occurrence regardless of the count.

        Returns True only on the transition from active to suspended (so the
        caller notifies exactly once), and False otherwise — including a repeat
        failure of an already-suspended plan or an absent script.
        """
        ...

    @abstractmethod
    async def delete(
        self,
        workspace_id: str,
        script_id: str,
        *,
        expected_updated_at: datetime | None,
    ) -> bool:
        """Delete when the row's ``updated_at`` still matches the observed value.

        Returns False when the script is absent or its row changed concurrently
        (a reschedule advances ``updated_at``, failing the compare-and-swap).
        """
        ...
