"""Handler-level unit tests for dynamic_stac_query.

Exercises the handler's branches (bbox validation, empty result, persist path,
rollback on error) by mocking the auth context, StacClient, and storage.
"""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from mcp.shared.exceptions import McpError

_STAC_TEST_ENVS = {
    "ROOTS_STAC_S3_BUCKET": "test-bucket",
    "ROOTS_STAC_WARDEN_URL": "http://test-warden",
    "ROOTS_STAC_CATALOG_URL": "http://test-catalog",
}
for k, v in _STAC_TEST_ENVS.items():
    os.environ.setdefault(k, v)

from fangorn.roots.geospatial.stac.tools.dynamic import register_collection_tool  # noqa: E402


def _mock_request_context(workspace_id="test-ws"):
    ctx = MagicMock()
    ctx.workspace_id = workspace_id
    return ctx


def _mock_client_meta(tool_call_id="tc-001"):
    return {
        "tool_call": {
            "tool_call_id": tool_call_id,
            "execution_id": "exec-001",
            "workspace_id": "test-ws",
            "tool_name": "roots-stac.TestCollection",
        }
    }


def _register_and_get_handler(stac_client, storage, tool_name="DynTest"):
    """Register a dynamic tool and extract its handler function."""
    from fangorn.roots.geospatial.stac.app import app
    from fangorn.roots.geospatial.stac.services.tool_registration import (
        StacToolRegistrationManager,
    )

    mgr = StacToolRegistrationManager()
    mgr.create_tool_registration_list([
        MagicMock(
            id="test-coll",
            title="Test",
            description="A test",
            extent=None,
            item_assets={},
            summaries={},
            keywords=[],
        )
    ])
    tool_metadata = {
        "name": tool_name,
        "description": "Test tool",
        "collection_id": "test-coll",
    }
    register_collection_tool(app, tool_metadata, mgr, stac_client, storage)

    for tool in app._tool_manager._tools.values():
        if tool.name == tool_name:
            return tool.fn
    raise RuntimeError(f"Tool {tool_name} not found after registration")


class TestBboxValidation:
    """Tests for bbox input validation in the handler."""

    @pytest.mark.asyncio
    async def test_invalid_bbox_length_errors(self):
        stac_client = AsyncMock()
        storage = MagicMock()
        storage.supports_incremental = True
        handler = _register_and_get_handler(stac_client, storage, "BboxLen")

        with (
            patch(
                "fangorn.roots.geospatial.stac.tools.dynamic.require_request_context",
                return_value=_mock_request_context(),
            ),
            patch(
                "fangorn.roots.geospatial.stac.tools.dynamic.read_client_ctx",
                return_value=_mock_client_meta(),
            ),
            pytest.raises(McpError),
        ):
            await handler(
                MagicMock(),
                output_title="test",
                bbox=[1.0, 2.0, 3.0],  # Only 3 values
                datetime_range=None,
                max_items=10,
            )

    @pytest.mark.asyncio
    async def test_invalid_bbox_order_errors(self):
        stac_client = AsyncMock()
        storage = MagicMock()
        storage.supports_incremental = True
        handler = _register_and_get_handler(stac_client, storage, "BboxOrd")

        with (
            patch(
                "fangorn.roots.geospatial.stac.tools.dynamic.require_request_context",
                return_value=_mock_request_context(),
            ),
            patch(
                "fangorn.roots.geospatial.stac.tools.dynamic.read_client_ctx",
                return_value=_mock_client_meta(),
            ),
            pytest.raises(McpError),
        ):
            await handler(
                MagicMock(),
                output_title="test",
                bbox=[50.0, 45.0, 10.0, 46.0],  # minLon > maxLon
                datetime_range=None,
                max_items=10,
            )

    @pytest.mark.asyncio
    async def test_invalid_coordinates_errors(self):
        stac_client = AsyncMock()
        storage = MagicMock()
        storage.supports_incremental = True
        handler = _register_and_get_handler(stac_client, storage, "BboxCoord")

        with (
            patch(
                "fangorn.roots.geospatial.stac.tools.dynamic.require_request_context",
                return_value=_mock_request_context(),
            ),
            patch(
                "fangorn.roots.geospatial.stac.tools.dynamic.read_client_ctx",
                return_value=_mock_client_meta(),
            ),
            pytest.raises(McpError),
        ):
            await handler(
                MagicMock(),
                output_title="test",
                bbox=[-200.0, 45.0, 10.0, 46.0],  # lon out of range
                datetime_range=None,
                max_items=10,
            )


