"""Tests for DatasetStorage.persist_and_respond() helper."""

import io
import json
from unittest.mock import AsyncMock, MagicMock, patch

import geopandas as gpd
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from shapely.geometry import Point

from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.models import WorkspaceObject
from fangorn.roots.core.storage import DatasetStorage


def _pending_object(workspace_id: str, title: str) -> WorkspaceObject:
    """A caller-built object before storage fills its location."""
    return WorkspaceObject(
        id="tc-1",
        workspace_id=workspace_id,
        title=title,
        structure=DataStructure.STRUCTURED,
        mime_type="application/vnd.apache.parquet",
        location="",
    )


@pytest.fixture
def storage():
    """Create a DatasetStorage with mocked S3."""
    s = DatasetStorage(
        bucket="test-bucket",
        prefix="xylem",
        source_name="roots-test",
    )
    # Mock the S3 client for write_parquet
    mock_s3 = AsyncMock()
    client_cm = MagicMock()
    client_cm.__aenter__ = AsyncMock(return_value=mock_s3)
    client_cm.__aexit__ = AsyncMock(return_value=False)
    with patch("fangorn.roots.core.storage.parquet.aws_client", return_value=client_cm):
        yield s


@pytest.fixture
def storage_and_s3():
    """A DatasetStorage plus the mocked S3 client it writes through."""
    s = DatasetStorage(bucket="test-bucket", prefix="xylem", source_name="roots-test")
    mock_s3 = AsyncMock()
    client_cm = MagicMock()
    client_cm.__aenter__ = AsyncMock(return_value=mock_s3)
    client_cm.__aexit__ = AsyncMock(return_value=False)
    with patch("fangorn.roots.core.storage.parquet.aws_client", return_value=client_cm):
        yield s, mock_s3


@pytest.fixture
def mock_ctx():
    """Create a mock MCP Context."""
    ctx = MagicMock()
    ctx.report_progress = AsyncMock()
    return ctx


@pytest.fixture
def sample_gdf():
    """Create a sample GeoDataFrame with 3 points."""
    return gpd.GeoDataFrame(
        [
            {"name": "A", "value": 1},
            {"name": "B", "value": 2},
            {"name": "C", "value": 3},
        ],
        geometry=[Point(0, 0), Point(1, 1), Point(2, 2)],
        crs="EPSG:4326",
    )


@pytest.fixture
def empty_gdf():
    """Create an empty GeoDataFrame."""
    return gpd.GeoDataFrame()


