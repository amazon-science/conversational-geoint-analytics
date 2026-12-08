"""Tests for the /api/v1/object CRUD endpoints."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pandas as pd
import pyarrow as pa
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.heartwood import RequestContext
from fangorn.heartwood.enums import DatasetStatus, DataStructure
from fangorn.heartwood.models.annotation import Annotation
from fangorn.heartwood.models.dimensions import Dimensions, SpatialInfo
from fangorn.warden.client import get_request_context
from fangorn.xylem.api.rest.routes import objects


@pytest.fixture
def mock_datastore():
    ds = AsyncMock()
    ds.metadata = AsyncMock()
    ds.handler = MagicMock()
    ds.handler.bucket = "bucket"
    ds.handler.prefix = "xylem"
    ds.handler.generate_presigned_put_url = AsyncMock()
    return ds


@pytest.fixture
def mock_duckdb_pool():
    return AsyncMock()


@pytest.fixture
def mock_request_context():
    return RequestContext(
        principal_id="user-123",
        principal_type="user",
        workspace_id="ws-test-123",
        auth_token="test-token",
        scopes=["read", "write", "execute"],
    )


@pytest.fixture
def mock_warden():
    warden = MagicMock()
    warden.check_resource_permission = AsyncMock(
        return_value=MagicMock(authorized=True)
    )
    return warden


@pytest.fixture
def app(mock_datastore, mock_duckdb_pool, mock_request_context, mock_warden):
    application = FastAPI()
    application.include_router(objects.router, prefix="/api/v1")
    application.state.datastore = mock_datastore
    application.state.duckdb_pool = mock_duckdb_pool
    application.state.warden = mock_warden
    application.dependency_overrides[get_request_context] = lambda: mock_request_context

    @application.middleware("http")
    async def authenticate(request, call_next):
        request.state.auth_context = mock_request_context
        return await call_next(request)

    return application


@pytest.fixture
def client(app):
    return TestClient(app, raise_server_exceptions=False)


def _make_mock_meta(
    id="ds-1",
    workspace_id="ws-test-123",
    source="test",
    structure=DataStructure.STRUCTURED,
    status_val=DatasetStatus.COMPLETE,
    title="Test Dataset",
    description=None,
    size=100,
    location="s3://bucket/xylem/ws-test-123/test/key.parquet",
    is_spatial=False,
    is_temporal=False,
    is_queryable=True,
    table_name="test_dataset",
    **kwargs,
):
    """Factory for mock metadata objects."""
    meta = MagicMock()
    meta.id = id
    meta.workspace_id = workspace_id
    meta.source = source
    meta.structure = structure
    meta.status = status_val
    meta.progress = 1.0
    meta.title = title
    meta.description = description
    meta.size = size
    meta.location = location
    meta.data_expired = kwargs.get("data_expired", False)
    meta.error_message = kwargs.get("error_message", None)
    meta.is_spatial = is_spatial
    meta.is_temporal = is_temporal
    meta.is_queryable = is_queryable
    meta.table_name = table_name
    meta.table_format = kwargs.get("table_format", None)
    meta.fill_pattern = kwargs.get("fill_pattern", None)
    meta.mime_type = kwargs.get("mime_type", None)
    meta.language = kwargs.get("language", None)
    meta.dimensions = kwargs.get("dimensions", None)
    meta.annotations = kwargs.get("annotations", None)
    meta.parent_dataset_ids = kwargs.get("parent_dataset_ids", [])
    meta.transformation = kwargs.get("transformation", None)
    meta.created_at = kwargs.get("created_at", None)
    meta.query_timestamp = kwargs.get("query_timestamp", None)
    return meta


class TestListObjects:
    def test_list_objects_returns_paginated(self, client, mock_datastore):
        mock_datastore.list_keyset.return_value = (
            [
                _make_mock_meta(id="ds-1", title="First"),
                _make_mock_meta(id="ds-2", title="Second"),
            ],
            None,
        )

        response = client.get("/api/v1/object")
        assert response.status_code == 200
        data = response.json()
        assert len(data["items"]) == 2
        assert data["has_more"] is False
        assert data["next_cursor"] is None

    def test_list_objects_pagination(self, client, mock_datastore):
        # The store owns the limit+1 probe, so it reports "more" by handing back
        # a resume key rather than an over-long page.
        mock_datastore.list_keyset.return_value = (
            [_make_mock_meta(id=f"ds-{i}") for i in range(10)],
            (datetime(2026, 8, 14, 12, 0, tzinfo=timezone.utc), "ds-9"),
        )

        response = client.get("/api/v1/object?limit=10")
        assert response.status_code == 200
        data = response.json()
        assert len(data["items"]) == 10
        assert data["has_more"] is True
        assert data["next_cursor"] is not None
        # The page size reaches the store unmodified — no +1 leaking to clients.
        assert mock_datastore.list_keyset.call_args.kwargs["limit"] == 10

    def test_list_objects_resumes_from_the_cursor_it_issued(
        self, client, mock_datastore
    ):
        # Round-trip: the cursor a page hands out must decode back to the key the
        # store asked to resume from. An offset cursor could not do this — it
        # named a position, so rows created between the two reads shifted it.
        key = (datetime(2026, 8, 14, 12, 0, tzinfo=timezone.utc), "ds-9")
        mock_datastore.list_keyset.return_value = (
            [_make_mock_meta(id="ds-1")],
            key,
        )
        first = client.get("/api/v1/object?limit=1")
        cursor = first.json()["next_cursor"]

        mock_datastore.list_keyset.return_value = (
            [_make_mock_meta(id="ds-10")],
            None,
        )
        second = client.get(f"/api/v1/object?limit=1&cursor={cursor}")

        assert second.status_code == 200
        assert mock_datastore.list_keyset.call_args.kwargs["after"] == key

    def test_list_objects_rejects_a_malformed_cursor(self, client, mock_datastore):
        # Falling back to the first page would append duplicates to whatever the
        # scrolling client already holds, so this must fail loudly.
        response = client.get("/api/v1/object?cursor=not-a-real-cursor")

        assert response.status_code == 400
        assert "cursor" in response.json()["detail"]
        mock_datastore.list_keyset.assert_not_called()

    def test_list_objects_filter_by_source(self, client, mock_datastore):
        # source/structure filtering happens in SQL: the route passes the filter
        # to the store, which returns only matching rows — instead of fetching
        # the whole workspace and filtering in Python. Mock simulates SQL
        # filtering; we also assert the filter was forwarded.
        all_rows = [
            _make_mock_meta(id="ds-1", source="ingest"),
            _make_mock_meta(id="ds-2", source="tool"),
        ]

        async def _page(_ws, *, source=None, structure=None, **_kw):
            return [r for r in all_rows if source is None or r.source == source], None

        mock_datastore.list_keyset.side_effect = _page

        response = client.get("/api/v1/object?source=ingest")
        assert response.status_code == 200
        data = response.json()
        assert len(data["items"]) == 1
        assert data["items"][0]["source"] == "ingest"
        assert mock_datastore.list_keyset.call_args.kwargs["source"] == "ingest"

    def test_list_objects_filter_by_structure(self, client, mock_datastore):
        all_rows = [
            _make_mock_meta(id="ds-1", structure=DataStructure.STRUCTURED),
            _make_mock_meta(id="ds-2", structure=DataStructure.UNSTRUCTURED),
        ]

        async def _page(_ws, *, source=None, structure=None, **_kw):
            return [
                r
                for r in all_rows
                if structure is None or (r.structure and r.structure.value == structure)
            ], None

        mock_datastore.list_keyset.side_effect = _page

        response = client.get("/api/v1/object?structure=structured")
        assert response.status_code == 200
        data = response.json()
        assert len(data["items"]) == 1
        assert mock_datastore.list_keyset.call_args.kwargs["structure"] == "structured"

    def test_list_objects_empty_workspace(self, client, mock_datastore):
        mock_datastore.list_keyset.return_value = ([], None)

        response = client.get("/api/v1/object")
        assert response.status_code == 200
        data = response.json()
        assert data["items"] == []
        assert data["has_more"] is False


class TestGetObject:
    def test_get_object_found(self, client, mock_datastore):
        mock_datastore.get_meta_hydrated.return_value = _make_mock_meta(
            id="ds-1", title="My Object"
        )

        response = client.get("/api/v1/object/ds-1")
        assert response.status_code == 200
        data = response.json()
        assert data["id"] == "ds-1"
        assert data["title"] == "My Object"
        # Consumers derive queryability from structure — no wire booleans.
        assert "capabilities" not in data
        assert data["structure"] == "structured"

    def test_get_object_carries_query_timestamp(self, client, mock_datastore):
        """Provenance matches /datasets: the query time is not dropped."""
        mock_datastore.get_meta_hydrated.return_value = _make_mock_meta(
            id="ds-1", query_timestamp="2026-10-19T12:00:00Z"
        )

        response = client.get("/api/v1/object/ds-1")

        assert response.status_code == 200
        provenance = response.json()["provenance"]
        assert provenance["query_timestamp"] == "2026-10-19T12:00:00Z"

    def test_get_object_not_found(self, client, mock_datastore):
        mock_datastore.get_meta_hydrated.return_value = None

        response = client.get("/api/v1/object/nonexistent")
        assert response.status_code == 404

    def test_get_object_spatial_capabilities(self, client, mock_datastore):
        meta = _make_mock_meta(
            id="spatial-1",
            is_spatial=True,
            dimensions=Dimensions(
                spatial=SpatialInfo(extent=[-122.5, 37.7, -122.4, 37.8])
            ),
        )
        mock_datastore.get_meta_hydrated.return_value = meta

        response = client.get("/api/v1/object/spatial-1")
        assert response.status_code == 200
        data = response.json()
        # Spatialness ships as the dimension itself, not a derived boolean.
        assert data["dimensions"]["spatial"]["extent"] == [-122.5, 37.7, -122.4, 37.8]


class TestCreateObject:
    def test_create_document_object(self, client, mock_datastore):
        mock_datastore.put_document.return_value = _make_mock_meta(
            id="doc-1",
            structure=DataStructure.UNSTRUCTURED,
            title="Test Doc",
            mime_type="text/markdown",
        )

        response = client.post(
            "/api/v1/object",
            json={
                "id": "doc-1",
                "source": "test",
                "content": "# Hello World",
                "title": "Test Doc",
                "structure": "unstructured",
                "mime_type": "text/markdown",
            },
        )
        assert response.status_code == 201
        data = response.json()
        assert data["id"] == "doc-1"
        mock_datastore.put_document.assert_called_once()

    def test_create_structured_object(self, client, mock_datastore):
        mock_obj = MagicMock()
        mock_obj.meta = _make_mock_meta(id="data-1", title="Structured Data")
        mock_datastore.put.return_value = mock_obj

        response = client.post(
            "/api/v1/object",
            json={
                "id": "data-1",
                "source": "ingest",
                "title": "Structured Data",
                "data": [{"name": "A", "value": 1}, {"name": "B", "value": 2}],
            },
        )
        assert response.status_code == 201
        mock_datastore.put.assert_called_once()

    def test_create_object_with_explicit_unstructured_but_no_content(
        self, client, mock_datastore
    ):
        mock_datastore.put_document.return_value = _make_mock_meta(
            id="empty-doc", structure=DataStructure.UNSTRUCTURED
        )

        response = client.post(
            "/api/v1/object",
            json={
                "id": "empty-doc",
                "source": "test",
                "structure": "unstructured",
                "title": "Empty",
            },
        )
        assert response.status_code == 201


class TestRegisterObject:
    def test_register_external_object(self, client, mock_datastore):
        mock_datastore.register_external.return_value = _make_mock_meta(
            id="ext-1",
            source="flink-ingest",
            location="s3://bucket/xylem/ws-test-123/flink-ingest/**/*.parquet",
        )

        response = client.post(
            "/api/v1/object/register",
            json={
                "id": "ext-1",
                "source": "flink-ingest",
                "location": "s3://bucket/xylem/ws-test-123/flink-ingest/**/*.parquet",
                "table_format": "parquet",
            },
        )
        assert response.status_code == 201
        data = response.json()
        assert data["id"] == "ext-1"

    def test_register_invalid_location(self, client):
        response = client.post(
            "/api/v1/object/register",
            json={
                "id": "bad-1",
                "source": "test",
                "location": "/local/path/data.parquet",
                "table_format": "parquet",
            },
        )
        assert response.status_code == 422

    def test_register_with_dimensions(self, client, mock_datastore):
        mock_datastore.register_external.return_value = _make_mock_meta(
            id="spatial-ext",
            is_spatial=True,
            dimensions=Dimensions(spatial=SpatialInfo(extent=[0, 0, 1, 1])),
        )

        response = client.post(
            "/api/v1/object/register",
            json={
                "id": "spatial-ext",
                "source": "ingest",
                "location": "s3://bucket/xylem/ws-test-123/ingest/geo.parquet",
                "table_format": "parquet",
                "dimensions": {"spatial": {"extent": [0, 0, 1, 1]}},
            },
        )
        assert response.status_code == 201


class TestGetObjectData:
    def test_get_tabular_data(self, client, mock_datastore, mock_duckdb_pool):
        meta = _make_mock_meta(id="ds-1", is_spatial=False)
        mock_datastore.get_meta.return_value = meta

        # A non-spatial object never probes for geometry, so this is its only
        # query — the same shape the sibling dataset route's tests use.
        result_df = pd.DataFrame({"name": ["Alice", "Bob"], "score": [95, 87]})
        mock_duckdb_pool.query.return_value = result_df

        response = client.get("/api/v1/object/ds-1/data")
        assert response.status_code == 200
        data = response.json()
        assert data["object_id"] == "ds-1"
        assert data["is_spatial"] is False
        assert len(data["data"]) == 2
        assert data["pagination"]["count"] == 2

    def test_get_spatial_data_as_geojson(
        self, client, mock_datastore, mock_duckdb_pool
    ):
        meta = _make_mock_meta(id="geo-1", is_spatial=True)
        mock_datastore.get_meta.return_value = meta

        native_geometry = pd.DataFrame({"column_type": ["GEOMETRY"]})
        result_df = pd.DataFrame({
            "name": ["Point A"],
            "geometry": ['{"type": "Point", "coordinates": [-122.4, 37.8]}'],
        })
        mock_duckdb_pool.query.side_effect = [native_geometry, result_df]

        response = client.get("/api/v1/object/geo-1/data")
        assert response.status_code == 200
        data = response.json()
        assert data["is_spatial"] is True
        assert data["data"]["type"] == "FeatureCollection"
        assert len(data["data"]["features"]) == 1
        assert data["data"]["features"][0]["geometry"]["type"] == "Point"

    def test_a_non_spatial_object_does_not_pay_for_the_geometry_probe(
        self, client, mock_datastore, mock_duckdb_pool
    ):
        """The common case is a plain table; probing it is a wasted round-trip.

        The sibling dataset route gates its probe the same way, so this also
        keeps the two from diverging.
        """
        meta = _make_mock_meta(id="flat-1", is_spatial=False)
        mock_datastore.get_meta.return_value = meta
        mock_duckdb_pool.query.return_value = pd.DataFrame({"name": ["Alice"]})

        response = client.get("/api/v1/object/flat-1/data")
        assert response.status_code == 200, response.text
        assert mock_duckdb_pool.query.await_count == 1, (
            "a non-spatial object issued more than the one data query"
        )

    def test_coordinate_only_object_gets_synthesized_points(
        self, client, mock_datastore, mock_duckdb_pool
    ):
        """A spatial object without geometry must not run the geometry SQL.

        Its coordinates are plain columns, so ``ST_AsGeoJSON(geometry)`` would
        binder-error and surface as a 500; the point is synthesized per row
        instead, keeping the shape the reported ``is_spatial`` promises.
        """
        meta = _make_mock_meta(
            id="latlon-1",
            is_spatial=True,
            dimensions=Dimensions(
                spatial=SpatialInfo(
                    latitude_column="latitude", longitude_column="longitude"
                )
            ),
        )
        mock_datastore.get_meta.return_value = meta
        no_geometry = pd.DataFrame({"column_type": []})
        rows = pd.DataFrame({
            "mmsi": [503327737],
            "latitude": [-20.6],
            "longitude": [115.6],
        })
        mock_duckdb_pool.query.side_effect = [no_geometry, rows]

        response = client.get("/api/v1/object/latlon-1/data")
        assert response.status_code == 200, response.text
        sql = mock_duckdb_pool.query.await_args.kwargs["sql"]
        assert "ST_AsGeoJSON" not in sql, (
            "the object carries no geometry column for that SQL to read"
        )
        feature = response.json()["data"]["features"][0]
        assert feature["geometry"] == {"type": "Point", "coordinates": [115.6, -20.6]}

    def test_coordinate_only_object_skips_the_geometry_sql_on_the_arrow_path(
        self, client, mock_datastore, mock_duckdb_pool
    ):
        """The arrow endpoint took the same gate change and needs the same guard.

        Gating on ``is_spatial`` would run ``ST_X(ST_Centroid(geometry))``
        against an object with no geometry column — a binder error surfacing as a
        500, which is what the JSON test above pins for its own branch. The map
        falls back to the synthesized-point GeoJSON for such an object, so the
        miss is a slow path, not a blank map.
        """
        meta = _make_mock_meta(
            id="latlon-arrow-1",
            is_spatial=True,
            dimensions=Dimensions(
                spatial=SpatialInfo(
                    latitude_column="latitude", longitude_column="longitude"
                )
            ),
        )
        mock_datastore.get_meta.return_value = meta
        no_geometry = pd.DataFrame({"column_type": []})
        rows = pa.table({"latitude": [-20.6], "longitude": [115.6]})
        mock_duckdb_pool.query.side_effect = [no_geometry, rows]

        response = client.get("/api/v1/object/latlon-arrow-1/data/arrow")
        assert response.status_code == 200, response.text
        sql = mock_duckdb_pool.query.await_args.kwargs["sql"]
        for geometry_sql in ("ST_Centroid", "ST_X", "ST_AsGeoJSON"):
            assert geometry_sql not in sql, (
                f"{geometry_sql} reads a geometry column this object does not have"
            )

    def test_get_data_not_found(self, client, mock_datastore):
        mock_datastore.get_meta.return_value = None

        response = client.get("/api/v1/object/nonexistent/data")
        assert response.status_code == 404

    def test_get_data_expired_object(self, client, mock_datastore):
        meta = _make_mock_meta(id="expired-1", data_expired=True)
        mock_datastore.get_meta.return_value = meta

        response = client.get("/api/v1/object/expired-1/data")
        assert response.status_code == 404

    def test_get_arrow_data_expired_object(
        self, client, mock_datastore, mock_duckdb_pool
    ):
        meta = _make_mock_meta(id="expired-1", data_expired=True)
        mock_datastore.get_meta.return_value = meta

        response = client.get("/api/v1/object/expired-1/data/arrow")

        assert response.status_code == 404
        mock_duckdb_pool.query.assert_not_called()

    def test_get_data_no_location(self, client, mock_datastore):
        meta = _make_mock_meta(id="pending-1", location=None)
        mock_datastore.get_meta.return_value = meta

        response = client.get("/api/v1/object/pending-1/data")
        assert response.status_code == 400

    def test_get_document_content(self, client, mock_datastore):
        meta = _make_mock_meta(
            id="doc-1",
            structure=DataStructure.UNSTRUCTURED,
            mime_type="text/markdown",
        )
        mock_datastore.get_meta.return_value = meta
        mock_datastore.get_document_content.return_value = "# Hello World"

        response = client.get("/api/v1/object/doc-1/data")
        assert response.status_code == 200
        data = response.json()
        assert data["data"]["content"] == "# Hello World"

    def test_get_blob_content_returns_415(self, client, mock_datastore):
        # BLOBs are opaque binary — refuse with 415 (naming the location)
        # rather than returning a null content payload.
        meta = _make_mock_meta(
            id="cog-1",
            structure=DataStructure.BLOB,
            mime_type="image/tiff",
            location="s3://bucket/xylem/ws/roots-geospatial-stac/cog-1.tiff",
        )
        mock_datastore.get_meta.return_value = meta

        response = client.get("/api/v1/object/cog-1/data")
        assert response.status_code == 415
        detail = response.json()["detail"]
        assert "image/tiff" in detail
        assert "s3://bucket/xylem/ws/roots-geospatial-stac/cog-1.tiff" in detail
        # A BLOB must never hit the text-decode path.
        mock_datastore.get_document_content.assert_not_called()

    def test_get_data_with_pagination(self, client, mock_datastore, mock_duckdb_pool):
        meta = _make_mock_meta(id="ds-1", is_spatial=False)
        mock_datastore.get_meta.return_value = meta

        result_df = pd.DataFrame({"x": range(5)})
        mock_duckdb_pool.query.return_value = result_df

        response = client.get("/api/v1/object/ds-1/data?limit=5&offset=10")
        assert response.status_code == 200
        data = response.json()
        assert data["pagination"]["limit"] == 5
        assert data["pagination"]["offset"] == 10


class TestGetObjectSchema:
    def test_get_schema_success(self, client, mock_datastore, mock_duckdb_pool):
        meta = _make_mock_meta(id="ds-schema")
        mock_datastore.get_meta.return_value = meta

        schema_df = pd.DataFrame({
            "column_name": ["id", "name", "geometry"],
            "column_type": ["INTEGER", "VARCHAR", "GEOMETRY"],
            "null": ["YES", "YES", "YES"],
        })
        mock_duckdb_pool.query.return_value = schema_df

        response = client.get("/api/v1/object/ds-schema/schema")
        assert response.status_code == 200
        data = response.json()
        assert data["object_id"] == "ds-schema"
        assert len(data["columns"]) == 3
        assert data["geometry_column"] == "geometry"

    def test_get_schema_not_found(self, client, mock_datastore):
        mock_datastore.get_meta.return_value = None
        response = client.get("/api/v1/object/nope/schema")
        assert response.status_code == 404

    def test_get_schema_expired_object(self, client, mock_datastore, mock_duckdb_pool):
        meta = _make_mock_meta(id="expired-1", data_expired=True)
        mock_datastore.get_meta.return_value = meta

        response = client.get("/api/v1/object/expired-1/schema")

        assert response.status_code == 404
        mock_duckdb_pool.query.assert_not_called()

    def test_get_schema_no_location(self, client, mock_datastore):
        meta = _make_mock_meta(id="no-loc", location=None)
        mock_datastore.get_meta.return_value = meta
        response = client.get("/api/v1/object/no-loc/schema")
        assert response.status_code == 400

    def test_get_schema_no_geometry(self, client, mock_datastore, mock_duckdb_pool):
        meta = _make_mock_meta(id="tabular")
        mock_datastore.get_meta.return_value = meta

        schema_df = pd.DataFrame({
            "column_name": ["id", "name"],
            "column_type": ["INTEGER", "VARCHAR"],
            "null": ["YES", "NO"],
        })
        mock_duckdb_pool.query.return_value = schema_df

        response = client.get("/api/v1/object/tabular/schema")
        assert response.status_code == 200
        data = response.json()
        assert data["geometry_column"] is None
        assert data["columns"][1]["nullable"] is False


class TestPatchObject:
    def test_patch_annotations(self, client, mock_datastore):
        existing_meta = _make_mock_meta(id="ds-1", annotations=[])
        mock_datastore.get_meta.return_value = existing_meta
        mock_datastore.merge_annotations.return_value = _make_mock_meta(
            id="ds-1",
            annotations=[Annotation(key="tag", value="important")],
        )

        response = client.patch(
            "/api/v1/object/ds-1",
            json={"annotations": [{"key": "tag", "value": "important"}]},
        )
        assert response.status_code == 200
        mock_datastore.merge_annotations.assert_called_once()

    def test_patch_immutable_annotation_rejected(self, client, mock_datastore):
        mock_datastore.get_meta.return_value = _make_mock_meta(
            id="ds-1", annotations=[]
        )

        response = client.patch(
            "/api/v1/object/ds-1",
            json={"annotations": [{"key": "system:internal", "value": "hack"}]},
        )
        assert response.status_code == 422

    def test_patch_dimensions(self, client, mock_datastore):
        mock_datastore.get_meta.return_value = _make_mock_meta(id="ds-1")
        mock_datastore.update_dimensions.return_value = _make_mock_meta(id="ds-1")

        response = client.patch(
            "/api/v1/object/ds-1",
            json={"dimensions": {"spatial": {"extent": [0, 0, 1, 1]}}},
        )
        assert response.status_code == 200

    def test_patch_dimensions_declares_timestamp_column(self, client, mock_datastore):
        mock_datastore.get_meta.return_value = _make_mock_meta(id="ds-1")
        mock_datastore.update_dimensions.return_value = _make_mock_meta(id="ds-1")

        response = client.patch(
            "/api/v1/object/ds-1",
            json={"dimensions": {"temporal": {"timestamp_column": "ts"}}},
        )
        assert response.status_code == 200
        patch = mock_datastore.update_dimensions.call_args.args[2]
        assert patch.temporal.timestamp_column == "ts"

    def test_patch_dimensions_value_error(self, client, mock_datastore):
        mock_datastore.get_meta.return_value = _make_mock_meta(id="ds-1")
        mock_datastore.update_dimensions.side_effect = ValueError(
            "Cannot patch temporal dimension"
        )

        response = client.patch(
            "/api/v1/object/ds-1",
            json={"dimensions": {"temporal": {"start": "2024-01-01"}}},
        )
        assert response.status_code == 422

    def test_patch_not_found(self, client, mock_datastore):
        mock_datastore.get_meta.return_value = None

        response = client.patch(
            "/api/v1/object/nope",
            json={"annotations": [{"key": "tag", "value": "x"}]},
        )
        assert response.status_code == 404


class TestDeleteObject:
    def test_delete_success(self, client, mock_datastore):
        mock_datastore.delete.return_value = True

        response = client.delete("/api/v1/object/ds-1")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "deleted"
        assert data["object_id"] == "ds-1"

    def test_delete_not_found(self, client, mock_datastore):
        mock_datastore.delete.return_value = False

        response = client.delete("/api/v1/object/nonexistent")
        assert response.status_code == 404


class TestSearchObjects:
    def test_search_with_query(self, client, mock_datastore):
        mock_datastore.metadata.search_datasets.return_value = [
            (_make_mock_meta(id="ds-1", title="Earthquake Data"), 0.95),
            (_make_mock_meta(id="ds-2", title="Seismic Monitor"), 0.72),
        ]

        response = client.post(
            "/api/v1/object/search",
            json={"query": "earthquake"},
        )
        assert response.status_code == 200
        data = response.json()
        assert len(data["items"]) == 2
        assert data["items"][0]["relevance_score"] == 0.95

    def test_search_empty_results(self, client, mock_datastore):
        mock_datastore.metadata.search_datasets.return_value = []

        response = client.post(
            "/api/v1/object/search",
            json={"query": "xyznonexistent"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["items"] == []

    def test_search_browse_mode(self, client, mock_datastore):
        mock_datastore.metadata.search_datasets.return_value = [
            (_make_mock_meta(id="ds-1"), 1.0),
        ]

        response = client.post("/api/v1/object/search", json={})
        assert response.status_code == 200

    def test_search_with_filters(self, client, mock_datastore):
        mock_datastore.metadata.search_datasets.return_value = []

        response = client.post(
            "/api/v1/object/search",
            json={
                "query": "vessels",
                "source": "ais-ingest",
                "structure": "structured",
                "limit": 5,
            },
        )
        assert response.status_code == 200
        mock_datastore.metadata.search_datasets.assert_called_once_with(
            workspace_ids=["ws-test-123"],
            query="vessels",
            dataset_type="structured",
            source="ais-ingest",
            limit=6,
            offset=0,
        )

    def test_search_is_scoped_to_the_active_workspace(self, client, mock_datastore):
        """Search reads only the caller's own workspace."""
        mock_datastore.metadata.search_datasets.return_value = []
        response = client.post("/api/v1/object/search", json={"query": "AIS"})
        assert response.status_code == 200
        assert mock_datastore.metadata.search_datasets.call_args.kwargs[
            "workspace_ids"
        ] == ["ws-test-123"]

    def test_search_pagination(self, client, mock_datastore):
        mock_datastore.metadata.search_datasets.return_value = [
            (_make_mock_meta(id=f"ds-{i}"), 0.5) for i in range(6)
        ]

        response = client.post(
            "/api/v1/object/search",
            json={"query": "test", "limit": 5},
        )
        assert response.status_code == 200
        data = response.json()
        assert len(data["items"]) == 5
        assert data["has_more"] is True
        assert data["next_cursor"] is not None


