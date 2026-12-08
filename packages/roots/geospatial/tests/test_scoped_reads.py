"""Geospatial servers read workspace data with the caller's workspace credentials.

Spatial analytics and geospatial tools thread the workspace to every read (see
``src/roots/tests/test_scoped_storage_reads.py`` for the storage layer).
"""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock, patch

import geopandas as gpd
import pandas as pd
import pytest

os.environ.setdefault("ROOTS_GEOSPATIAL_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_GEOSPATIAL_WARDEN_URL", "http://localhost:8010")
os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_WARDEN_URL", "http://localhost:8010")

WS = "ws-0123456789ab"
LOCATION = f"s3://test-bucket/xylem/{WS}/roots-geospatial-geoprocessing/d-1.parquet"


class TestWorkspaceIdIsThreaded:
    async def test_correlation_passes_workspace_to_every_query(self):
        from fangorn.roots.geospatial.spatial_analytics.services.correlation import (
            CorrelationService,
        )

        service = CorrelationService.__new__(CorrelationService)
        service.pool = MagicMock()
        service.pool.query = AsyncMock(
            return_value=pd.DataFrame({"column_name": ["x"]})
        )
        dataset = MagicMock(id="d-1", location=LOCATION, table_format=None)
        assert await service._dataset_column_names(dataset, WS) == {"x"}
        assert service.pool.query.await_args.kwargs["workspace_id"] == WS

    async def test_spatial_analytics_read_dataset_passes_workspace(self):
        from fangorn.roots.geospatial.spatial_analytics.tools._helpers import (
            read_dataset,
        )

        storage = MagicMock()
        storage.read_dataset = AsyncMock(return_value=gpd.GeoDataFrame({"a": [1]}))
        await read_dataset(storage, LOCATION, WS)
        storage.read_dataset.assert_awaited_once_with(LOCATION, workspace_id=WS)

    async def test_geospatial_tool_passes_workspace(self):
        from fangorn.roots.geospatial.geoprocessing.tools.centroid import centroid_tool

        tc = MagicMock()
        tc.workspace_id = WS
        tc.storage.read_dataset = AsyncMock(side_effect=RuntimeError("stop"))
        scope = MagicMock()
        scope.return_value.__aenter__ = AsyncMock(return_value=tc)
        scope.return_value.__aexit__ = AsyncMock(return_value=False)
        dataset = MagicMock(location=LOCATION)
        with (
            patch(
                "fangorn.roots.geospatial.geoprocessing.tools.centroid.tool_scope",
                scope,
            ),
            pytest.raises(RuntimeError, match="stop"),
        ):
            await centroid_tool(MagicMock(), dataset=dataset, output_title="c")
        tc.storage.read_dataset.assert_awaited_once_with(LOCATION, workspace_id=WS)
