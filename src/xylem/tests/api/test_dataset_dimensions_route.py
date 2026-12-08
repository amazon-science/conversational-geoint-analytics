"""Tests for ``PATCH /api/v1/datasets/{dataset_id}/dimensions``.

The Timeline saves a dataset's time column through this route. It needs a
``write`` grant, passes the patch to the datastore, and maps the datastore's
``ValueError`` (unknown column, immutable field) to 422.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.heartwood import RequestContext
from fangorn.heartwood.enums import DatasetStatus, DataStructure
from fangorn.heartwood.models.dimensions import Dimensions, TabularInfo, TemporalInfo
from fangorn.warden.client import get_request_context
from fangorn.xylem.api.rest.routes import datasets
from fangorn.xylem.domain.models import WorkspaceObjectMeta

WORKSPACE = "ws-alpha"
PATH = "/api/v1/datasets/ds-1/dimensions"
BODY = {"temporal": {"timestamp_column": "ts"}}


@pytest.fixture
def datastore():
    return AsyncMock()


@pytest.fixture
def warden():
    client = MagicMock()
    client.check_resource_permission = AsyncMock(
        return_value=MagicMock(authorized=True)
    )
    return client


@pytest.fixture
def client(datastore, warden):
    context = RequestContext(
        principal_id="user-1",
        principal_type="user",
        workspace_id=WORKSPACE,
        auth_token="token",
        scopes=["read", "write", "execute"],
    )
    app = FastAPI()
    app.include_router(datasets.router, prefix="/api/v1")
    app.state.datastore = datastore
    app.state.warden = warden
    app.dependency_overrides[get_request_context] = lambda: context

    @app.middleware("http")
    async def authenticate(request, call_next):
        request.state.auth_context = context
        return await call_next(request)

    return TestClient(app, raise_server_exceptions=False)


def _declared_meta() -> WorkspaceObjectMeta:
    return WorkspaceObjectMeta(
        id="ds-1",
        workspace_id=WORKSPACE,
        structure=DataStructure.STRUCTURED,
        source="test",
        status=DatasetStatus.COMPLETE,
        dimensions=Dimensions(
            tabular=TabularInfo(columns=[{"name": "ts", "type": "TIMESTAMP"}]),
            temporal=TemporalInfo(timestamp_column="ts"),
        ),
    )


class TestUpdateDatasetDimensions:
    def test_declares_timestamp_column(self, client, datastore):
        datastore.update_dimensions.return_value = _declared_meta()

        response = client.patch(PATH, json=BODY)

        assert response.status_code == 200, response.text
        assert response.json()["dimensions"]["temporal"]["timestamp_column"] == "ts"
        workspace_id, dataset_id, patch = datastore.update_dimensions.await_args.args
        assert (workspace_id, dataset_id) == (WORKSPACE, "ds-1")
        assert patch.temporal.timestamp_column == "ts"
        assert "timestamp_column" in patch.temporal.model_fields_set

    def test_unknown_column_is_422(self, client, datastore):
        datastore.update_dimensions.side_effect = ValueError(
            "Cannot set timestamp_column on dataset ds-1: no column named 'ts'"
        )

        response = client.patch(PATH, json=BODY)

        assert response.status_code == 422, response.text
        assert "no column named 'ts'" in response.json()["detail"]

    def test_missing_dataset_is_404(self, client, datastore):
        datastore.update_dimensions.return_value = None

        response = client.patch(PATH, json=BODY)

        assert response.status_code == 404, response.text

    def test_without_write_grant_is_403(self, client, datastore, warden):
        warden.check_resource_permission.return_value = MagicMock(authorized=False)

        response = client.patch(PATH, json=BODY)

        assert response.status_code == 403, response.text
        assert warden.check_resource_permission.await_args.kwargs["action"] == "write"
        datastore.update_dimensions.assert_not_called()
