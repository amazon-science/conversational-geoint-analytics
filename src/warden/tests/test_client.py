"""Tests for Warden client library."""

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from fangorn.heartwood import RequestContext
from fangorn.heartwood.exceptions import (
    AuthenticationInvalidError,
    ErrorCode,
    WardenThrottledError,
    WorkspaceAccessDeniedError,
    WorkspaceRequiredError,
)
from fangorn.warden.api.main import create_app
from fangorn.warden.client import (
    AuthorizationError,
    WardenClient,
    WardenUnavailableError,
)
from fangorn.warden.config import WardenConfig
from fangorn.warden.models.authorization import AuthzRequest, AuthzResponse


def _mock_transport_client(handler) -> WardenClient:
    """Build a WardenClient whose HTTP calls are answered by ``handler``."""
    client = WardenClient(base_url="http://warden")
    client._client = httpx.AsyncClient(
        base_url="http://warden", transport=httpx.MockTransport(handler)
    )
    return client


@pytest.fixture
def app():
    """Create test application."""
    return create_app(WardenConfig(database_url="postgresql://localhost/test"))


@pytest.fixture
async def test_client(app):
    """Create async test client."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


class TestAuthzModels:
    """Tests for authorization models."""

    def test_authz_request_minimal(self):
        """Test creating AuthzRequest with required fields only."""
        request = AuthzRequest(
            subject="user-123",
            action="invoke",
            resource="tool:esri/Query",
        )
        assert request.subject == "user-123"
        assert request.action == "invoke"
        assert request.resource == "tool:esri/Query"
        assert request.context == {}

    def test_authz_request_with_context(self):
        """Test creating AuthzRequest with context."""
        request = AuthzRequest(
            subject="user-123",
            action="read",
            resource="dataset:abc123",
            context={"workspace": "test-workspace"},
        )
        assert request.context == {"workspace": "test-workspace"}

    def test_authz_response_authorized(self):
        """Test creating authorized response."""
        response = AuthzResponse(
            authorized=True,
            reason="Policy matched",
            request_id="req-123",
        )
        assert response.authorized is True
        assert response.reason == "Policy matched"

    def test_authz_response_denied(self):
        """Test creating denied response."""
        response = AuthzResponse(
            authorized=False,
            reason="No matching policy",
            request_id="req-456",
        )
        assert response.authorized is False

    def test_authz_response_version_field_present(self):
        """Test that version field is present with default value."""
        response = AuthzResponse(authorized=True)
        assert response.version == "1"

    def test_authz_response_version_field_custom(self):
        """Test that version field can be set to custom value."""
        response = AuthzResponse(authorized=True, version="2")
        assert response.version == "2"

    def test_authz_response_principal_none_by_default(self):
        """Test that principal field is None by default."""
        response = AuthzResponse(authorized=False, reason="Denied")
        assert response.principal is None

    def test_authz_response_principal_serialization(self):
        """Test principal field serialization with RequestContext."""
        principal = RequestContext(
            principal_id="user-123",
            workspace_id="ws-demo-fangorn",
            auth_token="test-token",
        )
        response = AuthzResponse(
            authorized=True,
            reason="Authorized",
            request_id="req-789",
            principal=principal,
        )

        assert response.principal is not None
        assert response.principal.principal_id == "user-123"
        assert response.principal.workspace_id == "ws-demo-fangorn"
        assert response.principal.principal_type == "user"

    def test_authz_response_principal_serialization_to_dict(self):
        """Test that AuthzResponse with principal serializes correctly."""
        principal = RequestContext(
            principal_id="user-456",
            workspace_id="ws-test",
            scopes=["read", "write"],
            auth_token="test-token",
        )
        response = AuthzResponse(
            authorized=True,
            principal=principal,
        )

        data = response.model_dump()
        assert data["version"] == "1"
        assert data["authorized"] is True
        assert data["principal"]["principal_id"] == "user-456"
        assert data["principal"]["workspace_id"] == "ws-test"
        assert data["principal"]["scopes"] == ["read", "write"]


class TestAuthorizeEndpoint:
    """Tests for /authorize endpoint.

    Note: These tests verify the endpoint behavior without mocked dependencies.
    The endpoint now requires JWT validation and workspace resolution, so
    requests without proper tokens will return authorized=false.
    See test_authorize.py for comprehensive tests with mocked dependencies.
    """

    @pytest.mark.asyncio
    async def test_authorize_without_token_returns_unauthorized(self, test_client):
        """Test that requests without token return authorized=false."""
        response = await test_client.post(
            "/api/v1/authorize",
            json={
                "subject": "user-123",
                "action": "invoke",
                "resource": "tool:esri/Query",
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is False
        assert data["reason"] == "Authentication required"
        assert "request_id" in data

    @pytest.mark.asyncio
    async def test_authorize_with_context_without_token(self, test_client):
        """Test authorization with context but no token returns unauthorized."""
        response = await test_client.post(
            "/api/v1/authorize",
            json={
                "subject": "agent-geo",
                "action": "write",
                "resource": "dataset:results",
                "context": {"workspace": "demo"},
            },
        )
        assert response.status_code == 200
        assert response.json()["authorized"] is False

    @pytest.mark.asyncio
    async def test_authorize_with_invalid_token_returns_unauthorized(self, test_client):
        """Test authorization with invalid token returns unauthorized."""
        response = await test_client.post(
            "/api/v1/authorize",
            json={
                "subject": "user-123",
                "action": "read",
                "resource": "dataset:abc",
            },
            headers={"Authorization": "Bearer invalid-test-token"},
        )
        assert response.status_code == 200
        # Without proper JWT validator setup, this will fail validation
        assert response.json()["authorized"] is False


class TestHealthEndpoint:
    """Tests for /health endpoint."""

    @pytest.mark.asyncio
    async def test_health_returns_healthy(self, test_client):
        """Test health endpoint returns healthy status."""
        response = await test_client.get("/health")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"
        assert data["service"] == "warden"


class TestWardenClient:
    """Tests for WardenClient class.

    Note: These tests verify the client behavior against the real endpoint.
    Since the endpoint now requires JWT validation and workspace resolution,
    requests without proper tokens will return authorized=false.
    """

    @pytest.mark.asyncio
    async def test_client_authorize_without_token(self, app):
        """Test client authorize method without token returns unauthorized."""
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as http:
            # Create client with custom base_url
            client = WardenClient(base_url="http://test")
            client._client = http

            result = await client.authorize(
                subject="user-123",
                action="invoke",
                resource="tool:test",
            )

            assert isinstance(result, AuthzResponse)
            # Without a token, authorization should fail
            assert result.authorized is False
            assert result.reason == "Authentication required"

    @pytest.mark.asyncio
    async def test_client_health(self, app):
        """Test client health check."""
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as http:
            client = WardenClient(base_url="http://test")
            client._client = http

            is_healthy = await client.health()
            assert is_healthy is True

    @pytest.mark.asyncio
    async def test_client_context_manager(self, app):
        """Test client as async context manager."""
        transport = ASGITransport(app=app)

        async with WardenClient(base_url="http://test") as client:
            # Override client for testing
            client._client = AsyncClient(transport=transport, base_url="http://test")

            result = await client.authorize(
                subject="test",
                action="test",
                resource="test",
            )
            # Without a token, authorization should fail
            assert result.authorized is False


class TestClientExceptions:
    """Tests for Warden client exceptions."""

    def test_warden_unavailable_error_default_message(self):
        """Test WardenUnavailableError with default message."""
        error = WardenUnavailableError()
        assert str(error) == "Warden service unavailable"
        assert error.message == "Warden service unavailable"

    def test_warden_unavailable_error_custom_message(self):
        """Test WardenUnavailableError with custom message."""
        error = WardenUnavailableError("Connection refused")
        assert str(error) == "Connection refused"
        assert error.message == "Connection refused"

    def test_authorization_error_with_reason(self):
        """Test AuthorizationError with reason."""
        error = AuthorizationError(reason="No workspace assigned")
        assert str(error) == "No workspace assigned"
        assert error.reason == "No workspace assigned"
        assert error.request_id == ""

    def test_authorization_error_with_request_id(self):
        """Test AuthorizationError with request_id."""
        error = AuthorizationError(
            reason="Token expired",
            request_id="req-123",
        )
        assert error.reason == "Token expired"
        assert error.request_id == "req-123"


class TestWardenClientAuthorizeWithPrincipal:
    """Tests for WardenClient.authorize returning RequestContext."""

    @pytest.mark.asyncio
    async def test_authorize_returns_principal_context_when_authorized(self):
        """Test that authorize returns AuthzResponse with RequestContext."""
        # Create a mock response with RequestContext
        mock_response_data = {
            "version": "1",
            "authorized": True,
            "reason": "Authorized",
            "request_id": "req-test-123",
            "evaluated_at": "2025-01-01T00:00:00Z",
            "principal": {
                "principal_id": "user-123",
                "principal_type": "user",
                "workspace_id": "ws-demo-fangorn",
                "scopes": ["read", "write"],
                "auth_token": "valid-jwt-token",
            },
        }

        mock_response = MagicMock()
        mock_response.json.return_value = mock_response_data
        mock_response.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response

        client = WardenClient(base_url="http://test")
        client._client = mock_client

        result = await client.authorize(
            subject="user-123",
            action="invoke",
            resource="tool:test",
            token="valid-jwt-token",
        )

        assert isinstance(result, AuthzResponse)
        assert result.authorized is True
        assert result.principal is not None
        assert result.principal.principal_id == "user-123"
        assert result.principal.workspace_id == "ws-demo-fangorn"

    @pytest.mark.asyncio
    async def test_authorize_returns_none_principal_when_unauthorized(self):
        """Test that authorize returns None principal when unauthorized."""
        mock_response_data = {
            "version": "1",
            "authorized": False,
            "reason": "Authentication required",
            "request_id": "req-test-456",
            "evaluated_at": "2025-01-01T00:00:00Z",
            "principal": None,
        }

        mock_response = MagicMock()
        mock_response.json.return_value = mock_response_data
        mock_response.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response

        client = WardenClient(base_url="http://test")
        client._client = mock_client

        result = await client.authorize(
            subject="user-123",
            action="invoke",
            resource="tool:test",
        )

        assert isinstance(result, AuthzResponse)
        assert result.authorized is False
        assert result.principal is None


class TestWardenClientGetWorkspaceForToken:
    """Tests for WardenClient.get_workspace_for_token method."""

    @pytest.mark.asyncio
    async def test_get_workspace_for_token_returns_request_context(self):
        """Test that get_workspace_for_token returns RequestContext."""
        mock_response_data = {
            "version": "1",
            "authorized": True,
            "reason": "Authorized",
            "request_id": "req-test-789",
            "evaluated_at": "2025-01-01T00:00:00Z",
            "principal": {
                "principal_id": "user-456",
                "principal_type": "user",
                "workspace_id": "ws-test-workspace",
                "scopes": [],
                "auth_token": "valid-jwt-token",
            },
        }

        mock_response = MagicMock()
        mock_response.json.return_value = mock_response_data
        mock_response.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response

        client = WardenClient(base_url="http://test")
        client._client = mock_client

        result = await client.get_workspace_for_token("valid-jwt-token")

        assert isinstance(result, RequestContext)
        assert result.principal_id == "user-456"
        assert result.workspace_id == "ws-test-workspace"

    @pytest.mark.asyncio
    async def test_get_workspace_for_token_raises_authorization_error_on_denied(self):
        """Test that get_workspace_for_token raises AuthorizationError when denied."""
        mock_response_data = {
            "version": "1",
            "authorized": False,
            "reason": "No workspace assigned",
            "request_id": "req-denied-123",
            "evaluated_at": "2025-01-01T00:00:00Z",
            "principal": None,
        }

        mock_response = MagicMock()
        mock_response.json.return_value = mock_response_data
        mock_response.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response

        client = WardenClient(base_url="http://test")
        client._client = mock_client

        with pytest.raises(AuthorizationError) as exc_info:
            await client.get_workspace_for_token("invalid-token")

        assert exc_info.value.reason == "No workspace assigned"
        assert exc_info.value.request_id == "req-denied-123"

    @pytest.mark.asyncio
    async def test_get_workspace_for_token_raises_error_when_no_principal(self):
        """Test that get_workspace_for_token raises error when principal is None."""
        mock_response_data = {
            "version": "1",
            "authorized": True,
            "reason": "Authorized",
            "request_id": "req-no-principal",
            "evaluated_at": "2025-01-01T00:00:00Z",
            "principal": None,
        }

        mock_response = MagicMock()
        mock_response.json.return_value = mock_response_data
        mock_response.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response

        client = WardenClient(base_url="http://test")
        client._client = mock_client

        with pytest.raises(AuthorizationError) as exc_info:
            await client.get_workspace_for_token("token-without-principal")

        assert exc_info.value.reason == "No principal context returned"


class TestWardenClientTransientDenialRetry:
    """Tests for get_workspace_for_token retry on transient denials."""

    @pytest.mark.asyncio
    async def test_retries_on_transient_unavailable_denial(self):
        """Retries when Warden denies with SERVICE_UNAVAILABLE error code."""
        denied_response = {
            "version": "1",
            "authorized": False,
            "reason": "Workspace service unavailable",
            "error_code": "SERVICE_UNAVAILABLE",
            "request_id": "req-transient-1",
            "evaluated_at": "2025-01-01T00:00:00Z",
            "principal": None,
        }
        success_response = {
            "version": "1",
            "authorized": True,
            "reason": "Authorized",
            "request_id": "req-ok-2",
            "evaluated_at": "2025-01-01T00:00:00Z",
            "principal": {
                "principal_id": "user-1",
                "principal_type": "user",
                "workspace_id": "ws-1",
                "scopes": [],
                "auth_token": "tok",
            },
        }

        mock_response_1 = MagicMock()
        mock_response_1.json.return_value = denied_response
        mock_response_1.raise_for_status = MagicMock()

        mock_response_2 = MagicMock()
        mock_response_2.json.return_value = success_response
        mock_response_2.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.post.side_effect = [mock_response_1, mock_response_2]

        client = WardenClient(base_url="http://test")
        client._client = mock_client

        result = await client.get_workspace_for_token("valid-token")

        assert result.workspace_id == "ws-1"
        assert mock_client.post.call_count == 2

    @pytest.mark.asyncio
    async def test_retries_on_identity_provider_unavailable_denial(self):
        """Retries when Warden denies with SERVICE_UNAVAILABLE (identity provider cold)."""
        denied_response = {
            "version": "1",
            "authorized": False,
            "reason": "Identity provider unavailable",
            "error_code": "SERVICE_UNAVAILABLE",
            "request_id": "req-idp-cold",
            "evaluated_at": "2025-01-01T00:00:00Z",
            "principal": None,
        }
        success_response = {
            "version": "1",
            "authorized": True,
            "reason": "Authorized",
            "request_id": "req-ok",
            "evaluated_at": "2025-01-01T00:00:00Z",
            "principal": {
                "principal_id": "user-1",
                "principal_type": "user",
                "workspace_id": "ws-1",
                "scopes": [],
                "auth_token": "tok",
            },
        }

        mock_response_1 = MagicMock()
        mock_response_1.json.return_value = denied_response
        mock_response_1.raise_for_status = MagicMock()

        mock_response_2 = MagicMock()
        mock_response_2.json.return_value = success_response
        mock_response_2.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.post.side_effect = [mock_response_1, mock_response_2]

        client = WardenClient(base_url="http://test")
        client._client = mock_client

        result = await client.get_workspace_for_token("valid-token")

        assert result.workspace_id == "ws-1"
        assert mock_client.post.call_count == 2

    @pytest.mark.asyncio
    async def test_does_not_retry_on_permanent_denial(self):
        """Does NOT retry when error code is PERMISSION_DENIED."""
        denied_response = {
            "version": "1",
            "authorized": False,
            "reason": "Access denied",
            "error_code": "PERMISSION_DENIED",
            "request_id": "req-perm-deny",
            "evaluated_at": "2025-01-01T00:00:00Z",
            "principal": None,
        }

        mock_response = MagicMock()
        mock_response.json.return_value = denied_response
        mock_response.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response

        client = WardenClient(base_url="http://test")
        client._client = mock_client

        with pytest.raises(AuthorizationError):
            await client.get_workspace_for_token("bad-token")

        assert mock_client.post.call_count == 1

    @pytest.mark.asyncio
    async def test_raises_after_exhausting_retries(self):
        """Raises WardenUnavailableError after all retry attempts exhausted."""
        denied_response = {
            "version": "1",
            "authorized": False,
            "reason": "Identity provider unavailable",
            "error_code": "SERVICE_UNAVAILABLE",
            "request_id": "req-all-fail",
            "evaluated_at": "2025-01-01T00:00:00Z",
            "principal": None,
        }

        mock_response = MagicMock()
        mock_response.json.return_value = denied_response
        mock_response.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response

        client = WardenClient(base_url="http://test")
        client._client = mock_client

        with pytest.raises(WardenUnavailableError):
            await client.get_workspace_for_token("valid-token")

        assert mock_client.post.call_count == 3


class TestErrorCodeToExceptionMapping:
    """Tests for WardenClient error code to exception type mapping."""

    @pytest.mark.asyncio
    async def test_auth_expired_raises_authentication_expired_error(self):
        """AUTH_EXPIRED error code raises AuthenticationExpiredError."""
        from fangorn.heartwood.exceptions.auth import AuthenticationExpiredError

        denied_response = {
            "version": "1",
            "authorized": False,
            "reason": "Token has expired",
            "error_code": "AUTH_EXPIRED",
            "request_id": "req-expired",
            "evaluated_at": "2025-01-01T00:00:00Z",
            "principal": None,
        }

        mock_response = MagicMock()
        mock_response.json.return_value = denied_response
        mock_response.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response

        client = WardenClient(base_url="http://test")
        client._client = mock_client

        with pytest.raises(AuthenticationExpiredError):
            await client.get_workspace_for_token("expired-token")

    @pytest.mark.asyncio
    async def test_auth_invalid_raises_authentication_invalid_error(self):
        """AUTH_INVALID error code raises AuthenticationInvalidError."""
        from fangorn.heartwood.exceptions.auth import AuthenticationInvalidError

        denied_response = {
            "version": "1",
            "authorized": False,
            "reason": "Token signature invalid",
            "error_code": "AUTH_INVALID",
            "request_id": "req-invalid",
            "evaluated_at": "2025-01-01T00:00:00Z",
            "principal": None,
        }

        mock_response = MagicMock()
        mock_response.json.return_value = denied_response
        mock_response.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response

        client = WardenClient(base_url="http://test")
        client._client = mock_client

        with pytest.raises(AuthenticationInvalidError):
            await client.get_workspace_for_token("bad-token")

    @pytest.mark.asyncio
    async def test_auth_required_raises_authentication_required_error(self):
        """AUTH_REQUIRED error code raises AuthenticationRequiredError."""
        from fangorn.heartwood.exceptions.auth import AuthenticationRequiredError

        denied_response = {
            "version": "1",
            "authorized": False,
            "reason": "Authentication required",
            "error_code": "AUTH_REQUIRED",
            "request_id": "req-missing",
            "evaluated_at": "2025-01-01T00:00:00Z",
            "principal": None,
        }

        mock_response = MagicMock()
        mock_response.json.return_value = denied_response
        mock_response.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response

        client = WardenClient(base_url="http://test")
        client._client = mock_client

        with pytest.raises(AuthenticationRequiredError):
            await client.get_workspace_for_token("")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("error_code", "exc_class", "workspace_id"),
        [
            (
                ErrorCode.WORKSPACE_ACCESS_DENIED,
                WorkspaceAccessDeniedError,
                "ws-other",
            ),
            (ErrorCode.WORKSPACE_REQUIRED, WorkspaceRequiredError, None),
        ],
    )
    async def test_workspace_denial_raises_mapped_error(
        self,
        error_code: ErrorCode,
        exc_class: type[Exception],
        workspace_id: str | None,
    ):
        """Workspace denial error codes raise their mapped heartwood exception."""
        denied_response = {
            "version": "1",
            "authorized": False,
            "reason": "Access denied",
            "error_code": error_code.value,
            "request_id": "req-ws-deny",
            "evaluated_at": "2025-01-01T00:00:00Z",
            "principal": None,
        }

        mock_response = MagicMock()
        mock_response.json.return_value = denied_response
        mock_response.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response

        client = WardenClient(base_url="http://test")
        client._client = mock_client

        with pytest.raises(exc_class) as exc_info:
            await client.get_workspace_for_token("token", workspace_id=workspace_id)

        assert type(exc_info.value) is exc_class
        assert exc_info.value.error_code == error_code

    @pytest.mark.asyncio
    async def test_service_unavailable_raises_warden_unavailable_error(self):
        """SERVICE_UNAVAILABLE error code raises WardenUnavailableError."""
        from fangorn.heartwood.exceptions.auth import WardenUnavailableError

        denied_response = {
            "version": "1",
            "authorized": False,
            "reason": "Identity provider unavailable",
            "error_code": "SERVICE_UNAVAILABLE",
            "request_id": "req-unavail",
            "evaluated_at": "2025-01-01T00:00:00Z",
            "principal": None,
        }

        mock_response = MagicMock()
        mock_response.json.return_value = denied_response
        mock_response.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response

        client = WardenClient(base_url="http://test")
        client._client = mock_client

        with pytest.raises(WardenUnavailableError):
            await client.get_workspace_for_token("token")

    @pytest.mark.asyncio
    async def test_unknown_error_code_raises_generic_authorization_error(self):
        """Unknown/None error code raises generic AuthorizationError."""
        denied_response = {
            "version": "1",
            "authorized": False,
            "reason": "Something unexpected",
            "error_code": None,
            "request_id": "req-unknown",
            "evaluated_at": "2025-01-01T00:00:00Z",
            "principal": None,
        }

        mock_response = MagicMock()
        mock_response.json.return_value = denied_response
        mock_response.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response

        client = WardenClient(base_url="http://test")
        client._client = mock_client

        with pytest.raises(AuthorizationError) as exc_info:
            await client.get_workspace_for_token("token")

        assert exc_info.value.reason == "Something unexpected"


class TestWardenClientConnectionErrors:
    """Tests for WardenClient connection error handling."""

    @pytest.mark.asyncio
    async def test_authorize_raises_unavailable_on_connect_error(self):
        """Test that authorize raises WardenUnavailableError on connection failure."""
        mock_client = AsyncMock()
        mock_client.post.side_effect = httpx.ConnectError("Connection refused")

        client = WardenClient(base_url="http://unreachable")
        client._client = mock_client

        with pytest.raises(WardenUnavailableError) as exc_info:
            await client.authorize(
                subject="user-123",
                action="invoke",
                resource="tool:test",
            )

        assert "Failed to connect to Warden" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_authorize_raises_unavailable_on_timeout(self):
        """Test that authorize raises WardenUnavailableError on timeout."""
        mock_client = AsyncMock()
        mock_client.post.side_effect = httpx.TimeoutException("Request timed out")

        client = WardenClient(base_url="http://slow-server")
        client._client = mock_client

        with pytest.raises(WardenUnavailableError) as exc_info:
            await client.authorize(
                subject="user-123",
                action="invoke",
                resource="tool:test",
            )

        assert "Warden request timed out" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_get_workspace_for_token_raises_unavailable_on_connect_error(self):
        """Test that get_workspace_for_token raises WardenUnavailableError on connection failure."""
        mock_client = AsyncMock()
        mock_client.post.side_effect = httpx.ConnectError("Connection refused")

        client = WardenClient(base_url="http://unreachable")
        client._client = mock_client

        with pytest.raises(WardenUnavailableError):
            await client.get_workspace_for_token("some-token")

    @pytest.mark.asyncio
    async def test_authorize_raises_unavailable_on_http_503(self):
        """Test that authorize raises WardenUnavailableError on HTTP 503."""
        mock_response = MagicMock()
        mock_response.status_code = 503
        mock_response.raise_for_status.side_effect = httpx.HTTPStatusError(
            "Service Unavailable",
            request=MagicMock(),
            response=mock_response,
        )

        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response

        client = WardenClient(base_url="http://warden")
        client._client = mock_client

        with pytest.raises(WardenUnavailableError) as exc_info:
            await client.authorize(
                subject="user-123",
                action="invoke",
                resource="tool:test",
            )

        assert "503" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_authorize_raises_unavailable_on_http_502(self):
        """Test that authorize raises WardenUnavailableError on HTTP 502."""
        mock_response = MagicMock()
        mock_response.status_code = 502
        mock_response.raise_for_status.side_effect = httpx.HTTPStatusError(
            "Bad Gateway",
            request=MagicMock(),
            response=mock_response,
        )

        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response

        client = WardenClient(base_url="http://warden")
        client._client = mock_client

        with pytest.raises(WardenUnavailableError) as exc_info:
            await client.authorize(
                subject="user-123",
                action="invoke",
                resource="tool:test",
            )

        assert "502" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_authorize_raises_throttled_on_http_429(self):
        """Test that authorize raises WardenThrottledError on HTTP 429."""
        mock_response = MagicMock()
        mock_response.status_code = 429
        mock_response.headers = {"Retry-After": "2"}
        mock_response.raise_for_status.side_effect = httpx.HTTPStatusError(
            "Too Many Requests",
            request=MagicMock(),
            response=mock_response,
        )

        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response

        client = WardenClient(base_url="http://warden")
        client._client = mock_client

        with pytest.raises(WardenThrottledError) as exc_info:
            await client.authorize(
                subject="user-123",
                action="invoke",
                resource="tool:test",
            )

        assert exc_info.value.retry_after == 2.0

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("status_code", "expected"),
        [
            (400, AuthorizationError),
            (401, AuthenticationInvalidError),
            (403, AuthorizationError),
            (404, AuthorizationError),
            (422, AuthorizationError),
        ],
    )
    async def test_authorize_maps_4xx_to_authorization_error(
        self, status_code, expected
    ):
        """A leftover 4xx is a typed refusal, never a raw httpx error."""
        client = _mock_transport_client(
            lambda _: httpx.Response(status_code, json={"detail": "nope"})
        )

        with pytest.raises(expected) as exc_info:
            await client.authorize(subject="", action="", resource="workspace")

        assert f"({status_code}): nope" in exc_info.value.reason

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status_code", [500, 501, 507])
    async def test_authorize_maps_any_5xx_to_unavailable(self, status_code):
        """Every 5xx means Warden cannot answer, not only 502/503/504."""
        client = _mock_transport_client(lambda _: httpx.Response(status_code))

        with pytest.raises(WardenUnavailableError):
            await client.authorize(subject="", action="", resource="workspace")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "error",
        [
            httpx.RemoteProtocolError("Server disconnected"),
            httpx.ReadError("Connection reset"),
            httpx.WriteError("Broken pipe"),
        ],
    )
    async def test_authorize_maps_every_transport_error_to_unavailable(self, error):
        """Transport errors beyond connect/timeout also mean unavailable."""
        mock_client = AsyncMock()
        mock_client.post.side_effect = error
        client = WardenClient(base_url="http://warden")
        client._client = mock_client

        with pytest.raises(WardenUnavailableError):
            await client.authorize(subject="", action="", resource="workspace")

    @pytest.mark.asyncio
    async def test_authorize_ignores_unparseable_retry_after(self):
        """An HTTP-date Retry-After must not turn a 429 into a ValueError."""
        client = _mock_transport_client(
            lambda _: httpx.Response(
                429, headers={"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}
            )
        )

        with pytest.raises(WardenThrottledError) as exc_info:
            await client.authorize(subject="", action="", resource="workspace")

        assert exc_info.value.retry_after is None


class TestWardenClientBatchPermissionErrors:
    """check_resource_permissions_batch maps every failure to a typed error."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("status_code", "expected"),
        [
            (403, AuthorizationError),
            (404, AuthorizationError),
            (429, WardenThrottledError),
            (500, WardenUnavailableError),
        ],
    )
    async def test_status_errors_are_typed(self, status_code, expected):
        client = _mock_transport_client(lambda _: httpx.Response(status_code))

        with pytest.raises(expected):
            await client.check_resource_permissions_batch("tok", [], "ws-1")

    @pytest.mark.asyncio
    async def test_protocol_error_maps_to_unavailable(self):
        mock_client = AsyncMock()
        mock_client.post.side_effect = httpx.RemoteProtocolError("disconnected")
        client = WardenClient(base_url="http://warden")
        client._client = mock_client

        with pytest.raises(WardenUnavailableError):
            await client.check_resource_permissions_batch("tok", [], "ws-1")


