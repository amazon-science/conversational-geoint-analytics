"""Tests for ArcGISHTTPClient retry behaviour on paginated feature queries.

A public ArcGIS service that stalls on one page must not fail the whole tool
call: page fetches go through the client's retry loop, bounded by the
external-operation budget, and only transient failures are retried.
"""

import asyncio
from collections.abc import Callable

import httpx
import pytest

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.roots.core.arrow import classify_external_error
from fangorn.roots.geospatial.esri.clients import ArcGISHTTPClient
from fangorn.roots.geospatial.esri.models.exceptions import EsriMCPError, NetworkError

QUERY_URL = "https://services.example.com/arcgis/rest/services/X/FeatureServer/0/query"
PAGE = {
    "features": [{"attributes": {"id": 1}, "geometry": {"x": 0.0, "y": 0.0}}],
    "exceededTransferLimit": True,
}


def _client(
    handler: Callable[[httpx.Request], object],
    operation_timeout: float = 5.0,
) -> ArcGISHTTPClient:
    """Build a client whose transport is served by ``handler``.

    Args:
        handler: MockTransport handler (sync or async).
        operation_timeout: Total budget for one operation, retries included.

    Returns:
        An ArcGISHTTPClient with fast backoff and a mock transport.
    """
    client = ArcGISHTTPClient(
        rate_limit_delay=0.001, operation_timeout=operation_timeout
    )
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return client


class TestQueryFeaturesRetry:
    """query_features retries transient failures within the operation budget."""

    async def test_page_that_times_out_once_then_succeeds_returns_full_page(self):
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            if len(calls) == 1:
                raise httpx.ReadTimeout("", request=request)
            return httpx.Response(200, json=PAGE)

        client = _client(handler)

        features, exceeded = await client.query_features(QUERY_URL, {"where": "1=1"})

        assert features == PAGE["features"]
        assert exceeded is True
        assert len(calls) == 2

    @pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
    async def test_transient_status_is_retried(self, status: int):
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            if len(calls) == 1:
                return httpx.Response(status)
            return httpx.Response(200, json=PAGE)

        client = _client(handler)

        features, _ = await client.query_features(QUERY_URL, {"where": "1=1"})

        assert features == PAGE["features"]
        assert len(calls) == 2

    async def test_connect_error_is_retried(self):
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            if len(calls) == 1:
                raise httpx.ConnectError("connection refused", request=request)
            return httpx.Response(200, json=PAGE)

        client = _client(handler)

        features, _ = await client.query_features(QUERY_URL, {"where": "1=1"})

        assert features == PAGE["features"]
        assert len(calls) == 2

    async def test_persistent_timeout_fails_with_timeout_after_max_retries(self):
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            raise httpx.ReadTimeout("", request=request)

        client = _client(handler)

        with pytest.raises(httpx.TimeoutException) as exc_info:
            await client.query_features(QUERY_URL, {"where": "1=1"})

        assert classify_external_error(exc_info.value) == ErrorCode.TIMEOUT
        assert len(calls) == client.max_retries

    async def test_stalled_page_fails_with_timeout_within_operation_budget(self):
        budget = 0.3

        async def handler(request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(60)
            return httpx.Response(200, json=PAGE)

        client = _client(handler, operation_timeout=budget)
        loop = asyncio.get_running_loop()
        started = loop.time()

        with pytest.raises(httpx.TimeoutException) as exc_info:
            async with asyncio.timeout(budget * 5):
                await client.query_features(QUERY_URL, {"where": "1=1"})

        assert loop.time() - started < budget + 0.2
        assert classify_external_error(exc_info.value) == ErrorCode.TIMEOUT

    @pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
    async def test_client_error_status_is_not_retried(self, status: int):
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(status)

        client = _client(handler)

        with pytest.raises(httpx.HTTPStatusError):
            await client.query_features(QUERY_URL, {"where": "1=1"})

        assert len(calls) == 1

    async def test_arcgis_error_payload_is_not_retried(self):
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(
                200, json={"error": {"code": 400, "message": "Invalid where"}}
            )

        client = _client(handler)

        with pytest.raises(EsriMCPError, match="Invalid where"):
            await client.query_features(QUERY_URL, {"where": "bogus"})

        assert len(calls) == 1


class TestGetJsonRetry:
    """get_json shares the retry loop and keeps its NetworkError contract."""

    async def test_transient_failure_then_success_returns_json(self):
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            if len(calls) == 1:
                raise httpx.ReadTimeout("", request=request)
            return httpx.Response(200, json={"layers": []})

        client = _client(handler)

        assert await client.get_json(QUERY_URL) == {"layers": []}
        assert len(calls) == 2

    async def test_persistent_timeout_raises_network_error(self):
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("", request=request)

        client = _client(handler)

        with pytest.raises(NetworkError, match="Request timeout"):
            await client.get_json(QUERY_URL)

    async def test_not_found_is_not_retried(self):
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(404)

        client = _client(handler)

        with pytest.raises(NetworkError) as exc_info:
            await client.get_json(QUERY_URL)

        assert exc_info.value.status_code == 404
        assert len(calls) == 1
