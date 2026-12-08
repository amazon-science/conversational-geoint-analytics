"""Tests for heartwood tool exceptions."""

from fangorn.heartwood.exceptions.base import FangornError, NotFoundError
from fangorn.heartwood.exceptions.codes import ErrorCode
from fangorn.heartwood.exceptions.tools import (
    ToolExecutionError,
    ToolNotFoundError,
    ToolSchemaError,
    ToolTimeoutError,
    ToolValidationError,
)


class TestToolExceptions:
    def test_tool_not_found_error(self):
        error = ToolNotFoundError("Tool missing")
        assert isinstance(error, NotFoundError)

    def test_tool_execution_error(self):
        error = ToolExecutionError("Execution failed")
        assert isinstance(error, FangornError)

    def test_tool_timeout_error(self):
        error = ToolTimeoutError("Tool timeout")
        assert isinstance(error, FangornError)

    def test_tool_validation_error(self):
        error = ToolValidationError("Invalid input")
        assert isinstance(error, FangornError)

    def test_tool_schema_error(self):
        error = ToolSchemaError("Bad schema")
        assert isinstance(error, FangornError)


class TestToolExceptionErrorCodes:
    """Tests that tool exceptions carry correct default error codes."""

    def test_tool_not_found_has_code(self):
        error = ToolNotFoundError("Tool missing")
        assert error.error_code == ErrorCode.TOOL_NOT_FOUND

    def test_tool_execution_has_code(self):
        error = ToolExecutionError("Execution failed")
        assert error.error_code == ErrorCode.INVOCATION_ERROR

    def test_tool_timeout_has_code(self):
        error = ToolTimeoutError("Tool timeout")
        assert error.error_code == ErrorCode.TIMEOUT

    def test_tool_validation_has_code(self):
        error = ToolValidationError("Invalid input")
        assert error.error_code == ErrorCode.QUERY_ERROR

    def test_tool_schema_has_code(self):
        error = ToolSchemaError("Bad schema")
        assert error.error_code == ErrorCode.SCHEMA_MISMATCH

    def test_tool_not_found_code_override(self):
        """Instance-level error_code overrides the default."""
        error = ToolNotFoundError("missing", error_code=ErrorCode.SERVER_NOT_FOUND)
        assert error.error_code == ErrorCode.SERVER_NOT_FOUND

    def test_tool_execution_code_override(self):
        error = ToolExecutionError("failed", error_code=ErrorCode.UNKNOWN)
        assert error.error_code == ErrorCode.UNKNOWN

    def test_tool_not_found_propagated_error(self):
        """to_propagated_error uses the default error code."""
        error = ToolNotFoundError("Tool X not found")
        propagated = error.to_propagated_error(
            service="entmoot",
            component="executor",
            operation="invoke",
        )
        assert propagated.code == "TOOL_NOT_FOUND"

    def test_tool_timeout_propagated_error(self):
        error = ToolTimeoutError("Timed out after 30s")
        propagated = error.to_propagated_error(
            service="entmoot",
            component="executor",
            operation="invoke",
        )
        assert propagated.code == "TIMEOUT"
