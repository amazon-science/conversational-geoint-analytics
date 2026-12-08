"""Unit tests for fangorn.warden.client.fastapi module.

Tests the AuthMiddleware and FastAPI dependencies in isolation.
"""

from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from fangorn.heartwood import PlatformRole, RequestContext
from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.heartwood.exceptions.auth import WardenThrottledError
from fangorn.heartwood.logging import logger
from fangorn.warden.client import (
    AuthMiddleware,
    AuthorizationError,
    WardenClient,
    WardenUnavailableError,
    get_request_context,
    install_warden_auth,
    install_warden_error_handlers,
    require_auth,
)


@pytest.fixture
def warnings():
    """Every WARNING logged during the test, as its formatted message."""
    messages: list[str] = []
    handler_id = logger.add(
        lambda m: messages.append(m.record["message"]), level="WARNING"
    )
    yield messages
    logger.remove(handler_id)


def create_test_app(
    warden_client: AsyncMock | None = None,
    exclude_paths: list[str] | None = None,
) -> FastAPI:
    """Create a test FastAPI app with AuthMiddleware."""
    app = FastAPI()

    if warden_client is not None:
        app.state.warden_client = warden_client

    app.add_middleware(
        AuthMiddleware,
        exclude_paths=exclude_paths or ["/health"],
    )

    @app.get("/health")
    async def health():
        return {"status": "healthy"}

    @app.get("/protected")
    async def protected(context: RequestContext = Depends(get_request_context)):
        return {
            "workspace_id": context.workspace_id,
            "principal_id": context.principal_id,
        }

    @app.get("/require-auth-only")
    async def require_auth_only(_: None = Depends(require_auth)):
        return {"authenticated": True}

    return app


def create_mock_warden(principal: RequestContext | None = None) -> AsyncMock:
    """Create a mock WardenClient.

    The mock handles the new signature:
    get_workspace_for_token(token, workspace_id=None)
    """
    warden = AsyncMock()
    if principal:
        # Create a side_effect that returns the principal but respects workspace_id
        async def mock_get_workspace(
            token: str,
            workspace_id: str | None = None,
        ) -> RequestContext:
            # If workspace_id is provided, return context with that workspace
            if workspace_id:
                return principal.model_copy(update={"workspace_id": workspace_id})
            return principal

        warden.get_workspace_for_token = AsyncMock(side_effect=mock_get_workspace)
    return warden


def create_test_principal(
    workspace_id: str = "ws-test-123",
    principal_id: str = "user-456",
    scopes: list[str] | None = None,
    platform_role: PlatformRole = PlatformRole.NONE,
) -> RequestContext:
    """Create a test RequestContext."""
    return RequestContext(
        workspace_id=workspace_id,
        principal_id=principal_id,
        principal_type="user",
        auth_token="test-token",
        scopes=scopes or [],
        platform_role=platform_role,
    )


class TestHasScope:
    """The one scope predicate that require_scope and permission reports share."""

    @pytest.mark.parametrize(
        ("scopes", "expected"),
        [
            (["read", "manage"], True),
            (["*"], True),
            (["read", "write"], False),
            ([], False),
        ],
    )
    def test_matches_the_scope_or_the_wildcard(
        self, scopes: list[str], expected: bool
    ) -> None:
        from fangorn.warden.client.fastapi import has_scope

        assert has_scope(create_test_principal(scopes=scopes), "manage") is expected


class TestAuthMiddlewareExcludedPaths:
    """Tests for excluded path handling."""

    def test_excluded_path_bypasses_auth(self):
        """Health endpoint should not require auth."""
        app = create_test_app(warden_client=None)
        client = TestClient(app)

        response = client.get("/health")

        assert response.status_code == 200
        assert response.json() == {"status": "healthy"}

    def test_excluded_path_with_subpath(self):
        """Excluded paths should match subpaths."""
        app = create_test_app(
            warden_client=None,
            exclude_paths=["/public"],
        )

        @app.get("/public/data")
        async def public_data():
            return {"public": True}

        client = TestClient(app)
        response = client.get("/public/data")

        assert response.status_code == 200


