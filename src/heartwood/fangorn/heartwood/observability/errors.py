"""Error propagation models for cross-service error handling.

This module provides structured error models that capture trace context
and enable error chain propagation across service boundaries.

Example:
    from fangorn.heartwood.observability.errors import PropagatedError, ErrorSeverity

    error = PropagatedError(
        code="DATASET_NOT_FOUND",
        message="Dataset 'test' not found",
        severity=ErrorSeverity.ERROR,
        source=ErrorSource(service="xylem", component="datasets", operation="get"),
    )
"""

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class ErrorSeverity(str, Enum):
    """Severity level for propagated errors."""

    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


class ErrorSource(BaseModel):
    """Source location of an error within the system."""

    service: str = Field(description="Service name where error originated")
    component: str = Field(description="Component within the service")
    operation: str = Field(description="Operation that failed")


class PropagatedError(BaseModel):
    """Structured error for cross-service propagation.

    Captures error details along with trace context for debugging
    distributed failures.
    """

    code: str = Field(description="Machine-readable error code")
    message: str = Field(description="Human-readable error message")
    severity: ErrorSeverity = Field(
        default=ErrorSeverity.ERROR,
        description="Error severity level",
    )
    source: ErrorSource = Field(description="Error source location")
    execution_id: str | None = Field(
        default=None,
        description="Fangorn execution ID from Warden",
    )
    trace_id: str | None = Field(
        default=None,
        description="OpenTelemetry trace ID",
    )
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="When the error occurred",
    )
    details: dict[str, Any] | None = Field(
        default=None,
        description="Additional error context",
    )
    cause: "PropagatedError | None" = Field(
        default=None,
        description="Upstream error that caused this error",
    )


class ErrorResponse(BaseModel):
    """API response wrapper for propagated errors."""

    error: PropagatedError = Field(description="The propagated error")
    success: bool = Field(default=False, description="Always false for errors")
