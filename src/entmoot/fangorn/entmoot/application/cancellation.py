"""Cooperative cancellation signal backed by a key-value store.

The CancellationToken is created per-execution and checked by executors
between steps.  When cancellation is requested (via the cancel endpoint),
a key is set.  The executor polls this key between iterations and breaks
out of its loop cleanly.

Depends on the ``IKeyValueStore`` port, not the concrete ValkeyClient, so
the backing store stays swappable.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from fangorn.heartwood.logging import logger

if TYPE_CHECKING:
    from fangorn.entmoot.domain.interfaces import IKeyValueStore

CANCEL_KEY_PREFIX = "cancel:"
CANCEL_TTL_SECONDS = 3600
# How often wait() re-checks the durable cancel key. Bounds the latency
# between the cancel endpoint setting the key and a racing worker seeing it.
WAIT_POLL_INTERVAL_SECONDS = 0.5


class CancellationToken:
    """Cooperative cancellation signal for a single execution."""

    def __init__(self, valkey: "IKeyValueStore", execution_id: str) -> None:
        self._valkey = valkey
        self._key = f"{CANCEL_KEY_PREFIX}{execution_id}"
        self._cancelled = False

    async def is_cancelled(self) -> bool:
        if self._cancelled:
            return True
        try:
            result = await self._valkey.exists(self._key)
        except Exception as e:  # noqa: BLE001
            # A transient store error (Valkey reschedule/timeout — the client
            # has no retry) must NOT be read as "cancelled" nor allowed to
            # crash the caller. Critically, this method is polled inside
            # ``wait()``, which is raced against the executor in
            # ``_race_executor_with_cancellation``: an exception escaping here
            # would kill the waiter task, the executor would then "win" the
            # race, and a genuinely-cancelled turn would finalize as COMPLETED
            # (cancellation silently lost). Treat an unreadable key as
            # not-yet-cancelled; the next poll retries. The cancel key is
            # durable (1h TTL), so a real cancel is still observed once the
            # store recovers.
            logger.warning(
                "Cancellation check failed (transient store error); "
                "treating as not-yet-cancelled and retrying",
                key=self._key,
                error=str(e),
            )
            return False
        if result:
            self._cancelled = True
        return self._cancelled

    async def wait(self, poll_interval: float | None = None) -> None:
        """Block until cancellation is requested.

        A bounded poll of the durable ``cancel:{execution_id}`` key — no
        pub/sub. Designed to be raced against the executor task
        (``asyncio.wait(..., return_when=FIRST_COMPLETED)``) so a blocked
        executor can be interrupted the moment the user cancels.
        The caller must cancel this waiter when the executor wins.

        Args:
            poll_interval: Seconds between checks of the durable key.
                Defaults to ``WAIT_POLL_INTERVAL_SECONDS`` (resolved at call
                time so tests can tighten it).
        """
        interval = (
            poll_interval if poll_interval is not None else WAIT_POLL_INTERVAL_SECONDS
        )
        while not await self.is_cancelled():
            await asyncio.sleep(interval)

    async def request_cancel(self) -> None:
        await self._valkey.put(self._key, "1")
        await self._valkey.expire(self._key, CANCEL_TTL_SECONDS)

    async def cleanup(self) -> None:
        await self._valkey.delete(self._key)
