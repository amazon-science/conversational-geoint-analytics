"""Readiness-probe (/health) contract for platform MCP apps.

The MCP servers (roots-*) are rendered without a readiness probe historically,
so a pod reported Ready on process-start — before the streamable-http transport
could serve — and CI fired integration tests into that warm-up window (the
review4 deploy-gate race, 2026-07-27). ``create_platform_app`` now exposes an
unauthenticated ``/health`` route that is 503 until the session manager is
running and 200 afterwards. These tests pin that contract:

- /health returns 200 only after the lifespan has started the session manager
- /health returns 503 before/without the lifespan running
- /health needs NO Authorization header (the kubelet sends none)
"""

from __future__ import annotations

from starlette.testclient import TestClient

from fangorn.heartwood.mcp.models import MCPServerSettings
from fangorn.heartwood.mcp.server import FangornMCP


def _make_app(*, with_auth: bool):
    """Build a platform Starlette app.

    ``with_auth=True`` attaches the Warden auth middleware with a resolver that
    would 401/403 every request — so a passing /health test proves the auth
    bypass, not merely the absence of auth.
    """
    config = MCPServerSettings(server_name="test-mcp")
    mcp = FangornMCP(config=config, name="test-mcp")

    if not with_auth:
        return mcp.create_platform_app(warden_client=None)

    class _RejectingWarden:
        async def get_workspace_for_token(self, *args, **kwargs):
            raise AssertionError("resolver must not run for excluded /health")

    return mcp.create_platform_app(warden_client=_RejectingWarden())


class TestHealthReadiness:
    def test_health_is_503_before_lifespan(self) -> None:
        """Without entering the lifespan, the app is not ready → 503."""
        app = _make_app(with_auth=False)
        # No `with TestClient(...)` → lifespan does not run, mcp_ready stays False.
        client = TestClient(app)
        # raise_server_exceptions=False so a 503 is returned, not raised.
        response = client.get("/health")
        assert response.status_code == 503
        assert response.json()["status"] == "starting"

    def test_health_is_200_after_lifespan(self) -> None:
        """Entering the lifespan starts the session manager → 200 ready."""
        app = _make_app(with_auth=False)
        with TestClient(app) as client:  # __enter__ runs the lifespan
            response = client.get("/health")
            assert response.status_code == 200
            assert response.json()["status"] == "ready"

    def test_health_needs_no_auth_token(self) -> None:
        """The kubelet probes /health with no Bearer token. Even with the
        rejecting Warden middleware attached, /health must bypass auth and
        report ready — the resolver must never run."""
        app = _make_app(with_auth=True)
        with TestClient(app) as client:
            response = client.get("/health")  # no Authorization header
            assert response.status_code == 200
            assert response.json()["status"] == "ready"

    def test_mcp_path_still_requires_auth(self) -> None:
        """Guard against an over-broad bypass: a non-excluded path with no token
        must still be rejected by the auth middleware (401)."""
        app = _make_app(with_auth=True)
        with TestClient(app) as client:
            response = client.post("/mcp", json={})
            assert response.status_code == 401
