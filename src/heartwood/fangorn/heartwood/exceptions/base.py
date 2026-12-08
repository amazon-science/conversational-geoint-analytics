"""Base exception classes for Fangorn core."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fangorn.heartwood.observability.errors import (
    ErrorSeverity,
    ErrorSource,
    PropagatedError,
)
from fangorn.heartwood.observability.log_context import get_trace_context

if TYPE_CHECKING:
    from fangorn.heartwood.exceptions.codes import ErrorCode


class FangornError(Exception):
    """Base exception for all Fangorn errors.

    Attributes:
        error_code: Structured error code for cross-service classification.
            Subclasses can override this at the class level.
    """

    error_code: ErrorCode | None = None

    def __init__(
        self,
        message: str,
        details: dict | None = None,
        error_code: ErrorCode | None = None,
    ):
        """Initialize the exception.

        Args:
            message: Error message
            details: Additional error details
            error_code: Optional error code override. If not provided,
                uses the class-level default.
        """
        super().__init__(message)
        self.message = message
        self.details = details or {}
        if error_code is not None:
            self.error_code = error_code

    def to_propagated_error(
        self,
        service: str,
        component: str,
        operation: str,
        execution_id: str | None = None,
    ) -> "PropagatedError":
        """Convert this exception to a PropagatedError for cross-service propagation.

        Captures the current trace context from OpenTelemetry if available.

        Args:
            service: Service name where error occurred
            component: Component within the service
            operation: Operation that failed
            execution_id: Optional Fangorn execution ID

        Returns:
            PropagatedError instance with trace context
        """

        trace_ctx = get_trace_context()
        trace_id = trace_ctx.get("trace_id")

        if self.error_code is not None:
            error_code = self.error_code.value
        else:
            error_code = self._derive_error_code()

        return PropagatedError(
            code=error_code,
            message=self.message,
            severity=ErrorSeverity.ERROR,
            source=ErrorSource(
                service=service,
                component=component,
                operation=operation,
            ),
            execution_id=execution_id,
            trace_id=trace_id,
            details=self.details if self.details else None,
        )

    def _derive_error_code(self) -> str:
        """Derive error code from exception class name.

        Converts class name to UPPER_SNAKE_CASE format.
        e.g., NotFoundError -> NOT_FOUND_ERROR
        """
        class_name = self.__class__.__name__
        code = ""
        for i, char in enumerate(class_name):
            if char.isupper() and i > 0:
                code += "_"
            code += char.upper()
        return code


class ConfigurationError(FangornError):
    """Raised when there's a configuration error."""

    pass


class ValidationError(FangornError):
    """Raised when validation fails."""

    pass


class NotFoundError(FangornError):
    """Raised when a resource is not found."""

    pass


class AlreadyExistsError(FangornError):
    """Raised when attempting to create a resource that already exists."""

    pass


class PermissionError(FangornError):
    """Raised when an operation is not permitted."""

    def __init__(
        self,
        message: str,
        details: dict | None = None,
        error_code: ErrorCode | None = None,
    ):
        from fangorn.heartwood.exceptions.codes import ErrorCode  # noqa: PLC0415

        super().__init__(message, details, error_code or ErrorCode.PERMISSION_DENIED)


class TimeoutError(FangornError):
    """Raised when an operation times out."""

    def __init__(
        self,
        message: str,
        details: dict | None = None,
        error_code: ErrorCode | None = None,
    ):
        from fangorn.heartwood.exceptions.codes import ErrorCode  # noqa: PLC0415

        super().__init__(message, details, error_code or ErrorCode.TIMEOUT)


class DependencyError(FangornError):
    """Raised when a dependency error occurs."""

    pass