class TestAuthMiddlewareValidation:
    """Tests for auth header validation."""

    def test_missing_auth_header_returns_401(self):
        """Request without Authorization header should return 401."""
        warden = create_mock_warden(create_test_principal())
        app = create_test_app(warden_client=warden)
        client = TestClient(app)

        response = client.get("/protected")

        assert response.status_code == 401
        assert response.json()["detail"] == "Authorization required"

    def test_empty_auth_header_returns_401(self):
        """Empty Authorization header should return 401."""
        warden = create_mock_warden(create_test_principal())
        app = create_test_app(warden_client=warden)
        client = TestClient(app)

        response = client.get("/protected", headers={"Authorization": ""})

        assert response.status_code == 401

    def test_bearer_only_returns_401(self):
        """Authorization: Bearer without token should return 401."""
        warden = create_mock_warden(create_test_principal())
        app = create_test_app(warden_client=warden)
        client = TestClient(app)

        response = client.get("/protected", headers={"Authorization": "Bearer "})

        assert response.status_code == 401


class TestAuthMiddlewareWardenIntegration:
    """Tests for Warden client integration."""

    def test_valid_token_sets_context(self):
        """Valid token should set auth_context in request state."""
        principal = create_test_principal()
        warden = create_mock_warden(principal)
        app = create_test_app(warden_client=warden)
        client = TestClient(app)

        response = client.get(
            "/protected",
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 200
        assert response.json()["workspace_id"] == "ws-test-123"
        assert response.json()["principal_id"] == "user-456"
        # Verify Warden was called with token and optional workspace params
        warden.get_workspace_for_token.assert_called_once_with(
            "valid-token",
            workspace_id=None,
        )

    def test_lower_case_bearer_scheme_is_accepted(self):
        """The auth scheme is case-insensitive (RFC 7235)."""
        principal = create_test_principal()
        warden = create_mock_warden(principal)
        client = TestClient(create_test_app(warden_client=warden))

        response = client.get("/protected", headers={"Authorization": "bearer tok"})

        assert response.status_code == 200
        warden.get_workspace_for_token.assert_called_once_with(
            "tok",
            workspace_id=None,
        )

    @pytest.mark.parametrize("header", ["raw-token", "Basic dXNlcjpwYXNz"])
    def test_non_bearer_header_returns_401(self, header):
        """A bare token is rejected, as at every Warden entry point."""
        warden = create_mock_warden(create_test_principal())
        client = TestClient(create_test_app(warden_client=warden))

        response = client.get("/protected", headers={"Authorization": header})

        assert response.status_code == 401
        warden.get_workspace_for_token.assert_not_called()

    def test_authorization_error_returns_403(self):
        """AuthorizationError from Warden should return 403."""
        warden = AsyncMock()
        warden.get_workspace_for_token.side_effect = AuthorizationError("Invalid token")
        app = create_test_app(warden_client=warden)
        client = TestClient(app)

        response = client.get(
            "/protected",
            headers={"Authorization": "Bearer invalid"},
        )

        assert response.status_code == 403
        assert response.json()["detail"] == "Invalid token"
        assert response.json()["error_code"] == "PERMISSION_DENIED"

    def test_warden_unavailable_returns_503(self):
        """WardenUnavailableError should return 503."""
        warden = AsyncMock()
        warden.get_workspace_for_token.side_effect = WardenUnavailableError()
        app = create_test_app(warden_client=warden)
        client = TestClient(app)

        response = client.get(
            "/protected",
            headers={"Authorization": "Bearer token"},
        )

        assert response.status_code == 503
        assert response.json()["detail"] == "Warden service unavailable"
        assert response.json()["error_code"] == "SERVICE_UNAVAILABLE"
        assert response.headers["Retry-After"] == str(TIMEOUTS.retry_after_dependency)

    def test_warden_not_configured_returns_503(self):
        """Missing Warden client should return 503."""
        app = create_test_app(warden_client=None)
        client = TestClient(app)

        response = client.get(
            "/protected",
            headers={"Authorization": "Bearer token"},
        )

        assert response.status_code == 503
        assert response.json()["detail"] == "Authorization service not configured"


class TestAuthMiddlewareRealClientErrors:
    """A real WardenClient's failures never escape the middleware as a 500."""

    @staticmethod
    def _client_for(handler) -> TestClient:
        warden = WardenClient(base_url="http://warden")
        warden._client = httpx.AsyncClient(
            base_url="http://warden", transport=httpx.MockTransport(handler)
        )
        return TestClient(create_test_app(warden_client=warden))

    @pytest.mark.parametrize(
        ("warden_status", "expected_status"),
        [(400, 403), (401, 403), (403, 403), (422, 403), (429, 429), (500, 503)],
    )
    def test_status_errors_map_to_typed_responses(self, warden_status, expected_status):
        client = self._client_for(lambda _: httpx.Response(warden_status))

        response = client.get("/protected", headers={"Authorization": "Bearer t"})

        assert response.status_code == expected_status

    def test_protocol_error_returns_503_with_retry_after(self):
        def handler(_: httpx.Request) -> httpx.Response:
            raise httpx.RemoteProtocolError("Server disconnected")

        client = self._client_for(handler)

        response = client.get("/protected", headers={"Authorization": "Bearer t"})

        assert response.status_code == 503
        assert response.json()["error_code"] == "SERVICE_UNAVAILABLE"
        assert "Retry-After" in response.headers


class TestInstallWardenErrorHandlers:
    """A Warden call made inside a route answers like the middleware, not 500."""

    @staticmethod
    def _client_for(handler) -> TestClient:
        warden = WardenClient(base_url="http://warden")
        warden._client = httpx.AsyncClient(
            base_url="http://warden", transport=httpx.MockTransport(handler)
        )
        app = FastAPI()
        install_warden_error_handlers(app)

        @app.get("/grant-checked")
        async def grant_checked():
            result = await warden.check_resource_permission(
                token="t", action="execute", resource_type="tool", resource_id="x"
            )
            return {"authorized": result.authorized}

        return TestClient(app, raise_server_exceptions=False)

    @pytest.mark.parametrize(
        ("warden_status", "expected_status", "expected_code"),
        [
            (403, 403, "PERMISSION_DENIED"),
            (401, 403, "AUTH_INVALID"),
            (429, 429, "RATE_LIMITED"),
            (500, 503, "SERVICE_UNAVAILABLE"),
        ],
    )
    def test_status_errors_map_to_typed_responses(
        self, warden_status, expected_status, expected_code
    ):
        client = self._client_for(lambda _: httpx.Response(warden_status))

        response = client.get("/grant-checked")

        assert response.status_code == expected_status
        assert response.json()["error_code"] == expected_code

    def test_throttle_forwards_retry_after(self):
        client = self._client_for(
            lambda _: httpx.Response(429, headers={"Retry-After": "7"})
        )

        response = client.get("/grant-checked")

        assert response.status_code == 429
        assert response.headers["Retry-After"] == "7"

    def test_protocol_error_returns_503_with_retry_after(self):
        def handler(_: httpx.Request) -> httpx.Response:
            raise httpx.RemoteProtocolError("Server disconnected")

        client = self._client_for(handler)

        response = client.get("/grant-checked")

        assert response.status_code == 503
        assert response.headers["Retry-After"] == str(TIMEOUTS.retry_after_dependency)

    @pytest.mark.parametrize(
        ("warden_status", "error_name"),
        [
            (403, "AuthorizationError"),
            (429, "WardenThrottledError"),
            (500, "WardenUnavailableError"),
        ],
    )
    def test_mapped_error_is_logged_with_path_and_code(
        self, warden_status, error_name, warnings
    ):
        client = self._client_for(lambda _: httpx.Response(warden_status))

        client.get("/grant-checked")

        assert len(warnings) == 1
        assert "/grant-checked" in warnings[0]
        assert error_name in warnings[0]


class TestAuthMiddlewareWorkspaceValidation:
    """Tests for workspace header validation."""

    def test_matching_workspace_header_succeeds(self):
        """Workspace header matching principal should succeed."""
        principal = create_test_principal(workspace_id="ws-123")
        warden = create_mock_warden(principal)
        app = create_test_app(warden_client=warden)
        client = TestClient(app)

        response = client.get(
            "/protected",
            headers={
                "Authorization": "Bearer token",
                "X-Fangorn-Workspace": "ws-123",
            },
        )

        assert response.status_code == 200

    def test_mismatched_workspace_header_returns_403(self):
        """Workspace header for unauthorized workspace should return 403.

        When the user requests a workspace they don't have access to,
        Warden returns an AuthorizationError which the middleware converts to 403.
        """
        # Create a mock that raises AuthorizationError for unauthorized workspace
        warden = AsyncMock()

        async def mock_get_workspace(
            token: str,
            workspace_id: str | None = None,
        ) -> RequestContext:
            if workspace_id == "ws-different":
                raise AuthorizationError(reason="Access denied")
            return create_test_principal(workspace_id=workspace_id or "ws-123")

        warden.get_workspace_for_token = AsyncMock(side_effect=mock_get_workspace)
        app = create_test_app(warden_client=warden)
        client = TestClient(app)

        response = client.get(
            "/protected",
            headers={
                "Authorization": "Bearer token",
                "X-Fangorn-Workspace": "ws-different",
            },
        )

        assert response.status_code == 403
        assert response.json()["detail"] == "Access denied"


class TestGetRequestContext:
    """Tests for get_request_context dependency."""

    def test_returns_context_when_set(self):
        """Should return RequestContext from request state."""
        principal = create_test_principal()
        warden = create_mock_warden(principal)
        app = create_test_app(warden_client=warden)
        client = TestClient(app)

        response = client.get(
            "/protected",
            headers={"Authorization": "Bearer token"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["workspace_id"] == principal.workspace_id
        assert data["principal_id"] == principal.principal_id

    def test_raises_401_when_not_set(self):
        """Should raise 401 when auth_context not in request state."""
        app = FastAPI()

        @app.get("/no-middleware")
        async def no_middleware(ctx: RequestContext = Depends(get_request_context)):
            return {"workspace_id": ctx.workspace_id}

        client = TestClient(app)
        response = client.get("/no-middleware")

        assert response.status_code == 401
        assert response.json()["detail"] == "Authentication required"


class TestRequireAuth:
    """Tests for require_auth dependency."""

    def test_passes_when_authenticated(self):
        """Should pass when auth_context exists."""
        principal = create_test_principal()
        warden = create_mock_warden(principal)
        app = create_test_app(warden_client=warden)
        client = TestClient(app)

        response = client.get(
            "/require-auth-only",
            headers={"Authorization": "Bearer token"},
        )

        assert response.status_code == 200
        assert response.json()["authenticated"] is True

    def test_raises_401_when_not_authenticated(self):
        """Should raise 401 when auth_context missing."""
        app = FastAPI()

        @app.get("/no-middleware")
        async def no_middleware(_: None = Depends(require_auth)):
            return {"ok": True}

        client = TestClient(app)
        response = client.get("/no-middleware")

        assert response.status_code == 401


class TestAlternateWardenClientName:
    """Tests for alternate warden client attribute name."""

    def test_finds_warden_as_alternate_name(self):
        """Should find warden client stored as 'warden' (Xylem pattern)."""
        principal = create_test_principal()
        warden = create_mock_warden(principal)

        app = FastAPI()
        app.state.warden = warden  # Alternate name used by Xylem

        app.add_middleware(AuthMiddleware, exclude_paths=[])

        @app.get("/test")
        async def test_route(ctx: RequestContext = Depends(get_request_context)):
            return {"workspace_id": ctx.workspace_id}

        client = TestClient(app)
        response = client.get("/test", headers={"Authorization": "Bearer token"})

        assert response.status_code == 200
        assert response.json()["workspace_id"] == principal.workspace_id


class TestExecutionIdHandling:
    """Tests for execution_id resolution in middleware."""

    def test_execution_id_from_header_takes_precedence(self):
        """Header execution_id should override Warden response."""
        principal = RequestContext(
            workspace_id="ws-123",
            principal_id="user-456",
            principal_type="user",
            execution_id="warden-exec-id",
            auth_token="test-token",
        )
        warden = create_mock_warden(principal)
        app = create_test_app(warden_client=warden)

        @app.get("/exec-id")
        async def get_exec_id(ctx: RequestContext = Depends(get_request_context)):
            return {"execution_id": ctx.execution_id}

        client = TestClient(app)
        response = client.get(
            "/exec-id",
            headers={
                "Authorization": "Bearer token",
                "X-Fangorn-Execution": "header-exec-id",
            },
        )

        assert response.status_code == 200
        assert response.json()["execution_id"] == "header-exec-id"

    def test_execution_id_from_warden_when_no_header(self):
        """Warden execution_id should be used when no header provided."""
        principal = RequestContext(
            workspace_id="ws-123",
            principal_id="user-456",
            principal_type="user",
            execution_id="warden-exec-id",
            auth_token="test-token",
        )
        warden = create_mock_warden(principal)
        app = create_test_app(warden_client=warden)

        @app.get("/exec-id")
        async def get_exec_id(ctx: RequestContext = Depends(get_request_context)):
            return {"execution_id": ctx.execution_id}

        client = TestClient(app)
        response = client.get(
            "/exec-id",
            headers={"Authorization": "Bearer token"},
        )

        assert response.status_code == 200
        assert response.json()["execution_id"] == "warden-exec-id"

    def test_execution_id_none_when_warden_doesnt_provide(self):
        """Middleware uses Warden's execution_id as-is (no fallback minting)."""
        principal = create_test_principal()  # No execution_id
        warden = create_mock_warden(principal)
        app = create_test_app(warden_client=warden)

        @app.get("/exec-id")
        async def get_exec_id(ctx: RequestContext = Depends(get_request_context)):
            return {"execution_id": ctx.execution_id}

        client = TestClient(app)
        response = client.get(
            "/exec-id",
            headers={"Authorization": "Bearer token"},
        )

        assert response.status_code == 200
        # Middleware doesn't mint - uses Warden's value (None in this test case)
        # In production, Warden always mints execution_id
        assert response.json()["execution_id"] is None


class TestReadableWorkspacesHeaderIgnored:
    """A client-sent X-Fangorn-Readable-Workspaces header is not forwarded."""

    def test_header_is_not_passed_to_warden(self):
        """Only the token and the write workspace reach Warden."""
        warden = create_mock_warden(create_test_principal())
        client = TestClient(create_test_app(warden_client=warden))

        response = client.get(
            "/protected",
            headers={
                "Authorization": "Bearer token",
                "X-Fangorn-Readable-Workspaces": "ws-read-1,ws-read-2",
            },
        )

        assert response.status_code == 200
        warden.get_workspace_for_token.assert_called_once_with(
            "token",
            workspace_id=None,
        )


class TestRequireScope:
    """Tests for the require_scope dependency factory."""

    def _make_app(self):
        from fangorn.warden.client import require_scope

        app = FastAPI()

        @app.get("/scoped", dependencies=[Depends(require_scope("read"))])
        async def scoped_route():
            return {"ok": True}

        @app.get("/admin", dependencies=[Depends(require_scope("manage"))])
        async def admin_route():
            return {"ok": True}

        return app

    def test_scope_present_passes(self):
        app = self._make_app()

        @app.middleware("http")
        async def inject_context(request, call_next):
            request.state.auth_context = create_test_principal(
                scopes=["service", "read"]
            )
            return await call_next(request)

        client = TestClient(app)
        response = client.get("/scoped")
        assert response.status_code == 200

    def test_scope_missing_returns_403(self):
        app = self._make_app()

        @app.middleware("http")
        async def inject_context(request, call_next):
            request.state.auth_context = create_test_principal(scopes=["service"])
            return await call_next(request)

        client = TestClient(app)
        response = client.get("/scoped")
        assert response.status_code == 403
        assert "read" in response.json()["detail"]

    def test_scope_missing_is_logged_with_who_and_where(self):
        app = self._make_app()

        @app.middleware("http")
        async def inject_context(request, call_next):
            request.state.auth_context = create_test_principal(scopes=["service"])
            return await call_next(request)

        records: list[dict] = []
        sink_id = logger.add(lambda m: records.append(m.record), level="WARNING")
        try:
            TestClient(app).get("/scoped")
        finally:
            logger.remove(sink_id)

        (refused,) = [r for r in records if "scope missing" in r["message"]]
        assert refused["extra"]["principal_id"] == "user-456"
        assert refused["extra"]["scope"] == "read"
        assert refused["extra"]["path"] == "/scoped"

    def test_wildcard_passes_any_scope(self):
        app = self._make_app()

        @app.middleware("http")
        async def inject_context(request, call_next):
            request.state.auth_context = create_test_principal(scopes=["*"])
            return await call_next(request)

        client = TestClient(app)
        response = client.get("/admin")
        assert response.status_code == 200

    def test_no_auth_context_returns_401(self):
        app = self._make_app()
        client = TestClient(app)
        response = client.get("/scoped")
        assert response.status_code == 401

    def test_empty_scopes_returns_403(self):
        app = self._make_app()

        @app.middleware("http")
        async def inject_context(request, call_next):
            request.state.auth_context = create_test_principal(scopes=[])
            return await call_next(request)

        client = TestClient(app)
        response = client.get("/scoped")
        assert response.status_code == 403


class TestRequirePlatformAdmin:
    """Tests for the require_platform_admin dependency factory."""

    def _make_app(self, context: RequestContext | None):
        from fangorn.warden.client import require_platform_admin

        app = FastAPI()

        @app.post("/servers", dependencies=[Depends(require_platform_admin())])
        async def register_server():
            return {"ok": True}

        if context is not None:

            @app.middleware("http")
            async def inject_context(request, call_next):
                request.state.auth_context = context
                return await call_next(request)

        return TestClient(app)

    def test_platform_admin_passes(self):
        client = self._make_app(create_test_principal(platform_role=PlatformRole.ADMIN))

        assert client.post("/servers").status_code == 200

    def test_non_admin_returns_403(self):
        client = self._make_app(create_test_principal(platform_role=PlatformRole.NONE))

        response = client.post("/servers")

        assert response.status_code == 403
        assert "Platform administrator" in response.json()["detail"]

    def test_workspace_manage_scope_is_not_platform_admin(self):
        """A workspace owner holds every scope and still is not an operator.

        This is the whole reason require_platform_admin exists — a wildcard
        scope satisfies require_scope("manage") but must not open the registry.
        """
        client = self._make_app(create_test_principal(scopes=["*", "manage"]))

        assert client.post("/servers").status_code == 403

    def test_no_auth_context_returns_401(self):
        client = self._make_app(None)

        assert client.post("/servers").status_code == 401


class TestInstallWardenAuth:
    """One call adds both the token check and the route-level error handlers."""

    def test_adds_auth_middleware_with_exclude_paths(self):
        app = FastAPI()
        install_warden_auth(app, exclude_paths=["/health"])

        middleware = [m for m in app.user_middleware if m.cls is AuthMiddleware]
        assert len(middleware) == 1
        assert middleware[0].kwargs == {"exclude_paths": ["/health"]}

    def test_registers_route_level_error_handlers(self):
        app = FastAPI()
        install_warden_auth(app)

        for error_type in (
            AuthorizationError,
            WardenThrottledError,
            WardenUnavailableError,
        ):
            assert error_type in app.exception_handlers
