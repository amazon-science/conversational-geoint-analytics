"""Analytics reads workspace data with the caller's workspace credentials.

The query and inspection services thread the workspace to every pool query, so
the read signs with that workspace's scoped credentials (see
``src/roots/tests/test_scoped_storage_reads.py`` for the storage layer).
"""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock

import pandas as pd
import pytest

from fangorn.heartwood.exceptions import ScopedStorageUnavailableError

os.environ.setdefault("ROOTS_ANALYTICS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_ANALYTICS_WARDEN_URL", "http://localhost:8010")

WS = "ws-0123456789ab"
LOCATION = f"s3://test-bucket/xylem/{WS}/roots-geospatial-geoprocessing/d-1.parquet"


class TestWorkspaceIdIsThreaded:
    async def test_query_service_passes_workspace_to_the_pool(self):
        from fangorn.roots.platform.analytics.models import DatasetInfo
        from fangorn.roots.platform.analytics.services.query import QueryService

        pool = MagicMock()
        pool.query = AsyncMock(return_value=pd.DataFrame())
        service = QueryService(pool)
        dataset = DatasetInfo(
            id="d-1", table_name="d", location=LOCATION, structure="structured"
        )
        await service.query([dataset], "SELECT * FROM data", workspace_id=WS)
        await service.describe(dataset, workspace_id=WS)
        assert [c.kwargs["workspace_id"] for c in pool.query.await_args_list] == [
            WS,
            WS,
        ]

    async def test_query_service_maps_unavailable_credentials(self):
        from fangorn.roots.platform.analytics.models import DatasetInfo
        from fangorn.roots.platform.analytics.services.query import QueryService

        pool = MagicMock()
        pool.query = AsyncMock(side_effect=ScopedStorageUnavailableError("detail"))
        dataset = DatasetInfo(
            id="d-1", table_name="d", location=LOCATION, structure="structured"
        )
        with pytest.raises(ScopedStorageUnavailableError):
            await QueryService(pool).query([dataset], "SELECT 1", workspace_id=WS)

    async def test_inspection_service_passes_workspace_to_every_query(self):
        from fangorn.roots.platform.analytics.services.inspection import (
            InspectionService,
        )

        pool = MagicMock()
        schema = pd.DataFrame({"column_name": ["a"], "column_type": ["VARCHAR"]})

        async def _query(sql, **kwargs):
            if sql.startswith("DESCRIBE"):
                return schema
            if "COUNT(*) AS cnt" in sql:
                return pd.DataFrame({"cnt": [1]})
            return pd.DataFrame({"a": ["x"]})

        pool.query = AsyncMock(side_effect=_query)
        service = InspectionService(
            pool, top_values_max_distinct=10, top_values_limit=5
        )
        await service.preview(LOCATION, 2, workspace_id=WS)
        assert pool.query.await_count == 3
        assert {c.kwargs["workspace_id"] for c in pool.query.await_args_list} == {WS}
