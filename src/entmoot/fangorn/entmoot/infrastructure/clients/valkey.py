"""Async Valkey client for execution coordination state.

Thin wrapper around redis.asyncio for execution coordination,
job queuing (Streams), and agent memory (Hashes). Uses Valkey
(BSD-licensed) as the server backend.

All keys are automatically prefixed with the configured namespace
(default: "entmoot:") to avoid collisions with other users.
"""

import asyncio
import json
from typing import Any

import redis.asyncio as aioredis
from redis.backoff import ExponentialBackoff
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from redis.retry import Retry

from fangorn.heartwood.logging import logger

# Upper bound on the wait for the server's SUBSCRIBE confirmation. The pubsub
# socket has no timeout (see ``subscribe``), so without this a server that
# accepts the connection but never answers would hang the caller forever.
_SUBSCRIBE_CONFIRM_TIMEOUT_S = 10.0


class ValkeyClient:
    """Async client for Valkey coordination state.

    Args:
        url: Connection URL (e.g. redis://valkey:6379).
        prefix: Key namespace prefix (default: "entmoot:").
        pool_size: Maximum connection pool size.
    """

    def __init__(
        self,
        url: str = "redis://localhost:6379",
        prefix: str = "entmoot:",
        pool_size: int = 200,
        socket_timeout: float | None = 30.0,
    ) -> None:
        self._url = url
        self._prefix = prefix
        self._pool_size = pool_size
        self._socket_timeout = socket_timeout
        self._conn: aioredis.Redis | None = None

    async def initialize(self) -> None:
        """Create the connection pool and verify connectivity."""
        # Retry transient connection/timeout errors (e.g. a Valkey replica
        # rescheduling) instead of surfacing them to callers. Without this a
        # brief blip fails single ops — most damagingly the cancellation poll
        # (CancellationToken.wait), where a raised error would drop the whole
        # cancellation and finalize a stopped turn as completed.
        retry = Retry(ExponentialBackoff(base=0.1, cap=2.0), retries=3)
        self._conn = aioredis.from_url(
            self._url,
            max_connections=self._pool_size,
            decode_responses=True,
            socket_timeout=self._socket_timeout,
            retry=retry,
            retry_on_error=[RedisConnectionError, RedisTimeoutError],
        )
        await self._conn.ping()
        from urllib.parse import urlparse  # noqa: PLC0415

        parsed = urlparse(self._url)
        safe_url = f"{parsed.scheme}://{parsed.hostname}:{parsed.port}"
        tls = "TLS" if parsed.scheme == "rediss" else "plaintext"
        logger.info(f"Valkey connected: {safe_url} ({tls})")

    def _key(self, key: str) -> str:
        """Apply namespace prefix to a key."""
        return self._prefix + key

    async def put(self, key: str, value: str, ttl: int | None = None) -> None:
        """Store a string value, optionally with a TTL.

        Args:
            key: Key (will be prefixed automatically).
            value: String value to store.
            ttl: Optional TTL in seconds (set atomically via SET EX).
        """
        if ttl:
            await self._conn.set(self._key(key), value, ex=ttl)
        else:
            await self._conn.set(self._key(key), value)

    async def put_json(self, key: str, data: Any) -> None:
        """Store a JSON-serializable value.

        Args:
            key: Key (will be prefixed automatically).
            data: JSON-serializable object.
        """
        await self.put(key, json.dumps(data, default=str))

    async def set_if_absent(self, key: str, value: str, ttl: int | None = None) -> bool:
        """Atomically set a key only if it doesn't exist (SET NX [EX]).

        The idempotency primitive: returns True iff THIS call created the key.
        Used for execution ownership leases and one-time guards, so
        concurrent/duplicate callers race to a single winner.

        Args:
            key: Key (will be prefixed automatically).
            value: String value to store on win.
            ttl: Optional TTL in seconds (set atomically via SET NX EX).

        Returns:
            True if the key was created by this call; False if it already existed.
        """
        result = await self._conn.set(self._key(key), value, nx=True, ex=ttl)
        return bool(result)

    async def get(self, key: str) -> str | None:
        """Get a string value by key.

        Args:
            key: Key to look up (will be prefixed).

        Returns:
            String value, or None if the key doesn't exist.
        """
        return await self._conn.get(self._key(key))

    async def get_json(self, key: str) -> Any | None:
        """Get a JSON value by key.

        Args:
            key: Key to look up (will be prefixed).

        Returns:
            Parsed JSON object, or None if the key doesn't exist.
        """
        raw = await self.get(key)
        if raw is None:
            return None
        return json.loads(raw)

    async def get_prefix_json(self, prefix: str) -> list[tuple[str, Any]]:
        """Get all key-value pairs under a prefix, parsing as JSON.

        Uses SCAN for safe iteration over matching keys, then one
        non-transactional pipeline of single-key GETs per page. An MGET
        would fail with CROSSSLOT in cluster mode (ElastiCache Serverless,
        the local ValkeyCluster), where the scanned keys span hash slots.

        Args:
            prefix: Key prefix to scan (will be prefixed with namespace).

        Returns:
            List of (key, parsed_value) tuples with namespace prefix stripped.
        """
        pattern = self._key(prefix) + "*"
        results: list[tuple[str, Any]] = []
        cursor = 0
        while True:
            cursor, keys = await self._conn.scan(
                cursor=cursor, match=pattern, count=500
            )
            if keys:
                pipe = self._conn.pipeline(transaction=False)
                for k in keys:
                    pipe.get(k)
                values = await pipe.execute()
                for k, v in zip(keys, values):
                    if v is not None:
                        try:
                            clean_key = k[len(self._prefix) :]
                            results.append((clean_key, json.loads(v)))
                        except json.JSONDecodeError:
                            logger.warning(
                                f"Valkey: invalid JSON at key '{k}', skipping"
                            )
            if cursor == 0:
                break
        return results

    async def delete(self, key: str) -> None:
        """Delete a key.

        Args:
            key: Key to delete (will be prefixed).
        """
        await self._conn.delete(self._key(key))

    async def hset(self, key: str, mapping: dict[str, str]) -> None:
        """Set multiple hash fields.

        Args:
            key: Hash key (will be prefixed).
            mapping: Field-value pairs to set.
        """
        if mapping:
            await self._conn.hset(self._key(key), mapping=mapping)

    async def hgetall(self, key: str) -> dict[str, str]:
        """Get all fields and values of a hash.

        Args:
            key: Hash key (will be prefixed).

        Returns:
            Dict of field-value pairs (empty dict if key doesn't exist).
        """
        return await self._conn.hgetall(self._key(key))

    async def xadd(self, stream: str, fields: dict[str, str]) -> str:
        """Append an entry to a stream.

        Args:
            stream: Stream key (will be prefixed).
            fields: Field-value pairs for the entry.

        Returns:
            The auto-generated entry ID.
        """
        return await self._conn.xadd(self._key(stream), fields)

    async def xreadgroup(
        self,
        group: str,
        consumer: str,
        stream: str,
        count: int = 1,
        block: int = 5000,
    ) -> list:
        """Read from a stream as a consumer group member.

        Args:
            group: Consumer group name.
            consumer: Consumer name within the group.
            stream: Stream key (prefix applied automatically).
            count: Max messages to read.
            block: Block timeout in milliseconds (0 = forever).

        Returns:
            List of [stream_key, [(id, fields), ...]] entries, or empty list.
        """
        result = await self._conn.xreadgroup(
            groupname=group,
            consumername=consumer,
            streams={self._key(stream): ">"},
            count=count,
            block=block,
        )
        return result or []

    async def xack(self, stream: str, group: str, *ids: str) -> int:
        """Acknowledge messages in a consumer group.

        Args:
            stream: Stream key (will be prefixed).
            group: Consumer group name.
            ids: Message IDs to acknowledge.

        Returns:
            Number of messages acknowledged.
        """
        return await self._conn.xack(self._key(stream), group, *ids)

    async def ensure_consumer_group(self, stream: str, group: str) -> None:
        """Create a consumer group, ignoring if it already exists.

        Args:
            stream: Stream key (will be prefixed).
            group: Consumer group name.
        """
        try:
            await self._conn.xgroup_create(
                self._key(stream), group, id="$", mkstream=True
            )
        except aioredis.ResponseError as e:
            if "BUSYGROUP" not in str(e):
                raise

    async def xautoclaim(
        self,
        stream: str,
        group: str,
        consumer: str,
        min_idle: int,
        count: int = 10,
    ) -> tuple:
        """Claim idle messages from other consumers.

        Args:
            stream: Stream key (will be prefixed).
            group: Consumer group name.
            consumer: Consumer claiming the messages.
            min_idle: Minimum idle time in milliseconds.
            count: Max messages to claim.

        Returns:
            Tuple of (next_cursor, [(id, fields), ...]).
        """
        return await self._conn.xautoclaim(
            self._key(stream), group, consumer, min_idle_time=min_idle, count=count
        )

    async def xtrim(self, stream: str, maxlen: int) -> int:
        """Trim a stream to approximately maxlen entries.

        Args:
            stream: Stream key (will be prefixed).
            maxlen: Approximate maximum length.

        Returns:
            Number of entries removed.
        """
        return await self._conn.xtrim(
            self._key(stream), maxlen=maxlen, approximate=True
        )

    async def scan_hashes(self, prefix: str) -> list[tuple[str, dict[str, str]]]:
        """Scan for Hash keys matching a prefix and return their contents.

        Uses SCAN + a non-transactional pipeline of HGETALLs per page. A
        MULTI/EXEC over the scanned keys would fail with CROSSSLOT in
        cluster mode, where they span hash slots.

        Args:
            prefix: Key prefix to scan (will be prefixed with namespace).

        Returns:
            List of (key, hash_data) tuples with namespace prefix stripped.
        """
        pattern = self._key(prefix) + "*"
        results: list[tuple[str, dict[str, str]]] = []
        cursor = 0
        while True:
            cursor, keys = await self._conn.scan(
                cursor=cursor, match=pattern, count=500
            )
            if keys:
                pipe = self._conn.pipeline(transaction=False)
                for k in keys:
                    pipe.hgetall(k)
                values = await pipe.execute()
                for k, v in zip(keys, values):
                    if v:
                        clean_key = k[len(self._prefix) :]
                        results.append((clean_key, v))
            if cursor == 0:
                break
        return results

    async def zadd(
        self,
        key: str,
        mapping: dict[str, float],
        prefixed: bool = True,
        nx: bool = False,
    ) -> int:
        """Add members to a sorted set with scores.

        Args:
            key: Sorted set key.
            mapping: Member-score pairs.
            prefixed: Whether to apply namespace prefix (default True).
            nx: Only add members that don't already exist; never update a score.
                The return value then counts only the members this call created,
                which makes it an atomic claim — exactly one caller can win a
                given member (the scheduler's idempotency ledger relies on this).

        Returns:
            Number of new elements added.
        """
        k = self._key(key) if prefixed else key
        return await self._conn.zadd(k, mapping, nx=nx)

    async def zrangebyscore(
        self,
        key: str,
        min: float | str,
        max: float | str,
        prefixed: bool = True,
    ) -> list:
        """Get members from a sorted set by score range.

        Args:
            key: Sorted set key.
            min: Minimum score (inclusive), or "-inf".
            max: Maximum score (inclusive), or "+inf".
            prefixed: Whether to apply namespace prefix.

        Returns:
            List of members in score order.
        """
        k = self._key(key) if prefixed else key
        return await self._conn.zrangebyscore(k, min, max)

    async def zremrangebyrank(
        self, key: str, start: int, stop: int, prefixed: bool = True
    ) -> int:
        """Remove members from a sorted set by rank range.

        Args:
            key: Sorted set key.
            start: Start rank (0-based).
            stop: Stop rank (inclusive, negative = from end).
            prefixed: Whether to apply namespace prefix.

        Returns:
            Number of members removed.
        """
        k = self._key(key) if prefixed else key
        return await self._conn.zremrangebyrank(k, start, stop)

    async def zscore(
        self, key: str, member: str, prefixed: bool = True
    ) -> float | None:
        """Get the score of a member in a sorted set.

        Args:
            key: Sorted set key.
            member: Member to look up.
            prefixed: Whether to apply namespace prefix.

        Returns:
            Score as float, or None if member doesn't exist.
        """
        k = self._key(key) if prefixed else key
        return await self._conn.zscore(k, member)

    async def zremrangebyscore(
        self,
        key: str,
        min: float | str,
        max: float | str,
        prefixed: bool = True,
    ) -> int:
        """Remove members from a sorted set by score range.

        Args:
            key: Sorted set key.
            min: Minimum score (inclusive), or "-inf".
            max: Maximum score (inclusive), or "+inf".
            prefixed: Whether to apply namespace prefix.

        Returns:
            Number of members removed.
        """
        k = self._key(key) if prefixed else key
        return await self._conn.zremrangebyscore(k, min, max)

    async def zrem(self, key: str, *members: str, prefixed: bool = True) -> int:
        """Remove members from a sorted set.

        Returns:
            Number of members removed.
        """
        k = self._key(key) if prefixed else key
        return await self._conn.zrem(k, *members)

    async def publish(self, channel: str, message: str) -> int:
        """Publish a message to a channel.

        Args:
            channel: Channel name (NOT prefixed — pub/sub channels are global).
            message: Message string.

        Returns:
            Number of subscribers that received the message.
        """
        return await self._conn.publish(channel, message)

    async def subscribe(self, channel: str):
        """Create a pub/sub subscription with no socket timeout.

        Pubsub listeners wait indefinitely between messages (bounded by the
        caller's asyncio.wait_for, not the socket layer). A socket timeout
        here would kill SSE streams when Bedrock takes longer than the
        request/response timeout to produce events.

        Returns only once the server has confirmed the subscription.
        ``PubSub.subscribe`` merely sends SUBSCRIBE; until the confirmation
        arrives a message published on the channel can be dropped for this
        client. Callers replay a buffer right after subscribing, so waiting
        here is what makes "subscribe, then read the buffer" gap-free. The wait
        is bounded by ``_SUBSCRIBE_CONFIRM_TIMEOUT_S``; on any failure the
        pubsub is closed before the error propagates.

        Args:
            channel: Channel name (NOT prefixed).

        Returns:
            PubSub object with a confirmed subscription.

        Raises:
            TimeoutError: If the server does not confirm the subscription in time.
        """
        pubsub = self._conn.pubsub()
        pubsub.connection_pool = aioredis.ConnectionPool.from_url(
            self._url,
            max_connections=1,
            decode_responses=True,
            socket_timeout=None,
        )
        try:
            async with asyncio.timeout(_SUBSCRIBE_CONFIRM_TIMEOUT_S):
                await pubsub.subscribe(channel)
                while True:
                    msg = await pubsub.get_message(timeout=None)
                    if msg is not None and msg["type"] == "subscribe":
                        break
        except BaseException:
            await pubsub.aclose()
            raise
        return pubsub

    async def expire(self, key: str, seconds: int, prefixed: bool = True) -> None:
        """Set a TTL on a key.

        Args:
            key: Key.
            seconds: Time to live in seconds.
            prefixed: Whether to apply namespace prefix (default True).
        """
        k = self._key(key) if prefixed else key
        await self._conn.expire(k, seconds)

    async def exists(self, key: str, prefixed: bool = True) -> int:
        """Check if a key exists.

        Args:
            key: Key to check.
            prefixed: Whether to apply namespace prefix (default True).

        Returns:
            1 if key exists, 0 otherwise.
        """
        k = self._key(key) if prefixed else key
        return await self._conn.exists(k)

    async def delete_raw(self, key: str, prefixed: bool = True) -> int:
        """Delete a key, returning count of keys removed.

        Args:
            key: Key to delete.
            prefixed: Whether to apply namespace prefix (default True).

        Returns:
            Number of keys deleted.
        """
        k = self._key(key) if prefixed else key
        return await self._conn.delete(k)

    async def incr(self, key: str, prefixed: bool = True) -> int:
        """Atomically increment a counter and return the new value.

        Args:
            key: Counter key.
            prefixed: Whether to apply namespace prefix (default True).

        Returns:
            The value after increment.
        """
        k = self._key(key) if prefixed else key
        return await self._conn.incr(k)

    async def xpending_range(
        self,
        stream: str,
        group: str,
        min_id: str = "-",
        max_id: str = "+",
        count: int = 20,
        consumername: str | None = None,
    ) -> list:
        """Query pending entries for a consumer group.

        Args:
            stream: Stream key (will be prefixed).
            group: Consumer group name.
            min_id: Minimum message ID.
            max_id: Maximum message ID.
            count: Maximum entries to return.
            consumername: Filter to a specific consumer.

        Returns:
            List of pending entry dicts.
        """
        kwargs: dict = {
            "name": self._key(stream),
            "groupname": group,
            "min": min_id,
            "max": max_id,
            "count": count,
        }
        if consumername:
            kwargs["consumername"] = consumername
        return await self._conn.xpending_range(**kwargs)

    async def xinfo_consumers(self, stream: str, group: str) -> list:
        """List consumers in a consumer group.

        Args:
            stream: Stream key (will be prefixed).
            group: Consumer group name.

        Returns:
            List of consumer info dicts.
        """
        return await self._conn.xinfo_consumers(self._key(stream), group)

    async def xgroup_delconsumer(self, stream: str, group: str, consumer: str) -> int:
        """Remove a consumer from a consumer group.

        Args:
            stream: Stream key (will be prefixed).
            group: Consumer group name.
            consumer: Consumer name to remove.

        Returns:
            Number of pending messages owned by the deleted consumer.
        """
        return await self._conn.xgroup_delconsumer(self._key(stream), group, consumer)

    def pipeline(self) -> Any:
        """Return a non-transactional pipeline for batching commands.

        Commands are sent in one round trip but NOT wrapped in MULTI/EXEC:
        cluster mode (ElastiCache Serverless, the local ValkeyCluster)
        rejects a transaction whose keys span hash slots with CROSSSLOT.
        Where atomicity across keys is genuinely required, add a dedicated
        method whose keys share one slot through a ``{hash tag}``.

        Returns:
            A redis.asyncio Pipeline object. Queue commands then
            ``await pipe.execute()`` to send them in one round trip.
        """
        return self._conn.pipeline(transaction=False)

    def raw_key(self, key: str) -> str:
        """Apply namespace prefix without executing any command.

        Useful for building pipeline commands that need prefixed keys.
        """
        return self._key(key)

    async def xrange_single(self, stream: str, msg_id: str) -> dict[str, str] | None:
        """Fetch the fields of a single stream message by ID.

        Args:
            stream: Stream key (will be prefixed).
            msg_id: Message ID to fetch.

        Returns:
            Message fields dict, or None if not found.
        """
        results = await self._conn.xrange(
            self._key(stream), min=msg_id, max=msg_id, count=1
        )
        if results:
            _id, fields = results[0]
            return fields
        return None

    async def close(self) -> None:
        """Close the connection pool."""
        if self._conn is not None:
            await self._conn.aclose()
            self._conn = None