class TestObjectResponseModel:
    def test_response_includes_provenance(self, client, mock_datastore):
        meta = _make_mock_meta(
            id="ds-derived",
            source="catalog-query",
            parent_dataset_ids=["ds-input-1", "ds-input-2"],
            transformation="JOIN on region",
        )
        mock_datastore.get_meta_hydrated.return_value = meta

        response = client.get("/api/v1/object/ds-derived")
        assert response.status_code == 200
        data = response.json()
        assert data["provenance"]["source"] == "catalog-query"
        assert data["provenance"]["parent_ids"] == ["ds-input-1", "ds-input-2"]
        assert data["provenance"]["transformation"] == "JOIN on region"

    def test_response_ships_source_dimensions_not_booleans(
        self, client, mock_datastore
    ):
        from fangorn.heartwood.models.dimensions import TemporalInfo

        meta = _make_mock_meta(
            id="ds-1",
            structure=DataStructure.STRUCTURED,
            is_spatial=False,
            is_temporal=True,
            dimensions=Dimensions(
                spatial=None,
                temporal=TemporalInfo(),
            ),
        )
        mock_datastore.get_meta_hydrated.return_value = meta

        response = client.get("/api/v1/object/ds-1")
        assert response.status_code == 200
        data = response.json()
        # Source dimensions ship; capability booleans do not.
        assert "capabilities" not in data
        assert data["dimensions"]["temporal"] is not None
        assert data["dimensions"]["spatial"] is None


