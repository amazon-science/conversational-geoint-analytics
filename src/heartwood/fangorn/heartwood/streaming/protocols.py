"""Protocols for streaming infrastructure.

Defines the minimal interfaces that Valkey clients must implement.
``IEventStore`` supports the EventBuffer (sorted sets + pub/sub).
``IStreamClient`` supports Valkey Streams consumer group patterns
(XADD, XREADGROUP, XACK) used by entmoot's worker and its
script scheduler.
"""

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class IEventStore(Protocol):
    """Minimal sorted-set + pub/sub interface for event storage.

    Implementations should handle key prefixing internally —
    callers pass unprefixed logical keys.
    """

    async def zadd(self, key: str, mapping: dict[str, float]) -> int:
        """Add members to a sorted set with scores."""
        ...

    async def zrangebyscore(self, key: str, min: float | str, max: float | str) -> list:
        """Get members from a sorted set by score range."""
        ...

    async def zremrangebyrank(self, key: str, start: int, stop: int) -> int:
        """Remove members from a sorted set by rank range."""
        ...

    async def expire(self, key: str, seconds: int) -> bool:
        """Set a key's time to live in seconds."""
        ...

    async def exists(self, key: str) -> int:
        """Check if a key exists."""
        ...

    async def delete(self, key: str) -> int:
        """Delete a key."""
        ...

    async def publish(self, channel: str, message: str) -> int:
        """Publish a message to a pub/sub channel."""
        ...

    async def incr(self, key: str) -> int:
        """Atomically increment a counter and return the new value."""
        ...


@runtime_checkable
class IStreamClient(Protocol):
    """Valkey Streams consumer group interface.

    Supports the XADD/XREADGROUP/XACK pattern used by long-running
    workers that consume from a stream with at-least-once delivery.
    Implementations handle key prefixing internally.
    """

    async def xadd(self, stream: str, fields: dict[str, str]) -> str:
        """Append a message to a stream. Returns the message ID."""
        ...

    async def xreadgroup(
        self,
        group: str,
        consumer: str,
        stream: str,
        count: int = 1,
        block: int = 5000,
    ) -> list[Any]:
        """Read new messages from a stream as part of a consumer group."""
        ...

    async def xack(self, stream: str, group: str, *ids: str) -> int:
        """Acknowledge messages as processed."""
        ...

    async def xgroup_create(
        self, stream: str, group: str, start_id: str = "0", mkstream: bool = True
    ) -> bool:
        """Create a consumer group on a stream."""
        ...
