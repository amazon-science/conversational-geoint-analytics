"""HTTP client instrumentation for OpenTelemetry.

This module provides automatic instrumentation for HTTPX clients,
enabling trace context propagation on outbound HTTP requests.

Example:
    from fangorn.heartwood.observability import instrument_http_clients

    # Call once at service startup
    instrument_http_clients()

    # All subsequent HTTPX requests will include traceparent header
    async with httpx.AsyncClient() as client:
        response = await client.get("https://api.example.com")
"""

import logging

from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

__all__ = ["instrument_http_clients"]

_logger = logging.getLogger(__name__)


def instrument_http_clients() -> None:
    """Instrument HTTPX clients for automatic trace propagation.

    After calling this function, all HTTPX requests will automatically
    include the W3C traceparent header for distributed tracing.

    This function is idempotent - calling it multiple times is safe
    and will only instrument once.
    """
    instrumentor = HTTPXClientInstrumentor()
    if not instrumentor.is_instrumented_by_opentelemetry:
        instrumentor.instrument()
        _logger.debug("HTTPX client instrumentation enabled")
    else:
        _logger.debug("HTTPX client already instrumented, skipping")
