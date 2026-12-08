"""Tests for authorization exceptions."""

import pytest

from fangorn.heartwood.exceptions.auth import (
    AuthenticationExpiredError,
    AuthenticationInvalidError,
    AuthenticationRequiredError,
    AuthorizationError,
    WardenUnavailableError,
    WorkspaceAccessDeniedError,
)
from fangorn.heartwood.exceptions.base import FangornError
from fangorn.heartwood.exceptions.codes import ErrorCode


class TestAuthorizationExceptions:
    """Tests for authorization exception hierarchy."""

    def test_authorization_error_has_permission_denied_code(self) -> None:
        """AuthorizationError defaults to PERMISSION_DENIED."""
        error = AuthorizationError("access denied")
        assert error.error_code == ErrorCode.PERMISSION_DENIED
        assert error.reason == "access denied"

    def test_authorization_error_with_request_id(self) -> None:
        """AuthorizationError stores request_id for audit trail."""
        error = AuthorizationError("denied", request_id="req-123")
        assert error.request_id == "req-123"

    def test_authentication_required_error_has_code(self) -> None:
        """AuthenticationRequiredError has AUTH_REQUIRED code."""
        error = AuthenticationRequiredError()
        assert error.error_code == ErrorCode.AUTH_REQUIRED

    def test_authentication_required_error_custom_message(self) -> None:
        """AuthenticationRequiredError accepts custom message."""
        error = AuthenticationRequiredError("Token missing from request")
        assert "Token missing" in str(error)
        assert error.error_code == ErrorCode.AUTH_REQUIRED

    def test_authentication_invalid_error_has_code(self) -> None:
        """AuthenticationInvalidError has AUTH_INVALID code."""
        error = AuthenticationInvalidError()
        assert error.error_code == ErrorCode.AUTH_INVALID

    def test_authentication_invalid_error_custom_message(self) -> None:
        """AuthenticationInvalidError accepts custom message."""
        error = AuthenticationInvalidError("Signature verification failed")
        assert "Signature" in str(error)
        assert error.error_code == ErrorCode.AUTH_INVALID

    def test_authentication_expired_error_has_code(self) -> None:
        """AuthenticationExpiredError has AUTH_EXPIRED code."""
        error = AuthenticationExpiredError()
        assert error.error_code == ErrorCode.AUTH_EXPIRED

    def test_authentication_expired_error_custom_message(self) -> None:
        """AuthenticationExpiredError accepts custom message."""
        error = AuthenticationExpiredError("Token expired at 2024-01-01")
        assert "2024-01-01" in str(error)
        assert error.error_code == ErrorCode.AUTH_EXPIRED

    def test_workspace_access_denied_has_code(self) -> None:
        """WorkspaceAccessDeniedError has WORKSPACE_ACCESS_DENIED code."""
        error = WorkspaceAccessDeniedError("ws-123")
        assert error.error_code == ErrorCode.WORKSPACE_ACCESS_DENIED
        assert "ws-123" in str(error)

    def test_workspace_access_denied_stores_workspace_id(self) -> None:
        """WorkspaceAccessDeniedError stores workspace_id attribute."""
        error = WorkspaceAccessDeniedError("ws-456")
        assert error.workspace_id == "ws-456"

    def test_workspace_access_denied_custom_reason(self) -> None:
        """WorkspaceAccessDeniedError accepts custom reason."""
        error = WorkspaceAccessDeniedError("ws-789", "User not a member")
        assert "User not a member" in str(error)
        assert error.error_code == ErrorCode.WORKSPACE_ACCESS_DENIED

    def test_warden_unavailable_has_service_unavailable_code(self) -> None:
        """WardenUnavailableError has SERVICE_UNAVAILABLE code."""
        error = WardenUnavailableError()
        assert error.error_code == ErrorCode.SERVICE_UNAVAILABLE

    def test_warden_unavailable_custom_message(self) -> None:
        """WardenUnavailableError accepts custom message."""
        error = WardenUnavailableError("Connection refused to warden:8010")
        assert "Connection refused" in str(error)
        assert error.error_code == ErrorCode.SERVICE_UNAVAILABLE

    def test_all_auth_errors_inherit_from_fangorn_error(self) -> None:
        """All auth exceptions inherit from FangornError."""
        errors = [
            AuthorizationError("test"),
            AuthenticationRequiredError(),
            AuthenticationInvalidError(),
            AuthenticationExpiredError(),
            WorkspaceAccessDeniedError("ws"),
            WardenUnavailableError(),
        ]
        for error in errors:
            assert isinstance(error, FangornError)
            assert hasattr(error, "error_code")
            assert hasattr(error, "to_propagated_error")

    def test_all_auth_errors_have_valid_error_codes(self) -> None:
        """All auth exceptions have valid ErrorCode enum values."""
        errors = [
            AuthorizationError("test"),
            AuthenticationRequiredError(),
            AuthenticationInvalidError(),
            AuthenticationExpiredError(),
            WorkspaceAccessDeniedError("ws"),
            WardenUnavailableError(),
        ]
        for error in errors:
            assert isinstance(error.error_code, ErrorCode)

    def test_authorization_error_to_propagated_error(self) -> None:
        """AuthorizationError can be converted to PropagatedError."""
        error = AuthorizationError("access denied", request_id="req-123")
        propagated = error.to_propagated_error(
            service="xylem",
            component="gateway",
            operation="invoke_tool",
        )
        assert propagated.code == ErrorCode.PERMISSION_DENIED.value
        assert propagated.message == "access denied"
        assert propagated.source.service == "xylem"


class TestAuthorizationErrorInheritance:
    """Tests for authorization error inheritance chain."""

    def test_authentication_required_inherits_from_authorization(self) -> None:
        """AuthenticationRequiredError inherits from AuthorizationError."""
        error = AuthenticationRequiredError()
        assert isinstance(error, AuthorizationError)

    def test_authentication_invalid_inherits_from_authorization(self) -> None:
        """AuthenticationInvalidError inherits from AuthorizationError."""
        error = AuthenticationInvalidError()
        assert isinstance(error, AuthorizationError)

    def test_authentication_expired_inherits_from_authorization(self) -> None:
        """AuthenticationExpiredError inherits from AuthorizationError."""
        error = AuthenticationExpiredError()
        assert isinstance(error, AuthorizationError)

    def test_workspace_access_denied_inherits_from_authorization(self) -> None:
        """WorkspaceAccessDeniedError inherits from AuthorizationError."""
        error = WorkspaceAccessDeniedError("ws")
        assert isinstance(error, AuthorizationError)

    def test_warden_unavailable_does_not_inherit_from_authorization(self) -> None:
        """WardenUnavailableError inherits from FangornError, not AuthorizationError."""
        error = WardenUnavailableError()
        assert isinstance(error, FangornError)
        assert not isinstance(error, AuthorizationError)

    def test_can_catch_all_auth_errors_with_authorization_error(self) -> None:
        """All auth errors except WardenUnavailableError can be caught as AuthorizationError."""
        auth_errors = [
            AuthorizationError("test"),
            AuthenticationRequiredError(),
            AuthenticationInvalidError(),
            AuthenticationExpiredError(),
            WorkspaceAccessDeniedError("ws"),
        ]
        for error in auth_errors:
            with pytest.raises(AuthorizationError):
                raise error
