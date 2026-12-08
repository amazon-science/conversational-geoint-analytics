"""IEventStore adapter for entmoot's ValkeyClient.

Wraps ValkeyClient to implement heartwood's IEventStore protocol,
using unprefixed keys (the EventBuffer in heartwood handles the
fangorn: prefix itself).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fangorn.entmoot.infrastructure.clients.valkey import ValkeyClient


class ValkeyEventStore:
    """Adapts entmoot's ValkeyClient to heartwood's IEventStore protocol.

    All operations bypass entmoot's key prefix since heartwood's
    EventBuffer manages its own fangorn: prefix convention.
    """

    def __init__(self, client: ValkeyClient) -> None:
        self._client = client

    async def zadd(self, key: str, mapping: dict[str, float]) -> int:
        """Add members to a sorted set with scores."""
        return await self._client.zadd(key, mapping, prefixed=False)

    async def zrangebyscore(self, key: str, min: float | str, max: float | str) -> list:
        """Get members from a sorted set by score range."""
        return await self._client.zrangebyscore(key, min, max, prefixed=False)

    async def zremrangebyrank(self, key: str, start: int, stop: int) -> int:
        """Remove members from a sorted set by rank range."""
        return await self._client.zremrangebyrank(key, start, stop, prefixed=False)

    async def expire(self, key: str, seconds: int) -> bool:
        """Set a key's time to live in seconds."""
        await self._client.expire(key, seconds, prefixed=False)
        return True

    async def exists(self, key: str) -> int:
        """Check if a key exists."""
        return await self._client.exists(key, prefixed=False)

    async def delete(self, key: str) -> int:
        """Delete a key."""
        return await self._client.delete_raw(key, prefixed=False)

    async def publish(self, channel: str, message: str) -> int:
        """Publish a message to a pub/sub channel."""
        return await self._client.publish(channel, message)

    async def incr(self, key: str) -> int:
        """Atomically increment a counter and return the new value."""
        return await self._client.incr(key, prefixed=False)
