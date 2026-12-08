"""Tests for error propagation models."""

from datetime import datetime, timezone


class TestErrorSeverity:
    """Tests for ErrorSeverity enum."""

    def test_severity_values(self):
        """Test severity enum has expected values."""
        from fangorn.heartwood.observability.errors import ErrorSeverity

        assert ErrorSeverity.WARNING == "warning"
        assert ErrorSeverity.ERROR == "error"
        assert ErrorSeverity.CRITICAL == "critical"


class TestErrorSource:
    """Tests for ErrorSource model."""

    def test_create_error_source(self):
        """Test creating an ErrorSource."""
        from fangorn.heartwood.observability.errors import ErrorSource

        source = ErrorSource(
            service="xylem",
            component="datasets",
            operation="get",
        )

        assert source.service == "xylem"
        assert source.component == "datasets"
        assert source.operation == "get"

    def test_serialization(self):
        """Test ErrorSource serializes to dict."""
        from fangorn.heartwood.observability.errors import ErrorSource

        source = ErrorSource(
            service="xylem",
            component="datasets",
            operation="get",
        )

        data = source.model_dump()

        assert data == {
            "service": "xylem",
            "component": "datasets",
            "operation": "get",
        }


class TestPropagatedError:
    """Tests for PropagatedError model."""

    def test_create_minimal(self):
        """Test creating PropagatedError with minimal fields."""
        from fangorn.heartwood.observability.errors import ErrorSource, PropagatedError

        error = PropagatedError(
            code="TEST_ERROR",
            message="Test error message",
            source=ErrorSource(
                service="test",
                component="test",
                operation="test",
            ),
        )

        assert error.code == "TEST_ERROR"
        assert error.message == "Test error message"
        assert error.execution_id is None
        assert error.trace_id is None
        assert error.details is None
        assert error.cause is None

    def test_create_full(self):
        """Test creating PropagatedError with all fields."""
        from fangorn.heartwood.observability.errors import (
            ErrorSeverity,
            ErrorSource,
            PropagatedError,
        )

        error = PropagatedError(
            code="DATASET_NOT_FOUND",
            message="Dataset 'test' not found",
            severity=ErrorSeverity.ERROR,
            source=ErrorSource(
                service="xylem",
                component="datasets",
                operation="get",
            ),
            execution_id="exec-123",
            trace_id="abc123def456",
            details={"dataset_id": "test"},
        )

        assert error.code == "DATASET_NOT_FOUND"
        assert error.severity == ErrorSeverity.ERROR
        assert error.execution_id == "exec-123"
        assert error.trace_id == "abc123def456"
        assert error.details == {"dataset_id": "test"}

    def test_timestamp_auto_generated(self):
        """Test timestamp is automatically generated."""
        from fangorn.heartwood.observability.errors import ErrorSource, PropagatedError

        before = datetime.now(timezone.utc)

        error = PropagatedError(
            code="TEST",
            message="Test",
            source=ErrorSource(service="test", component="test", operation="test"),
        )

        after = datetime.now(timezone.utc)

        assert before <= error.timestamp <= after

    def test_nested_cause(self):
        """Test PropagatedError can have nested cause."""
        from fangorn.heartwood.observability.errors import ErrorSource, PropagatedError

        cause = PropagatedError(
            code="ROOT_CAUSE",
            message="Root cause error",
            source=ErrorSource(service="roots", component="esri", operation="query"),
        )

        error = PropagatedError(
            code="UPSTREAM_ERROR",
            message="Upstream service failed",
            source=ErrorSource(service="xylem", component="gateway", operation="call"),
            cause=cause,
        )

        assert error.cause is not None
        assert error.cause.code == "ROOT_CAUSE"

    def test_serialization(self):
        """Test PropagatedError serializes to JSON-compatible dict."""
        import json

        from fangorn.heartwood.observability.errors import ErrorSource, PropagatedError

        error = PropagatedError(
            code="TEST",
            message="Test",
            source=ErrorSource(service="test", component="test", operation="test"),
        )

        data = error.model_dump(mode="json")

        # Should be JSON serializable
        json_str = json.dumps(data)
        assert json_str is not None


class TestErrorResponse:
    """Tests for ErrorResponse model."""

    def test_create_error_response(self):
        """Test creating an ErrorResponse."""
        from fangorn.heartwood.observability.errors import (
            ErrorResponse,
            ErrorSource,
            PropagatedError,
        )

        error = PropagatedError(
            code="TEST",
            message="Test",
            source=ErrorSource(service="test", component="test", operation="test"),
        )

        response = ErrorResponse(error=error)

        assert response.success is False
        assert response.error.code == "TEST"


class TestFangornErrorToPropagatedError:
    """Tests for FangornError.to_propagated_error method."""

    def test_converts_to_propagated_error(self):
        """Test FangornError converts to PropagatedError."""
        from fangorn.heartwood.exceptions import NotFoundError
        from fangorn.heartwood.observability.errors import PropagatedError

        exc = NotFoundError("Resource not found", details={"id": "123"})

        error = exc.to_propagated_error(
            service="xylem",
            component="datasets",
            operation="get",
        )

        assert isinstance(error, PropagatedError)
        assert error.code == "NOT_FOUND_ERROR"
        assert error.message == "Resource not found"
        assert error.source.service == "xylem"
        assert error.source.component == "datasets"
        assert error.source.operation == "get"
        assert error.details == {"id": "123"}

    def test_includes_execution_id(self):
        """Test execution_id is included when provided."""
        from fangorn.heartwood.exceptions import FangornError

        exc = FangornError("Test error")

        error = exc.to_propagated_error(
            service="test",
            component="test",
            operation="test",
            execution_id="exec-456",
        )

        assert error.execution_id == "exec-456"

    def test_derives_error_code_from_class_name(self):
        """Test error code is derived from exception class name."""
        from fangorn.heartwood.exceptions import (
            AlreadyExistsError,
            ConfigurationError,
            ValidationError,
        )

        config_error = ConfigurationError("Config error")
        validation_error = ValidationError("Validation error")
        exists_error = AlreadyExistsError("Already exists")

        assert (
            config_error.to_propagated_error("s", "c", "o").code
            == "CONFIGURATION_ERROR"
        )
        assert (
            validation_error.to_propagated_error("s", "c", "o").code
            == "VALIDATION_ERROR"
        )
        assert (
            exists_error.to_propagated_error("s", "c", "o").code
            == "ALREADY_EXISTS_ERROR"
        )