class TestEmptyResultBranch:
    """Tests for the empty result path."""

    @pytest.mark.asyncio
    async def test_empty_search_returns_empty_result(self):
        stac_client = AsyncMock()
        stac_client.search.return_value = {"features": [], "numberMatched": 0}

        storage = MagicMock()
        storage.supports_incremental = True
        storage.empty_result = MagicMock(
            return_value=[MagicMock(type="text", text="empty")]
        )
        storage.begin_incremental = AsyncMock()

        handler = _register_and_get_handler(stac_client, storage, "EmptyTest")

        with (
            patch(
                "fangorn.roots.geospatial.stac.tools.dynamic.require_request_context",
                return_value=_mock_request_context(),
            ),
            patch(
                "fangorn.roots.geospatial.stac.tools.dynamic.read_client_ctx",
                return_value=_mock_client_meta(),
            ),
        ):
            await handler(
                MagicMock(),
                output_title="Empty",
                bbox=[10.0, 45.0, 11.0, 46.0],
                datetime_range="2024-06-01/2024-06-07",
                max_items=10,
            )

        storage.empty_result.assert_called_once()
        storage.begin_incremental.assert_not_called()


class TestPersistPath:
    """Tests for the persist/write path."""

    @pytest.mark.asyncio
    async def test_iceberg_persist_calls_begin_and_finalize(self):
        stac_client = AsyncMock()
        stac_client.search.return_value = {
            "features": [
                {
                    "id": "item-1",
                    "collection": "test-coll",
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [
                            [[10, 45], [11, 45], [11, 46], [10, 46], [10, 45]]
                        ],
                    },
                    "properties": {"datetime": "2024-06-01T10:00:00Z"},
                    "assets": {"B04": {"href": "s3://bucket/B04.tif"}},
                }
            ],
            "numberMatched": 1,
        }

        storage = MagicMock()
        storage.supports_incremental = True
        storage.begin_incremental = AsyncMock()
        storage.finalize_incremental = AsyncMock(
            return_value=[MagicMock(type="text", text="persisted")]
        )

        handler = _register_and_get_handler(stac_client, storage, "IcebergTest")

        with (
            patch(
                "fangorn.roots.geospatial.stac.tools.dynamic.require_request_context",
                return_value=_mock_request_context(),
            ),
            patch(
                "fangorn.roots.geospatial.stac.tools.dynamic.read_client_ctx",
                return_value=_mock_client_meta(),
            ),
        ):
            await handler(
                MagicMock(),
                output_title="Persist Test",
                bbox=[10.0, 45.0, 11.0, 46.0],
                datetime_range="2024-06-01/2024-06-07",
                max_items=10,
            )

        storage.begin_incremental.assert_called_once()
        storage.finalize_incremental.assert_called_once()
        finalize_kwargs = storage.finalize_incremental.call_args[1]
        assert finalize_kwargs["crs"] == "EPSG:4326"
        assert finalize_kwargs["row_cap"] == 10
        assert finalize_kwargs["extent"] is not None, (
            "extent should be computed from item geometries"
        )
        assert len(finalize_kwargs["extent"]) == 4
        assert finalize_kwargs["query_time_window"] == [
            "2024-06-01T10:00:00Z",
            "2024-06-01T10:00:00Z",
        ]

    @pytest.mark.asyncio
    async def test_parquet_fallback_calls_persist_and_respond(self):
        stac_client = AsyncMock()
        stac_client.search.return_value = {
            "features": [
                {
                    "id": "item-1",
                    "collection": "parquet-coll",
                    "geometry": None,
                    "properties": {"datetime": "2024-06-01T10:00:00Z"},
                    "assets": {},
                }
            ],
            "numberMatched": 1,
        }

        storage = MagicMock()
        storage.supports_incremental = False
        storage.persist_and_respond = AsyncMock(
            return_value=[MagicMock(type="text", text="persisted-parquet")]
        )

        handler = _register_and_get_handler(stac_client, storage, "ParquetTest")

        with (
            patch(
                "fangorn.roots.geospatial.stac.tools.dynamic.require_request_context",
                return_value=_mock_request_context(),
            ),
            patch(
                "fangorn.roots.geospatial.stac.tools.dynamic.read_client_ctx",
                return_value=_mock_client_meta("tc-parquet"),
            ),
        ):
            await handler(
                MagicMock(),
                output_title="Parquet Test",
                bbox=None,
                datetime_range=None,
                max_items=10,
            )

        storage.persist_and_respond.assert_called_once()
        # Storage appends the truncation notice; the tool owes it the cap it
        # fetched under, on this path and the incremental one above.
        assert storage.persist_and_respond.call_args.kwargs["row_cap"] == 10