class TestPersistAndRespond:
    @pytest.mark.asyncio
    async def test_transformation_lands_on_the_response_provenance(
        self, storage, mock_ctx, sample_gdf
    ):
        result = await storage.persist_and_respond(
            ctx=mock_ctx,
            gdf=sample_gdf,
            workspace_id="ws-123",
            tool_call_id="tc-456",
            title="Test Dataset",
            description="Test operation",
            summary="Created 3 features",
            transformation="textract_analysis",
        )

        payload = json.loads(result[1].text)
        assert payload["provenance"]["transformation"] == "textract_analysis"

    @pytest.mark.asyncio
    async def test_no_transformation_leaves_provenance_unlabelled(
        self, storage, mock_ctx, sample_gdf
    ):
        result = await storage.persist_and_respond(
            ctx=mock_ctx,
            gdf=sample_gdf,
            workspace_id="ws-123",
            tool_call_id="tc-456",
            title="Test Dataset",
            description="Test operation",
            summary="Created 3 features",
        )

        payload = json.loads(result[1].text)
        assert payload["provenance"].get("transformation") is None

    @pytest.mark.asyncio
    async def test_persist_writes_parquet_and_returns_response(
        self, storage, mock_ctx, sample_gdf
    ):
        result = await storage.persist_and_respond(
            ctx=mock_ctx,
            gdf=sample_gdf,
            workspace_id="ws-123",
            tool_call_id="tc-456",
            title="Test Dataset",
            description="Test operation",
            summary="Created 3 features",
        )

        # Should return list of TextContent
        assert isinstance(result, list)
        assert len(result) == 2

        # First item: assistant summary
        assert result[0].text == "Created 3 features"
        assert result[0].annotations.audience == ["assistant"]

        # Second item: DATASET-labeled JSON
        assert result[1].annotations.label == "dataset"
        assert '"size":3' in result[1].text
        assert '"workspace_id":"ws-123"' in result[1].text
        assert '"title":"Test Dataset"' in result[1].text

    @pytest.mark.asyncio
    async def test_persist_empty_gdf_skips_s3(self, storage, mock_ctx, empty_gdf):
        result = await storage.persist_and_respond(
            ctx=mock_ctx,
            gdf=empty_gdf,
            workspace_id="ws-123",
            tool_call_id="tc-456",
            title="Empty Dataset",
            description="No results",
            summary="No features found",
        )

        # Should return response without writing to S3
        assert isinstance(result, list)
        assert len(result) == 2
        assert '"size":0' in result[1].text
        assert '"location":""' in result[1].text

        # report_progress should NOT have been called (no S3 write)
        mock_ctx.report_progress.assert_not_called()

    @pytest.mark.asyncio
    async def test_persist_reports_progress(self, storage, mock_ctx, sample_gdf):
        await storage.persist_and_respond(
            ctx=mock_ctx,
            gdf=sample_gdf,
            workspace_id="ws-123",
            tool_call_id="tc-456",
            title="Test",
            description="Test",
            summary="Done",
        )

        # Should report progress at 0.0 and 1.0
        assert mock_ctx.report_progress.call_count == 2
        calls = mock_ctx.report_progress.call_args_list
        assert calls[0].args == (0.0, None, None)
        assert calls[1].args == (1.0, None, None)

    @pytest.mark.asyncio
    async def test_persist_source_defaults_to_storage_name(
        self, storage, mock_ctx, sample_gdf
    ):
        result = await storage.persist_and_respond(
            ctx=mock_ctx,
            gdf=sample_gdf,
            workspace_id="ws-123",
            tool_call_id="tc-456",
            title="Test",
            description="Test",
            summary="Done",
        )

        import json

        parsed = json.loads(result[1].text)
        assert parsed["provenance"]["source"] == "roots-test"

    @pytest.mark.asyncio
    async def test_persist_custom_crs(self, storage, mock_ctx, sample_gdf):
        result = await storage.persist_and_respond(
            ctx=mock_ctx,
            gdf=sample_gdf,
            workspace_id="ws-123",
            tool_call_id="tc-456",
            title="Test",
            description="Test",
            summary="Done",
            crs="EPSG:3857",
        )

        import json

        parsed = json.loads(result[1].text)
        assert parsed["structure"] == "structured"
        assert parsed["dimensions"]["spatial"]["crs"] == "EPSG:3857"

    @pytest.mark.asyncio
    async def test_persist_custom_source(self, storage, mock_ctx, sample_gdf):
        result = await storage.persist_and_respond(
            ctx=mock_ctx,
            gdf=sample_gdf,
            workspace_id="ws-123",
            tool_call_id="tc-456",
            title="Test",
            description="Test",
            summary="Done",
            source="roots-custom",
        )

        import json

        parsed = json.loads(result[1].text)
        assert parsed["provenance"]["source"] == "roots-custom"

    @pytest.mark.asyncio
    async def test_persist_progress_failure_nonfatal(
        self, storage, mock_ctx, sample_gdf
    ):
        mock_ctx.report_progress.side_effect = Exception("Connection lost")

        # Should NOT raise — progress failure is swallowed
        result = await storage.persist_and_respond(
            ctx=mock_ctx,
            gdf=sample_gdf,
            workspace_id="ws-123",
            tool_call_id="tc-456",
            title="Test",
            description="Test",
            summary="Done",
        )

        # Should still return valid response
        assert isinstance(result, list)
        assert len(result) == 2
        assert '"size":3' in result[1].text

    @pytest.mark.asyncio
    async def test_persist_provenance_fields(self, storage, mock_ctx, sample_gdf):
        result = await storage.persist_and_respond(
            ctx=mock_ctx,
            gdf=sample_gdf,
            workspace_id="ws-123",
            tool_call_id="tc-456",
            title="Test",
            description="Test",
            summary="Done",
            query_extent="POLYGON((0 0, 0 1, 1 1, 1 0, 0 0))",
            query_time_window=["2025-01-01T00:00:00Z", "2025-01-07T00:00:00Z"],
            query_timestamp="2025-01-07T12:00:00Z",
        )

        import json

        parsed = json.loads(result[1].text)
        # query_extent goes into dimensions.spatial, query_timestamp into provenance
        assert (
            parsed["dimensions"]["spatial"]["query_extent"]
            == "POLYGON((0 0, 0 1, 1 1, 1 0, 0 0))"
        )
        assert parsed["dimensions"]["temporal"]["query_time_window"] == [
            "2025-01-01T00:00:00Z",
            "2025-01-07T00:00:00Z",
        ]
        assert parsed["provenance"]["query_timestamp"] == "2025-01-07T12:00:00Z"

    @pytest.mark.asyncio
    async def test_persist_auto_populates_query_timestamp(
        self, storage, mock_ctx, sample_gdf
    ):
        result = await storage.persist_and_respond(
            ctx=mock_ctx,
            gdf=sample_gdf,
            workspace_id="ws-123",
            tool_call_id="tc-456",
            title="Test",
            description="Test",
            summary="Done",
        )

        import json

        parsed = json.loads(result[1].text)
        assert parsed["provenance"]["query_timestamp"] is not None
        assert "T" in parsed["provenance"]["query_timestamp"]

    @pytest.mark.asyncio
    async def test_persist_empty_gdf_has_provenance(self, storage, mock_ctx, empty_gdf):
        result = await storage.persist_and_respond(
            ctx=mock_ctx,
            gdf=empty_gdf,
            workspace_id="ws-123",
            tool_call_id="tc-456",
            title="Empty",
            description="No results",
            summary="None found",
            query_extent="POINT(-77 38)",
        )

        import json

        parsed = json.loads(result[1].text)
        assert parsed["size"] == 0
        assert parsed["dimensions"]["spatial"]["query_extent"] == "POINT(-77 38)"
        assert parsed["provenance"]["query_timestamp"] is not None

    @pytest.mark.asyncio
    async def test_persist_null_geometry_produces_null_extent(self, storage, mock_ctx):
        """GeoDataFrame with geometry column but all null values should not
        produce NaN in the extent field (which breaks JSON serialization)."""
        gdf = gpd.GeoDataFrame(
            {"value": [1, 2, 3], "geometry": [None, None, None]},
        )

        result = await storage.persist_and_respond(
            ctx=mock_ctx,
            gdf=gdf,
            workspace_id="ws-123",
            tool_call_id="tc-456",
            title="Null Geometry",
            description="Test",
            summary="Done",
        )

        import json

        parsed = json.loads(result[1].text)
        assert parsed["dimensions"]["spatial"]["extent"] is None


