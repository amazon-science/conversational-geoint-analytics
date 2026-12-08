"""Regression tests: object routes enforce Warden dataset grants.

Workspace membership alone (what the auth middleware checks) admits viewers of
a workspace. Writing an object must therefore require a ``write``
grant, and reading one a ``read`` grant on the workspace that owns it, the
same rules the ``/datasets`` routes apply. Writing an object by hand also needs
the ``write`` scope, which the route checks whatever the grant check says.
"""

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.heartwood import RequestContext
from fangorn.heartwood.enums import DatasetStatus, DataStructure
from fangorn.heartwood.models.delegation import SCHEDULED_EXECUTION_SCOPES
from fangorn.warden.client import get_request_context
from fangorn.xylem.api.rest.routes import objects

WORKSPACE = "ws-alpha"
LOCATION = f"s3://fangorn-datastore/{WORKSPACE}/obj-1.parquet"

# (method, path, body, success status, datastore method the route writes with)
WRITE_REQUESTS: list[tuple[str, str, dict[str, Any] | None, int, str]] = [
    (
        "POST",
        "/api/v1/object",
        {"id": "obj-1", "source": "test", "content": "# doc"},
        201,
        "put_document",
    ),
    (
        "POST",
        "/api/v1/object/register",
        {
            "id": "obj-1",
            "source": "test",
            "location": LOCATION,
            "table_format": "parquet",
        },
        201,
        "register_external",
    ),
    ("PATCH", "/api/v1/object/obj-1", {"status": "complete"}, 200, "update_status"),
    ("DELETE", "/api/v1/object/obj-1", None, 200, "delete"),
]
WRITE_PARAMS = ("method", "path", "body", "expected_status", "write_method")
WRITE_IDS = ["create", "register", "patch", "delete"]

READ_PATHS = [
    "/api/v1/object/obj-1",
    "/api/v1/object/obj-1/data",
    "/api/v1/object/obj-1/data/arrow",
    "/api/v1/object/obj-1/download",
    "/api/v1/object/obj-1/schema",
]


@pytest.fixture
def datastore():
    ds = AsyncMock()
    ds.metadata = AsyncMock()
    ds.handler = MagicMock()
    ds.handler.bucket = "fangorn-datastore"
    return ds


@pytest.fixture
def warden():
    client = MagicMock()
    client.check_resource_permission = AsyncMock(
        return_value=MagicMock(authorized=False)
    )
    return client


@pytest.fixture
def duckdb_pool():
    pool = AsyncMock()
    pool.query.return_value = pd.DataFrame({"name": ["row"]})
    return pool


@pytest.fixture
def context():
    return RequestContext(
        principal_id="member-1",
        principal_type="user",
        workspace_id=WORKSPACE,
        auth_token="token",
        scopes=["read", "write", "execute"],
    )


def _client(datastore, warden, duckdb_pool, context: RequestContext) -> TestClient:
    app = FastAPI()
    app.include_router(objects.router, prefix="/api/v1")
    app.state.datastore = datastore
    app.state.duckdb_pool = duckdb_pool
    app.state.warden = warden
    app.state.download_service = MagicMock()
    app.dependency_overrides[get_request_context] = lambda: context

    @app.middleware("http")
    async def authenticate(request, call_next):
        request.state.auth_context = context
        return await call_next(request)

    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def client(datastore, warden, duckdb_pool, context):
    return _client(datastore, warden, duckdb_pool, context)


def _meta() -> MagicMock:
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
    meta.location = LOCATION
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


def _send(client: TestClient, method: str, path: str, body: dict[str, Any] | None):
    return client.request(method, path, json=body)


def _assert_no_datastore_writes(datastore: AsyncMock) -> None:
    for name in (
        "put_document",
        "put",
        "register_external",
        "update_status",
        "merge_annotations",
        "update_dimensions",
        "delete",
    ):
        getattr(datastore, name).assert_not_called()


class TestWritesRequireWriteGrant:
    @pytest.mark.parametrize(WRITE_PARAMS, WRITE_REQUESTS, ids=WRITE_IDS)
    def test_without_write_grant_is_refused(
        self,
        client,
        datastore,
        warden,
        method,
        path,
        body,
        expected_status,
        write_method,
    ):
        datastore.get_meta.return_value = _meta()
        response = _send(client, method, path, body)
        assert response.status_code == 403, (
            f"{method} {path} returned {response.status_code} without a write grant"
        )
        _assert_no_datastore_writes(datastore)
        call = warden.check_resource_permission.await_args
        assert call.kwargs["action"] == "write"
        assert call.kwargs["resource_type"] == "dataset"
        assert call.kwargs["resource_id"] == "obj-1"

    @pytest.mark.parametrize(WRITE_PARAMS, WRITE_REQUESTS, ids=WRITE_IDS)
    def test_with_write_grant_is_allowed(
        self,
        client,
        datastore,
        warden,
        method,
        path,
        body,
        expected_status,
        write_method,
    ):
        warden.check_resource_permission.return_value = MagicMock(authorized=True)
        meta = _meta()
        meta.workspace_id = WORKSPACE
        datastore.get_meta.return_value = meta
        datastore.put_document.return_value = meta
        datastore.update_status.return_value = meta
        datastore.register_external.return_value = meta
        datastore.delete.return_value = True
        response = _send(client, method, path, body)
        assert response.status_code == expected_status, response.text
        getattr(datastore, write_method).assert_awaited_once()


class TestAScheduledRunCannotWriteAnObjectByHand:
    """The route refuses a run's token ``write``, whatever the grant check says."""

    @pytest.mark.parametrize(WRITE_PARAMS, WRITE_REQUESTS, ids=WRITE_IDS)
    def test_the_run_is_refused(
        self,
        datastore,
        warden,
        duckdb_pool,
        context,
        method,
        path,
        body,
        expected_status,
        write_method,
    ):
        warden.check_resource_permission.return_value = MagicMock(authorized=True)
        datastore.get_meta.return_value = _meta()
        run = context.model_copy(
            update={
                "principal_type": "execution",
                "scopes": sorted(SCHEDULED_EXECUTION_SCOPES),
            }
        )

        response = _send(
            _client(datastore, warden, duckdb_pool, run), method, path, body
        )

        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "Missing required scope: write"
        _assert_no_datastore_writes(datastore)


class TestReadsRequireReadGrant:
    @pytest.mark.parametrize("path", READ_PATHS)
    def test_without_read_grant_is_refused(
        self, client, datastore, duckdb_pool, warden, path
    ):
        datastore.get_meta.return_value = _meta()
        datastore.get_meta_hydrated.return_value = _meta()
        response = client.get(path)
        assert response.status_code == 403, (
            f"GET {path} returned {response.status_code} without a read grant"
        )
        duckdb_pool.query.assert_not_called()
        call = warden.check_resource_permission.await_args
        assert call.kwargs["action"] == "read"
        assert call.kwargs["workspace_id"] == WORKSPACE