class TestRegisterObjectTabularMapping:
    """POST /object/register — flat tabular fields map into dimensions."""

    _BASE = {
        "id": "obj-1",
        "source": "external",
        "location": "s3://bucket/xylem/ws-test-123/external/obj-1.parquet",
        "table_format": "parquet",
        "structure": "structured",
    }

    def test_flat_columns_and_identity_map_into_tabular(self, client, mock_datastore):
        mock_datastore.register_external.return_value = _make_mock_meta(id="obj-1")

        response = client.post(
            "/api/v1/object/register",
            json={
                **self._BASE,
                "columns": [{"name": "place_id", "type": "string"}],
                "identity_column": "place_id",
            },
        )

        assert response.status_code == 201
        dims = mock_datastore.register_external.call_args.kwargs["dimensions"]
        assert dims.tabular.columns == [{"name": "place_id", "type": "string"}]
        assert dims.tabular.identity_column == "place_id"

    def test_flat_fields_never_clobber_supplied_tabular(self, client, mock_datastore):
        mock_datastore.register_external.return_value = _make_mock_meta(id="obj-1")

        response = client.post(
            "/api/v1/object/register",
            json={
                **self._BASE,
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

    def test_no_tabular_fields_pass_dimensions_through(self, client, mock_datastore):
        mock_datastore.register_external.return_value = _make_mock_meta(id="obj-1")

        response = client.post("/api/v1/object/register", json=self._BASE)

        assert response.status_code == 201
        assert mock_datastore.register_external.call_args.kwargs["dimensions"] is None

    @pytest.mark.parametrize(
        "flat",
        [
            {"columns": [{"name": "place_id", "type": "string"}]},
            {"identity_column": "place_id"},
        ],
        ids=["columns-without-identity", "identity-without-columns"],
    )
    def test_partial_flat_declaration_is_422(self, client, mock_datastore, flat):
        """Whole or absent: half the flat pair never registers an object."""
        response = client.post("/api/v1/object/register", json={**self._BASE, **flat})

        assert response.status_code == 422
        assert "send both or neither" in response.json()["detail"]
        mock_datastore.register_external.assert_not_called()

    def test_identity_absent_from_columns_is_422(self, client, mock_datastore):
        """An identity naming no declared column is not row-addressable."""
        response = client.post(
            "/api/v1/object/register",
            json={
                **self._BASE,
                "columns": [{"name": "place_id", "type": "string"}],
                "identity_column": "missing_id",
            },
        )

        assert response.status_code == 422
        assert "not in columns" in response.json()["detail"]
        mock_datastore.register_external.assert_not_called()
