"""Unit tests for the tool-discovery route projections.

The discovery endpoints (`/gateway/tools`, `/gateway/tools/search`) serialize a
server through the SLIM ``DiscoveryServerResponse`` rather than the full
``ServerResponse`` the ``/servers`` admin endpoints use. That trim is
security-relevant: the full shape carries ``auth_config`` (and heartbeat /
failure / registration bookkeeping), and before the trim any caller with
``read`` scope got the server's ``auth_config`` back on the discovery path.

The registry still SELECTs ``auth_config`` into the ``ServerRegistration`` (it's
needed elsewhere), so the omission lives ONLY in this projection — nothing
downstream drops it. These tests pin the projection so a regression that swapped
the discovery routes back to the full ``server_to_response`` (re-leaking
``auth_config``) fails loudly instead of staying green.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.base import BaseHTTPMiddleware

from fangorn.heartwood import RequestContext
from fangorn.heartwood.models import (
    HealthStatus,
    ServerRegistration,
    ToolDefinition,
    ToolSearchResult,
    TransportType,
)
from fangorn.warden.client import get_request_context
from fangorn.xylem.api.rest.dependencies import get_gateway_service
from fangorn.xylem.api.rest.routes.tools import (
    DiscoveryServerResponse,
    _server_to_discovery_response,
    router,
)


def _server_with_secrets() -> ServerRegistration:
    """A fully-populated registration, including the fields discovery must drop."""
    return ServerRegistration(
        id="roots-esri-1",
        name="ESRI Server 1",
        endpoint="http://roots-esri-1:8000/mcp",
        transport=TransportType.STREAMABLE_HTTP,
        tool_group="data-layers",
        heartbeat_enabled=True,
        heartbeat_interval_seconds=30,
        auth_config={"token": "super-secret", "kind": "bearer"},
        metadata={"note": "internal"},
        health_status=HealthStatus.HEALTHY,
        consecutive_failures=3,
    )


class TestDiscoveryServerProjection:
    def test_keeps_only_the_discovery_fields(self):
        """The projection carries exactly identity/addressing + tool_group +
        health — the fields a discovery client reads."""
        projected = _server_to_discovery_response(_server_with_secrets())

        assert projected.id == "roots-esri-1"
        assert projected.name == "ESRI Server 1"
        assert projected.endpoint == "http://roots-esri-1:8000/mcp"
        assert projected.transport == TransportType.STREAMABLE_HTTP
        assert projected.tool_group == "data-layers"
        assert projected.health_status == HealthStatus.HEALTHY

    def test_drops_auth_config_and_operational_fields(self):
        """The security-relevant trim: auth_config never rides the discovery
        path, and neither does the operational bookkeeping. Assert on the
        serialized payload — that's what actually crosses the wire."""
        payload = _server_to_discovery_response(_server_with_secrets()).model_dump()

        # The whole point of the projection: no credential material on discovery.
        assert "auth_config" not in payload
        # Operational bookkeeping a discovery client never reads is gone too.
        for dropped in (
            "heartbeat_enabled",
            "heartbeat_interval_seconds",
            "consecutive_failures",
            "registered_at",
            "last_seen",
            "metadata",
        ):
            assert dropped not in payload, f"{dropped} must not ride the discovery path"

        # And the model can't be tricked into carrying auth_config via extra keys.
        assert set(payload) == {
            "id",
            "name",
            "endpoint",
            "transport",
            "tool_group",
            "health_status",
        }

    def test_model_has_no_auth_config_field(self):
        """Structural guard: the model type itself declares no auth_config, so a
        future edit can't repopulate it."""
        assert "auth_config" not in DiscoveryServerResponse.model_fields


class _InjectAuthContextMiddleware(BaseHTTPMiddleware):
    """Set request.state.auth_context so require_scope('read') passes."""

    def __init__(self, app, context: RequestContext):
        super().__init__(app)
        self._context = context

    async def dispatch(self, request, call_next):
        request.state.auth_context = self._context
        return await call_next(request)


def _tool(name: str = "QueryData", server_id: str = "roots-esri-1") -> ToolDefinition:
    return ToolDefinition(name=name, server_id=server_id, description="d")


def _search_result() -> ToolSearchResult:
    """One enumerate hit whose server carries auth_config (must NOT leak)."""
    return ToolSearchResult(
        tool=_tool(),
        server=_server_with_secrets(),
        relevance_score=1.0,
    )


@pytest.fixture
def mock_context() -> RequestContext:
    return RequestContext(
        principal_id="test-user",
        workspace_id="ws-1",
        auth_token="test-token",
        scopes=["read", "write", "manage"],
    )


