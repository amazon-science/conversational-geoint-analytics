"""Regression tests: a person's changes to a dataset need ``write``.

Workspace membership alone (what the auth middleware checks) admits viewers of
a workspace. ``PATCH /datasets/{id}/status`` (setting ``empty`` hides
a dataset) and ``POST /datasets/documents`` (an upsert on workspace and id)
must therefore require a ``write`` grant, like the sibling dataset writes.

Every change a person makes by hand also needs the ``write`` scope, which a
run's token never holds; the route refuses it whatever the grant check says.
"""

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.heartwood import RequestContext
from fangorn.heartwood.enums import DatasetStatus, DataStructure
from fangorn.heartwood.models.delegation import SCHEDULED_EXECUTION_SCOPES
from fangorn.warden.client import get_request_context
from fangorn.xylem.api.rest.routes import datasets
from fangorn.xylem.domain.models import WorkspaceObjectMeta

WORKSPACE = "ws-alpha"

# (method, path, body, success status, datastore method, resource id)
WRITE_REQUESTS: list[tuple[str, str, dict[str, Any], int, str, str]] = [
    (
        "PATCH",
        "/api/v1/datasets/ds-1/status",
        {"status": "empty"},
        200,
        "update_status",
        "ds-1",
    ),
    (
        "POST",
        "/api/v1/datasets/documents",
        {
            "document_id": "doc-1",
            "source": "test",
            "title": "Doc",
            "content": "# doc",
        },
        201,
        "put_document",
        "doc-1",
    ),
]
WRITE_PARAMS = (
    "method",
    "path",
    "body",
    "expected_status",
    "write_method",
    "resource_id",
)
WRITE_IDS = ["status", "document"]

HAND_CHANGES = [
    ("POST", "/api/v1/datasets/register"),
    ("POST", "/api/v1/datasets"),
    ("DELETE", "/api/v1/datasets/ds-1"),
    ("POST", "/api/v1/datasets/ds-1/expire"),
    ("PATCH", "/api/v1/datasets/ds-1/status"),
    ("PATCH", "/api/v1/datasets/ds-1/annotations"),
    ("PATCH", "/api/v1/datasets/ds-1/dimensions"),
    ("POST", "/api/v1/datasets/documents"),
]


@pytest.fixture
def datastore():
    return AsyncMock()


@pytest.fixture
def warden():
    client = MagicMock()
    client.check_resource_permission = AsyncMock(
        return_value=MagicMock(authorized=False)
    )
    return client


@pytest.fixture
def context():
    return RequestContext(
        principal_id="member-1",
        principal_type="user",
        workspace_id=WORKSPACE,
        auth_token="token",
        scopes=["read", "write", "execute"],
    )


def _app(datastore, warden, context: RequestContext) -> TestClient:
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


@pytest.fixture
def client(datastore, warden, context):
    return _app(datastore, warden, context)


def _meta() -> WorkspaceObjectMeta:
    return WorkspaceObjectMeta(
        id="ds-1",
        workspace_id=WORKSPACE,
        structure=DataStructure.UNSTRUCTURED,
        source="test",
        status=DatasetStatus.EMPTY,
    )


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
        resource_id,
    ):
        response = client.request(method, path, json=body)
        assert response.status_code == 403, response.text
        datastore.update_status.assert_not_called()
        datastore.put_document.assert_not_called()
        call = warden.check_resource_permission.await_args
        assert call.kwargs["action"] == "write"
        assert call.kwargs["resource_type"] == "dataset"
        assert call.kwargs["resource_id"] == resource_id
        assert call.kwargs["workspace_id"] == WORKSPACE

    @pytest.mark.parametrize(WRITE_PARAMS, WRITE_REQUESTS, ids=WRITE_IDS)
    def test_missing_token_is_refused_without_asking_warden(
        self,
        datastore,
        warden,
        context,
        method,
        path,
        body,
        expected_status,
        write_method,
        resource_id,
    ):
        tokenless = _app(
            datastore, warden, context.model_copy(update={"auth_token": None})
        )
        warden.check_resource_permission.return_value = MagicMock(authorized=True)
        response = tokenless.request(method, path, json=body)
        assert response.status_code == 403, response.text
        getattr(datastore, write_method).assert_not_called()
        warden.check_resource_permission.assert_not_called()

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
        resource_id,
    ):
        warden.check_resource_permission.return_value = MagicMock(authorized=True)
        getattr(datastore, write_method).return_value = _meta()
        response = client.request(method, path, json=body)
        assert response.status_code == expected_status, response.text
        getattr(datastore, write_method).assert_awaited_once()


class TestAScheduledRunCannotChangeADatasetByHand:
    """The route refuses a run's token ``write``, whatever the grant check says."""

    @pytest.mark.parametrize(("method", "path"), HAND_CHANGES)
    def test_the_run_is_refused(self, datastore, warden, context, method, path):
        warden.check_resource_permission.return_value = MagicMock(authorized=True)
        run = context.model_copy(
            update={
                "principal_type": "execution",
                "scopes": sorted(SCHEDULED_EXECUTION_SCOPES),
            }
        )

        response = _app(datastore, warden, run).request(method, path, json={})

        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "Missing required scope: write"
        assert not datastore.method_calls
