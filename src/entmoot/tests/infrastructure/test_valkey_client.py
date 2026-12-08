"""Tests for the async Valkey client."""

import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from fangorn.entmoot.infrastructure.clients.valkey import ValkeyClient


@pytest.fixture
def mock_conn():
    """Provide a mock redis.asyncio connection instance."""
    r = AsyncMock()
    r.ping = AsyncMock()
    r.set = AsyncMock()
    r.get = AsyncMock(return_value=None)
    r.delete = AsyncMock()
    r.scan = AsyncMock(return_value=(0, []))
    r.hset = AsyncMock()
    r.hgetall = AsyncMock(return_value={})
    r.xadd = AsyncMock(return_value="1234567890-0")
    r.xreadgroup = AsyncMock(return_value=None)
    r.xack = AsyncMock(return_value=1)
    r.xgroup_create = AsyncMock()
    r.xautoclaim = AsyncMock(return_value=("0-0", []))
    r.xtrim = AsyncMock(return_value=0)
    r.expire = AsyncMock()
    r.aclose = AsyncMock()
    return r


@pytest.fixture
def client(mock_conn):
    """Provide a ValkeyClient with mocked connection."""
    c = ValkeyClient(url="redis://test:6379", prefix="test:", pool_size=5)
    c._conn = mock_conn
    return c


class TestValkeyLifecycle:
    @pytest.mark.asyncio
    async def test_initialize_creates_connection(self):
        with patch(
            "fangorn.entmoot.infrastructure.clients.valkey.aioredis"
        ) as mock_aioredis:
            mock_connection = AsyncMock()
            mock_connection.ping = AsyncMock()
            mock_aioredis.from_url.return_value = mock_connection

            client = ValkeyClient(url="redis://host:6379", prefix="ns:", pool_size=8)
            await client.initialize()

            mock_aioredis.from_url.assert_called_once()
            args, kwargs = mock_aioredis.from_url.call_args
            assert args == ("redis://host:6379",)
            assert kwargs["max_connections"] == 8
            assert kwargs["decode_responses"] is True
            assert kwargs["socket_timeout"] == 30.0
            # Transient connection/timeout errors must be retried, not surfaced
            # to callers (most critically the cancellation poll — see
            # CancellationToken.wait).
            assert kwargs["retry"] is not None
            assert RedisConnectionError in kwargs["retry_on_error"]
            assert RedisTimeoutError in kwargs["retry_on_error"]
            mock_connection.ping.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_close_shuts_down_pool(self, client, mock_conn):
        await client.close()
        mock_conn.aclose.assert_awaited_once()
        assert client._conn is None

    @pytest.mark.asyncio
    async def test_close_is_idempotent(self):
        c = ValkeyClient()
        await c.close()  # Should not raise


class TestValkeyPut:
    @pytest.mark.asyncio
    async def test_put_stores_with_prefix(self, client, mock_conn):
        await client.put("mykey", "myvalue")
        mock_conn.set.assert_awaited_once_with("test:mykey", "myvalue")

    @pytest.mark.asyncio
    async def test_put_json_serializes(self, client, mock_conn):
        await client.put_json("data", {"status": "running", "count": 42})
        call_args = mock_conn.set.call_args
        stored = json.loads(call_args.args[1])
        assert stored == {"status": "running", "count": 42}


class TestValkeyGet:
    @pytest.mark.asyncio
    async def test_get_returns_value(self, client, mock_conn):
        mock_conn.get.return_value = "hello"
        result = await client.get("k1")
        assert result == "hello"
        mock_conn.get.assert_awaited_once_with("test:k1")

    @pytest.mark.asyncio
    async def test_get_returns_none_for_missing(self, client, mock_conn):
        mock_conn.get.return_value = None
        result = await client.get("missing")
        assert result is None

    @pytest.mark.asyncio
    async def test_get_json_parses(self, client, mock_conn):
        data = {"execution_id": "e1", "status": "completed"}
        mock_conn.get.return_value = json.dumps(data)
        result = await client.get_json("e1")
        assert result == data

    @pytest.mark.asyncio
    async def test_get_json_returns_none_for_missing(self, client, mock_conn):
        mock_conn.get.return_value = None
        result = await client.get_json("nope")
        assert result is None


class TestValkeyDelete:
    @pytest.mark.asyncio
    async def test_delete_sends_correct_key(self, client, mock_conn):
        await client.delete("old-key")
        mock_conn.delete.assert_awaited_once_with("test:old-key")


class TestValkeyHash:
    @pytest.mark.asyncio
    async def test_hset_stores_mapping(self, client, mock_conn):
        await client.hset("exec:e1", {"status": "running", "started_at": "2026-01-01"})
        mock_conn.hset.assert_awaited_once_with(
            "test:exec:e1",
            mapping={"status": "running", "started_at": "2026-01-01"},
        )

    @pytest.mark.asyncio
    async def test_hset_skips_empty_mapping(self, client, mock_conn):
        await client.hset("exec:e1", {})
        mock_conn.hset.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_hgetall_returns_mapping(self, client, mock_conn):
        mock_conn.hgetall.return_value = {"status": "completed", "duration_ms": "500"}
        result = await client.hgetall("exec:e1")
        assert result == {"status": "completed", "duration_ms": "500"}
        mock_conn.hgetall.assert_awaited_once_with("test:exec:e1")


