"""Tests for structured error codes.

Tests the ErrorCode enum and its integration with FangornError.
"""

import pytest

from fangorn.heartwood.exceptions import ErrorCode, FangornError
from fangorn.heartwood.exceptions.auth import AuthenticationRequiredError
from fangorn.heartwood.exceptions.base import (
    NotFoundError,
    PermissionError,
    TimeoutError,
)


class TestErrorCode:
    """Tests for ErrorCode enum."""

    def test_all_codes_exist(self) -> None:
        """Verify all expected error codes are defined."""
        expected_codes = [
            # Data availability
            "DATA_UNAVAILABLE",
            "DATASET_NOT_FOUND",
            "DATASET_EMPTY",
            # Schema/query
            "SCHEMA_MISMATCH",
            "QUERY_ERROR",
            "UPSTREAM_TOO_LARGE",
            # Tool/capability
            "TOOL_NOT_FOUND",
            "SERVER_NOT_FOUND",
            "SERVER_UNREACHABLE",
            "CAPABILITY_UNAVAILABLE",
            "CAPABILITY_INPUT_ERROR",
            "CAPABILITY_MODEL_ERROR",
            "CAPABILITY_TIMEOUT",
            "INVOCATION_ERROR",
            "TRAINING_JOB_NOT_FOUND",
            "CAPABILITY_NOT_EVALUABLE",
            "ENDPOINT_IN_USE",
            # Transient
            "TIMEOUT",
            "CAPABILITY_NOT_READY",
            "RATE_LIMITED",
            "SERVICE_UNAVAILABLE",
            "CONNECTION_ERROR",
            # Auth
            "AUTH_REQUIRED",
            "AUTH_INVALID",
            "AUTH_EXPIRED",
            "PERMISSION_DENIED",
            "WORKSPACE_ACCESS_DENIED",
            # Session
            "SESSION_UNRECOVERABLE",
            # Unknown
            "UNKNOWN",
        ]

        for code_name in expected_codes:
            assert hasattr(ErrorCode, code_name), f"Missing ErrorCode.{code_name}"
            code = getattr(ErrorCode, code_name)
            assert code.value == code_name

    def test_error_code_is_string_enum(self) -> None:
        """ErrorCode values should be strings for JSON serialization."""
        assert ErrorCode.TIMEOUT == "TIMEOUT"
        assert ErrorCode.UNKNOWN == "UNKNOWN"
        assert isinstance(ErrorCode.DATA_UNAVAILABLE.value, str)

    def test_error_code_from_string(self) -> None:
        """ErrorCode can be constructed from string value."""
        code = ErrorCode("TIMEOUT")
        assert code == ErrorCode.TIMEOUT

    def test_invalid_error_code_raises(self) -> None:
        """Invalid string raises ValueError."""
        with pytest.raises(ValueError):
            ErrorCode("INVALID_CODE")


class TestFangornErrorWithCode:
    """Tests for FangornError error_code integration."""

    def test_default_error_code_is_none(self) -> None:
        """Base FangornError has no default error code."""
        error = FangornError("test error")
        assert error.error_code is None

    def test_error_code_via_constructor(self) -> None:
        """Error code can be set via constructor."""
        error = FangornError("test error", error_code=ErrorCode.TIMEOUT)
        assert error.error_code == ErrorCode.TIMEOUT

    def test_error_code_accessible_as_attribute(self) -> None:
        """Error code is accessible via .error_code attribute."""
        error = FangornError("test", error_code=ErrorCode.DATA_UNAVAILABLE)
        assert error.error_code == ErrorCode.DATA_UNAVAILABLE
        assert error.error_code.value == "DATA_UNAVAILABLE"

    def test_subclass_can_override_default(self) -> None:
        """Subclasses can set class-level default error code."""

        class CustomError(FangornError):
            error_code = ErrorCode.SCHEMA_MISMATCH

        error = CustomError("schema issue")
        assert error.error_code == ErrorCode.SCHEMA_MISMATCH

    def test_instance_override_takes_precedence(self) -> None:
        """Instance-level error_code overrides class default."""

        class CustomError(FangornError):
            error_code = ErrorCode.SCHEMA_MISMATCH

        error = CustomError("different issue", error_code=ErrorCode.QUERY_ERROR)
        assert error.error_code == ErrorCode.QUERY_ERROR


class TestBuiltinExceptionsHaveErrorCodes:
    """Tests for built-in exception error codes."""

    def test_timeout_error_has_code(self) -> None:
        """TimeoutError has TIMEOUT error code."""
        error = TimeoutError("operation timed out")
        assert error.error_code == ErrorCode.TIMEOUT

    def test_permission_error_has_code(self) -> None:
        """PermissionError has PERMISSION_DENIED error code."""
        error = PermissionError("access denied")
        assert error.error_code == ErrorCode.PERMISSION_DENIED

    def test_auth_required_error_has_code(self) -> None:
        """AuthenticationRequiredError has AUTH_REQUIRED error code."""
        error = AuthenticationRequiredError()
        assert error.error_code == ErrorCode.AUTH_REQUIRED

    def test_not_found_error_no_default_code(self) -> None:
        """NotFoundError has no default code (uses derived code)."""
        error = NotFoundError("resource not found")
        # NotFoundError doesn't set a default, so it's None
        assert error.error_code is None


class TestToPropagatedError:
    """Tests for to_propagated_error with error codes."""

    def test_propagated_error_includes_code(self) -> None:
        """to_propagated_error includes the error code."""
        error = FangornError("test", error_code=ErrorCode.DATASET_NOT_FOUND)
        propagated = error.to_propagated_error(
            service="test-service",
            component="test-component",
            operation="test-op",
        )
        assert propagated.code == "DATASET_NOT_FOUND"

    def test_propagated_error_derives_code_when_none(self) -> None:
        """to_propagated_error derives code from class name when no error_code."""
        error = NotFoundError("missing")
        propagated = error.to_propagated_error(
            service="test-service",
            component="test-component",
            operation="test-op",
        )
        # Derived from class name: NotFoundError -> NOT_FOUND_ERROR
        assert propagated.code == "NOT_FOUND_ERROR"

    def test_propagated_error_with_subclass_default(self) -> None:
        """to_propagated_error uses subclass default error code."""
        error = TimeoutError("timed out")
        propagated = error.to_propagated_error(
            service="gateway",
            component="mcp",
            operation="invoke",
        )
        assert propagated.code == "TIMEOUT"
