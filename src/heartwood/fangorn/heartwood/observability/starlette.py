"""Starlette/ASGI instrumentation for OpenTelemetry.

This module provides instrumentation for Starlette applications to enable
distributed tracing. It extracts trace context from incoming requests
(traceparent header) and creates spans for request handling.

Example:
    from fangorn.heartwood.observability import instrument_starlette

    # Instrument a Starlette app
    starlette_app = Starlette(...)
    instrument_starlette(starlette_app)
"""

import logging

from opentelemetry.instrumentation.starlette import StarletteInstrumentor
from starlette.applications import Starlette

__all__ = ["instrument_starlette"]

_logger = logging.getLogger(__name__)


def instrument_starlette(app: Starlette) -> None:
    """Instrument a Starlette application for distributed tracing.

    This enables:
    - Extraction of trace context from incoming requests (traceparent header)
    - Creation of server spans for each request
    - Propagation of trace context to downstream services

    Should be called after creating the Starlette app but before running it.

    Args:
        app: The Starlette application to instrument.

    Note:
        This function is idempotent - calling it multiple times on the same
        app is safe (though wasteful).
    """
    try:
        StarletteInstrumentor.instrument_app(app)
        _logger.debug("Starlette app instrumented for tracing")
    except Exception as e:
        _logger.warning(f"Failed to instrument Starlette app: {e}")
