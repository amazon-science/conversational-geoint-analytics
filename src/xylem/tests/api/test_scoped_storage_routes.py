"""REST reads of workspace data run with the workspace's own credentials.

The dataset and object read routes (``/data``, ``/data/arrow``, ``/schema``)
pass the catalogue row's ``workspace_id`` (always the caller's active
workspace, since a request reads only that one) to every DuckDB query, so a
scoped pool signs with that workspace's reader credentials. When those cannot
be issued the read fails closed with a 503 that names no cause.
"""

from unittest.mock import AsyncMock, MagicMock

import pandas as pd
import pyarrow as pa
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.heartwood import RequestContext
from fangorn.heartwood.enums import DatasetStatus, DataStructure, TableFormat
from fangorn.heartwood.exceptions import (
    SCOPED_STORAGE_UNAVAILABLE_MESSAGE,
    ScopedStorageUnavailableError,
)
from fangorn.warden.client import get_request_context
from fangorn.xylem.api.rest.main import create_app
from fangorn.xylem.api.rest.routes import datasets, objects
from fangorn.xylem.api.rest.routes.datasets import geom_parse_expr
from fangorn.xylem.api.rest.storage_errors import (
    scoped_storage_unavailable_handler,
)
from fangorn.xylem.domain.models import WorkspaceObjectMeta

BUCKET = "fangorn-datastore"
WORKSPACE = "ws-caller"
LOCATION = f"s3://{BUCKET}/xylem/{WORKSPACE}/test/obj-1.parquet"

READ_PATHS = [
    "/api/v1/datasets/obj-1/data",
    "/api/v1/datasets/obj-1/data/arrow",
    "/api/v1/datasets/obj-1/schema",
    "/api/v1/object/obj-1/data",
    "/api/v1/object/obj-1/data/arrow",
    "/api/v1/object/obj-1/schema",
]

SECRET_CAUSE = "AssumeRole on arn:aws:iam::123456789012:role/reader refused"


@pytest.fixture
def datastore():
    ds = AsyncMock()
    ds.handler = MagicMock()
    ds.handler.bucket = BUCKET
    ds.handler.prefix = "xylem"
    ds.get_meta.return_value = _meta()
    return ds


@pytest.fixture
def duckdb_pool():
    return AsyncMock()


@pytest.fixture
def client(datastore, duckdb_pool):
    app = FastAPI()
    app.include_router(datasets.router, prefix="/api/v1")
    app.include_router(objects.router, prefix="/api/v1")
    app.add_exception_handler(
        ScopedStorageUnavailableError, scoped_storage_unavailable_handler
    )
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


def _meta() -> WorkspaceObjectMeta:
    return WorkspaceObjectMeta(
        id="obj-1",
        workspace_id=WORKSPACE,
        source="test",
        structure=DataStructure.STRUCTURED,
        table_format=TableFormat.PARQUET,
        status=DatasetStatus.COMPLETE,
        location=LOCATION,
    )


def _rows_for(path: str) -> pd.DataFrame | pa.Table:
    rows = pd.DataFrame({
        "column_name": ["name"],
        "column_type": ["VARCHAR"],
        "name": ["row"],
    })
    return pa.Table.from_pandas(rows) if path.endswith("/arrow") else rows


class TestReadsRunAsTheWorkspace:
    @pytest.mark.parametrize("path", READ_PATHS)
    def test_every_query_carries_the_workspace(self, client, duckdb_pool, path):
        duckdb_pool.query.return_value = _rows_for(path)

        response = client.get(path)

        assert response.status_code == 200, response.text
        workspaces = {
            call.kwargs.get("workspace_id")
            for call in duckdb_pool.query.await_args_list
        }
        assert workspaces == {WORKSPACE}

    async def test_geometry_probes_carry_the_workspace(self):
        pool = AsyncMock()
        pool.query.side_effect = [
            pd.DataFrame({"column_type": ["VARCHAR"]}),
            pd.DataFrame({"geometry": ["POINT (1 2)"]}),
        ]

        expr = await geom_parse_expr(
            pool, "read_parquet('s3://x')", workspace_id=WORKSPACE
        )

        assert expr == 'ST_GeomFromText("geometry")'
        assert [c.kwargs["workspace_id"] for c in pool.query.await_args_list] == [
            WORKSPACE,
            WORKSPACE,
        ]


class TestUnavailableCredentialsFailClosed:
    @pytest.mark.parametrize("path", READ_PATHS)
    def test_refused_credentials_are_a_generic_503(self, client, duckdb_pool, path):
        duckdb_pool.query.side_effect = ScopedStorageUnavailableError(SECRET_CAUSE)

        response = client.get(path)

        assert response.status_code == 503
        assert response.json() == {"detail": SCOPED_STORAGE_UNAVAILABLE_MESSAGE}
        assert "arn:" not in response.text

    def test_document_content_refusal_is_a_503(self, client, datastore):
        """A route without its own translation falls to the app handler."""
        datastore.get_meta.return_value = _meta().model_copy(
            update={"structure": DataStructure.UNSTRUCTURED}
        )
        datastore.get_document_content.side_effect = ScopedStorageUnavailableError(
            SECRET_CAUSE
        )

        response = client.get("/api/v1/datasets/obj-1/content")

        assert response.status_code == 503
        assert response.json() == {"detail": SCOPED_STORAGE_UNAVAILABLE_MESSAGE}

    def test_the_service_app_installs_the_handler(self):
        app = create_app()

        assert (
            app.exception_handlers[ScopedStorageUnavailableError]
            is scoped_storage_unavailable_handler
        )