class TestEmptyResult:
    def test_empty_result_returns_structured_response(self, storage):
        result = storage.empty_result(
            workspace_id="ws-123",
            tool_call_id="tc-789",
            title="Empty Test",
            description="No features",
            summary="Nothing found",
        )

        assert isinstance(result, list)
        assert len(result) == 2
        assert result[0].text == "Nothing found"
        assert result[1].annotations.label == "dataset"

        import json

        parsed = json.loads(result[1].text)
        assert parsed["size"] == 0
        assert parsed["location"] == ""
        assert parsed["status"].upper() == "EMPTY"
        assert parsed["provenance"]["query_timestamp"] is not None

    def test_empty_result_with_provenance(self, storage):
        result = storage.empty_result(
            workspace_id="ws-123",
            tool_call_id="tc-789",
            title="Empty Test",
            description="No features",
            summary="Nothing found",
            query_extent="POLYGON((0 0, 0 1, 1 1, 1 0, 0 0))",
            query_time_window=["2025-01-01T00:00:00Z", "2025-01-07T00:00:00Z"],
        )

        import json

        parsed = json.loads(result[1].text)
        assert (
            parsed["dimensions"]["spatial"]["query_extent"]
            == "POLYGON((0 0, 0 1, 1 1, 1 0, 0 0))"
        )
        assert parsed["dimensions"]["temporal"]["query_time_window"] == [
            "2025-01-01T00:00:00Z",
            "2025-01-07T00:00:00Z",
        ]


