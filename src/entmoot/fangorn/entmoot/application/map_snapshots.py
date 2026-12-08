"""Valkey-backed mailbox for the browser's replies to ``ui.snapshot()``.

The browser posts its capture to the API process; the sandbox call waiting for
it runs in a worker process. A short-lived key per request bridges the two:
the API writes it once (first image wins, so two tabs on one chat cannot swap
the picture under the agent), and the worker polls it until the sandbox's
timeout. An error reply ("no map is open") is kept under its own key and
reported only if no image arrives within a grace period: a tab without a map
answers at once, while the tab with the map is still waiting for it to settle.
Polling a key rather than pub/sub keeps a reply that lands before the waiter
starts polling, the same trade the cancellation token makes.

Depends on the ``IKeyValueStore`` port, not the concrete ValkeyClient.
"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING

from pydantic import ValidationError

from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.map_snapshot import MapSnapshotSubmission
from fangorn.heartwood.logging import logger

if TYPE_CHECKING:
    from fangorn.entmoot.domain.interfaces import IKeyValueStore

MAP_SNAPSHOT_KEY_PREFIX = "map-snapshot:"
MAP_SNAPSHOT_POLL_INTERVAL_SECONDS = 0.25
# Timings are EntmootConfig fields (map_snapshot_*), validated to nest; these
# read their defaults so a bare inbox (tests, the API's deliver path) matches.
_DEFAULT_TTL_S: int = EntmootConfig.model_fields["map_snapshot_ttl_s"].default
_DEFAULT_WAIT_S: float = EntmootConfig.model_fields["map_snapshot_wait_s"].default
_DEFAULT_ERROR_GRACE_S: float = EntmootConfig.model_fields[
    "map_snapshot_error_grace_s"
].default


def map_snapshot_key(execution_id: str, request_id: str) -> str:
    """Key holding the reply for one snapshot request."""
    return f"{MAP_SNAPSHOT_KEY_PREFIX}{execution_id}:{request_id}"


def map_snapshot_error_key(execution_id: str, request_id: str) -> str:
    """Key holding an error reply, which never displaces an image."""
    return f"{map_snapshot_key(execution_id, request_id)}:error"


class MapSnapshotInbox:
    """``IMapSnapshotInbox`` over a key-value store."""

    def __init__(
        self,
        store: IKeyValueStore,
        *,
        ttl_s: int = _DEFAULT_TTL_S,
        poll_interval_s: float = MAP_SNAPSHOT_POLL_INTERVAL_SECONDS,
        error_grace_s: float = _DEFAULT_ERROR_GRACE_S,
        wait_s: float = _DEFAULT_WAIT_S,
    ) -> None:
        self._store = store
        self._ttl_s = ttl_s
        self._poll_interval_s = poll_interval_s
        self._error_grace_s = error_grace_s
        self._wait_s = wait_s

    @property
    def wait_s(self) -> float:
        """How long a ``ui.snapshot()`` call waits for the reply."""
        return self._wait_s

    async def deliver(
        self,
        execution_id: str,
        request_id: str,
        submission: MapSnapshotSubmission,
    ) -> bool:
        """Store the reply once per kind; a later reply of the same kind is dropped.

        Images and errors are kept apart, so an error can never claim the slot
        an image from another tab needs.

        Returns:
            True if this reply was stored, False if one of its kind already was.
        """
        key = (
            map_snapshot_error_key(execution_id, request_id)
            if submission.error is not None
            else map_snapshot_key(execution_id, request_id)
        )
        return await self._store.set_if_absent(
            key, submission.model_dump_json(), ttl=self._ttl_s
        )

    async def wait_for(
        self,
        execution_id: str,
        request_id: str,
        timeout_s: float,
    ) -> MapSnapshotSubmission | None:
        """Poll for the reply until it arrives or ``timeout_s`` elapses.

        An image is returned as soon as it lands. An error reply is held for
        the error grace period (or until the deadline) in case another tab's
        image follows. Keys are deleted once read so the image does not
        outlive its use.
        A transient store error is retried at the next poll, not raised: the
        caller's answer to "nothing arrived" is already a clean timeout.

        Returns:
            The browser's reply, or None if none arrived in time.
        """
        key = map_snapshot_key(execution_id, request_id)
        error_key = map_snapshot_error_key(execution_id, request_id)
        deadline = time.monotonic() + max(timeout_s, 0.0)
        error: MapSnapshotSubmission | None = None
        error_seen_at = 0.0
        while True:
            image = await self._read(key, execution_id, request_id)
            if image is not None:
                await self._discard(key, error_key)
                return image
            if error is None:
                error = await self._read(error_key, execution_id, request_id)
                error_seen_at = time.monotonic()
            now = time.monotonic()
            if error is not None and (
                now - error_seen_at >= self._error_grace_s or now >= deadline
            ):
                await self._discard(key, error_key)
                return error
            remaining = deadline - now
            if remaining <= 0:
                return None
            await asyncio.sleep(min(self._poll_interval_s, remaining))

    async def _read(
        self, key: str, execution_id: str, request_id: str
    ) -> MapSnapshotSubmission | None:
        """Read one reply key; None when absent, unreadable, or the read failed."""
        try:
            raw = await self._store.get(key)
        except Exception as exc:  # noqa: BLE001 - retried at the next poll
            logger.warning(
                "Map snapshot poll failed; retrying",
                execution_id=execution_id,
                request_id=request_id,
                error=str(exc),
            )
            return None
        if raw is None:
            return None
        try:
            return MapSnapshotSubmission.model_validate_json(raw)
        except ValidationError:
            # Validated on the way in; a value that no longer parses is corrupt.
            logger.warning(
                "Discarding unreadable map snapshot",
                execution_id=execution_id,
                request_id=request_id,
            )
            await self._discard(key)
            return None

    async def _discard(self, *keys: str) -> None:
        for key in keys:
            try:
                await self._store.delete(key)
            except Exception as exc:  # noqa: BLE001 - the TTL reclaims it anyway
                logger.debug("Map snapshot key delete failed", error=str(exc))