class TestRollbackOnError:
    """Tests for rollback when persist fails."""

    @pytest.mark.asyncio
    async def test_rollback_called_on_finalize_error(self):
        stac_client = AsyncMock()
        stac_client.search.return_value = {
            "features": [
                {
                    "id": "item-1",
                    "collection": "test-coll",
                    "geometry": None,
                    "properties": {"datetime": "2024-06-01T10:00:00Z"},
                    "assets": {},
                }
            ],
            "numberMatched": 1,
        }

        storage = MagicMock()
        storage.supports_incremental = True
        storage.begin_incremental = AsyncMock()
        storage.finalize_incremental = AsyncMock(
            side_effect=RuntimeError("S3 write failed")
        )
        storage.rollback_incremental = AsyncMock()

        handler = _register_and_get_handler(stac_client, storage, "RollbackTest")

        with (
            patch(
                "fangorn.roots.geospatial.stac.tools.dynamic.require_request_context",
                return_value=_mock_request_context(),
            ),
            patch(
                "fangorn.roots.geospatial.stac.tools.dynamic.read_client_ctx",
                return_value=_mock_client_meta(),
            ),
            pytest.raises(McpError),
        ):
            await handler(
                MagicMock(),
                output_title="Rollback Test",
                bbox=None,
                datetime_range=None,
                max_items=10,
            )

        storage.rollback_incremental.assert_called_once()


class TestSpatialDimensionPopulated:
    """Verify that extent alone triggers SpatialInfo in WorkspaceObject."""

    def test_build_object_includes_spatial_when_extent_provided(self):
        """_build_object must produce SpatialInfo when extent is non-None,
        even without geometry_column or query_extent."""
        from fangorn.heartwood.enums import DatasetStatus, TableFormat
        from fangorn.roots.core.storage.parquet import DatasetStorage

        obj = DatasetStorage._build_object(
            id="test-id",
            workspace_id="ws-test",
            title="Test",
            description="Test dataset",
            location="s3://bucket/test",
            size=5,
            status=DatasetStatus.COMPLETE,
            columns=None,
            geometry_column=None,
            crs="EPSG:4326",
            extent=[10.0, 45.0, 11.0, 46.0],
            source="roots-geospatial-stac",
            query_extent=None,
            query_time_window=["2024-06-01T00:00:00Z", "2024-06-07T00:00:00Z"],
            query_timestamp="2024-06-07T00:00:00Z",
            table_format=TableFormat.ICEBERG,
        )

        assert obj.dimensions is not None, "dimensions should not be None"
        assert obj.dimensions.spatial is not None, (
            "spatial should be populated when extent is provided"
        )
        assert obj.dimensions.spatial.crs == "EPSG:4326"
        assert obj.dimensions.spatial.extent == [10.0, 45.0, 11.0, 46.0]
        assert obj.dimensions.temporal is not None
        assert obj.dimensions.temporal.query_time_window == [
            "2024-06-01T00:00:00Z",
            "2024-06-07T00:00:00Z",
        ]

    def test_build_object_no_spatial_when_no_extent(self):
        """_build_object should NOT produce SpatialInfo when extent is None
        and geometry_column/query_extent are also None."""
        from fangorn.heartwood.enums import DatasetStatus, TableFormat
        from fangorn.roots.core.storage.parquet import DatasetStorage

        obj = DatasetStorage._build_object(
            id="test-id",
            workspace_id="ws-test",
            title="Test",
            description="Test dataset",
            location="s3://bucket/test",
            size=0,
            status=DatasetStatus.COMPLETE,
            columns=None,
            geometry_column=None,
            crs="EPSG:4326",
            extent=None,
            source="roots-geospatial-stac",
            query_extent=None,
            query_time_window=None,
            query_timestamp=None,
            table_format=TableFormat.ICEBERG,
        )

        assert obj.dimensions is None, (
            "dimensions should be None when no spatial or temporal data"
        )
