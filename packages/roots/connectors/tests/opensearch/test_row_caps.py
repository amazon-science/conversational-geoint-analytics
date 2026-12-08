"""Both OpenSearch search tools hand storage the cap they fetched under.

`max_results` goes straight to the query's `size`, so a search that matches more
records than that returns exactly `max_results` rows and reads as complete.
Storage appends the truncation notice, but only for a caller that names its
bound — so the wiring is what has to be pinned, not the notice helper. The bound
named has to be the one the fetch ran under, which is why the schema's ceiling
and the client's clamp are pinned to the same config field here too.
"""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

os.environ.setdefault("ROOTS_OPENSEARCH_ENDPOINT_URL", "https://search.test")
os.environ.setdefault("ROOTS_OPENSEARCH_INDEX", "records")
os.environ.setdefault("ROOTS_OPENSEARCH_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_OPENSEARCH_WARDEN_URL", "http://warden:8010")

from fangorn.roots.connectors.opensearch import server  # noqa: E402
from fangorn.roots.connectors.opensearch.clients.opensearch_client import (
    OpenSearchClient,  # noqa: E402
)
from fangorn.roots.connectors.opensearch.config import OpenSearchConfig  # noqa: E402

_HIT = {
    "_source": {
        "id": "rec-1",
        "productType": "X",
        "collect_start": "2024-06-01T10:00:00Z",
    }
}


def _storage() -> MagicMock:
    storage = MagicMock()
    storage.persist_and_respond = AsyncMock(return_value=[])
    storage.empty_result = MagicMock(return_value=[])
    return storage


def _worker_context() -> MagicMock:
    ctx = MagicMock()
    ctx.workspace_id = "ws-test"
    ctx.tool_call_id = "call-1"
    ctx.log_context = MagicMock(return_value={})
    return ctx


def _row_cap(storage: MagicMock) -> int | None:
    storage.persist_and_respond.assert_awaited_once()
    return storage.persist_and_respond.await_args.kwargs.get("row_cap")


class TestSearchToolsHandTheirCapToStorage:
    @pytest.mark.asyncio
    async def test_structured_search(self):
        storage = _storage()
        os_client = MagicMock()
        os_client.build_query = MagicMock(return_value={})
        os_client.search = AsyncMock(return_value={"hits": {"hits": [_HIT]}})

        with patch.object(
            server, "get_worker_context", MagicMock(return_value=_worker_context())
        ):
            server.app.state.os_client = os_client
            server.app.state.storage = storage
            await server.search_tool(
                MagicMock(),
                output_title="out",
                keyword="",
                type_filter="",
                date_from="",
                date_to="",
                bbox_min_lon=0.0,
                bbox_min_lat=0.0,
                bbox_max_lon=0.0,
                bbox_max_lat=0.0,
                max_results=25,
            )

        assert _row_cap(storage) == 25
        assert os_client.search.await_args.kwargs["size"] == 25


class TestTheAdvertisedBoundIsTheServerCeiling:
    """The number a caller may ask for is the number the fetch runs under.

    Both tools bound `max_results` by `ROOTS_OPENSEARCH_MAX_RESULTS` in the
    schema, so the requested cap is the effective one — which is what makes it
    the right thing to report. Advertising a wider range than the server honours
    would offer the agent rows it cannot have, and would hedge the wrong results.
    """

    @pytest.mark.parametrize("tool", ["Search", "LuceneQuery"])
    def test_the_schema_bound_is_the_configured_ceiling(self, tool):
        from mcp.server.fastmcp import FastMCP

        fn = server.search_tool if tool == "Search" else server.lucene_query_tool
        mcp = FastMCP("schema-probe")
        mcp.add_tool(fn, name="probe")

        schema = mcp._tool_manager.get_tool("probe").parameters
        bound = schema["properties"]["max_results"]

        assert bound["maximum"] == server.config.max_results
        assert bound["default"] == server.config.max_results
        assert bound["minimum"] == 1
        assert "TRUNCATED" in bound["description"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("size", [200, 500, 900])
    async def test_a_get_params_search_asks_for_the_advertised_bound(self, size):
        """The `get_params` client clamps to the configured ceiling, not a
        literal of its own, so the number the schema advertises is the number
        the fetch asks for and `row_cap` is the bound it ran under."""
        config = OpenSearchConfig(
            endpoint_url="https://search.test",
            s3_bucket="test-bucket",
            warden_url="http://warden:8010",
            kms_region="us-east-1",
            response_format="get_params",
            max_results=500,
        )
        client = OpenSearchClient(config=config, auth_provider=MagicMock())
        client._get_with_params = AsyncMock(return_value={})

        await client.search({"query_string": {"query": "x"}}, size=size)
        await client.close()

        params = client._get_with_params.await_args.args[1]
        assert params["page_size"] == str(min(size, config.max_results))

    @pytest.mark.asyncio
    async def test_lucene_query(self):
        storage = _storage()
        os_client = MagicMock()
        os_client.search_raw_lucene = AsyncMock(return_value={"hits": {"hits": [_HIT]}})

        with patch.object(
            server, "get_worker_context", MagicMock(return_value=_worker_context())
        ):
            server.app.state.os_client = os_client
            server.app.state.storage = storage
            await server.lucene_query_tool(
                MagicMock(),
                output_title="out",
                query="id:rec-1",
                max_results=7,
            )

        assert _row_cap(storage) == 7