class TestValkeyStream:
    @pytest.mark.asyncio
    async def test_xadd_appends_to_stream(self, client, mock_conn):
        result = await client.xadd("jobs", {"execution_id": "e1", "message": "hello"})
        assert result == "1234567890-0"
        mock_conn.xadd.assert_awaited_once_with(
            "test:jobs",
            {"execution_id": "e1", "message": "hello"},
        )

    @pytest.mark.asyncio
    async def test_xreadgroup_reads_from_group(self, client, mock_conn):
        mock_conn.xreadgroup.return_value = [
            ["test:jobs", [("1-0", {"execution_id": "e1"})]]
        ]
        result = await client.xreadgroup("workers", "w-0", "jobs", count=1, block=1000)
        assert len(result) == 1
        mock_conn.xreadgroup.assert_awaited_once_with(
            groupname="workers",
            consumername="w-0",
            streams={"test:jobs": ">"},
            count=1,
            block=1000,
        )

    @pytest.mark.asyncio
    async def test_xreadgroup_returns_empty_on_none(self, client, mock_conn):
        mock_conn.xreadgroup.return_value = None
        result = await client.xreadgroup("workers", "w-0", "jobs")
        assert result == []

    @pytest.mark.asyncio
    async def test_xack_acknowledges_messages(self, client, mock_conn):
        await client.xack("jobs", "workers", "1-0", "2-0")
        mock_conn.xack.assert_awaited_once_with("test:jobs", "workers", "1-0", "2-0")

    @pytest.mark.asyncio
    async def test_ensure_consumer_group_creates(self, client, mock_conn):
        await client.ensure_consumer_group("jobs", "workers")
        mock_conn.xgroup_create.assert_awaited_once_with(
            "test:jobs", "workers", id="$", mkstream=True
        )

    @pytest.mark.asyncio
    async def test_ensure_consumer_group_ignores_busygroup(self, client, mock_conn):
        import redis.asyncio as aioredis

        mock_conn.xgroup_create.side_effect = aioredis.ResponseError(
            "BUSYGROUP Consumer Group name already exists"
        )
        # Should not raise
        await client.ensure_consumer_group("jobs", "workers")


class TestValkeyTTL:
    @pytest.mark.asyncio
    async def test_expire_sets_ttl(self, client, mock_conn):
        await client.expire("exec:e1", 86400)
        mock_conn.expire.assert_awaited_once_with("test:exec:e1", 86400)


class TestValkeyKeyPrefix:
    def test_key_applies_prefix(self):
        c = ValkeyClient(prefix="entmoot:")
        assert c._key("exec/e1") == "entmoot:exec/e1"

    def test_empty_prefix(self):
        c = ValkeyClient(prefix="")
        assert c._key("mykey") == "mykey"


class TestValkeySubscribe:
    @pytest.mark.asyncio
    async def test_returns_only_after_subscription_confirmed(self, client, mock_conn):
        """SUBSCRIBE is fire-and-forget; callers replay a buffer right after.

        Returning before the server's confirmation leaves a window in which a
        published event reaches neither the replay nor this subscriber.
        """
        order: list[str] = []
        pubsub = AsyncMock()
        pubsub.subscribe = AsyncMock(side_effect=lambda *_: order.append("sub"))

        async def _get_message(**_kw):
            order.append("read")
            return None if order.count("read") == 1 else {"type": "subscribe"}

        pubsub.get_message = AsyncMock(side_effect=_get_message)
        mock_conn.pubsub = lambda: pubsub

        with patch("fangorn.entmoot.infrastructure.clients.valkey.aioredis"):
            result = await client.subscribe("chan")

        assert result is pubsub
        pubsub.subscribe.assert_awaited_once_with("chan")
        assert order == ["sub", "read", "read"]

    @pytest.mark.asyncio
    async def test_unconfirmed_subscription_times_out_and_closes(
        self, client, mock_conn, monkeypatch
    ):
        """A server that accepts SUBSCRIBE but never confirms must not hang."""
        from fangorn.entmoot.infrastructure.clients import valkey as valkey_module

        monkeypatch.setattr(valkey_module, "_SUBSCRIBE_CONFIRM_TIMEOUT_S", 0.05)
        pubsub = AsyncMock()

        async def _never_confirmed(**_kw):
            await asyncio.sleep(60)

        pubsub.get_message = AsyncMock(side_effect=_never_confirmed)
        mock_conn.pubsub = lambda: pubsub

        with patch("fangorn.entmoot.infrastructure.clients.valkey.aioredis"):
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(client.subscribe("chan"), timeout=5.0)

        pubsub.aclose.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_failed_confirmation_wait_closes_the_pubsub(self, client, mock_conn):
        pubsub = AsyncMock()
        pubsub.get_message = AsyncMock(side_effect=RedisConnectionError("gone"))
        mock_conn.pubsub = lambda: pubsub

        with patch("fangorn.entmoot.infrastructure.clients.valkey.aioredis"):
            with pytest.raises(RedisConnectionError):
                await client.subscribe("chan")

        pubsub.aclose.assert_awaited_once()