@pytest.fixture
def mock_gateway() -> MagicMock:
    gateway = MagicMock()
    gateway.enumerate_tools = AsyncMock(return_value=[_search_result()])
    return gateway


@pytest.fixture
def client(mock_context: RequestContext, mock_gateway: MagicMock) -> TestClient:
    app = FastAPI()
    app.include_router(router, prefix="/api/v1/gateway")
    app.dependency_overrides[get_gateway_service] = lambda: mock_gateway
    app.dependency_overrides[get_request_context] = lambda: mock_context
    app.add_middleware(_InjectAuthContextMiddleware, context=mock_context)
    return TestClient(app)


class TestEnumerateToolsRoute:
    """TestClient coverage for GET /gateway/tools (mirrors TestSearchTools).

    The route otherwise has only live-cluster integration coverage, so a
    regression in the query-param wiring, the ToolSearchResponse shape, the
    slim-projection serialization, or the 500 path would stay green in unit CI.
    """

    def test_returns_200_with_count_and_null_query(
        self, client: TestClient, mock_gateway: MagicMock
    ):
        response = client.get("/api/v1/gateway/tools?tool_group=data-layers")

        assert response.status_code == 200
        data = response.json()
        assert data["count"] == 1
        assert data["query"] is None
        assert len(data["results"]) == 1

    def test_server_payload_uses_slim_projection(self, client: TestClient):
        """The enumerate route must serialize servers through the slim
        DiscoveryServerResponse — auth_config never rides the discovery path."""
        response = client.get("/api/v1/gateway/tools")

        assert response.status_code == 200
        server = response.json()["results"][0]["server"]
        assert set(server) == {
            "id",
            "name",
            "endpoint",
            "transport",
            "tool_group",
            "health_status",
        }
        assert "auth_config" not in server

    def test_query_params_forward_to_gateway(
        self, client: TestClient, mock_gateway: MagicMock, mock_context: RequestContext
    ):
        """tool_group / server_id (and the request-scoped workspace) forward to
        gateway.enumerate_tools."""
        client.get(
            "/api/v1/gateway/tools?tool_group=data-layers&server_id=roots-esri-1"
        )

        mock_gateway.enumerate_tools.assert_awaited_once_with(
            tool_group="data-layers",
            server_id="roots-esri-1",
            workspace_id=mock_context.workspace_id,
        )

    def test_defaults_when_no_params(self, client: TestClient, mock_gateway: MagicMock):
        client.get("/api/v1/gateway/tools")

        _, kwargs = mock_gateway.enumerate_tools.await_args
        assert kwargs["tool_group"] is None
        assert kwargs["server_id"] is None

    def test_gateway_error_returns_500(
        self, client: TestClient, mock_gateway: MagicMock
    ):
        mock_gateway.enumerate_tools = AsyncMock(side_effect=RuntimeError("boom"))

        response = client.get("/api/v1/gateway/tools")

        assert response.status_code == 500
        assert "Failed to enumerate tools" in response.json()["detail"]


class TestUnavailableServersRoute:
    """GET /gateway/tools/unavailable-servers names servers that are down."""

    @staticmethod
    def _down() -> ServerRegistration:
        server = _server_with_secrets()
        server.health_status = HealthStatus.UNREACHABLE
        server.record_error("Connection refused")
        return server

    def test_returns_status_error_and_last_seen_without_secrets(
        self, client: TestClient, mock_gateway: MagicMock
    ):
        mock_gateway.list_unavailable_servers = AsyncMock(return_value=[self._down()])

        response = client.get("/api/v1/gateway/tools/unavailable-servers")

        assert response.status_code == 200
        (server,) = response.json()["servers"]
        assert server["id"] == "roots-esri-1"
        assert server["health_status"] == "unreachable"
        assert server["last_error"] == "Connection refused"
        assert "last_seen" in server
        assert "auth_config" not in server and "endpoint" not in server

    def test_filters_forward_to_gateway(
        self, client: TestClient, mock_gateway: MagicMock, mock_context: RequestContext
    ):
        mock_gateway.list_unavailable_servers = AsyncMock(return_value=[])

        client.get(
            "/api/v1/gateway/tools/unavailable-servers"
            "?tool_group=data-layers&server_id=roots-esri-1"
        )

        mock_gateway.list_unavailable_servers.assert_awaited_once_with(
            tool_group="data-layers",
            server_id="roots-esri-1",
            workspace_id=mock_context.workspace_id,
        )

    def test_gateway_error_returns_500(
        self, client: TestClient, mock_gateway: MagicMock
    ):
        mock_gateway.list_unavailable_servers = AsyncMock(side_effect=RuntimeError("x"))

        response = client.get("/api/v1/gateway/tools/unavailable-servers")

        assert response.status_code == 500
