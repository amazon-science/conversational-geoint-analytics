"""Unit tests for the shared XylemConnection.

These cover the gateway-routed reads a roots server relies on: tool discovery
(the drift-proof replacement for a hardcoded analytic-tool list) and dataset
metadata/sample resolution (incl. the GeoJSON FeatureCollection shape).
"""

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from fangorn.roots.platform.artifacts.xylem import (
    ANALYTICS_SERVER_ID,
    DatasetContext,
    XylemConnection,
)

_HEADERS = {"Authorization": "Bearer test"}


def _resp(status_code: int, json_data: dict) -> MagicMock:
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status_code
    resp.json.return_value = json_data
    resp.raise_for_status = MagicMock()
    if status_code >= 400:
        resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            "err", request=MagicMock(), response=resp
        )
    return resp


def _connection(client: MagicMock) -> XylemConnection:
    return XylemConnection.wrap(client)


class TestDiscoverToolNames:
    @pytest.mark.asyncio
    async def test_returns_tool_names_for_server(self):
        client = MagicMock()
        client.get = AsyncMock(
            return_value=_resp(
                200,
                {
                    "items": [
                        {"tool": {"name": "RunSQLQuery"}},
                        {"tool": {"name": "SummarizeDataset"}},
                    ]
                },
            )
        )
        conn = _connection(client)

        names = await conn.discover_analytic_tool_names(_HEADERS)

        assert names == {"RunSQLQuery", "SummarizeDataset"}
        # Discovery is scoped to the analytics server via the gateway.
        _, kwargs = client.get.call_args
        assert kwargs["params"]["server_id"] == ANALYTICS_SERVER_ID

    @pytest.mark.asyncio
    async def test_empty_set_on_http_error(self):
        client = MagicMock()
        client.get = AsyncMock(side_effect=httpx.ConnectError("down"))
        conn = _connection(client)

        assert await conn.discover_analytic_tool_names(_HEADERS) == set()

    @pytest.mark.asyncio
    async def test_ignores_malformed_items(self):
        client = MagicMock()
        client.get = AsyncMock(
            return_value=_resp(
                200,
                {
                    "items": [
                        {"tool": {}},
                        {"nope": 1},
                        {"tool": {"name": "RunSQLQuery"}},
                    ]
                },
            )
        )
        conn = _connection(client)

        assert await conn.discover_analytic_tool_names(_HEADERS) == {"RunSQLQuery"}


class TestResolveDatasetContext:
    @pytest.mark.asyncio
    async def test_geojson_feature_collection_properties_extracted(self):
        client = MagicMock()
        client.get = AsyncMock(
            side_effect=[
                _resp(200, {"title": "AIS Data", "size": 100, "columns": ["speed"]}),
                _resp(
                    200,
                    {
                        "data": {
                            "type": "FeatureCollection",
                            "features": [
                                {
                                    "geometry": {
                                        "type": "Point",
                                        "coordinates": [1, 2],
                                    },
                                    "properties": {"speed": 12},
                                },
                                {
                                    "geometry": {
                                        "type": "Point",
                                        "coordinates": [3, 4],
                                    },
                                    "properties": {"speed": 8},
                                },
                            ],
                        }
                    },
                ),
            ]
        )
        conn = _connection(client)

        contexts = await conn.resolve_dataset_context(["ds-1"], _HEADERS)

        assert len(contexts) == 1
        ctx = contexts[0]
        assert ctx.title == "AIS Data"
        assert ctx.row_count == 100
        assert ctx.sample_rows == [{"speed": 12}, {"speed": 8}]
        section = ctx.to_prompt_section()
        assert "AIS Data" in section
        assert "Sample data (2 rows)" in section
        # Properties extracted — not raw GeoJSON geometry.
        assert "coordinates" not in section

    @pytest.mark.asyncio
    async def test_tabular_rows_list(self):
        client = MagicMock()
        client.get = AsyncMock(
            side_effect=[
                _resp(200, {"title": "Tabular"}),
                _resp(200, {"rows": [{"col": "a"}, {"col": "b"}]}),
            ]
        )
        conn = _connection(client)

        contexts = await conn.resolve_dataset_context(["ds-2"], _HEADERS)

        assert contexts[0].sample_rows == [{"col": "a"}, {"col": "b"}]

    @pytest.mark.asyncio
    async def test_unresolvable_dataset_skipped(self):
        client = MagicMock()
        client.get = AsyncMock(return_value=_resp(404, {}))
        conn = _connection(client)

        assert await conn.resolve_dataset_context(["ds-missing"], _HEADERS) == []

    @pytest.mark.asyncio
    async def test_data_endpoint_error_yields_no_sample(self):
        client = MagicMock()
        client.get = AsyncMock(
            side_effect=[
                _resp(200, {"title": "Meta only"}),
                _resp(500, {}),
            ]
        )
        conn = _connection(client)

        contexts = await conn.resolve_dataset_context(["ds-3"], _HEADERS)

        assert contexts[0].title == "Meta only"
        assert contexts[0].sample_rows == []
        assert "Sample data" not in contexts[0].to_prompt_section()


class TestConnectionLifecycle:
    @pytest.mark.asyncio
    async def test_wrap_does_not_own_client(self):
        client = MagicMock()
        client.aclose = AsyncMock()
        conn = XylemConnection.wrap(client)

        await conn.aclose()

        client.aclose.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_from_config_owns_and_closes_client(self):
        config = MagicMock()
        config.xylem_url = "http://xylem:8000"
        conn = XylemConnection.from_config(config)

        assert isinstance(conn.client, httpx.AsyncClient)
        await conn.aclose()
        assert conn.client.is_closed

    def test_dataset_context_prompt_section_minimal(self):
        ctx = DatasetContext(dataset_id="d", title="T")
        section = ctx.to_prompt_section()
        assert section.strip() == "## T"