class TestZeroRowResultWithSchema:
    """A zero-row result that knows its columns is stored as a table.

    Downstream tools (RunSQLQuery and every other dataset-reading tool) are
    handed its location and read an empty table, instead of the gateway
    refusing a dataset with no storage location.
    """

    @pytest.mark.asyncio
    async def test_zero_row_gdf_is_written_as_a_readable_empty_table(
        self, storage_and_s3, mock_ctx
    ):
        storage, mock_s3 = storage_and_s3
        gdf = gpd.GeoDataFrame(
            {"mag": pd.Series([], dtype="float64")},
            geometry=gpd.GeoSeries([], crs="EPSG:4326"),
        )

        result = await storage.persist_and_respond(
            ctx=mock_ctx,
            gdf=gdf,
            workspace_id="ws-123",
            tool_call_id="tc-456",
            title="Quakes",
            description="No results",
            summary="No features found",
        )

        parsed = json.loads(result[1].text)
        location = "s3://test-bucket/xylem/ws-123/roots-test/tc-456.parquet"
        assert parsed["location"] == location
        assert parsed["status"] == "empty"
        assert parsed["size"] == 0
        body = mock_s3.put_object.call_args.kwargs["Body"]
        table = pq.read_table(io.BytesIO(body))
        assert table.num_rows == 0
        assert set(table.column_names) == {"mag", "geometry"}

    @pytest.mark.asyncio
    async def test_zero_column_gdf_still_has_no_location(
        self, storage_and_s3, mock_ctx, empty_gdf
    ):
        """No columns means no schema to store; a zero-column file is unreadable."""
        storage, mock_s3 = storage_and_s3

        result = await storage.persist_and_respond(
            ctx=mock_ctx,
            gdf=empty_gdf,
            workspace_id="ws-123",
            tool_call_id="tc-456",
            title="Empty",
            description="No results",
            summary="None found",
        )

        assert json.loads(result[1].text)["location"] == ""
        mock_s3.put_object.assert_not_called()

    @pytest.mark.asyncio
    async def test_zero_row_arrow_table_is_written_and_stays_empty(
        self, storage, mock_ctx
    ):
        table = pa.table({"score": pa.array([], pa.float64())})
        obj = _pending_object("ws-123", "Scores")

        with (
            patch("fangorn.roots.core.storage.parquet.pq.write_table") as write_table,
            patch("fangorn.roots.core.storage.parquet.pa.fs.S3FileSystem"),
        ):
            await storage.persist(mock_ctx, table, obj, "No rows scored")

        write_table.assert_called_once()
        assert obj.location == "s3://test-bucket/xylem/ws-123/roots-test/tc-1.parquet"
        assert obj.status == "empty"
        assert obj.size == 0

    @pytest.mark.asyncio
    async def test_zero_column_arrow_table_is_not_written(self, storage, mock_ctx):
        obj = _pending_object("ws-123", "Nothing")

        with patch("fangorn.roots.core.storage.parquet.pq.write_table") as write_table:
            await storage.persist(mock_ctx, pa.table({}), obj, "No rows")

        write_table.assert_not_called()
        assert obj.location == ""
        assert obj.status == "empty"
