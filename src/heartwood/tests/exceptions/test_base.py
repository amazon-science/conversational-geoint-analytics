"""Tests for heartwood base exceptions."""

from fangorn.heartwood.exceptions.base import (
    AlreadyExistsError,
    ConfigurationError,
    DependencyError,
    FangornError,
    NotFoundError,
    PermissionError,
    TimeoutError,
    ValidationError,
)
from fangorn.heartwood.exceptions.codes import ErrorCode


class TestFangornError:
    def test_basic_creation(self):
        error = FangornError("Something went wrong")
        assert str(error) == "Something went wrong"
        assert error.message == "Something went wrong"

    def test_with_details(self):
        error = FangornError("Error", details={"key": "value"})
        assert error.details == {"key": "value"}

    def test_default_details(self):
        error = FangornError("Error")
        assert error.details == {}

    def test_default_error_code(self):
        error = FangornError("Error")
        assert error.error_code is None

    def test_with_error_code(self):
        error = FangornError("Error", error_code=ErrorCode.UNKNOWN)
        assert error.error_code == ErrorCode.UNKNOWN

    def test_derive_error_code(self):
        error = FangornError("Error")
        code = error._derive_error_code()
        assert code == "FANGORN_ERROR"

    def test_to_propagated_error(self):
        error = FangornError("Test error", details={"ctx": "test"})
        propagated = error.to_propagated_error(
            service="xylem",
            component="gateway",
            operation="query",
        )
        assert propagated.message == "Test error"
        assert propagated.source.service == "xylem"
        assert propagated.source.component == "gateway"

    def test_to_propagated_error_with_error_code(self):
        error = FangornError("Error", error_code=ErrorCode.TIMEOUT)
        propagated = error.to_propagated_error(
            service="entmoot",
            component="executor",
            operation="invoke",
        )
        assert propagated.code == ErrorCode.TIMEOUT.value

    def test_to_propagated_error_with_execution_id(self):
        error = FangornError("Error")
        propagated = error.to_propagated_error(
            service="xylem",
            component="gateway",
            operation="query",
            execution_id="exec-123",
        )
        assert propagated.execution_id == "exec-123"


class TestSubclasses:
    def test_configuration_error(self):
        error = ConfigurationError("Bad config")
        assert isinstance(error, FangornError)
        assert str(error) == "Bad config"

    def test_validation_error(self):
        error = ValidationError("Invalid input")
        assert isinstance(error, FangornError)

    def test_not_found_error(self):
        error = NotFoundError("Resource not found")
        assert isinstance(error, FangornError)

    def test_already_exists_error(self):
        error = AlreadyExistsError("Already exists")
        assert isinstance(error, FangornError)

    def test_permission_error(self):
        error = PermissionError("Not allowed")
        assert isinstance(error, FangornError)
        assert error.error_code == ErrorCode.PERMISSION_DENIED

    def test_timeout_error(self):
        error = TimeoutError("Timed out")
        assert isinstance(error, FangornError)
        assert error.error_code == ErrorCode.TIMEOUT

    def test_dependency_error(self):
        error = DependencyError("Dependency failed")
        assert isinstance(error, FangornError)

    def test_derive_code_for_not_found(self):
        error = NotFoundError("Missing")
        code = error._derive_error_code()
        assert code == "NOT_FOUND_ERROR"
