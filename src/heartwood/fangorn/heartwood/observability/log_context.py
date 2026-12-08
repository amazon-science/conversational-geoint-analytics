"""Loguru-OpenTelemetry bridge for log-trace correlation.

This module provides utilities to extract trace context from the current
OpenTelemetry span and include it in log records.

Example:
    from fangorn.heartwood.observability.log_context import get_trace_context

    trace_ctx = get_trace_context()
    # Returns: {"trace_id": "abc123...", "span_id": "def456..."}
    # Or empty dict if no active span
"""

import logging

# Use standard logging to avoid circular import with fangorn.heartwood.logging
_logger = logging.getLogger(__name__)

try:
    from opentelemetry import trace

    _HAS_OTEL = True
except ImportError:
    _HAS_OTEL = False


def get_trace_context() -> dict[str, str]:
    """Extract trace context from the current OpenTelemetry span.

    Returns a dictionary with trace_id and span_id if a valid span exists,
    otherwise returns an empty dictionary.

    Returns:
        Dictionary with trace_id and span_id, or empty dict if no span
    """
    if not _HAS_OTEL:
        return {}

    try:
        span = trace.get_current_span()
        span_context = span.get_span_context()

        # Check if span context is valid (not a no-op span)
        if span_context.is_valid:
            return {
                "trace_id": format(span_context.trace_id, "032x"),
                "span_id": format(span_context.span_id, "016x"),
            }
    except Exception as e:
        _logger.warning(f"Failed to extract trace context: {e}")

    return {}
