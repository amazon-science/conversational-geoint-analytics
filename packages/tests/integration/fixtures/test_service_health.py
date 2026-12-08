"""Unit tests for ``check_service_health`` in ``fixtures/services.py``.

Pure unit tests — no cluster, no network. They regression-guard the
transient-retry contract of the service health gate that every ``require_*``
fixture depends on.

Backstory: the gate originally retried ONLY on HTTP 503. A slow/cold MCP pod
(a Karpenter-rescheduled ``roots-geospatial-geoprocessing`` whose first ``/mcp`` response
exceeded the 5s budget) raised ``httpx.TimeoutException``, which escaped the
retry loop with ZERO retries and hard-failed the whole canary/capability
suite — a recurring "roots-geospatial-geoprocessing: timeout" flake. Timeouts and connect
errors are just as transient as a 503 during a reschedule, so all three are
now retried over the same window; a genuinely-down service reproduces the
failure across every attempt and still fails (no masking).
"""

from __future__ import annotations

import httpx
import pytest
from fixtures import services
from fixtures.services import ServiceConfig, check_service_health

pytestmark = pytest.mark.static


class _FakeClient:
    """AsyncClient stand-in: yields a scripted sequence of status codes or
    exceptions, one per ``get`` call, and counts attempts."""

    def __init__(self, sequence: list[int | Exception]) -> None:
        self._sequence = list(sequence)
        self.calls = 0

    async def get(self, url: str, timeout: float | None = None) -> httpx.Response:
        item = self._sequence[self.calls]
        self.calls += 1
        if isinstance(item, Exception):
            raise item
        return httpx.Response(item)


_MCP = ServiceConfig(
    name="RootsGeo", gateway_path="/roots/geospatial", health_endpoint="/mcp"
)


@pytest.fixture(autouse=True)
def _no_retry_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    """Zero the inter-attempt delay so these unit tests don't actually wait."""

    async def _instant(_seconds: float) -> None:
        return None

    monkeypatch.setattr(services.asyncio, "sleep", _instant)


class TestTransientRetry:
    """Transient failures (503, timeout, connect-refused) are retried and,
    if the service recovers within the window, the probe succeeds."""

    @pytest.mark.asyncio
    async def test_timeout_then_success_recovers(self) -> None:
        # The exact flake: cold pod times out, then answers. Must retry, not
        # hard-fail on the first timeout.
        client = _FakeClient([
            httpx.TimeoutException("t"),
            httpx.TimeoutException("t"),
            200,
        ])
        ok, msg = await check_service_health(client, _MCP, base_url="http://x")
        assert ok is True, msg
        assert client.calls == 3

    @pytest.mark.asyncio
    async def test_503_then_success_recovers(self) -> None:
        # 401 is a healthy answer for an auth-enforced /mcp endpoint.
        client = _FakeClient([503, 401])
        ok, msg = await check_service_health(client, _MCP, base_url="http://x")
        assert ok is True, msg
        assert client.calls == 2

    @pytest.mark.asyncio
    async def test_connect_error_then_success_recovers(self) -> None:
        client = _FakeClient([httpx.ConnectError("x"), 200])
        ok, msg = await check_service_health(client, _MCP, base_url="http://x")
        assert ok is True, msg
        assert client.calls == 2


class TestGenuineOutageStillFails:
    """A service that reproduces the same failure across every attempt still
    fails — the retry must not mask a real outage."""

    @pytest.mark.asyncio
    async def test_persistent_timeout_fails_after_all_attempts(self) -> None:
        client = _FakeClient(
            [httpx.TimeoutException("t")] * services._HEALTH_RETRY_ATTEMPTS
        )
        ok, msg = await check_service_health(client, _MCP, base_url="http://x")
        assert ok is False
        assert "timeout" in msg
        assert client.calls == services._HEALTH_RETRY_ATTEMPTS

    @pytest.mark.asyncio
    async def test_persistent_connect_refused_fails_after_all_attempts(self) -> None:
        client = _FakeClient(
            [httpx.ConnectError("x")] * services._HEALTH_RETRY_ATTEMPTS
        )
        ok, msg = await check_service_health(client, _MCP, base_url="http://x")
        assert ok is False
        assert "connection refused" in msg
        assert client.calls == services._HEALTH_RETRY_ATTEMPTS


class TestNoWastedRetries:
    """Definitive answers (success or a non-transient error) resolve on the
    first attempt — no pointless retry latency."""

    @pytest.mark.asyncio
    async def test_immediate_success_does_not_retry(self) -> None:
        client = _FakeClient([200])
        ok, msg = await check_service_health(client, _MCP, base_url="http://x")
        assert ok is True and client.calls == 1

    @pytest.mark.asyncio
    async def test_non_transient_status_fails_fast(self) -> None:
        # A 404 is a real "unhealthy", not a reschedule — fail on attempt 1.
        client = _FakeClient([404])
        ok, msg = await check_service_health(client, _MCP, base_url="http://x")
        assert ok is False
        assert "404" in msg
        assert client.calls == 1
