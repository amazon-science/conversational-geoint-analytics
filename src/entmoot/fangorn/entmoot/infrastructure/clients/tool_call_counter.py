"""Valkey-backed counter for the per-user tool-call rate limit."""

from __future__ import annotations

from fangorn.entmoot.infrastructure.clients.valkey import ValkeyClient


class ValkeyToolCallCounter:
    """``IToolCallCounter`` over a Valkey ``INCR`` + ``EXPIRE`` transaction."""

    def __init__(self, valkey: ValkeyClient) -> None:
        self._valkey = valkey

    async def increment(self, key: str, *, ttl_seconds: int) -> int:
        """Add one to ``key`` and (re)arm its expiry in one MULTI/EXEC.

        Args:
            key: Counter key, namespaced by the client's prefix.
            ttl_seconds: Lifetime of the key.

        Returns:
            The count after this increment.
        """
        raw_key = self._valkey.raw_key(key)
        async with self._valkey.pipeline() as pipe:
            pipe.incr(raw_key)
            pipe.expire(raw_key, ttl_seconds)
            count, _ = await pipe.execute()
        return int(count)


__all__ = ["ValkeyToolCallCounter"]
