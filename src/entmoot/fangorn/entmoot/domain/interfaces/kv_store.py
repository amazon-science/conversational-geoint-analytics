"""Key-value / coordination store protocol.

The application layer (cancellation tokens, execution lifecycle, agent
coordination tools) needs a small, durable key-value + hash + stream surface
for cross-process state. It must not depend on the concrete ``ValkeyClient`` —
that binds the application to Redis/Valkey and makes the backing store
unswappable.

``IKeyValueStore`` is the port: a structural Protocol covering exactly the
operations those consumers use. ``ValkeyClient`` already satisfies it, so it is
the production adapter; a test double or a different backing store can be
substituted without touching the application layer. This mirrors the existing
``fangorn.heartwood.streaming.protocols.IEventStore`` seam used by ``EventBuffer``.
"""

from typing import Protocol, runtime_checkable


@runtime_checkable
class IKeyValueStore(Protocol):
    """Durable key-value, hash, and stream operations for coordination state.

    Scoped to what the application layer actually uses — not the full Redis
    command set. Implementations may key-prefix internally (the ``prefixed``
    flags mirror ValkeyClient's namespacing).
    """

    async def put(self, key: str, value: str, ttl: int | None = None) -> None:
        """Set a string value, optionally with a TTL in seconds."""
        ...

    async def set_if_absent(self, key: str, value: str, ttl: int | None = None) -> bool:
        """Atomically set a key only if absent (SET NX [EX]).

        Returns True iff THIS call created the key. The single-winner
        primitive underlying execution ownership leases and one-time guards.
        """
        ...

    async def get(self, key: str) -> str | None:
        """Get a string value, or None if absent."""
        ...

    async def delete(self, key: str) -> None:
        """Delete a key."""
        ...

    async def exists(self, key: str, prefixed: bool = True) -> int:
        """Return 1 if the key exists, else 0."""
        ...

    async def expire(self, key: str, seconds: int, prefixed: bool = True) -> None:
        """Set a TTL (seconds) on an existing key."""
        ...

    async def hset(self, key: str, mapping: dict[str, str]) -> None:
        """Set multiple fields on a hash."""
        ...

    async def hgetall(self, key: str) -> dict[str, str]:
        """Get all fields of a hash (empty dict if absent)."""
        ...

    async def xadd(self, stream: str, fields: dict[str, str]) -> str:
        """Append an entry to a stream; returns the entry id."""
        ...


__all__ = ["IKeyValueStore"]
