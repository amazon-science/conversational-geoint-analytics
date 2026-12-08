"""Tests for ExecutionLease — cross-consumer execution ownership.

The lease is the exclusion that stops an XAUTOCLAIM-redelivered job from
being re-run by a peer consumer while its original owner is still alive.
"""

import asyncio

import pytest

from fangorn.entmoot.application import execution_lease as lease_mod
from fangorn.entmoot.application.execution_lease import (
    LEASE_RENEW_INTERVAL_S,
    LEASE_TTL_S,
    ExecutionLease,
    validate_lease_timings,
)


class _InMemoryKV:
    """Shared IKeyValueStore double — one Valkey visible to all workers."""

    def __init__(self) -> None:
        self._strings: dict[str, str] = {}
        self.expire_calls: list[tuple[str, int]] = []

    async def set_if_absent(self, key: str, value: str, ttl: int | None = None) -> bool:
        if key in self._strings:
            return False
        self._strings[key] = value
        return True

    async def get(self, key: str) -> str | None:
        return self._strings.get(key)

    async def delete(self, key: str) -> None:
        self._strings.pop(key, None)

    async def expire(self, key: str, seconds: int, prefixed: bool = True) -> None:
        self.expire_calls.append((key, seconds))


class TestValidateLeaseTimings:
    def test_shipped_defaults_are_valid(self):
        """The committed constants must satisfy their own invariant."""
        validate_lease_timings()  # must not raise

    def test_renew_interval_provides_headroom(self):
        """Sanity-check the shipped ratio: renew must be well under TTL."""
        assert LEASE_RENEW_INTERVAL_S * 2 < LEASE_TTL_S

    def test_rejects_renew_interval_too_close_to_ttl(self, monkeypatch):
        """A renew interval without >=2x headroom must fail fast at startup.

        This is the invariant that, if violated, lets a LIVE owner's lease
        lapse before it renews — a peer preempts it and re-runs the job.
        """
        monkeypatch.setattr(lease_mod, "LEASE_TTL_S", 90)
        monkeypatch.setattr(lease_mod, "LEASE_RENEW_INTERVAL_S", 60)
        with pytest.raises(ValueError, match="LEASE_RENEW_INTERVAL_S"):
            validate_lease_timings()

    def test_rejects_nonpositive_timings(self, monkeypatch):
        monkeypatch.setattr(lease_mod, "LEASE_RENEW_INTERVAL_S", 0)
        with pytest.raises(ValueError, match="must be positive"):
            validate_lease_timings()


class TestAcquire:
    @pytest.mark.asyncio
    async def test_uncontended_acquire_wins(self):
        kv = _InMemoryKV()
        lease = ExecutionLease(kv, "exec-1", "worker-a")
        assert await lease.acquire() is True
        assert await kv.get("exec:lease:exec-1") == "worker-a"

    @pytest.mark.asyncio
    async def test_peer_cannot_acquire_live_lease(self):
        kv = _InMemoryKV()
        a = ExecutionLease(kv, "exec-1", "worker-a")
        b = ExecutionLease(kv, "exec-1", "worker-b")
        assert await a.acquire() is True
        assert await b.acquire() is False, (
            "A peer must not acquire a lease already held by a live owner."
        )

    @pytest.mark.asyncio
    async def test_same_owner_reacquire_renews(self):
        """Autoclaim-to-self / same-pod redelivery re-wins and refreshes TTL."""
        kv = _InMemoryKV()
        a = ExecutionLease(kv, "exec-1", "worker-a")
        assert await a.acquire() is True
        again = ExecutionLease(kv, "exec-1", "worker-a")
        assert await again.acquire() is True
        assert ("exec:lease:exec-1", LEASE_TTL_S) in kv.expire_calls

    @pytest.mark.asyncio
    async def test_peer_acquires_after_owner_releases(self):
        kv = _InMemoryKV()
        a = ExecutionLease(kv, "exec-1", "worker-a")
        assert await a.acquire() is True
        await a.release()
        b = ExecutionLease(kv, "exec-1", "worker-b")
        assert await b.acquire() is True, (
            "Once the owner releases, a peer must be able to take over."
        )


class TestRelease:
    @pytest.mark.asyncio
    async def test_release_drops_own_key(self):
        kv = _InMemoryKV()
        lease = ExecutionLease(kv, "exec-1", "worker-a")
        await lease.acquire()
        await lease.release()
        assert await kv.get("exec:lease:exec-1") is None

    @pytest.mark.asyncio
    async def test_release_does_not_delete_peer_lease(self):
        """After a lapse, if a peer took over, our release must not evict them."""
        kv = _InMemoryKV()
        a = ExecutionLease(kv, "exec-1", "worker-a")
        await a.acquire()
        # Simulate lapse + peer takeover: overwrite the holder.
        await kv.delete("exec:lease:exec-1")
        b = ExecutionLease(kv, "exec-1", "worker-b")
        await b.acquire()
        # A now releases (it finally noticed it's done) — must not evict B.
        await a.release()
        assert await kv.get("exec:lease:exec-1") == "worker-b"

    @pytest.mark.asyncio
    async def test_release_without_heartbeat_is_safe(self):
        kv = _InMemoryKV()
        lease = ExecutionLease(kv, "exec-1", "worker-a")
        await lease.acquire()
        # No start_heartbeat() called — release must still work.
        await lease.release()
        assert await kv.get("exec:lease:exec-1") is None


class TestHeartbeat:
    @pytest.mark.asyncio
    async def test_heartbeat_renews_then_stops_on_release(self, monkeypatch):
        """The heartbeat renews the TTL while running and stops cleanly."""
        import fangorn.entmoot.application.execution_lease as mod

        # Make the renew loop tick almost immediately.
        monkeypatch.setattr(mod, "LEASE_RENEW_INTERVAL_S", 0.01)
        kv = _InMemoryKV()
        lease = ExecutionLease(kv, "exec-1", "worker-a")
        await lease.acquire()
        lease.start_heartbeat()
        await asyncio.sleep(0.05)  # allow a few renew ticks
        await lease.release()

        renews = [c for c in kv.expire_calls if c[0] == "exec:lease:exec-1"]
        assert len(renews) >= 1, "Heartbeat should have renewed the lease TTL."
        # Key released; no further renewals possible.
        assert await kv.get("exec:lease:exec-1") is None

    @pytest.mark.asyncio
    async def test_heartbeat_stops_when_lease_lost_to_peer(self, monkeypatch):
        """If a peer takes the lease mid-run, the heartbeat must stop renewing
        rather than stomp the peer's claim."""
        import fangorn.entmoot.application.execution_lease as mod

        monkeypatch.setattr(mod, "LEASE_RENEW_INTERVAL_S", 0.01)
        kv = _InMemoryKV()
        lease = ExecutionLease(kv, "exec-1", "worker-a")
        await lease.acquire()
        lease.start_heartbeat()
        # Peer takes over (owner was presumed dead).
        await kv.delete("exec:lease:exec-1")
        kv._strings["exec:lease:exec-1"] = "worker-b"
        await asyncio.sleep(0.05)
        # A's release must not evict B.
        await lease.release()
        assert await kv.get("exec:lease:exec-1") == "worker-b"
