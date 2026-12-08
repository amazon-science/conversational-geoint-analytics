"""Structured logging for Fangorn platform.

This module re-exports logging functionality from fangorn.heartwood.observability
for backward compatibility. The actual implementation lives in
fangorn.heartwood.observability.logger.

Example:
    from fangorn.heartwood.logging import logger, get_logger

    # Use the default logger
    logger.info("Application started")

    # Get a named logger
    log = get_logger("my-service")
    log.info("Processing request")
"""

# Re-export from observability module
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

__all__ = [
    "logger",
    "get_logger",
    "intercept_standard_logging",
    # Internals for testing
    "InterceptHandler",
    "format_extra",
    "dev_logger_sink",
    "cloudwatch_json_logger_sink",
    "custom_sink",
]
