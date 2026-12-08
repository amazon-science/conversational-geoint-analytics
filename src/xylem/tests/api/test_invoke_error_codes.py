"""POST /tools/{server}/{tool}/invoke names the failure class in its body.

The body is ``{"detail": str, "error_code": str}`` — the shape Warden's refusals
already use — so Entmoot no longer guesses the class from the HTTP status (a 422
for "data unavailable" read as "bad arguments").
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.base import BaseHTTPMiddleware

from fangorn.heartwood import RequestContext
from fangorn.heartwood.exceptions import ErrorCode
from fangorn.warden.client import get_request_context
from fangorn.xylem.api.rest.dependencies import get_gateway_service, get_warden_client
from fangorn.xylem.api.rest.routes.invoke import router
from fangorn.xylem.domain.exceptions import (
    DataUnavailableError,
    InvocationError,
    ServerNotFoundError,
    ServerUnreachableError,
    ToolNotFoundError,
)


class _InjectAuthContextMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, context: RequestContext):
        super().__init__(app)
        self._context = context

    async def dispatch(self, request, call_next):
        request.state.auth_context = self._context
        return await call_next(request)


@pytest.fixture
def mock_context() -> RequestContext:
    return RequestContext(
        principal_id="test-user",
        workspace_id="ws-1",
        auth_token="test-token",
        scopes=["execute"],
    )


@pytest.fixture
def mock_gateway() -> MagicMock:
    return MagicMock()


@pytest.fixture
def client(mock_context: RequestContext, mock_gateway: MagicMock) -> TestClient:
    warden = MagicMock()
    warden.check_resource_permission = AsyncMock(
        return_value=MagicMock(authorized=True)
    )
    app = FastAPI()
    app.include_router(router, prefix="/api/v1/gateway")
    app.dependency_overrides[get_gateway_service] = lambda: mock_gateway
    app.dependency_overrides[get_request_context] = lambda: mock_context
    app.dependency_overrides[get_warden_client] = lambda: warden
    app.add_middleware(_InjectAuthContextMiddleware, context=mock_context)
    return TestClient(app)


def _invoke(client: TestClient):
    return client.post("/api/v1/gateway/tools/roots-x/Tool/invoke", json={})


class TestInvokeErrorCodeBody:
    @pytest.mark.parametrize(
        ("error", "status", "code"),
        [
            (ServerNotFoundError("roots-x"), 404, ErrorCode.SERVER_NOT_FOUND),
            (ToolNotFoundError("Tool", "roots-x"), 404, ErrorCode.TOOL_NOT_FOUND),
            (
                ServerUnreachableError("roots-x", "refused"),
                503,
                ErrorCode.SERVER_UNREACHABLE,
            ),
            (
                DataUnavailableError("dataset gone"),
                422,
                ErrorCode.DATA_UNAVAILABLE,
            ),
            (
                DataUnavailableError(
                    "dataset empty", error_code=ErrorCode.DATASET_EMPTY
                ),
                422,
                ErrorCode.DATASET_EMPTY,
            ),
            (
                InvocationError("Tool", "roots-x", "boom"),
                500,
                ErrorCode.INVOCATION_ERROR,
            ),
            (RuntimeError("unexpected"), 500, ErrorCode.UNKNOWN),
        ],
    )
    def test_failure_carries_its_code(
        self,
        client: TestClient,
        mock_gateway: MagicMock,
        error: Exception,
        status: int,
        code: ErrorCode,
    ):
        mock_gateway.invoke_tool = AsyncMock(side_effect=error)

        response = _invoke(client)

        assert response.status_code == status
        body = response.json()
        assert body["error_code"] == code.value
        assert isinstance(body["detail"], str)
