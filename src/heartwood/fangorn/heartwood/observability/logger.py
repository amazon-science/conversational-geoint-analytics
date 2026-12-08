"""Structured logging implementation using Loguru with OTEL integration.

This module provides the core logging infrastructure for Fangorn, including:
- Loguru-based structured logging
- Automatic trace context injection from OpenTelemetry spans
- Environment-aware formatting (dev vs JSON for production)
- Standard library logging interception
- Credential redaction of every line a sink writes (see ``redaction``)

Example:
    from fangorn.heartwood.observability import logger, get_logger

    # Use the default logger
    logger.info("Application started")

    # Get a named logger for a service
    log = get_logger("my-service")
    log.info("Processing request", request_id="abc123")
"""

import json
import logging
import os
import sys
from traceback import format_exception, format_tb
from typing import Any

from loguru import logger

from .log_context import get_trace_context
from .redaction import redact, redact_value

LOG_LEVEL = os.environ.get("LOG_LEVEL", "DEBUG").upper()

# FANGORN_ENV: "production" for JSON, anything else for dev format
# HEARTWOOD_LOG_FORMAT: "json" for JSON, "dev" for dev format (takes precedence)
FANGORN_ENV = os.environ.get("FANGORN_ENV", "development").lower()
LOG_FORMAT = os.environ.get("HEARTWOOD_LOG_FORMAT", "").lower()


def _use_json_format() -> bool:
    """Determine if JSON format should be used based on environment."""
    if LOG_FORMAT:
        return LOG_FORMAT == "json"
    return FANGORN_ENV == "production"


class InterceptHandler(logging.Handler):
    """Intercept standard logging and route to loguru.

    This allows third-party libraries using Python's standard logging
    (like the MCP SDK) to have their logs formatted consistently with
    our loguru-based logging.
    """

    def emit(self, record: logging.LogRecord) -> None:
        try:
            level = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno

        # Find caller from where originated the logged message
        frame, depth = logging.currentframe(), 2
        while frame and frame.f_code.co_filename == logging.__file__:
            frame = frame.f_back
            depth += 1

        logger.opt(depth=depth, exception=record.exc_info).log(
            level, record.getMessage()
        )


def format_extra(extra: dict[str, Any]) -> dict[str, Any]:
    """Format extra fields, handling non-serializable objects."""
    formatted = {}
    for k, v in extra.items():
        try:
            # Test JSON serialization
            json.dumps(v)
            formatted[k] = v
        except (TypeError, ValueError):
            formatted[k] = str(v)
    return formatted


def dev_logger_sink(record: dict[str, Any], logger_name: str) -> None:
    """Development-friendly log sink with colors and trace context."""
    # ANSI color codes
    GREEN = "\033[32m"
    CYAN = "\033[36m"
    YELLOW = "\033[33m"
    RESET = "\033[0m"

    timestamp = f"{GREEN}{record['time'].strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]}{RESET}"
    level = record["level"].name.ljust(8)
    location = f"{CYAN}{record['name']}:{record['function']}:{record['line']}{RESET}"

    name_part = f"{CYAN}logger::{logger_name}{RESET}"

    # Add trace context if available (truncated for readability)
    trace_part = ""
    trace_ctx = get_trace_context()
    if trace_ctx:
        short_trace = trace_ctx["trace_id"][:8]
        trace_part = f"{YELLOW}trace={short_trace}{RESET} | "

    extra_str = (
        " ".join(f"{k}={v}" for k, v in record["extra"].items())
        if record["extra"]
        else ""
    )
    extra_part = f"{extra_str} | " if extra_str else ""

    log_line = (
        f"{timestamp} | {level} | {trace_part}{name_part} | "
        f"{location} | {extra_part}{record['message']}\n"
    )

    # Render exception type, value, and traceback when present. Without this,
    # logger.exception() in dev format silently drops the root cause — the
    # traceback only reached the CloudWatch/JSON sink.
    exception = record["exception"]
    if exception is not None and hasattr(exception.type, "__name__"):
        tb_str = "".join(
            format_exception(exception.type, exception.value, exception.traceback)
        )
        log_line += f"{YELLOW}{tb_str}{RESET}"

    sys.stderr.write(redact(log_line))
    sys.stderr.flush()


def cloudwatch_json_logger_sink(record: dict[str, Any], logger_name: str) -> None:
    """JSON log sink for production/CloudWatch."""
    structured_log = {
        "timestamp": record["time"].isoformat(),
        "level": record["level"].name,
        "name": logger_name,
        "message": record["message"],
        "source": {
            "file": record["file"].name,
            "function": record["function"],
            "line": record["line"],
            "module": record["name"],
        },
        "extra": format_extra(record["extra"]) if record["extra"] else {},
    }

    trace_ctx = get_trace_context()
    if trace_ctx:
        structured_log["trace_id"] = trace_ctx.get("trace_id")
        structured_log["span_id"] = trace_ctx.get("span_id")

    if record["exception"]:
        # if exception was called outside of an actual exception, just log the error
        if hasattr(record["exception"].type, "__name__"):
            structured_log["exception"] = {
                "type": record["exception"].type.__name__,
                "value": str(record["exception"].value),
                "traceback": format_tb(record["exception"].traceback),
            }
    structured_log = redact_value(structured_log)
    try:
        structured_str = json.dumps(structured_log)
    except TypeError:
        # Fallback to string representation if JSON serialization fails
        structured_str = redact(str(structured_log))
    sys.stderr.write(structured_str + "\n")
    sys.stderr.flush()


def custom_sink(message: Any) -> None:
    """Route logs to appropriate sink based on environment."""
    record: dict[str, Any] = message.record
    logger_name = record["extra"].pop("logger_name", "default")
    if _use_json_format():
        cloudwatch_json_logger_sink(record, logger_name)
    else:
        dev_logger_sink(record, logger_name)


# Remove default handler and add custom sink with configurable level
logger.remove()
logger.add(custom_sink, level=LOG_LEVEL)


def intercept_standard_logging(level: int = logging.INFO) -> None:
    """Install intercept handler to route standard logging to loguru.

    This captures logs from third-party libraries (like MCP SDK) that use
    Python's standard logging module.

    Args:
        level: Minimum log level to intercept (default: INFO)
    """
    logging.basicConfig(handlers=[InterceptHandler()], level=level, force=True)

    # Also intercept specific loggers that might be configured separately
    for logger_name in ["mcp", "httpx", "httpcore", "uvicorn", "uvicorn.access"]:
        logging.getLogger(logger_name).handlers = [InterceptHandler()]
        logging.getLogger(logger_name).propagate = False


# Install intercept handler by default
intercept_standard_logging()


def get_logger(name: str):
    """Get a named logger instance.

    Args:
        name: Logger name for identification in logs

    Returns:
        Bound logger instance with the given name
    """
    return logger.bind(logger_name=name)
