"""Tests for CancellationToken."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from fangorn.entmoot.application.cancellation import (
    CANCEL_KEY_PREFIX,
    CANCEL_TTL_SECONDS,
    CancellationToken,
)


@pytest.fixture
def valkey():
    mock = AsyncMock()
    mock.exists = AsyncMock(return_value=0)
    mock.put = AsyncMock()
    mock.expire = AsyncMock()
    mock.delete = AsyncMock()
    return mock


@pytest.fixture
def token(valkey):
    return CancellationToken(valkey, "exec-abc123")


class TestIsCancelled:
    @pytest.mark.asyncio
    async def test_returns_false_initially(self, token, valkey):
        valkey.exists.return_value = 0
        assert await token.is_cancelled() is False
        valkey.exists.assert_awaited_once_with(f"{CANCEL_KEY_PREFIX}exec-abc123")

    @pytest.mark.asyncio
    async def test_returns_true_when_key_exists(self, token, valkey):
        valkey.exists.return_value = 1
        assert await token.is_cancelled() is True

    @pytest.mark.asyncio
    async def test_caches_after_first_true(self, token, valkey):
        valkey.exists.return_value = 1
        assert await token.is_cancelled() is True

        valkey.exists.reset_mock()
        assert await token.is_cancelled() is True
        valkey.exists.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_does_not_cache_false(self, token, valkey):
        valkey.exists.return_value = 0
        assert await token.is_cancelled() is False
        assert await token.is_cancelled() is False
        assert valkey.exists.await_count == 2

    @pytest.mark.asyncio
    async def test_store_error_is_not_cancelled_and_does_not_raise(self, token, valkey):
        # A transient store error (Valkey blip; the client has no retry) must
        # read as not-yet-cancelled, NOT crash — else it would kill the poll
        # loop in wait() and silently drop the cancellation (finalizing a
        # stopped turn as completed). The error must also not be cached as a
        # terminal answer: a later successful check still observes the cancel.
        valkey.exists = AsyncMock(side_effect=ConnectionError("valkey down"))
        assert await token.is_cancelled() is False  # no raise

        valkey.exists = AsyncMock(return_value=1)
        assert await token.is_cancelled() is True


class TestWait:
    """wait() — bounded poll of the durable cancel key (#615)."""

    @pytest.mark.asyncio
    async def test_returns_immediately_when_already_cancelled(self, token, valkey):
        valkey.exists.return_value = 1
        await asyncio.wait_for(token.wait(poll_interval=10.0), timeout=1.0)

    @pytest.mark.asyncio
    async def test_polls_until_key_appears(self, token, valkey):
        """The waiter keeps re-checking the durable key — no pub/sub."""
        results = iter([0, 0, 1])
        valkey.exists = AsyncMock(side_effect=lambda _key: next(results))

        await asyncio.wait_for(token.wait(poll_interval=0.01), timeout=2.0)

        assert valkey.exists.await_count == 3

    @pytest.mark.asyncio
    async def test_waiter_is_cancellable(self, token, valkey):
        """The executor-wins path cancels the waiter; it must unwind cleanly."""
        valkey.exists.return_value = 0
        waiter = asyncio.create_task(token.wait(poll_interval=0.01))
        await asyncio.sleep(0.05)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter

    @pytest.mark.asyncio
    async def test_survives_transient_store_error_then_detects_cancel(
        self, token, valkey
    ):
        """The root-cause regression: a transient store error mid-poll must NOT
        kill the waiter. Before the fix, the raised error escaped wait(), the
        waiter task died, the executor won the race, and a genuinely-cancelled
        turn finalized as COMPLETED. The waiter must ride through the blip and
        still return once the durable cancel key appears."""
        results = iter([0, ConnectionError("valkey blip"), 0, 1])

        async def _flaky(_key):
            r = next(results)
            if isinstance(r, Exception):
                raise r
            return r

        valkey.exists = AsyncMock(side_effect=_flaky)
        await asyncio.wait_for(token.wait(poll_interval=0.01), timeout=2.0)
        assert valkey.exists.await_count == 4


class TestRequestCancel:
    @pytest.mark.asyncio
    async def test_sets_key_with_ttl(self, token, valkey):
        await token.request_cancel()
        valkey.put.assert_awaited_once_with(f"{CANCEL_KEY_PREFIX}exec-abc123", "1")
        valkey.expire.assert_awaited_once_with(
            f"{CANCEL_KEY_PREFIX}exec-abc123", CANCEL_TTL_SECONDS
        )


class TestCleanup:
    @pytest.mark.asyncio
    async def test_deletes_key(self, token, valkey):
        await token.cleanup()
        valkey.delete.assert_awaited_once_with(f"{CANCEL_KEY_PREFIX}exec-abc123")
