"""Exclusive ownership lease for a running execution.

The problem this solves: jobs run on a Valkey Stream consumer group, and
``XAUTOCLAIM`` measures idleness from *last delivery*. A healthy job that
outruns the autoclaim min-idle window (an LLM-bound chat turn routinely does)
looks stalled and gets redelivered to a *second* consumer, which then
re-runs the whole agent loop — two divergent artifacts, a duplicate-key crash
on the second flush, and doubled Bedrock spend.

``ExecutionStatus`` can't prevent this: it tracks how far the work has
*progressed* (QUEUED -> RUNNING -> ...), not *which live worker owns it*.
``ExecutionLifecycle.start()`` is deliberately idempotent on RUNNING so a
genuinely-crashed owner's redelivered job stays re-runnable — but that same
branch can't tell a dead owner from a live-but-slow one.

The lease is that missing axis. Ownership is a short-TTL key
(``exec:lease:{execution_id}``) claimed via ``SET NX`` and renewed by a
heartbeat while the owner runs:

* Live owner keeps renewing -> a peer's ``SET NX`` keeps failing -> no re-run.
* Owner crashes -> no renewal -> the key lapses within ``LEASE_TTL_S`` ->
  the next peer to be redelivered the job wins the ``SET NX`` and takes over.

Crash recovery is thus bounded by the lease TTL, independent of how long the
job legitimately runs. The key additionally carries the owner's consumer name
so renewal/release can assert ownership and never touch a peer's lease.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from fangorn.heartwood.logging import logger

if TYPE_CHECKING:
    from fangorn.entmoot.domain.interfaces import IKeyValueStore

_LEASE_KEY = "exec:lease:{execution_id}"

# Short relative to job duration: a crashed owner's lease must lapse quickly so
# a peer can take over, but comfortably longer than the renewal interval so a
# live owner never loses its lease to a transient renew hiccup.
LEASE_TTL_S = 90
# Renew well inside the TTL so two consecutive missed renewals still leave the
# owner holding a valid lease (TTL / 3).
LEASE_RENEW_INTERVAL_S = 30

# The renewal must survive at least one missed tick: if a single slow renew
# (GC pause, brief Valkey blip) could let the TTL lapse, a LIVE owner loses its
# own lease and a peer preempts it — silently reintroducing the double-run this
# lease exists to prevent. Require headroom of >=2 intervals.
_MIN_RENEW_HEADROOM = 2


def validate_lease_timings() -> None:
    """Assert the lease renew/TTL invariant. Call at worker startup.

    Raises:
        ValueError: if the renewal interval is not safely below the TTL.
    """
    if LEASE_RENEW_INTERVAL_S <= 0 or LEASE_TTL_S <= 0:
        raise ValueError(
            f"Lease timings must be positive: "
            f"LEASE_RENEW_INTERVAL_S={LEASE_RENEW_INTERVAL_S}, "
            f"LEASE_TTL_S={LEASE_TTL_S}"
        )
    if LEASE_RENEW_INTERVAL_S * _MIN_RENEW_HEADROOM >= LEASE_TTL_S:
        raise ValueError(
            f"LEASE_RENEW_INTERVAL_S ({LEASE_RENEW_INTERVAL_S}s) must be at "
            f"least {_MIN_RENEW_HEADROOM}x below LEASE_TTL_S ({LEASE_TTL_S}s) so "
            f"a live owner survives a missed renewal without its lease lapsing. "
            f"Otherwise a healthy owner can be preempted by a peer — the "
            f"duplicate-execution bug the lease prevents."
        )


async def is_leased(valkey: "IKeyValueStore", execution_id: str) -> bool:
    """Whether a live worker holds ``execution_id``'s lease."""
    return bool(await valkey.exists(_LEASE_KEY.format(execution_id=execution_id)))


class ExecutionLease:
    """A single worker's exclusive claim on one execution.

    Not reusable across executions — construct one per (execution_id, owner).
    """

    def __init__(self, valkey: "IKeyValueStore", execution_id: str, owner: str) -> None:
        self._valkey = valkey
        self._execution_id = execution_id
        self._owner = owner
        self._key = _LEASE_KEY.format(execution_id=execution_id)
        self._heartbeat: asyncio.Task | None = None

    async def acquire(self) -> bool:
        """Claim ownership. True iff this worker won the lease.

        Idempotent for the SAME owner: a re-delivery to the consumer that
        already holds the lease re-wins (renews) rather than being locked out
        by its own key. A DIFFERENT owner is refused while the lease is live.
        """
        if await self._valkey.set_if_absent(self._key, self._owner, ttl=LEASE_TTL_S):
            return True

        # Key exists — only the current holder may re-acquire (autoclaim-to-self
        # or a same-pod redelivery). A peer is refused.
        holder = await self._valkey.get(self._key)
        if holder == self._owner:
            await self._valkey.expire(self._key, LEASE_TTL_S)
            return True
        return False

    def start_heartbeat(self) -> None:
        """Begin renewing the lease in the background until released."""
        if self._heartbeat is None:
            self._heartbeat = asyncio.create_task(self._renew_loop())

    async def _renew_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(LEASE_RENEW_INTERVAL_S)
                # Only renew if we still hold it; if a peer took over after a
                # lapse, do not stomp their claim — stop renewing instead.
                holder = await self._valkey.get(self._key)
                if holder != self._owner:
                    logger.warning(
                        "Execution lease lost mid-run; stopping renewal",
                        execution_id=self._execution_id,
                        owner=self._owner,
                        holder=holder,
                    )
                    return
                await self._valkey.expire(self._key, LEASE_TTL_S)
        except asyncio.CancelledError:
            pass

    async def release(self) -> None:
        """Stop the heartbeat and drop the lease if we still own it."""
        if self._heartbeat is not None:
            self._heartbeat.cancel()
            try:
                await self._heartbeat
            except asyncio.CancelledError:
                pass
            self._heartbeat = None

        # Release only our own lease — never delete a peer's (they may have
        # taken over after a lapse).
        holder = await self._valkey.get(self._key)
        if holder == self._owner:
            await self._valkey.delete(self._key)