class TestWardenClientTokenExchange:
    """Tests for WardenClient.exchange_token method."""

    @pytest.mark.asyncio
    async def test_exchange_token_sends_correct_request(self):
        """Test that exchange_token sends the right payload and headers."""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "access_token": "exec-token-123",
            "token_type": "Bearer",
            "expires_in": 86400,
            "scope": "service mlflow:read",
        }
        mock_response.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response

        client = WardenClient(base_url="http://test")
        client._client = mock_client

        result = await client.exchange_token(
            identity_token="identity-jwt-abc",
            scopes=["service", "mlflow:read"],
            workspace_id="system",
        )

        assert result == "exec-token-123"
        mock_client.post.assert_called_once_with(
            "/api/v1/token/exchange",
            json={"scope": ["service", "mlflow:read"], "workspace_id": "system"},
            headers={"Authorization": "Bearer identity-jwt-abc"},
        )

    @pytest.mark.asyncio
    async def test_exchange_token_raises_on_connect_error(self):
        """Test exchange_token raises WardenUnavailableError on connection failure."""
        mock_client = AsyncMock()
        mock_client.post.side_effect = httpx.ConnectError("Connection refused")

        client = WardenClient(base_url="http://unreachable")
        client._client = mock_client

        with pytest.raises(WardenUnavailableError):
            await client.exchange_token(
                identity_token="identity-jwt",
                scopes=["service"],
            )


