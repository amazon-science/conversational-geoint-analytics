"""Alert store protocol — monitors and the derived per-user feed."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from fangorn.entmoot.domain.models.alert import Alert, AlertState


class AlertStore(ABC):
    """Workspace-scoped storage for monitors, plus per-user dismissals.

    Monitors live in a dedicated table alongside ``entmoot.scripts``, so a monitor
    is a plain row and the monitoring view is one indexed query. Implementations
    own no connection lifecycle: the composition root builds and closes
    whatever they run on.
    """

    @abstractmethod
    async def declare(
        self,
        workspace_id: str,
        script_id: str,
        name: str,
        *,
        state: AlertState,
        reason: str,
        details: dict[str, Any],
        source_dataset_ids: list[str],
        description: str,
        execution_id: str | None,
        alert_id: str,
    ) -> Alert:
        """Record a monitor's state, creating the monitor on first declaration.

        This is the single write the ``alerts`` SDK namespace performs. Whether
        the declaration *changed* the state is not returned, because nothing needs
        to act on the edge: the feed derives itself by comparing
        ``state_changed_at`` to each user's acknowledgement. That removes the
        read-then-notify race the old design had to reason about — two concurrent
        runs declaring alarm advance ``state_changed_at`` once, and a user who has
        not acknowledged since then sees exactly one feed entry either way.

        ``alert_id`` is used only when inserting; an existing monitor keeps its id
        so feed deep-links stay valid across runs.
        """
        ...

    @abstractmethod
    async def get(self, workspace_id: str, alert_id: str) -> Alert | None:
        """Return the monitor, or None if absent in this workspace."""
        ...

    @abstractmethod
    async def list(
        self,
        workspace_ids: list[str],
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Alert]:
        """Return a page of monitors, alarming first."""
        ...

    @abstractmethod
    async def list_for_script(
        self, workspace_id: str, script_id: str, name: str | None = None
    ) -> list[Alert]:
        """Return one script's monitors, optionally just the one called ``name``.

        Scoped in the query (keyed like ``delete_by_name``), so a script's
        monitors are never lost off the end of a workspace-wide page.
        """
        ...

    @abstractmethod
    async def delete(self, workspace_id: str, alert_id: str) -> bool:
        """Delete a monitor and any acknowledgements of it; False when absent."""
        ...

    @abstractmethod
    async def delete_by_name(
        self, workspace_id: str, script_id: str, name: str
    ) -> bool:
        """Delete a script's monitor by the name the script addresses it by.

        The script-facing counterpart to :meth:`delete` (which needs an id the
        UI has but a script body does not). Retires a monitor a script has
        stopped declaring — keyed by the same (workspace, script, name) tuple
        ``declare`` upserts on. False when no such monitor exists.
        """
        ...

    @abstractmethod
    async def list_feed(
        self,
        workspace_id: str,
        user_id: str,
        *,
        limit: int = 50,
    ) -> list[Alert]:
        """Return this user's undismissed alarming monitors, newest change first.

        The notification feed, derived rather than stored: an alarming monitor is
        in the feed unless this user acknowledged it at or after its current
        ``state_changed_at``. A monitor that recovers and re-breaks reappears
        automatically, because the new change timestamp postdates the old
        acknowledgement.
        """
        ...

    @abstractmethod
    async def acknowledge(self, workspace_id: str, user_id: str, alert_id: str) -> bool:
        """Dismiss a monitor for one user; False when the monitor is absent."""
        ...
