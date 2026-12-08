"""MCPHttpAuthMiddleware denial responses carry a classifiable error code."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.heartwood.exceptions import (
    AuthorizationError,
    WorkspaceAccessDeniedError,
    WorkspaceRequiredError,
)
from fangorn.heartwood.exceptions.auth import (
    WardenThrottledError,
    WardenUnavailableError,
)
from fangorn.heartwood.exceptions.codes import ErrorCode
from fangorn.heartwood.mcp.http_auth_middleware import MCPHttpAuthMiddleware
from fangorn.heartwood.mcp.models import MCPServerSettings
from fangorn.heartwood.mcp.server import FangornMCP


def _client_denying_with(error: Exception) -> TestClient:
    async def resolver(token, workspace_id=None):
        raise error

    app = FastAPI()

    @app.post("/mcp")
    async def mcp() -> dict:
        return {"reached": True}

    app.add_middleware(MCPHttpAuthMiddleware, resolver=resolver)
    return TestClient(app)


class TestDenialBody:
    @pytest.mark.parametrize(
        ("error", "code"),
        [
            (WorkspaceRequiredError(), ErrorCode.WORKSPACE_REQUIRED),
            (WorkspaceAccessDeniedError("ws-1"), ErrorCode.WORKSPACE_ACCESS_DENIED),
        ],
        ids=["workspace-required", "workspace-access-denied"],
    )
    def test_carries_the_error_code(self, error, code):
        client = _client_denying_with(error)

        response = client.post("/mcp", headers={"Authorization": "Bearer t"})

        assert response.status_code == 403
        assert response.json()["error_code"] == code.value
        assert response.json()["detail"] == error.reason


class TestWardenFailure:
    """An outage or throttle answers 503/429 with Retry-After, not a 500."""

    def test_unavailable_is_503_with_retry_after(self):
        client = _client_denying_with(WardenUnavailableError())

        response = client.post("/mcp", headers={"Authorization": "Bearer t"})

        assert response.status_code == 503
        assert response.json()["error_code"] == ErrorCode.SERVICE_UNAVAILABLE.value
        assert response.headers["Retry-After"] == str(TIMEOUTS.retry_after_dependency)

    def test_throttled_is_429_with_retry_after(self):
        client = _client_denying_with(WardenThrottledError(retry_after=4))

        response = client.post("/mcp", headers={"Authorization": "Bearer t"})

        assert response.status_code == 429
        assert response.json()["error_code"] == ErrorCode.RATE_LIMITED.value
        assert response.headers["Retry-After"] == "4"


class TestBearerParsing:
    """The scheme is case-insensitive and a bare token is not a credential."""

    @staticmethod
    def _client(seen: list[str]) -> TestClient:
        async def resolver(token, workspace_id=None):
            seen.append(token)
            raise AuthorizationError("stop here")

        app = FastAPI()

        @app.post("/mcp")
        async def mcp() -> dict:
            return {"reached": True}

        app.add_middleware(MCPHttpAuthMiddleware, resolver=resolver)
        return TestClient(app)

    def test_lower_case_bearer_passes_the_token_alone(self):
        seen: list[str] = []

        self._client(seen).post("/mcp", headers={"Authorization": "bearer tok"})

        assert seen == ["tok"]

    @pytest.mark.parametrize("header", ["raw-token", "Basic dXNlcjpwYXNz"])
    def test_non_bearer_header_is_401_without_resolving(self, header):
        seen: list[str] = []

        response = self._client(seen).post("/mcp", headers={"Authorization": header})

        assert response.status_code == 401
        assert seen == []


class TestPlatformAppAuth:
    """The app every roots server serves refuses unauthenticated MCP calls.

    Roots servers are reachable in-cluster without the gateway, so this is
    what stands between an in-cluster caller and a tool.
    """

    @staticmethod
    def _client() -> TestClient:
        class _Warden:
            async def get_workspace_for_token(self, token, **kwargs):
                raise AuthorizationError("Invalid token")

        app = FangornMCP(config=MCPServerSettings(server_name="t"), name="t")
        return TestClient(app.create_platform_app(warden_client=_Warden()))

    def test_no_token_is_401(self):
        response = self._client().post("/mcp", json={})

        assert response.status_code == 401
        assert response.json()["error"] == "unauthorized"

    def test_token_warden_rejects_is_403(self):
        response = self._client().post(
            "/mcp", json={}, headers={"Authorization": "Bearer invalid-token"}
        )

        assert response.status_code == 403
        assert response.json()["detail"] == "Invalid token"