class TestAcquireServiceToken:
    """Tests for WardenClient.acquire_service_token (k8s SA-token vending)."""

    @pytest.mark.asyncio
    async def test_system_token_request_shape(self, tmp_path):
        """Reads the projected SA token and POSTs it to /token/service with the
        default system-scope body."""
        sa = tmp_path / "token"
        sa.write_text("projected-sa-token\n")  # trailing newline must be stripped

        mock_response = MagicMock()
        mock_response.json.return_value = {"access_token": "svc-exec-token"}
        mock_response.raise_for_status = MagicMock()
        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response

        client = WardenClient(base_url="http://warden")
        client._client = mock_client

        result = await client.acquire_service_token(
            scopes=["service"], sa_token_path=str(sa)
        )

        assert result == "svc-exec-token"
        mock_client.post.assert_called_once_with(
            "/api/v1/token/service",
            json={"scope": ["service"], "workspace_id": "system"},
            headers={"Authorization": "Bearer projected-sa-token"},
        )

    @pytest.mark.asyncio
    @pytest.mark.asyncio
    async def test_missing_sa_token_file_raises_unavailable(self, tmp_path):
        """If the projected SA token can't be read, fail closed with a clear
        WardenUnavailableError — never silently send no/empty credentials."""
        client = WardenClient(base_url="http://warden")
        client._client = AsyncMock()  # must not be reached

        with pytest.raises(WardenUnavailableError) as exc:
            await client.acquire_service_token(
                sa_token_path=str(tmp_path / "does-not-exist")
            )
        assert "ServiceAccount token" in str(exc.value)
        client._client.post.assert_not_called()

    @pytest.mark.asyncio
    async def test_connect_error_maps_to_unavailable(self, tmp_path):
        sa = tmp_path / "token"
        sa.write_text("sa-tok")
        mock_client = AsyncMock()
        mock_client.post.side_effect = httpx.ConnectError("refused")

        client = WardenClient(base_url="http://unreachable")
        client._client = mock_client

        with pytest.raises(WardenUnavailableError):
            await client.acquire_service_token(sa_token_path=str(sa))

    @pytest.mark.asyncio
    async def test_http_403_is_an_authorization_error(self, tmp_path):
        """A 403 (e.g. SA not allowlisted) is a permanent refusal, not an outage:
        reporting it as unavailable makes callers retry it."""
        sa = tmp_path / "token"
        sa.write_text("sa-tok")
        client = _mock_transport_client(
            lambda _: httpx.Response(
                403, json={"detail": "ServiceAccount not authorized"}
            )
        )

        with pytest.raises(AuthorizationError) as exc:
            await client.acquire_service_token(sa_token_path=str(sa))
        assert "403" in exc.value.reason
        assert "ServiceAccount not authorized" in exc.value.reason


