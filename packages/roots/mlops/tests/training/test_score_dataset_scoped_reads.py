"""ScoreDataset reads the dataset it scores with the caller's workspace credentials."""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

os.environ.setdefault("ROOTS_MLOPS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_MLOPS_WARDEN_URL", "http://localhost:8010")

WS = "ws-0123456789ab"
LOCATION = f"s3://test-bucket/xylem/{WS}/roots-geospatial-geoprocessing/d-1.parquet"


class TestScoreDatasetReadsAsTheWorkspace:
    async def test_scoring_query_carries_the_workspace(self):
        from mcp.shared.exceptions import McpError

        from fangorn.heartwood.enums import DataStructure
        from fangorn.heartwood.mcp import raise_tool_error
        from fangorn.heartwood.models import WorkspaceObject
        from fangorn.roots.mlops.training.tools.score_dataset import score_dataset

        tc = AsyncMock()
        tc.workspace_id = WS
        tc.raise_error = MagicMock(side_effect=raise_tool_error)
        tc.duckdb_pool.query_with_udf = AsyncMock(side_effect=RuntimeError("stop"))
        scope = MagicMock()
        scope.return_value.__aenter__ = AsyncMock(return_value=tc)
        scope.return_value.__aexit__ = AsyncMock(return_value=False)
        module = "fangorn.roots.mlops.training.tools.score_dataset"
        with (
            patch(f"{module}.tool_scope", scope),
            patch(
                f"{module}.read_client_ctx",
                return_value={"tool_call": {"tool_call_id": "tc-1"}},
            ),
            patch(f"{module}.resolve_model_uri", AsyncMock()),
            patch(
                f"{module}.resolve_feature_order",
                AsyncMock(return_value=(["x"], {})),
            ),
            patch(
                f"{module}.build_arrow_udf",
                return_value=(lambda x: x, ["DOUBLE"], "DOUBLE"),
            ),
            pytest.raises(McpError),
        ):
            await score_dataset(
                MagicMock(),
                dataset=WorkspaceObject(
                    id="d-1",
                    workspace_id=WS,
                    title="d",
                    structure=DataStructure.STRUCTURED,
                    mime_type="application/vnd.apache.parquet",
                    location=LOCATION,
                    table_name="d",
                ),
                model_uri=f"models:/{WS}__m/1",
                input_schema={"properties": {"x": {"type": "number"}}},
                framework="sklearn",
                output_column="prediction",
                where_clause=None,
                result_name=None,
            )

        call = tc.duckdb_pool.query_with_udf.await_args
        assert call.kwargs["workspace_id"] == WS
