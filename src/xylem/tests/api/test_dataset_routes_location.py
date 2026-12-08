"""Regression tests: dataset read routes confine stored locations.

``/datasets/{id}/data``, ``/data/arrow`` and ``/schema`` turn the catalogued
location into a DuckDB read. A stored location outside the dataset's own
workspace prefix in the datastore bucket — a row written before registration
validated locations, or tampered metadata — must be refused before DuckDB sees
it, whatever grant the caller holds.
"""

from unittest.mock import AsyncMock, MagicMock

import pandas as pd
import pyarrow as pa
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.heartwood import RequestContext
from fangorn.heartwood.enums import DatasetStatus, DataStructure, TableFormat
from fangorn.warden.client import get_request_context
from fangorn.xylem.api.rest.routes.datasets import router
from fangorn.xylem.domain.models import WorkspaceObjectMeta

BUCKET = "fangorn-datastore"
WORKSPACE = "ws-alpha"
OTHER_WORKSPACE = "ws-beta"
OWN_LOCATION = f"s3://{BUCKET}/xylem/{WORKSPACE}/test/ds-1.parquet"

FOREIGN_LOCATIONS = [
    f"s3://{BUCKET}/xylem/{OTHER_WORKSPACE}/test/data.parquet",
    f"s3://some-other-bucket/xylem/{WORKSPACE}/test/data.parquet",
    f"s3://{BUCKET}/xylem/{WORKSPACE}/../{OTHER_WORKSPACE}/data.parquet",
    f"s3://{BUCKET}/xylem/*/test/*.parquet",
]
FOREIGN_IDS = [
    "other-workspace-prefix",
    "other-bucket",
    "traversal",
    "glob-across-workspaces",
]

READ_PATHS = [
    "/api/v1/datasets/ds-1/data",
    "/api/v1/datasets/ds-1/data/arrow",
    "/api/v1/datasets/ds-1/schema",
]


@pytest.fixture
def datastore():
    ds = AsyncMock()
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
    app.include_router(router, prefix="/api/v1")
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
    )
    app.dependency_overrides[get_request_context] = lambda: context
    return TestClient(app, raise_server_exceptions=False)


def _meta(
    location: str = OWN_LOCATION, workspace_id: str = WORKSPACE
) -> WorkspaceObjectMeta:
    return WorkspaceObjectMeta(
        id="ds-1",
        workspace_id=workspace_id,
        source="test",
        structure=DataStructure.STRUCTURED,
        table_format=TableFormat.PARQUET,
        status=DatasetStatus.COMPLETE,
        location=location,
    )


def _rows_for(path: str) -> pd.DataFrame | pa.Table:
    rows = pd.DataFrame({
        "column_name": ["name"],
        "column_type": ["VARCHAR"],
        "name": ["row"],
    })
    # The Arrow route serializes a pyarrow Table; the others read a frame.
    return pa.Table.from_pandas(rows) if path.endswith("/arrow") else rows


class TestDatasetReadsValidateStoredLocation:
    @pytest.mark.parametrize("path", READ_PATHS)
    @pytest.mark.parametrize("location", FOREIGN_LOCATIONS, ids=FOREIGN_IDS)
    def test_stored_location_outside_workspace_is_not_read(
        self, client, datastore, duckdb_pool, path, location
    ):
        datastore.get_meta.return_value = _meta(location)
        duckdb_pool.query.return_value = _rows_for(path)
        response = client.get(path)
        assert response.status_code == 403, (
            f"GET {path} with stored location {location} returned "
            f"{response.status_code}"
        )
        assert "Location denied" in response.json()["detail"]
        duckdb_pool.query.assert_not_called()

    @pytest.mark.parametrize("path", READ_PATHS)
    def test_stored_location_inside_workspace_is_read(
        self, client, datastore, duckdb_pool, path
    ):
        datastore.get_meta.return_value = _meta()
        duckdb_pool.query.return_value = _rows_for(path)
        response = client.get(path)
        assert response.status_code == 200, response.text
        duckdb_pool.query.assert_awaited()
