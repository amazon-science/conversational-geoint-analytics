"""Regression tests: object routes confine S3 locations to the workspace.

Registering an object must apply the same rule as registering an external
dataset: the location has to sit inside the caller's workspace prefix in the
datastore bucket. Reading an object's data, Arrow stream or schema re-checks
the stored location against the object's own workspace (``workspace_read_expr``)
before DuckDB sees it, so a row registered before that rule existed cannot be
used to read another workspace's data through these routes.
"""

from unittest.mock import AsyncMock, MagicMock

import pandas as pd
import pyarrow as pa
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.heartwood import RequestContext
from fangorn.heartwood.enums import DatasetStatus, DataStructure
from fangorn.warden.client import get_request_context
from fangorn.xylem.api.rest.routes import objects

BUCKET = "fangorn-datastore"
WORKSPACE = "ws-alpha"
OTHER_WORKSPACE = "ws-beta"
OWN_LOCATION = f"s3://{BUCKET}/xylem/{WORKSPACE}/test/obj-1.parquet"

FOREIGN_LOCATIONS = [
    f"s3://{BUCKET}/xylem/{OTHER_WORKSPACE}/test/data.parquet",
    f"s3://some-other-bucket/xylem/{WORKSPACE}/test/data.parquet",
    f"s3://{BUCKET}/xylem/{WORKSPACE}/../{OTHER_WORKSPACE}/data.parquet",
    f"s3://{BUCKET}/xylem/*/test/*.parquet",
    f"s3://{BUCKET}/**/{WORKSPACE}/test/data.parquet",
]
FOREIGN_IDS = [
    "other-workspace-prefix",
    "other-bucket",
    "traversal",
    "glob-across-workspaces",
    "glob-before-workspace",
]


@pytest.fixture
def datastore():
    ds = AsyncMock()
    ds.metadata = AsyncMock()
    ds.handler = MagicMock()
    ds.handler.bucket = BUCKET
    ds.handler.prefix = "xylem"
    return ds


@pytest.fixture
def duckdb_pool():
    return AsyncMock()


@pytest.fixture
def client(datastore, duckdb_pool):
    app = FastAPI()
    app.include_router(objects.router, prefix="/api/v1")
    app.state.datastore = datastore
    app.state.duckdb_pool = duckdb_pool
    app.state.warden = MagicMock()
    app.state.warden.check_resource_permission = AsyncMock(
        return_value=MagicMock(authorized=True)
    )
    context = RequestContext(
        principal_id="user-1",
        principal_type="user",
        workspace_id=WORKSPACE,
        auth_token="token",
        scopes=["read", "write", "execute"],
    )
    app.dependency_overrides[get_request_context] = lambda: context

    @app.middleware("http")
    async def authenticate(request, call_next):
        request.state.auth_context = context
        return await call_next(request)

    return TestClient(app, raise_server_exceptions=False)


def _register(client: TestClient, location: str):
    return client.post(
        "/api/v1/object/register",
        json={
            "id": "obj-1",
            "source": "test",
            "location": location,
            "table_format": "parquet",
        },
    )


def _meta(location: str = OWN_LOCATION) -> MagicMock:
    meta = MagicMock()
    meta.id = "obj-1"
    meta.workspace_id = WORKSPACE
    meta.source = "test"
    meta.structure = DataStructure.STRUCTURED
    meta.status = DatasetStatus.COMPLETE
    meta.progress = 1.0
    meta.title = "Object"
    meta.description = None
    meta.size = 1
    meta.location = location
    meta.data_expired = False
    meta.error_message = None
    meta.is_spatial = False
    meta.is_temporal = False
    meta.is_queryable = True
    meta.table_name = "obj_1"
    meta.table_format = None
    meta.fill_pattern = None
    meta.mime_type = None
    meta.language = None
    meta.dimensions = None
    meta.annotations = None
    meta.parent_dataset_ids = []
    meta.transformation = None
    meta.created_at = None
    meta.query_timestamp = None
    return meta


class TestRegisterValidatesLocation:
    @pytest.mark.parametrize("location", FOREIGN_LOCATIONS, ids=FOREIGN_IDS)
    def test_location_outside_workspace_is_rejected(self, client, datastore, location):
        datastore.register_external.return_value = _meta(location)
        response = _register(client, location)
        assert response.status_code == 403, (
            f"registering {location} returned {response.status_code}; object "
            "registration must apply validate_workspace_location"
        )
        assert "Location denied" in response.json()["detail"]
        datastore.register_external.assert_not_called()

    @pytest.mark.parametrize(
        "location",
        [
            OWN_LOCATION,
            f"s3://{BUCKET}/xylem/{WORKSPACE}/test/**/*.parquet",
        ],
        ids=["single-file", "glob-inside-workspace"],
    )
    def test_location_inside_workspace_is_registered(self, client, datastore, location):
        datastore.register_external.return_value = _meta(location)
        response = _register(client, location)
        assert response.status_code == 201
        datastore.register_external.assert_awaited_once()


READ_PATHS = [
    "/api/v1/object/obj-1/data",
    "/api/v1/object/obj-1/data/arrow",
    "/api/v1/object/obj-1/schema",
]


class TestReadsValidateStoredLocation:
    @pytest.mark.parametrize("path", READ_PATHS)
    @pytest.mark.parametrize("location", FOREIGN_LOCATIONS, ids=FOREIGN_IDS)
    def test_stored_location_outside_workspace_is_not_read(
        self, client, datastore, duckdb_pool, path, location
    ):
        datastore.get_meta.return_value = _meta(location)
        duckdb_pool.query.return_value = pd.DataFrame({"name": ["row"]})
        response = client.get(path)
        assert response.status_code == 403, (
            f"GET {path} with stored location {location} returned "
            f"{response.status_code}"
        )
        duckdb_pool.query.assert_not_called()

    @pytest.mark.parametrize("path", READ_PATHS)
    def test_stored_location_inside_workspace_is_read(
        self, client, datastore, duckdb_pool, path
    ):
        datastore.get_meta.return_value = _meta()
        rows = pd.DataFrame({
            "column_name": ["name"],
            "column_type": ["VARCHAR"],
            "name": ["row"],
        })
        # The Arrow route serializes a pyarrow Table; the others read a frame.
        duckdb_pool.query.return_value = (
            pa.Table.from_pandas(rows) if path.endswith("/arrow") else rows
        )
        response = client.get(path)
        assert response.status_code == 200, response.text
        duckdb_pool.query.assert_awaited()
