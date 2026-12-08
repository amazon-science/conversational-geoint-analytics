"""Tests for OpenSearchClient auth-failure classification.

A 401/403 raises ``OpenSearchAuthError`` without retrying on
both the POST (``opensearch``) and GET (``get_params``) search paths, instead
of the GET path letting an unclassified ``httpx.HTTPStatusError`` escape.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from fangorn.roots.connectors.opensearch.clients.opensearch_client import (
    OpenSearchClient,
)
from fangorn.roots.connectors.opensearch.models.exceptions import OpenSearchAuthError


@pytest.fixture
def make_client():

    def _make(response_format: str, status_code: int) -> tuple[OpenSearchClient, list]:
        config = MagicMock()
        config.endpoint_url = "https://example.com/api"
        config.search_path = "/_search"
        config.request_timeout = 30
        config.max_retries = 3
        config.max_results = 1000
        config.response_format = response_format
        config.type_field = "productType"
        auth = MagicMock()
        auth.get_auth_headers = AsyncMock(return_value={})
        client = OpenSearchClient(config=config, auth_provider=auth)

        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(status_code, text="nope")

        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        return client, requests

    return _make


class TestSearchAuthErrors:
    @pytest.mark.parametrize("response_format", ["opensearch", "get_params"])
    @pytest.mark.parametrize("status_code", [401, 403])
    @pytest.mark.asyncio
    async def test_auth_status_raises_auth_error_once(
        self, make_client, response_format, status_code
    ):
        client, requests = make_client(response_format, status_code)

        with pytest.raises(OpenSearchAuthError) as exc:
            await client.search({"match_all": {}}, size=10)

        assert f"({status_code})" in str(exc.value)
        assert len(requests) == 1
        assert requests[0].method == (
            "GET" if response_format == "get_params" else "POST"
        )
        await client.close()
