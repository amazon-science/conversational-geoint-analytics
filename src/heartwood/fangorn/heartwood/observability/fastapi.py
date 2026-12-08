"""FastAPI instrumentation for OpenTelemetry.

This module provides automatic instrumentation for FastAPI applications,
including request tracing and Fangorn context extraction from headers.

Example:
    from fastapi import FastAPI
    from fangorn.heartwood.observability import instrument_fastapi

    app = FastAPI()
    instrument_fastapi(app)
"""

from typing import TYPE_CHECKING, Callable

from opentelemetry import trace
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from starlette.requests import Request
from starlette.responses import Response

from fangorn.heartwood.observability.constants import (
    ATTR_EXECUTION_ID,
    ATTR_WORKSPACE_ID,
)
from fangorn.heartwood.utils.constants import HEADER_EXECUTION_ID, HEADER_WORKSPACE_ID

if TYPE_CHECKING:
    from fastapi import FastAPI


def instrument_fastapi(app: "FastAPI") -> None:
    """Instrument a FastAPI application with OpenTelemetry tracing.

    Adds automatic request/response tracing and middleware to extract
    Fangorn context headers (execution_id, workspace_id) as span attributes.

    Args:
        app: FastAPI application instance to instrument
    """
    FastAPIInstrumentor.instrument_app(app)

    app.middleware("http")(_create_fangorn_context_middleware())


def _create_fangorn_context_middleware() -> Callable:
    """Create middleware that extracts Fangorn headers into span attributes."""

    async def fangorn_context_middleware(
        request: Request,
        call_next: Callable,
    ) -> Response:
        """Extract Fangorn context headers and add to current span."""
        span = trace.get_current_span()

        execution_id = request.headers.get(HEADER_EXECUTION_ID)
        if execution_id:
            span.set_attribute(ATTR_EXECUTION_ID, execution_id)

        workspace_id = request.headers.get(HEADER_WORKSPACE_ID)
        if workspace_id:
            span.set_attribute(ATTR_WORKSPACE_ID, workspace_id)

        return await call_next(request)

    return fangorn_context_middleware
