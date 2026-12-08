"""Unit tests for the ClientPool retry transport.

_RetryTransport retries transient upstream-unavailable responses (a replica
draining during consolidation/redeploy) but is METHOD-aware:
  - 503 (Envoy no-healthy-upstream, request never ran) → retry any method.
  - 502 (may have executed mid-flight) → retry idempotent methods only, so a
    non-idempotent POST /invoke is NOT retried (would risk double side effects).

The fake transport scripts a sequence of status codes; asyncio.sleep is patched
so backoff doesn't slow the suite.
"""

from unittest.mock import AsyncMock, patch

import httpx
import pytest

from fangorn.entmoot.infrastructure.clients.pool import _RetryTransport


class _ScriptedTransport(httpx.AsyncBaseTransport):
    """Returns the next scripted status code on each call; records call count."""

    def __init__(self, status_codes: list[int]) -> None:
        self._codes = list(status_codes)
        self.calls = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        code = self._codes.pop(0) if self._codes else 200
        return httpx.Response(code, request=request, content=b"{}")

    async def aclose(self) -> None:  # pragma: no cover - trivial
        pass


def _req(method: str = "GET") -> httpx.Request:
    return httpx.Request(method, "http://xylem/api/v1/gateway/tools/s/t/invoke")


@pytest.fixture(autouse=True)
def _no_sleep():
    """Patch asyncio.sleep so backoff is instant in tests."""
    with patch(
        "fangorn.entmoot.infrastructure.clients.pool.asyncio.sleep", new=AsyncMock()
    ) as m:
        yield m


class TestRetryTransport:
    async def test_non_5xx_passes_through_without_retry(self):
        inner = _ScriptedTransport([200])
        t = _RetryTransport(inner, max_attempts=3, base_delay=1.0)
        resp = await t.handle_async_request(_req("GET"))
        assert resp.status_code == 200
        assert inner.calls == 1  # no retry

    async def test_503_retried_then_succeeds(self):
        inner = _ScriptedTransport([503, 200])
        t = _RetryTransport(inner, max_attempts=3, base_delay=1.0)
        resp = await t.handle_async_request(_req("GET"))
        assert resp.status_code == 200
        assert inner.calls == 2  # one retry

    async def test_persistent_503_returns_last_after_max_attempts(self):
        inner = _ScriptedTransport([503, 503, 503, 503])
        t = _RetryTransport(inner, max_attempts=3, base_delay=1.0)
        resp = await t.handle_async_request(_req("GET"))
        assert resp.status_code == 503
        assert inner.calls == 4  # initial + 3 retries

    async def test_503_retried_for_post_too(self, _no_sleep):
        # 503 = request never reached a handler → safe to retry even a POST.
        inner = _ScriptedTransport([503, 200])
        t = _RetryTransport(inner, max_attempts=3, base_delay=1.0)
        resp = await t.handle_async_request(_req("POST"))
        assert resp.status_code == 200
        assert inner.calls == 2

    async def test_502_NOT_retried_for_post(self):
        # 502 may mean the POST already executed (mid-flight drain) — retrying
        # could double-write. Must NOT retry a non-idempotent method.
        inner = _ScriptedTransport([502, 200])
        t = _RetryTransport(inner, max_attempts=3, base_delay=1.0)
        resp = await t.handle_async_request(_req("POST"))
        assert resp.status_code == 502  # surfaced, not retried
        assert inner.calls == 1

    async def test_502_retried_for_idempotent_get(self):
        inner = _ScriptedTransport([502, 200])
        t = _RetryTransport(inner, max_attempts=3, base_delay=1.0)
        resp = await t.handle_async_request(_req("GET"))
        assert resp.status_code == 200
        assert inner.calls == 2

    async def test_backoff_is_linear_and_bounded(self, _no_sleep):
        inner = _ScriptedTransport([503, 503, 200])
        t = _RetryTransport(inner, max_attempts=3, base_delay=2.0)
        await t.handle_async_request(_req("GET"))
        # delays: attempt0 -> 2.0, attempt1 -> 4.0
        delays = [c.args[0] for c in _no_sleep.call_args_list]
        assert delays == [2.0, 4.0]