def _call_exchange_token(client: WardenClient, _tmp_path):
    return client.exchange_token(identity_token="identity-jwt")


def _call_acquire_service_token(client: WardenClient, tmp_path):
    sa = tmp_path / "token"
    sa.write_text("sa-tok")
    return client.acquire_service_token(sa_token_path=str(sa))


_TOKEN_CALLS = [
    _call_exchange_token,
    _call_acquire_service_token,
]


class TestTokenStatusMapping:
    """Token methods distinguish refusal, throttling and outage."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("call", _TOKEN_CALLS)
    @pytest.mark.parametrize("status_code", [400, 403, 404])
    async def test_4xx_is_an_authorization_error(self, call, status_code, tmp_path):
        client = _mock_transport_client(
            lambda _: httpx.Response(status_code, json={"detail": "denied"})
        )

        with pytest.raises(AuthorizationError) as exc:
            await call(client, tmp_path)
        assert f"({status_code}): denied" in exc.value.reason

    @pytest.mark.asyncio
    @pytest.mark.parametrize("call", _TOKEN_CALLS)
    async def test_plain_text_detail_is_truncated(self, call, tmp_path):
        client = _mock_transport_client(lambda _: httpx.Response(403, text="x" * 500))

        with pytest.raises(AuthorizationError) as exc:
            await call(client, tmp_path)
        assert exc.value.reason.endswith("(403): " + "x" * 200)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("call", _TOKEN_CALLS)
    async def test_non_string_detail_falls_back_to_raw_text(self, call, tmp_path):
        body = {"detail": [{"msg": "bad"}]}
        client = _mock_transport_client(lambda _: httpx.Response(422, json=body))

        with pytest.raises(AuthorizationError) as exc:
            await call(client, tmp_path)
        assert exc.value.reason.endswith(
            "(422): " + httpx.Response(422, json=body).text
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("call", _TOKEN_CALLS)
    async def test_401_is_authentication_invalid(self, call, tmp_path):
        client = _mock_transport_client(lambda _: httpx.Response(401))

        with pytest.raises(AuthenticationInvalidError):
            await call(client, tmp_path)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("call", _TOKEN_CALLS)
    async def test_429_is_throttled_with_retry_after(self, call, tmp_path):
        client = _mock_transport_client(
            lambda _: httpx.Response(429, headers={"Retry-After": "3"})
        )

        with pytest.raises(WardenThrottledError) as exc:
            await call(client, tmp_path)
        assert exc.value.retry_after == 3.0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("call", _TOKEN_CALLS)
    @pytest.mark.parametrize("status_code", [500, 503])
    async def test_5xx_is_unavailable(self, call, status_code, tmp_path):
        client = _mock_transport_client(lambda _: httpx.Response(status_code))

        with pytest.raises(WardenUnavailableError):
            await call(client, tmp_path)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("call", _TOKEN_CALLS)
    async def test_protocol_error_is_unavailable(self, call, tmp_path):
        def handler(_: httpx.Request) -> httpx.Response:
            raise httpx.RemoteProtocolError("Server disconnected")

        client = _mock_transport_client(handler)

        with pytest.raises(WardenUnavailableError):
            await call(client, tmp_path)
