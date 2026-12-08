"""Observability module for logging, distributed tracing, and error propagation.

This module provides the core observability infrastructure for Fangorn services:
- Structured logging with Loguru and OTEL trace context
- OpenTelemetry tracing configuration and instrumentation
- Error propagation models for cross-service error handling

Import order is important to avoid circular imports:
1. log_context (no dependencies)
2. logger (depends on log_context)
3. tracing (depends on logger)
4. other modules

Example:
    from fangorn.heartwood.observability import (
        # Logging
        logger,
        get_logger,
        intercept_standard_logging,
        # Tracing
        configure_tracing,
        get_tracer,
        instrument_fastapi,
        instrument_http_clients,
        trace_mcp_call,
    )

    # Configure tracing at startup
    configure_tracing()

    # Get a named logger
    log = get_logger("my-service")
    log.info("Service started")
"""

# 1. Log context - no dependencies, must be first
# 2. Error models - depend only on pydantic, no OTEL
from fangorn.heartwood.observability.errors import (
    ErrorResponse,
    ErrorSeverity,
    ErrorSource,
    PropagatedError,
)
from fangorn.heartwood.observability.log_context import get_trace_context

# 3. Logger - depends on log_context + loguru (always available)
from fangorn.heartwood.observability.logger import (
    InterceptHandler,
    cloudwatch_json_logger_sink,
    custom_sink,
    dev_logger_sink,
    format_extra,
    get_logger,
    intercept_standard_logging,
    logger,
)


# 4. Heavy instrumentation — deferred so lightweight consumers
#    (Flink, Spark) that only need config/iceberg/logging don't
#    pull in fastapi, httpx, or opentelemetry SDK at import time.
def __getattr__(name: str):
    _deferred = {
        "configure_tracing": (".tracing", "configure_tracing"),
        "get_tracer": (".tracing", "get_tracer"),
        "shutdown_tracing": (".tracing", "shutdown_tracing"),
        "reset_tracing_for_tests": (".tracing", "reset_tracing_for_tests"),
        "instrument_fastapi": (".fastapi", "instrument_fastapi"),
        "instrument_http_clients": (".http", "instrument_http_clients"),
        "instrument_starlette": (".starlette", "instrument_starlette"),
        "trace_mcp_call": (".mcp", "trace_mcp_call"),
    }
    if name in _deferred:
        module_path, attr = _deferred[name]
        import importlib

        # nosemgrep: python.lang.security.audit.non-literal-import.non-literal-import
        mod = importlib.import_module(module_path, __package__)
        return getattr(mod, attr)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    # Logging
    "logger",
    "get_logger",
    "intercept_standard_logging",
    "get_trace_context",
    # Logging internals (for testing)
    "InterceptHandler",
    "format_extra",
    "dev_logger_sink",
    "cloudwatch_json_logger_sink",
    "custom_sink",
    # Tracing configuration
    "configure_tracing",
    "get_tracer",
    "shutdown_tracing",
    "reset_tracing_for_tests",
    # Instrumentation
    "instrument_fastapi",
    "instrument_http_clients",
    "instrument_starlette",
    "trace_mcp_call",
    # Error propagation
    "ErrorSeverity",
    "ErrorSource",
    "PropagatedError",
    "ErrorResponse",
]
