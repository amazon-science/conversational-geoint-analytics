"""Holds each execution's latest map state where the sandbox can read it.

Written by the API (seeded at submission, then each browser report), read by
the worker's ``entmoot-local_GetMapState`` verb. The flow is described in
``domain/models/map_state.py``.
"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING

from pydantic import ValidationError

from fangorn.entmoot.domain.models.map_state import StoredUIState, UIStateSnapshot
from fangorn.heartwood.logging import logger

if TYPE_CHECKING:
    from fangorn.entmoot.domain.interfaces.kv_store import IKeyValueStore

UI_STATE_KEY = "ui_state:{execution_id}"
"""Not under ``exec:`` — that prefix is scanned as hashes by the history view."""

UI_STATE_TTL_MARGIN_SECONDS = 600
"""Kept this long past the longest an execution may run, so a turn's state never
expires while the turn can still read it."""

_POLL_INTERVAL_SECONDS = 0.25


class UIStateService:
    """Reads and writes one execution's latest map state in Valkey."""

    def __init__(
        self, valkey: IKeyValueStore, *, ttl_seconds: int | None = None
    ) -> None:
        """Create the service.

        Args:
            valkey: Key-value store shared by the API and the worker.
            ttl_seconds: How long a written state lives (see
                :func:`ui_state_ttl`). Only writers need it; a reader omits it.
        """
        self._valkey = valkey
        self._ttl = ttl_seconds

    async def seed(self, execution_id: str, snapshot: UIStateSnapshot) -> None:
        """Record the state sent with the turn, before the job is queued.

        Args:
            execution_id: The execution the state belongs to.
            snapshot: The browser's maps as the turn was sent.
        """
        stored = StoredUIState(applied_ui_actions=0, state=snapshot, from_browser=False)
        await self._valkey.put(
            self._key(execution_id),
            stored.model_dump_json(),
            ttl=self._write_ttl(),
        )

    async def report(
        self, execution_id: str, applied_ui_actions: int, snapshot: UIStateSnapshot
    ) -> None:
        """Record what the browser shows after applying ``applied_ui_actions``.

        Args:
            execution_id: The execution whose actions the browser applied.
            applied_ui_actions: How many of its UI actions the browser applied.
            snapshot: The maps as the browser now draws them.
        """
        stored = StoredUIState(
            applied_ui_actions=applied_ui_actions,
            state=snapshot,
            from_browser=True,
        )
        await self._valkey.put(
            self._key(execution_id),
            stored.model_dump_json(),
            ttl=self._write_ttl(),
        )

    async def load(self, execution_id: str) -> StoredUIState | None:
        """The latest state held for ``execution_id``, or None if none is."""
        raw = await self._valkey.get(self._key(execution_id))
        if not raw:
            return None
        try:
            return StoredUIState.model_validate_json(raw)
        except ValidationError:
            logger.warning("Discarding unreadable UI state", execution_id=execution_id)
            return None

    async def wait_for(
        self, execution_id: str, min_applied: int, timeout: float
    ) -> tuple[StoredUIState | None, bool]:
        """Wait until the browser has applied ``min_applied`` actions and settled.

        Settled means no layer is still loading, so feature counts are final.

        Args:
            execution_id: The execution to read.
            min_applied: UI actions the turn emitted so far.
            timeout: Seconds to wait before returning what is held.

        Returns:
            The latest state (None, at once, if nothing is held) and whether
            it is current: the browser confirmed every action and finished
            loading.
        """
        deadline = time.monotonic() + max(timeout, 0.0)
        stored = await self.load(execution_id)
        if stored is None:
            # Nothing was sent with the turn, so no browser will report: a
            # saved script or API client must not wait for one.
            return None, False
        if not stored.from_browser and min_applied == 0:
            # No action was sent, so the browser will not report: the state
            # sent with the turn is all there is.
            return stored, not _is_loading(stored)
        while True:
            if _is_current(stored, min_applied):
                return stored, True
            if time.monotonic() >= deadline:
                return stored, False
            await asyncio.sleep(_POLL_INTERVAL_SECONDS)
            stored = await self.load(execution_id) or stored

    def _write_ttl(self) -> int:
        """The TTL for a write; a write with none would never expire."""
        if self._ttl is None:
            raise ValueError("UIStateService needs ttl_seconds to write.")
        return self._ttl

    @staticmethod
    def _key(execution_id: str) -> str:
        return UI_STATE_KEY.format(execution_id=execution_id)


def ui_state_ttl(worker_job_timeout: float, execution_timeout: float) -> int:
    """TTL for a written state: past the longest any execution may run.

    Args:
        worker_job_timeout: ``EntmootConfig.worker_job_timeout`` (seconds).
        execution_timeout: ``EntmootConfig.execution_timeout`` (seconds).

    Returns:
        Seconds a written state should live.
    """
    longest = max(worker_job_timeout, execution_timeout)
    return int(longest) + UI_STATE_TTL_MARGIN_SECONDS


def _is_current(stored: StoredUIState, min_applied: int) -> bool:
    """Whether ``stored`` reflects every emitted action, fully loaded."""
    if min_applied > 0 and (
        not stored.from_browser or stored.applied_ui_actions < min_applied
    ):
        return False
    return not _is_loading(stored)


def _is_loading(stored: StoredUIState) -> bool:
    """Whether any layer of any map is still loading."""
    return any(layer.loading for vp in stored.state.maps for layer in vp.layers)


__all__ = [
    "UI_STATE_KEY",
    "UI_STATE_TTL_MARGIN_SECONDS",
    "UIStateService",
    "ui_state_ttl",
]
