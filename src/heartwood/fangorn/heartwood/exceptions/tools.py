"""Tool-related exceptions."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .base import FangornError, NotFoundError

if TYPE_CHECKING:
    from fangorn.heartwood.exceptions.codes import ErrorCode


class ToolNotFoundError(NotFoundError):
    """Raised when a tool is not found."""

    def __init__(
        self,
        message: str,
        details: dict | None = None,
        error_code: ErrorCode | None = None,
    ):
        from fangorn.heartwood.exceptions.codes import ErrorCode  # noqa: PLC0415

        super().__init__(message, details, error_code or ErrorCode.TOOL_NOT_FOUND)


class ToolExecutionError(FangornError):
    """Raised when tool execution fails."""

    def __init__(
        self,
        message: str,
        details: dict | None = None,
        error_code: ErrorCode | None = None,
    ):
        from fangorn.heartwood.exceptions.codes import ErrorCode  # noqa: PLC0415

        super().__init__(message, details, error_code or ErrorCode.INVOCATION_ERROR)


class ToolTimeoutError(FangornError):
    """Raised when tool execution times out."""

    def __init__(
        self,
        message: str,
        details: dict | None = None,
        error_code: ErrorCode | None = None,
    ):
        from fangorn.heartwood.exceptions.codes import ErrorCode  # noqa: PLC0415

        super().__init__(message, details, error_code or ErrorCode.TIMEOUT)


class ToolValidationError(FangornError):
    """Raised when tool input validation fails."""

    def __init__(
        self,
        message: str,
        details: dict | None = None,
        error_code: ErrorCode | None = None,
    ):
        from fangorn.heartwood.exceptions.codes import ErrorCode  # noqa: PLC0415

        super().__init__(message, details, error_code or ErrorCode.QUERY_ERROR)


class ToolSchemaError(FangornError):
    """Raised when there's an error with tool schema."""

    def __init__(
        self,
        message: str,
        details: dict | None = None,
        error_code: ErrorCode | None = None,
    ):
        from fangorn.heartwood.exceptions.codes import ErrorCode  # noqa: PLC0415

        super().__init__(message, details, error_code or ErrorCode.SCHEMA_MISMATCH)
