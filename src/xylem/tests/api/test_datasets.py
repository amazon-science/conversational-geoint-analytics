"""Tests for dataset CRUD endpoints.

Tests verify workspace transparency - workspace is derived from context,
not from URL path parameters.
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pandas as pd
import pyarrow as pa
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.heartwood import RequestContext
from fangorn.heartwood.enums import DatasetStatus, DataStructure, TableFormat
from fangorn.heartwood.models.annotation import Annotation
from fangorn.heartwood.models.dimensions import (
    Dimensions,
    SpatialInfo,
    TabularInfo,
    TemporalInfo,
)
from fangorn.warden.client import get_request_context
from fangorn.xylem.api.rest.routes.datasets import _to_response, router
from fangorn.xylem.domain.models import WorkspaceObjectMeta
from fangorn.xylem.domain.services.catalogue import DatasetGCResult
from fangorn.xylem.domain.services.download import DownloadUrlService


@pytest.fixture
def mock_datastore():
    """Create a mock datastore."""
    datastore = AsyncMock()
    datastore.handler = MagicMock()
    datastore.handler.bucket = "fangorn-datastore"
    datastore.handler.prefix = "xylem"
    return datastore


@pytest.fixture
def mock_duckdb_pool():
    """Create a mock DuckDB pool."""
    pool = AsyncMock()
    return pool


@pytest.fixture
def mock_request_context():
    """Create a mock request context."""
    return RequestContext(
        principal_id="user-123",
        principal_type="user",
        workspace_id="ws-workspace-1",
        auth_token="test-token",
        scopes=["read", "write", "execute"],
    )


@pytest.fixture
def mock_warden_client():
    """Create a mock warden client that approves all dataset grants."""
    warden = MagicMock()
    authz_response = MagicMock()
    authz_response.authorized = True
    warden.check_resource_permission = AsyncMock(return_value=authz_response)
    return warden


@pytest.fixture
def app_with_datastore(
    mock_datastore, mock_duckdb_pool, mock_request_context, mock_warden_client
):
    """Create a FastAPI app with mocked datastore and request context."""
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.state.datastore = mock_datastore
    app.state.download_service = DownloadUrlService(
        handler=mock_datastore.handler, ttl_seconds=900
    )
    app.state.duckdb_pool = mock_duckdb_pool
    app.state.warden = mock_warden_client

    app.dependency_overrides[get_request_context] = lambda: mock_request_context

    @app.middleware("http")
    async def authenticate(request, call_next):
        request.state.auth_context = mock_request_context
        return await call_next(request)

    return app


@pytest.fixture
def client(app_with_datastore):
    """Create a test client."""
    return TestClient(app_with_datastore)


@pytest.fixture
def sample_dataset_meta():
    """Create sample dataset metadata."""
    return WorkspaceObjectMeta(
        id="test-dataset",
        workspace_id="ws-workspace-1",
        structure=DataStructure.STRUCTURED,
        source="test-source",
        title="Test Dataset",
        description="A test dataset",
        location="s3://fangorn-datastore/xylem/ws-workspace-1/test-source/key.parquet",
        size=100,
        dimensions=Dimensions(spatial=SpatialInfo()),
    )


def _rows(meta, count, start=0, prefix="dataset"):
    """Rows as the store sees them: (created_at, dataset_id, metadata).

    `created_at` is the table column the keyset rides, one second apart so the
    ordering is unambiguous. Index order is oldest-first; the store returns
    newest-first.
    """
    return [
        (
            datetime(2026, 8, 14, 12, 0, start + i, tzinfo=timezone.utc),
            f"{prefix}-{start + i}",
            meta.model_copy(update={"id": f"{prefix}-{start + i}"}),
        )
        for i in range(count)
    ]


def _keyset_pager(rows):
    """Stand-in for list_keyset over a *live* row list.

    Mirrors the SQL: order by (created_at, dataset_id) descending, seek strictly
    past `after`, and read one row beyond the page to report `has_more`. Reading
    `rows` on each call is the point — it lets a test mutate the list between
    pages the way an agent writing datasets would.
    """

    async def _page(_ws, *, limit, after=None, **_kw):
        ordered = sorted(rows, key=lambda r: (r[0], r[1]), reverse=True)
        if after is not None:
            ordered = [r for r in ordered if (r[0], r[1]) < after]
        window = ordered[: limit + 1]
        page = window[:limit]
        has_more = len(window) > limit
        next_key = (page[-1][0], page[-1][1]) if has_more and page else None
        return [r[2] for r in page], next_key

    return _page


class TestListDatasets:
    """Tests for GET /datasets (workspace derived from principal)."""

    def test_list_datasets_returns_empty_list(self, client, mock_datastore):
        """Test listing datasets from empty workspace."""
        mock_datastore.list_keyset.return_value = ([], None)

        response = client.get("/api/v1/datasets")

        assert response.status_code == 200
        data = response.json()
        assert data["items"] == []
        assert data["has_more"] is False
        assert data["next_cursor"] is None

    def test_list_datasets_returns_datasets(
        self, client, mock_datastore, sample_dataset_meta
    ):
        """Test listing datasets returns dataset metadata."""
        mock_datastore.list_keyset.return_value = (
            [sample_dataset_meta],
            None,
        )

        response = client.get("/api/v1/datasets")

        assert response.status_code == 200
        data = response.json()
        assert len(data["items"]) == 1
        assert data["has_more"] is False

        ds = data["items"][0]
        assert ds["id"] == "test-dataset"
        assert ds["workspace_id"] == "ws-workspace-1"
        assert ds["source"] == "test-source"
        assert ds["title"] == "Test Dataset"

    def test_list_datasets_handles_error(self, client, mock_datastore):
        """Test listing datasets handles errors gracefully."""
        mock_datastore.list_keyset.side_effect = Exception("Database error")

        response = client.get("/api/v1/datasets")

        assert response.status_code == 500
        assert "Failed to list datasets" in response.json()["detail"]

    def test_list_datasets_pagination(
        self, client, mock_datastore, sample_dataset_meta
    ):
        """Walking to the end of a static list yields each row exactly once."""
        rows = _rows(sample_dataset_meta, 3)
        mock_datastore.list_keyset.side_effect = _keyset_pager(rows)

        response = client.get("/api/v1/datasets?limit=2")
        assert response.status_code == 200
        first = response.json()
        assert [d["id"] for d in first["items"]] == ["dataset-2", "dataset-1"]
        assert first["has_more"] is True
        assert first["next_cursor"] is not None

        response = client.get(f"/api/v1/datasets?limit=2&cursor={first['next_cursor']}")
        assert response.status_code == 200
        second = response.json()
        assert [d["id"] for d in second["items"]] == ["dataset-0"]
        assert second["has_more"] is False
        assert second["next_cursor"] is None

    def test_paging_is_stable_when_datasets_are_created_mid_scroll(
        self, client, mock_datastore, sample_dataset_meta
    ):
        """The reason this list is keyset-paginated rather than offset-paginated.

        Agents create datasets while the user scrolls. An offset names a
        position, so two inserts at the head shift every later page down by two
        and the second page re-serves rows the client already has — the reader
        sees duplicates and never sees the two rows that were pushed past its
        window. A cursor names a row, so the second page resumes exactly where
        the first ended regardless of what arrived above it.
        """
        rows = _rows(sample_dataset_meta, 4)
        mock_datastore.list_keyset.side_effect = _keyset_pager(rows)

        first = client.get("/api/v1/datasets?limit=2").json()
        assert [d["id"] for d in first["items"]] == ["dataset-3", "dataset-2"]

        # Two datasets land at the head between the two reads.
        rows.extend(_rows(sample_dataset_meta, 2, start=4, prefix="new"))

        second = client.get(
            f"/api/v1/datasets?limit=2&cursor={first['next_cursor']}"
        ).json()

        # Resumes below dataset-2: no repeat of the first page, nothing skipped.
        assert [d["id"] for d in second["items"]] == ["dataset-1", "dataset-0"]
        assert second["has_more"] is False

    def test_list_datasets_rejects_a_malformed_cursor(self, client, mock_datastore):
        """Falling back to the first page would duplicate rows for the client."""
        response = client.get("/api/v1/datasets?cursor=not-a-real-cursor")

        assert response.status_code == 400
        assert "cursor" in response.json()["detail"]
        mock_datastore.list_keyset.assert_not_called()


class TestGetDatasetMetadata:
    """Tests for GET /datasets/{dataset_id} (workspace derived from principal)."""

    def test_get_dataset_metadata_returns_metadata(
        self, client, mock_datastore, sample_dataset_meta
    ):
        """Test getting dataset metadata."""
        mock_datastore.get_meta_hydrated.return_value = sample_dataset_meta

        response = client.get("/api/v1/datasets/test-dataset")

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == "test-dataset"
        assert data["title"] == "Test Dataset"

    def test_get_dataset_metadata_returns_404_when_not_found(
        self, client, mock_datastore
    ):
        """Test getting non-existent dataset returns 404."""
        mock_datastore.get_meta_hydrated.return_value = None

        response = client.get("/api/v1/datasets/nonexistent")

        assert response.status_code == 404
        assert "not found" in response.json()["detail"]


class TestGetDocumentContent:
    """Tests for GET /datasets/{dataset_id}/content."""

    def test_unstructured_returns_content(self, client, mock_datastore):
        meta = WorkspaceObjectMeta(
            id="doc-1",
            workspace_id="ws-workspace-1",
            structure=DataStructure.UNSTRUCTURED,
            source="test",
            title="Notes",
            location="s3://bucket/doc-1.md",
            mime_type="text/markdown",
        )
        mock_datastore.get_meta.return_value = meta
        mock_datastore.get_document_content.return_value = "# Hello"

        response = client.get("/api/v1/datasets/doc-1/content")

        assert response.status_code == 200
        assert response.json()["content"] == "# Hello"

    def test_blob_returns_415_with_location(self, client, mock_datastore):
        meta = WorkspaceObjectMeta(
            id="cog-1",
            workspace_id="ws-workspace-1",
            structure=DataStructure.BLOB,
            source="roots-geospatial-stac",
            title="Harvested COG",
            location="s3://bucket/xylem/ws/roots-geospatial-stac/cog-1.tiff",
            mime_type="image/tiff",
        )
        mock_datastore.get_meta.return_value = meta

        response = client.get("/api/v1/datasets/cog-1/content")

        assert response.status_code == 415
        detail = response.json()["detail"]
        assert "image/tiff" in detail
        assert "s3://bucket/xylem/ws/roots-geospatial-stac/cog-1.tiff" in detail
        mock_datastore.get_document_content.assert_not_called()

    def test_missing_returns_404(self, client, mock_datastore):
        mock_datastore.get_meta.return_value = None

        response = client.get("/api/v1/datasets/nope/content")

        assert response.status_code == 404


class TestGetDatasetData:
    """Tests for GET /datasets/{dataset_id}/data (workspace derived from principal)."""

    def test_get_dataset_data_returns_data(
        self, client, mock_datastore, mock_duckdb_pool, sample_dataset_meta
    ):
        """Test getting dataset data."""
        import pandas as pd

        # Mock metadata lookup with fallback
        mock_datastore.get_meta.return_value = sample_dataset_meta

        # Mock DuckDB query results for the sequential calls:
        # 1. geom_parse_expr: what type is the geometry column? (GEOMETRY = native)
        # 2. Actual data query
        type_check_df = pd.DataFrame({"column_type": ["GEOMETRY"]})
        data_df = pd.DataFrame({
            "geometry": ['{"type": "Point", "coordinates": [0, 0]}'],
            "name": ["Test Feature"],
        })
        mock_duckdb_pool.query.side_effect = [
            type_check_df,
            data_df,
        ]

        response = client.get("/api/v1/datasets/test-dataset/data")

        assert response.status_code == 200
        data = response.json()
        assert data["dataset_id"] == "test-dataset"
        assert data["workspace_id"] == "ws-workspace-1"
        assert data["data"]["type"] == "FeatureCollection"
        assert len(data["data"]["features"]) == 1

    def test_get_dataset_data_returns_404_when_not_found(
        self, client, mock_datastore, mock_duckdb_pool
    ):
        """Test getting non-existent dataset data returns 404."""
        mock_datastore.get_meta.return_value = None

        response = client.get("/api/v1/datasets/nonexistent/data")

        assert response.status_code == 404


class TestGetDatasetDataArrow:
    """Tests for GET /datasets/{dataset_id}/data/arrow (#620).

    The binary point path in the UI can only render Point rows, so the Arrow
    projection must carry a per-row __geometry_type column next to the
    centroid coordinates and __geometry_json — otherwise polygon centroids are
    indistinguishable from real points and get painted as scatter dots.
    """

    def _arrow_result(self) -> pa.Table:
        return pa.table({
            "__longitude": pa.array([-122.4, 10.0]),
            "__latitude": pa.array([37.8, 20.0]),
            "__geometry_type": pa.array(["POINT", "POLYGON"]),
            "__geometry_json": pa.array([
                '{"type": "Point", "coordinates": [-122.4, 37.8]}',
                '{"type": "Polygon", "coordinates": [[[0,0],[1,0],[1,1],[0,0]]]}',
            ]),
        })

    def test_spatial_arrow_query_includes_geometry_type(
        self, client, mock_datastore, mock_duckdb_pool, sample_dataset_meta
    ):
        """The spatial Arrow query projects __geometry_type per row."""
        mock_datastore.get_meta.return_value = sample_dataset_meta
        type_check_df = pd.DataFrame({"column_type": ["GEOMETRY"]})
        mock_duckdb_pool.query.side_effect = [type_check_df, self._arrow_result()]

        response = client.get("/api/v1/datasets/test-dataset/data/arrow")

        assert response.status_code == 200
        assert response.headers["content-type"] == "application/vnd.apache.arrow.stream"

        # The data query (second call) must project the geometry type next to
        # the centroid coordinates and geometry JSON.
        data_query = mock_duckdb_pool.query.call_args_list[1].kwargs["sql"]
        assert "ST_GeometryType" in data_query
        assert "__geometry_type" in data_query
        assert "__longitude" in data_query
        assert "__latitude" in data_query
        assert "__geometry_json" in data_query

    def test_spatial_arrow_response_round_trips_geometry_type(
        self, client, mock_datastore, mock_duckdb_pool, sample_dataset_meta
    ):
        """The IPC stream returned to the UI contains the type column."""
        mock_datastore.get_meta.return_value = sample_dataset_meta
        type_check_df = pd.DataFrame({"column_type": ["GEOMETRY"]})
        mock_duckdb_pool.query.side_effect = [type_check_df, self._arrow_result()]

        response = client.get("/api/v1/datasets/test-dataset/data/arrow")

        assert response.status_code == 200
        table = pa.ipc.open_stream(response.content).read_all()
        assert "__geometry_type" in table.column_names
        assert table.column("__geometry_type").to_pylist() == ["POINT", "POLYGON"]
        assert response.headers["X-Arrow-Row-Count"] == "2"

    def test_arrow_without_geometry_column_omits_synthetic_columns(
        self, client, mock_datastore, mock_duckdb_pool, sample_dataset_meta
    ):
        """A spatial dataset without a geometry column keeps SELECT *."""
        mock_datastore.get_meta.return_value = sample_dataset_meta
        # geom_parse_expr finds no geometry column
        no_geom_df = pd.DataFrame({"column_type": []})
        plain = pa.table({"value": pa.array([1, 2, 3])})
        mock_duckdb_pool.query.side_effect = [no_geom_df, plain]

        response = client.get("/api/v1/datasets/test-dataset/data/arrow")

        assert response.status_code == 200
        data_query = mock_duckdb_pool.query.call_args_list[1].kwargs["sql"]
        assert "__geometry_type" not in data_query
        table = pa.ipc.open_stream(response.content).read_all()
        assert table.column_names == ["value"]


class TestGeomParseExpr:
    """Encoding detection for the geometry column read expression.

    Agent-generated spatial datasets (RunSQLQuery → Iceberg) persist geometry
    as raw WKB in a BLOB after the write-path CAST(col AS GEOMETRY) (#500),
    which DuckDB serializes back to WKB on projection. The read path wraps the
    returned expression in ST_AsGeoJSON(...), so a BLOB must be decoded with
    ST_GeomFromWKB — otherwise ST_AsGeoJSON(BLOB) raises a DuckDB
    BinderException and GET /datasets/{id}/data 500s (the "UIAction opens a
    dataset panel that fails to load" symptom).
    """

    @pytest.mark.asyncio
    async def test_blob_geometry_decoded_via_wkb(self):
        from fangorn.xylem.api.rest.routes.datasets import geom_parse_expr

        pool = AsyncMock()
        pool.query.return_value = pd.DataFrame({"column_type": ["BLOB"]})

        expr = await geom_parse_expr(
            pool, "iceberg_scan('s3://...')", workspace_id="ws-1"
        )

        assert expr is not None and "ST_GeomFromWKB" in expr, (
            f"BLOB geometry must be decoded with ST_GeomFromWKB so the caller's "
            f"ST_AsGeoJSON wrapper binds; got {expr!r}. A bare column name yields "
            f"ST_AsGeoJSON(BLOB) → BinderException → 500 on the data fetch."
        )

    @pytest.mark.asyncio
    async def test_native_geometry_returns_bare_column(self):
        from fangorn.xylem.api.rest.routes.datasets import geom_parse_expr

        pool = AsyncMock()
        pool.query.return_value = pd.DataFrame({"column_type": ["GEOMETRY"]})

        expr = await geom_parse_expr(
            pool, "read_parquet('s3://...')", workspace_id="ws-1"
        )

        assert expr == '"geometry"'

    @pytest.mark.asyncio
    async def test_missing_geometry_returns_none(self):
        from fangorn.xylem.api.rest.routes.datasets import geom_parse_expr

        pool = AsyncMock()
        pool.query.return_value = pd.DataFrame({"column_type": []})

        expr = await geom_parse_expr(
            pool, "read_parquet('s3://...')", workspace_id="ws-1"
        )

        assert expr is None


class TestCreateDataset:
    """Tests for POST /datasets (workspace derived from principal)."""

    def test_create_dataset_returns_201(
        self, client, mock_datastore, sample_dataset_meta
    ):
        """Test creating a dataset returns 201."""
        mock_obj = MagicMock()
        mock_obj.meta = sample_dataset_meta
        mock_datastore.put.return_value = mock_obj

        response = client.post(
            "/api/v1/datasets",
            json={
                "dataset_id": "test-dataset",
                "source": "test-source",
                "data": {"type": "FeatureCollection", "features": []},
                "title": "Test Dataset",
            },
        )

        assert response.status_code == 201
        data = response.json()
        assert data["id"] == "test-dataset"

    def test_create_dataset_handles_error(self, client, mock_datastore):
        """Test creating dataset handles errors."""
        mock_datastore.put.side_effect = Exception("Storage error")

        response = client.post(
            "/api/v1/datasets",
            json={
                "dataset_id": "test-dataset",
                "source": "test-source",
                "data": {},
            },
        )

        assert response.status_code == 500


class TestDeleteDataset:
    """Tests for DELETE /datasets/{dataset_id} (workspace derived from principal)."""

    def test_delete_dataset_returns_success(self, client, mock_datastore):
        """Test deleting a dataset returns success."""
        mock_datastore.delete.return_value = True

        response = client.delete("/api/v1/datasets/test-dataset")

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "deleted"
        assert data["dataset_id"] == "test-dataset"

    def test_delete_dataset_returns_404_when_not_found(self, client, mock_datastore):
        """Test deleting non-existent dataset returns 404."""
        mock_datastore.delete.return_value = False

        response = client.delete("/api/v1/datasets/nonexistent")

        assert response.status_code == 404


class TestExpireDataset:
    """Tests for POST /datasets/{dataset_id}/expire (workspace derived from principal)."""

    def test_expire_dataset_returns_updated_metadata(
        self, client, mock_datastore, sample_dataset_meta
    ):
        """Test expiring a dataset returns updated metadata."""
        expired_meta = sample_dataset_meta.model_copy(update={"data_expired": True})
        mock_datastore.set_expired.return_value = expired_meta

        response = client.post("/api/v1/datasets/test-dataset/expire")

        assert response.status_code == 200
        data = response.json()
        assert data["data_expired"] is True

    def test_expire_dataset_returns_404_when_not_found(self, client, mock_datastore):
        """Test expiring non-existent dataset returns 404."""
        mock_datastore.set_expired.return_value = None

        response = client.post("/api/v1/datasets/nonexistent/expire")

        assert response.status_code == 404


class TestWorkspaceFromPrincipal:
    """Tests verifying workspace is derived from principal, not URL."""

    def test_workspace_derived_from_principal(self, client, mock_datastore):
        """Test that workspace_id comes from principal context."""
        mock_datastore.list_keyset.return_value = ([], None)

        # No workspace_id in URL - derived from principal
        response = client.get("/api/v1/datasets")

        assert response.status_code == 200
        # Verify datastore was called with principal's workspace_id
        mock_datastore.list_keyset.assert_called_once()
        assert mock_datastore.list_keyset.call_args.args[0] == "ws-workspace-1"


class TestSearchDatasets:
    """Tests for GET /datasets/search — the UI's dataset discovery endpoint.

    Search reads the caller's own workspace only: data crosses workspaces only
    by copy, so no other workspace's names or annotations are listed.
    """

    def test_search_is_scoped_to_the_active_workspace(self, client, mock_datastore):
        mock_datastore.metadata.search_datasets.return_value = []

        response = client.get("/api/v1/datasets/search", params={"query": "AIS"})
        assert response.status_code == 200
        assert mock_datastore.metadata.search_datasets.call_args.kwargs[
            "workspace_ids"
        ] == ["ws-workspace-1"]

    def test_filters_are_pushed_into_the_query(self, client, mock_datastore):
        mock_datastore.metadata.search_datasets.return_value = []

        response = client.get(
            "/api/v1/datasets/search",
            params={"source": "user-upload", "structure": "blob"},
        )
        assert response.status_code == 200, response.text

        kwargs = mock_datastore.metadata.search_datasets.call_args.kwargs
        assert kwargs["workspace_ids"] == ["ws-workspace-1"]
        assert kwargs["source"] == "user-upload"
        assert kwargs["dataset_type"] == "blob"


class TestGetDatasetSchema:
    """Tests for GET /datasets/{dataset_id}/schema endpoint."""

    def test_get_schema_returns_columns(
        self, client, mock_datastore, mock_duckdb_pool, sample_dataset_meta
    ):
        """Test getting dataset schema returns column information."""
        import pandas as pd

        # Mock metadata lookup - dataset with location
        mock_datastore.get_meta.return_value = sample_dataset_meta

        # Mock DuckDB DESCRIBE result
        mock_df = pd.DataFrame({
            "column_name": ["id", "name", "geometry"],
            "column_type": ["INTEGER", "VARCHAR", "GEOMETRY"],
            "null": ["YES", "NO", "YES"],
        })
        mock_duckdb_pool.query.return_value = mock_df

        response = client.get("/api/v1/datasets/test-dataset/schema")

        assert response.status_code == 200
        data = response.json()
        assert data["dataset_id"] == "test-dataset"
        assert data["workspace_id"] == "ws-workspace-1"
        assert len(data["columns"]) == 3
        assert data["geometry_column"] == "geometry"

        # Verify column structure
        id_col = next(c for c in data["columns"] if c["name"] == "id")
        assert id_col["type"] == "INTEGER"
        assert id_col["nullable"] is True

    def test_get_schema_returns_404_when_not_found(
        self, client, mock_datastore, mock_duckdb_pool
    ):
        """Test getting schema for non-existent dataset returns 404."""
        mock_datastore.get_meta.return_value = None

        response = client.get("/api/v1/datasets/nonexistent/schema")

        assert response.status_code == 404
        assert "not found" in response.json()["detail"]

    def test_get_schema_returns_404_when_expired(
        self, client, mock_datastore, mock_duckdb_pool, sample_dataset_meta
    ):
        """An expired dataset is gone, as on /data — never introspected."""
        expired = sample_dataset_meta.model_copy(update={"data_expired": True})
        mock_datastore.get_meta.return_value = expired

        response = client.get("/api/v1/datasets/test-dataset/schema")

        assert response.status_code == 404
        assert "expired" in response.json()["detail"]
        mock_duckdb_pool.query.assert_not_called()

    def test_get_schema_returns_400_when_no_location(
        self, client, mock_datastore, mock_duckdb_pool, sample_dataset_meta
    ):
        """Test getting schema for dataset without location returns 400."""
        # Dataset without location (e.g., pending or expired)
        meta_no_location = sample_dataset_meta.model_copy(update={"location": None})
        mock_datastore.get_meta.return_value = meta_no_location

        response = client.get("/api/v1/datasets/test-dataset/schema")

        assert response.status_code == 400
        assert "no location" in response.json()["detail"]

    def test_get_schema_handles_duckdb_error(
        self, client, mock_datastore, mock_duckdb_pool, sample_dataset_meta
    ):
        """Test getting schema handles DuckDB errors gracefully."""
        mock_datastore.get_meta.return_value = sample_dataset_meta
        mock_duckdb_pool.query.side_effect = Exception("DuckDB error")

        response = client.get("/api/v1/datasets/test-dataset/schema")

        assert response.status_code == 500
        assert "Failed to get dataset schema" in response.json()["detail"]

    def test_get_schema_detects_geometry_column_by_type(
        self, client, mock_datastore, mock_duckdb_pool, sample_dataset_meta
    ):
        """Test schema detection identifies geometry column by GEOMETRY type."""
        import pandas as pd

        mock_datastore.get_meta.return_value = sample_dataset_meta

        # Geometry column with different name but GEOMETRY type
        mock_df = pd.DataFrame({
            "column_name": ["id", "geom"],
            "column_type": ["INTEGER", "GEOMETRY"],
            "null": ["NO", "YES"],
        })
        mock_duckdb_pool.query.return_value = mock_df

        response = client.get("/api/v1/datasets/test-dataset/schema")

        assert response.status_code == 200
        data = response.json()
        assert data["geometry_column"] == "geom"

    def test_get_schema_no_geometry_for_tabular(
        self, client, mock_datastore, mock_duckdb_pool
    ):
        """Test schema for tabular dataset has no geometry column."""
        import pandas as pd

        from fangorn.heartwood.enums import DatasetStatus

        # Create tabular dataset
        tabular_meta = WorkspaceObjectMeta(
            id="tabular-dataset",
            workspace_id="ws-workspace-1",
            structure=DataStructure.STRUCTURED,
            source="test-source",
            title="Tabular Dataset",
            location="s3://fangorn-datastore/xylem/ws-workspace-1/test-source/tabular.parquet",
            status=DatasetStatus.COMPLETE,
        )
        mock_datastore.get_meta.return_value = tabular_meta

        mock_df = pd.DataFrame({
            "column_name": ["id", "value", "category"],
            "column_type": ["INTEGER", "DOUBLE", "VARCHAR"],
            "null": ["NO", "YES", "YES"],
        })
        mock_duckdb_pool.query.return_value = mock_df

        response = client.get("/api/v1/datasets/tabular-dataset/schema")

        assert response.status_code == 200
        data = response.json()
        assert data["geometry_column"] is None
        assert len(data["columns"]) == 3


class TestRegisterExternalDataset:
    """Tests for POST /datasets/register (external S3 location)."""

    def test_register_external_dataset(
        self, client, mock_datastore, sample_dataset_meta
    ):
        """Register an external dataset by S3 location."""
        mock_datastore.register_external.return_value = sample_dataset_meta

        response = client.post(
            "/api/v1/datasets/register",
            json={
                "dataset_id": "test-dataset",
                "source": "test-ingest",
                "structure": "structured",
                "title": "AIS Live Feed",
                "description": "Vessel positions from Kafka",
                "location": "s3://fangorn-datastore/xylem/ws-workspace-1/test-ingest/ais/**/*.parquet",
                "table_format": "parquet",
                "size": 50000,
            },
        )

        assert response.status_code == 201
        data = response.json()
        assert data["id"] == "test-dataset"
        from fangorn.heartwood.enums import FillPattern, TableFormat

        mock_datastore.register_external.assert_called_once_with(
            workspace_id="ws-workspace-1",
            dataset_id="test-dataset",
            source="test-ingest",
            location="s3://fangorn-datastore/xylem/ws-workspace-1/test-ingest/ais/**/*.parquet",
            structure=DataStructure.STRUCTURED,
            title="AIS Live Feed",
            description="Vessel positions from Kafka",
            size=50000,
            fill_pattern=FillPattern.SNAPSHOT,
            table_format=TableFormat.PARQUET,
            dimensions=None,
            annotations=None,
        )

    def test_flat_columns_and_identity_map_into_tabular(
        self, client, mock_datastore, sample_dataset_meta
    ):
        """Flat request fields land in dimensions.tabular."""
        mock_datastore.register_external.return_value = sample_dataset_meta

        response = client.post(
            "/api/v1/datasets/register",
            json={
                "dataset_id": "test-dataset",
                "source": "test-ingest",
                "structure": "structured",
                "location": "s3://fangorn-datastore/xylem/ws-workspace-1/t/d.parquet",
                "table_format": "parquet",
                "columns": [{"name": "OBJECTID", "type": "int64"}],
                "identity_column": "OBJECTID",
            },
        )

        assert response.status_code == 201
        dims = mock_datastore.register_external.call_args.kwargs["dimensions"]
        assert dims.tabular.columns == [{"name": "OBJECTID", "type": "int64"}]
        assert dims.tabular.identity_column == "OBJECTID"

    def test_flat_fields_never_clobber_supplied_tabular(
        self, client, mock_datastore, sample_dataset_meta
    ):
        """A caller-supplied dimensions.tabular is authoritative."""
        mock_datastore.register_external.return_value = sample_dataset_meta

        response = client.post(
            "/api/v1/datasets/register",
            json={
                "dataset_id": "test-dataset",
                "source": "test-ingest",
                "structure": "structured",
                "location": "s3://fangorn-datastore/xylem/ws-workspace-1/t/d.parquet",
                "table_format": "parquet",
                "columns": [{"name": "flat", "type": "int64"}],
                "identity_column": "flat",
                "dimensions": {
                    "tabular": {
                        "columns": [{"name": "declared", "type": "int64"}],
                        "identity_column": "declared",
                    },
                },
            },
        )

        assert response.status_code == 201
        dims = mock_datastore.register_external.call_args.kwargs["dimensions"]
        assert dims.tabular.identity_column == "declared"
        assert dims.tabular.columns == [{"name": "declared", "type": "int64"}]

    _REGISTER_BASE = {
        "dataset_id": "test-dataset",
        "source": "test-ingest",
        "structure": "structured",
        "location": "s3://fangorn-datastore/xylem/ws-workspace-1/t/d.parquet",
        "table_format": "parquet",
    }

    @pytest.mark.parametrize(
        "flat",
        [
            {"columns": [{"name": "OBJECTID", "type": "int64"}]},
            {"identity_column": "OBJECTID"},
        ],
        ids=["columns-without-identity", "identity-without-columns"],
    )
    def test_partial_flat_declaration_is_422(self, client, mock_datastore, flat):
        """Whole or absent: half the flat pair never registers a dataset."""
        response = client.post(
            "/api/v1/datasets/register",
            json={**self._REGISTER_BASE, **flat},
        )

        assert response.status_code == 422
        assert "send both or neither" in response.json()["detail"]
        mock_datastore.register_external.assert_not_called()

    def test_identity_absent_from_columns_is_422(self, client, mock_datastore):
        """An identity naming no declared column is not row-addressable."""
        response = client.post(
            "/api/v1/datasets/register",
            json={
                **self._REGISTER_BASE,
                "columns": [{"name": "OBJECTID", "type": "int64"}],
                "identity_column": "missing_id",
            },
        )

        assert response.status_code == 422
        assert "not in columns" in response.json()["detail"]
        mock_datastore.register_external.assert_not_called()

    def test_register_external_dataset_minimal_fields(
        self, client, mock_datastore, sample_dataset_meta
    ):
        """Register with only required fields."""
        mock_datastore.register_external.return_value = sample_dataset_meta

        response = client.post(
            "/api/v1/datasets/register",
            json={
                "dataset_id": "test-dataset",
                "source": "reference",
                "structure": "structured",
                "location": "s3://fangorn-datastore/xylem/ws-workspace-1/reference/data.parquet",
                "table_format": "parquet",
            },
        )

        assert response.status_code == 201
        mock_datastore.register_external.assert_called_once()

    def test_register_external_dataset_missing_location(self, client):
        """Missing required location field returns 422."""
        response = client.post(
            "/api/v1/datasets/register",
            json={
                "dataset_id": "test-dataset",
                "source": "test-ingest",
                "structure": "structured",
            },
        )

        assert response.status_code == 422

    def test_register_external_dataset_unauthorized(self, client, mock_warden_client):
        """Unauthorized write grant returns 403."""
        authz_response = MagicMock()
        authz_response.authorized = False
        mock_warden_client.check_resource_permission = AsyncMock(
            return_value=authz_response
        )

        response = client.post(
            "/api/v1/datasets/register",
            json={
                "dataset_id": "test-dataset",
                "source": "test-ingest",
                "structure": "structured",
                "location": "s3://bucket/data.parquet",
                "table_format": "parquet",
            },
        )

        assert response.status_code == 403

    def test_register_external_dataset_invalid_location(self, client):
        """Non-S3 URI returns 422."""
        response = client.post(
            "/api/v1/datasets/register",
            json={
                "dataset_id": "test-dataset",
                "source": "reference",
                "structure": "structured",
                "location": "https://example.com/data.parquet",
            },
        )

        assert response.status_code == 422

    def test_register_external_dataset_s3_no_bucket(self, client):
        """S3 URI without bucket name returns 422."""
        response = client.post(
            "/api/v1/datasets/register",
            json={
                "dataset_id": "test-dataset",
                "source": "reference",
                "structure": "structured",
                "location": "s3:///path/data.parquet",
            },
        )

        assert response.status_code == 422


class TestRegisterExternalDatasetLocationSecurity:
    """Tests for cross-tenant S3 path traversal prevention (CWE-22)."""

    def test_register_cross_tenant_location_returns_403(self, client):
        """Location pointing to another workspace's prefix is rejected."""
        response = client.post(
            "/api/v1/datasets/register",
            json={
                "dataset_id": "stolen",
                "source": "external",
                "structure": "structured",
                "location": "s3://fangorn-datastore/xylem/ws-other-workspace/src/data.parquet",
                "table_format": "parquet",
            },
        )
        assert response.status_code == 403
        assert "Location denied" in response.json()["detail"]

    def test_register_wrong_bucket_returns_403(self, client):
        """Location in a different bucket is rejected."""
        response = client.post(
            "/api/v1/datasets/register",
            json={
                "dataset_id": "stolen",
                "source": "external",
                "structure": "structured",
                "location": "s3://evil-bucket/xylem/ws-workspace-1/src/data.parquet",
                "table_format": "parquet",
            },
        )
        assert response.status_code == 403
        assert "Location denied" in response.json()["detail"]

    def test_register_path_traversal_returns_403(self, client):
        """Location with .. traversal is rejected."""
        response = client.post(
            "/api/v1/datasets/register",
            json={
                "dataset_id": "stolen",
                "source": "external",
                "structure": "structured",
                "location": "s3://fangorn-datastore/xylem/ws-workspace-1/../other-ws/data.parquet",
                "table_format": "parquet",
            },
        )
        assert response.status_code == 403

    def test_register_valid_workspace_location_succeeds(
        self, client, mock_datastore, sample_dataset_meta
    ):
        """Location within caller's workspace prefix succeeds."""
        mock_datastore.register_external.return_value = sample_dataset_meta

        response = client.post(
            "/api/v1/datasets/register",
            json={
                "dataset_id": "legit-dataset",
                "source": "ingest",
                "structure": "structured",
                "location": "s3://fangorn-datastore/xylem/ws-workspace-1/ingest/data.parquet",
                "table_format": "parquet",
            },
        )
        assert response.status_code == 201


class TestGetDocumentContentAuth:
    """Tests for authorization on get_document_content endpoint."""

    def test_get_document_content_without_read_grant_returns_403(
        self, client, mock_warden_client
    ):
        """Denied read grant returns 403."""
        authz_response = MagicMock()
        authz_response.authorized = False
        mock_warden_client.check_resource_permission = AsyncMock(
            return_value=authz_response
        )

        response = client.get("/api/v1/datasets/doc-1/content")
        assert response.status_code == 403

    def test_get_document_content_with_read_grant_returns_200(
        self, client, mock_datastore
    ):
        """Authorized request returns document content."""
        mock_datastore.get_document_content.return_value = "<html>report</html>"
        meta = MagicMock()
        meta.title = "Report"
        meta.mime_type = "text/html"
        meta.language = None
        mock_datastore.get_meta.return_value = meta

        response = client.get("/api/v1/datasets/doc-1/content")
        assert response.status_code == 200
        data = response.json()
        assert data["content"] == "<html>report</html>"
        assert data["title"] == "Report"

    def test_get_document_content_not_found_returns_404(self, client, mock_datastore):
        """Non-existent document returns 404."""
        mock_datastore.get_document_content.return_value = None

        response = client.get("/api/v1/datasets/nonexistent/content")
        assert response.status_code == 404


class TestGetDatasetDownloadUrl:
    """Tests for the presigned download endpoint.

    This is the only route that serves a BLOB's bytes, so its refusals matter
    as much as its success: every one of them either prevents a signed URL for
    the wrong object or prevents one being minted without an access decision.
    """

    SIGNED = "https://s3.amazonaws.com/b/k?X-Amz-Signature=deadbeef"

    @pytest.fixture
    def blob_meta(self):
        return WorkspaceObjectMeta(
            id="cog-1",
            workspace_id="ws-workspace-1",
            structure=DataStructure.BLOB,
            source="roots-geospatial-stac",
            title="Harvested COG",
            location="s3://fangorn-datastore/xylem/ws-workspace-1/roots-geospatial-stac/cog-1.tiff",
            mime_type="image/tiff",
            size=4096,
        )

    @pytest.fixture
    def presigning_datastore(self, mock_datastore, blob_meta):
        """A datastore whose handler presigns successfully."""
        mock_datastore.get_meta.return_value = blob_meta
        mock_datastore.handler.exists = AsyncMock(return_value=True)
        mock_datastore.handler.generate_presigned_get_url = AsyncMock(
            return_value=(self.SIGNED, "Harvested_COG.tiff")
        )
        return mock_datastore

    def test_returns_signed_url_and_expiry(self, client, presigning_datastore):
        response = client.get("/api/v1/datasets/cog-1/download")

        assert response.status_code == 200
        body = response.json()
        assert body["url"] == self.SIGNED
        assert body["filename"] == "Harvested_COG.tiff"
        assert body["mime_type"] == "image/tiff"
        assert body["size"] == 4096
        assert body["expires_in"] == 900
        assert body["expires_at"] is not None

    def test_filename_offers_title_plus_stored_extension(
        self, client, presigning_datastore
    ):
        """The browser should not save workspace imagery as its object id.

        The extension comes from the stored key, not the mime type: the key is
        what is actually being served.
        """
        client.get("/api/v1/datasets/cog-1/download")

        _, kwargs = presigning_datastore.handler.generate_presigned_get_url.call_args
        assert kwargs["filename"] == "Harvested COG.tiff"

    def test_title_already_carrying_the_extension_is_not_doubled(
        self, client, presigning_datastore, blob_meta
    ):
        blob_meta.title = "cog-1.tiff"

        client.get("/api/v1/datasets/cog-1/download")

        _, kwargs = presigning_datastore.handler.generate_presigned_get_url.call_args
        assert kwargs["filename"] == "cog-1.tiff"

    def test_without_read_grant_returns_403_and_signs_nothing(
        self, client, presigning_datastore, mock_warden_client
    ):
        """The grant check must gate the signing, not merely precede it."""
        authz_response = MagicMock()
        authz_response.authorized = False
        mock_warden_client.check_resource_permission = AsyncMock(
            return_value=authz_response
        )

        response = client.get("/api/v1/datasets/cog-1/download")

        assert response.status_code == 403
        presigning_datastore.handler.generate_presigned_get_url.assert_not_called()

    def test_lookup_and_grant_use_the_active_workspace(
        self, client, presigning_datastore, mock_warden_client
    ):
        """The object is looked up, and its grant checked, in the caller's own
        workspace — there is no fallback to another one."""
        response = client.get("/api/v1/datasets/cog-1/download")

        assert response.status_code == 200
        args = presigning_datastore.get_meta.call_args.args
        assert args == ("ws-workspace-1", "cog-1")
        _, kwargs = mock_warden_client.check_resource_permission.call_args
        assert kwargs["workspace_id"] == "ws-workspace-1"

    def test_missing_object_returns_404(self, client, mock_datastore):
        mock_datastore.get_meta.return_value = None

        response = client.get("/api/v1/datasets/nope/download")
        assert response.status_code == 404

    def test_object_without_location_returns_404(
        self, client, presigning_datastore, blob_meta
    ):
        blob_meta.location = None

        response = client.get("/api/v1/datasets/cog-1/download")

        assert response.status_code == 404
        presigning_datastore.handler.generate_presigned_get_url.assert_not_called()

    def test_catalogued_but_absent_bytes_return_404(self, client, presigning_datastore):
        """A signed URL for a missing key would fail as S3 XML in the browser."""
        presigning_datastore.handler.exists = AsyncMock(return_value=False)

        response = client.get("/api/v1/datasets/cog-1/download")

        assert response.status_code == 404
        presigning_datastore.handler.generate_presigned_get_url.assert_not_called()

    def test_expired_data_returns_404(self, client, presigning_datastore, blob_meta):
        blob_meta.data_expired = True

        response = client.get("/api/v1/datasets/cog-1/download")

        assert response.status_code == 404
        presigning_datastore.handler.generate_presigned_get_url.assert_not_called()

    def test_blob_inheriting_the_iceberg_format_default_is_still_downloadable(
        self, client, presigning_datastore, blob_meta
    ):
        """``table_format`` defaults to ICEBERG on the shared metadata model, so
        a BLOB that never had it cleared claims to be a table. Refusing on the
        format alone would block every such blob — which is most of them."""
        assert blob_meta.table_format is TableFormat.ICEBERG, (
            "fixture no longer exercises the inherited default"
        )

        response = client.get("/api/v1/datasets/cog-1/download")
        assert response.status_code == 200

    def test_iceberg_table_returns_415(self, client, presigning_datastore, blob_meta):
        """An Iceberg table is a file tree — signing its location would hand the
        browser a directory, so refuse instead of serving something broken."""
        blob_meta.structure = DataStructure.STRUCTURED
        blob_meta.table_format = TableFormat.ICEBERG

        response = client.get("/api/v1/datasets/cog-1/download")

        assert response.status_code == 415
        assert "Iceberg" in response.json()["detail"]
        presigning_datastore.handler.generate_presigned_get_url.assert_not_called()

    def test_location_outside_owning_workspace_returns_403(
        self, client, presigning_datastore, blob_meta
    ):
        """Defense-in-depth: this is the step that mints a credential, so a
        location that escapes its workspace is refused even though the grant
        check passed."""
        blob_meta.location = "s3://fangorn-datastore/xylem/other-ws/x/cog-1.tiff"

        response = client.get("/api/v1/datasets/cog-1/download")

        assert response.status_code == 403
        presigning_datastore.handler.generate_presigned_get_url.assert_not_called()

    def test_wrong_bucket_returns_403(self, client, presigning_datastore, blob_meta):
        blob_meta.location = "s3://someone-elses-bucket/ws-workspace-1/x/cog-1.tiff"

        response = client.get("/api/v1/datasets/cog-1/download")

        assert response.status_code == 403
        presigning_datastore.handler.generate_presigned_get_url.assert_not_called()

    def test_structured_parquet_is_downloadable(
        self, client, presigning_datastore, blob_meta
    ):
        """The refusal is keyed on storage layout, not on structure: a single
        parquet has one object to sign, so there is no reason to refuse it."""
        blob_meta.structure = DataStructure.STRUCTURED
        blob_meta.table_format = TableFormat.PARQUET
        blob_meta.location = (
            "s3://fangorn-datastore/xylem/ws-workspace-1/tool/ds-1.parquet"
        )

        response = client.get("/api/v1/datasets/cog-1/download")
        assert response.status_code == 200


class TestDatasetResponseMetadata:
    """Tests for WorkspaceObject metadata surfacing in WorkspaceObjectResponse."""

    def test_response_includes_dimensions(self):
        """Spatial and temporal dimensions with query context are present."""
        meta = WorkspaceObjectMeta(
            id="dim-test",
            workspace_id="ws-1",
            structure=DataStructure.STRUCTURED,
            source="test",
            title="Dim Test",
            location="s3://b/k",
            status=DatasetStatus.COMPLETE,
            dimensions=Dimensions(
                spatial=SpatialInfo(
                    crs="EPSG:4326",
                    extent=[-122.5, 37.7, -122.3, 37.9],
                    geometry_column="geometry",
                    latitude_column="lat",
                    longitude_column="lon",
                    query_extent="POLYGON((-122.5 37.7,-122.3 37.7,-122.3 37.9,-122.5 37.9,-122.5 37.7))",
                ),
                temporal=TemporalInfo(
                    timezone="UTC",
                    time_range=["2026-01-01T00:00:00Z", "2026-12-31T23:59:59Z"],
                    timestamp_column="event_time",
                    query_time_window=["2026-01-01T00:00:00Z", "2026-06-30T23:59:59Z"],
                ),
            ),
        )
        resp = _to_response(meta)
        assert resp.dimensions is not None
        assert resp.dimensions.spatial is not None
        assert resp.dimensions.spatial.crs == "EPSG:4326"
        assert resp.dimensions.spatial.extent == [-122.5, 37.7, -122.3, 37.9]
        assert resp.dimensions.spatial.geometry_column == "geometry"
        assert resp.dimensions.spatial.latitude_column == "lat"
        assert resp.dimensions.spatial.query_extent is not None
        assert "POLYGON" in resp.dimensions.spatial.query_extent
        assert resp.dimensions.temporal is not None
        assert resp.dimensions.temporal.timezone == "UTC"
        assert resp.dimensions.temporal.time_range == [
            "2026-01-01T00:00:00Z",
            "2026-12-31T23:59:59Z",
        ]
        assert resp.dimensions.temporal.timestamp_column == "event_time"
        assert resp.dimensions.temporal.query_time_window == [
            "2026-01-01T00:00:00Z",
            "2026-06-30T23:59:59Z",
        ]

    def test_response_includes_columns(self):
        """Column schema rides the tabular dimension in the response."""
        meta = WorkspaceObjectMeta(
            id="col-test",
            workspace_id="ws-1",
            structure=DataStructure.STRUCTURED,
            source="test",
            title="Col Test",
            location="s3://b/k",
            status=DatasetStatus.COMPLETE,
            dimensions=Dimensions(
                tabular=TabularInfo(
                    columns=[
                        {"name": "id", "type": "int64"},
                        {"name": "name", "type": "string"},
                        {"name": "geometry", "type": "geometry"},
                    ],
                    identity_column="id",
                ),
            ),
        )
        resp = _to_response(meta)
        tabular = resp.dimensions.tabular
        assert tabular is not None
        assert len(tabular.columns) == 3
        assert tabular.columns[0]["name"] == "id"
        assert tabular.columns[0]["type"] == "int64"
        assert tabular.columns[2]["name"] == "geometry"
        assert tabular.identity_column == "id"
        # The flat wire field is gone — dimensions.tabular is the only shape.
        assert not hasattr(resp, "columns")

    def test_response_includes_annotations(self):
        """Annotations are present in the response."""
        meta = WorkspaceObjectMeta(
            id="ann-test",
            workspace_id="ws-1",
            structure=DataStructure.STRUCTURED,
            source="test",
            title="Ann Test",
            location="s3://b/k",
            status=DatasetStatus.COMPLETE,
            annotations=[
                Annotation(key="entity:vessel", value="12"),
                Annotation(key="topic", value="maritime"),
            ],
        )
        resp = _to_response(meta)
        assert resp.annotations is not None
        assert len(resp.annotations) == 2
        assert resp.annotations[0].key == "entity:vessel"
        assert resp.annotations[0].value == "12"
        assert resp.annotations[1].key == "topic"

    def test_response_carries_source_fields_not_capability_booleans(self):
        """The wire ships the SOURCE fields (dimensions, structure, format,
        fill) — consumers derive capabilities; no denormalized booleans."""
        from fangorn.heartwood.enums import FillPattern, TableFormat

        meta = WorkspaceObjectMeta(
            id="cap-test",
            workspace_id="ws-1",
            structure=DataStructure.STRUCTURED,
            source="test",
            title="Cap Test",
            location="s3://b/k",
            status=DatasetStatus.COMPLETE,
            table_format=TableFormat.ICEBERG,
            fill_pattern=FillPattern.STREAMING,
            dimensions=Dimensions(
                spatial=SpatialInfo(crs="EPSG:4326"),
                temporal=TemporalInfo(timezone="UTC"),
            ),
        )
        resp = _to_response(meta)
        assert not hasattr(resp, "capabilities")
        assert resp.dimensions is not None
        assert resp.dimensions.spatial is not None
        assert resp.dimensions.temporal is not None
        assert resp.structure == "structured"
        assert resp.table_format == "iceberg"
        assert resp.fill_pattern == FillPattern.STREAMING

    def test_response_includes_structure_and_mime_type(self):
        """Structure and mime_type are present in the response."""
        meta = WorkspaceObjectMeta(
            id="struct-test",
            workspace_id="ws-1",
            structure=DataStructure.STRUCTURED,
            source="test",
            title="Struct Test",
            location="s3://b/k",
            status=DatasetStatus.COMPLETE,
            mime_type="application/vnd.apache.parquet",
        )
        resp = _to_response(meta)
        assert resp.structure == "structured"
        assert resp.mime_type == "application/vnd.apache.parquet"

    def test_response_includes_provenance(self):
        """Structured provenance object is present with source, lineage, and context."""
        meta = WorkspaceObjectMeta(
            id="prov-test",
            workspace_id="ws-1",
            structure=DataStructure.STRUCTURED,
            source="roots-geospatial-esri",
            title="Prov Test",
            location="s3://b/k",
            status=DatasetStatus.COMPLETE,
            parent_dataset_ids=["parent-1", "parent-2"],
            transformation="buffer_500m",
            query_timestamp="2026-04-13T12:00:00Z",
        )
        resp = _to_response(meta)
        assert resp.provenance is not None
        assert resp.provenance.source == "roots-geospatial-esri"
        assert resp.provenance.parent_ids == ["parent-1", "parent-2"]
        assert resp.provenance.transformation == "buffer_500m"
        assert resp.provenance.query_timestamp == "2026-04-13T12:00:00Z"
        assert resp.provenance.created_at is not None  # auto-filled by DatasetMetadata

    def test_response_includes_table_format(self):
        """Table format is present in the response."""
        from fangorn.heartwood.enums import TableFormat

        meta = WorkspaceObjectMeta(
            id="fmt-test",
            workspace_id="ws-1",
            structure=DataStructure.STRUCTURED,
            source="test",
            title="Fmt Test",
            location="s3://b/k",
            status=DatasetStatus.COMPLETE,
            table_format=TableFormat.ICEBERG,
        )
        resp = _to_response(meta)
        assert resp.table_format == "iceberg"

    def test_response_backward_compat_without_new_fields(self):
        """WorkspaceObjectMeta without new fields still works — structure defaults."""
        meta = WorkspaceObjectMeta(
            id="legacy-test",
            workspace_id="ws-1",
            structure=DataStructure.STRUCTURED,
            source="test",
            title="Legacy Test",
            location="s3://b/k",
            size=100,
        )
        resp = _to_response(meta)
        # Existing fields still work
        assert resp.id == "legacy-test"
        assert resp.structure == "structured"
        assert resp.title == "Legacy Test"
        assert resp.size == 100
        assert resp.dimensions is None
        assert resp.annotations is None
        # Provenance always populated (source and parent_ids exist on all WorkspaceObjectMeta)
        assert resp.provenance is not None
        assert resp.provenance.source == "test"
        assert resp.provenance.transformation is None
        assert resp.provenance.query_timestamp is None

    def test_response_serializes_to_json(self, client, mock_datastore):
        """Full round-trip: WorkspaceObjectMeta with metadata → JSON response."""
        from fangorn.heartwood.enums import TableFormat

        meta = WorkspaceObjectMeta(
            id="json-test",
            workspace_id="ws-workspace-1",
            structure=DataStructure.STRUCTURED,
            source="test",
            title="JSON Test",
            location="s3://b/k",
            status=DatasetStatus.COMPLETE,
            table_format=TableFormat.ICEBERG,
            mime_type="application/vnd.apache.parquet",
            dimensions=Dimensions(
                tabular=TabularInfo(
                    columns=[{"name": "id", "type": "int64"}],
                    identity_column="id",
                ),
                spatial=SpatialInfo(
                    crs="EPSG:4326",
                    extent=[-1.0, -1.0, 1.0, 1.0],
                    geometry_column="geom",
                    query_extent="POLYGON((-1 -1,1 -1,1 1,-1 1,-1 -1))",
                ),
            ),
            annotations=[Annotation(key="topic", value="test")],
            transformation="spatial_join",
            query_timestamp="2026-04-13T12:00:00Z",
        )
        mock_datastore.get_meta_hydrated.return_value = meta

        response = client.get("/api/v1/datasets/json-test")

        assert response.status_code == 200
        data = response.json()
        assert data["structure"] == "structured"
        assert data["table_format"] == "iceberg"
        assert data["mime_type"] == "application/vnd.apache.parquet"
        assert "columns" not in data
        assert data["dimensions"]["tabular"]["columns"] == [
            {"name": "id", "type": "int64"}
        ]
        assert data["dimensions"]["tabular"]["identity_column"] == "id"
        assert data["dimensions"]["spatial"]["crs"] == "EPSG:4326"
        assert data["dimensions"]["spatial"]["geometry_column"] == "geom"
        assert (
            data["dimensions"]["spatial"]["query_extent"]
            == "POLYGON((-1 -1,1 -1,1 1,-1 1,-1 -1))"
        )
        assert data["dimensions"]["temporal"] is None
        assert data["annotations"] == [
            {"key": "topic", "value": "test", "metadata": None}
        ]
        assert "capabilities" not in data
        assert data["provenance"]["source"] == "test"
        assert data["provenance"]["transformation"] == "spatial_join"
        assert data["provenance"]["query_timestamp"] == "2026-04-13T12:00:00Z"


class TestUpdateDatasetAnnotations:
    """PATCH /datasets/{id}/annotations — atomic annotation merge."""

    def test_merge_annotations_200(self, client, mock_datastore, sample_dataset_meta):
        """Successful annotation merge returns 200 with updated meta."""
        sample_dataset_meta.annotations = [Annotation(key="tag", value="merged")]
        mock_datastore.merge_annotations.return_value = sample_dataset_meta

        response = client.patch(
            "/api/v1/datasets/test-dataset/annotations",
            json={"annotations": [{"key": "tag", "value": "merged"}]},
        )
        assert response.status_code == 200
        mock_datastore.merge_annotations.assert_called_once()

    def test_merge_annotations_404_not_found(self, client, mock_datastore):
        """Returns 404 when dataset doesn't exist."""
        mock_datastore.merge_annotations.return_value = None

        response = client.patch(
            "/api/v1/datasets/missing/annotations",
            json={"annotations": [{"key": "tag", "value": "v"}]},
        )
        assert response.status_code == 404

    def test_immutable_namespace_rejected_422(self, client, mock_datastore):
        """Immutable namespace annotations are rejected with 422."""
        response = client.patch(
            "/api/v1/datasets/test-dataset/annotations",
            json={"annotations": [{"key": "system:internal", "value": "hack"}]},
        )
        assert response.status_code == 422
        assert "immutable" in response.json()["detail"].lower()


class TestDatasetGCEndpoint:
    """POST /datasets/gc — service-principal-only platform maintenance sweep."""

    def test_non_service_principal_rejected_403(self, client, mock_datastore):
        """A user principal (default context) must be denied — this is a
        cross-workspace delete, guarded to service principals only."""
        response = client.post("/api/v1/datasets/gc")
        assert response.status_code == 403
        # Guard rejects BEFORE touching the datastore.
        mock_datastore.gc_stale_datasets.assert_not_called()

    def test_service_principal_runs_sweep(
        self, mock_datastore, mock_duckdb_pool, mock_warden_client
    ):
        """A service principal invokes the sweep and the body reflects the
        candidates/deleted/failed counts."""
        service_ctx = RequestContext(
            principal_id="service:reaper",
            principal_type="service",
            workspace_id="system",
            auth_token="svc-token",
        )
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.datastore = mock_datastore
        app.state.duckdb_pool = mock_duckdb_pool
        app.state.warden = mock_warden_client
        app.dependency_overrides[get_request_context] = lambda: service_ctx

        mock_datastore.gc_stale_datasets = AsyncMock(
            return_value=DatasetGCResult(candidates=5, deleted=4, failed=1)
        )
        svc_client = TestClient(app)

        response = svc_client.post("/api/v1/datasets/gc?older_than_days=30&limit=50")

        assert response.status_code == 200
        assert response.json() == {"candidates": 5, "deleted": 4, "failed": 1}
        mock_datastore.gc_stale_datasets.assert_awaited_once_with(
            older_than_days=30, limit=50
        )
