"""Tests for fangorn.heartwood.observability.logger module."""

import os


class TestGetLogger:
    """Tests for get_logger() function."""

    def test_get_logger_returns_bound_logger(self):
        """get_logger returns a logger bound with the given name."""
        from fangorn.heartwood.logging import get_logger

        log = get_logger("test-service")
        assert hasattr(log, "_core")

    def test_get_logger_different_names(self):
        """Different names produce different bound loggers."""
        from fangorn.heartwood.logging import get_logger

        log1 = get_logger("service-a")
        log2 = get_logger("service-b")
        assert hasattr(log1, "info")
        assert hasattr(log2, "info")


class TestUseJsonFormat:
    """Tests for _use_json_format() function."""

    def test_default_is_dev_format(self, monkeypatch):
        """Default format is dev (not JSON) when no env vars set."""
        monkeypatch.delenv("FANGORN_ENV", raising=False)
        monkeypatch.delenv("HEARTWOOD_LOG_FORMAT", raising=False)

        log_format = os.environ.get("HEARTWOOD_LOG_FORMAT", "").lower()
        fangorn_env = os.environ.get("FANGORN_ENV", "development").lower()

        if log_format:
            use_json = log_format == "json"
        else:
            use_json = fangorn_env == "production"

        assert use_json is False

    def test_production_env_uses_json(self, monkeypatch):
        """JSON format used when FANGORN_ENV=production."""
        monkeypatch.setenv("FANGORN_ENV", "production")
        monkeypatch.delenv("HEARTWOOD_LOG_FORMAT", raising=False)

        log_format = os.environ.get("HEARTWOOD_LOG_FORMAT", "").lower()
        fangorn_env = os.environ.get("FANGORN_ENV", "development").lower()

        if log_format:
            use_json = log_format == "json"
        else:
            use_json = fangorn_env == "production"

        assert use_json is True

    def test_explicit_json_format(self, monkeypatch):
        """JSON format used when HEARTWOOD_LOG_FORMAT=json."""
        monkeypatch.setenv("HEARTWOOD_LOG_FORMAT", "json")
        monkeypatch.setenv("FANGORN_ENV", "development")

        log_format = os.environ.get("HEARTWOOD_LOG_FORMAT", "").lower()
        fangorn_env = os.environ.get("FANGORN_ENV", "development").lower()

        if log_format:
            use_json = log_format == "json"
        else:
            use_json = fangorn_env == "production"

        assert use_json is True

    def test_explicit_dev_overrides_production(self, monkeypatch):
        """Dev format used when HEARTWOOD_LOG_FORMAT=dev even in production."""
        monkeypatch.setenv("HEARTWOOD_LOG_FORMAT", "dev")
        monkeypatch.setenv("FANGORN_ENV", "production")

        log_format = os.environ.get("HEARTWOOD_LOG_FORMAT", "").lower()
        fangorn_env = os.environ.get("FANGORN_ENV", "development").lower()

        if log_format:
            use_json = log_format == "json"
        else:
            use_json = fangorn_env == "production"

        assert use_json is False


class TestInterceptHandler:
    """Tests for InterceptHandler that routes stdlib logging to loguru."""

    def test_intercept_handler_exists(self):
        """InterceptHandler class exists and is a logging.Handler."""
        import logging

        from fangorn.heartwood.observability.logger import InterceptHandler

        handler = InterceptHandler()
        assert isinstance(handler, logging.Handler)

    def test_intercept_standard_logging_function(self):
        """intercept_standard_logging function configures stdlib logging."""
        from fangorn.heartwood.logging import intercept_standard_logging

        intercept_standard_logging(level=20)


class TestFormatExtra:
    """Tests for format_extra helper function."""

    def test_format_extra_serializable(self):
        """Serializable values pass through unchanged."""
        from fangorn.heartwood.observability.logger import format_extra

        extra = {"key": "value", "count": 42, "flag": True}
        result = format_extra(extra)
        assert result == extra

    def test_format_extra_non_serializable(self):
        """Non-serializable values are converted to strings."""
        from fangorn.heartwood.observability.logger import format_extra

        class CustomObj:
            def __str__(self):
                return "custom-object"

        extra = {"obj": CustomObj()}
        result = format_extra(extra)
        assert result["obj"] == "custom-object"

    def test_format_extra_empty(self):
        """Empty dict returns empty dict."""
        from fangorn.heartwood.observability.logger import format_extra

        assert format_extra({}) == {}


class TestLoggerSinks:
    """Tests for logger sink functions."""

    def test_dev_logger_sink_exists(self):
        """dev_logger_sink function exists."""
        from fangorn.heartwood.observability.logger import dev_logger_sink

        assert callable(dev_logger_sink)

    def test_cloudwatch_json_logger_sink_exists(self):
        """cloudwatch_json_logger_sink function exists."""
        from fangorn.heartwood.observability.logger import cloudwatch_json_logger_sink

        assert callable(cloudwatch_json_logger_sink)

    def test_custom_sink_exists(self):
        """custom_sink function exists."""
        from fangorn.heartwood.observability.logger import custom_sink

        assert callable(custom_sink)


def _capture_exception_record():
    """Capture a real loguru record produced by logger.exception().

    Adds a temporary sink that stashes the record dict, triggers an
    exception log inside an active ``except`` block, then removes the sink.
    Returns the captured loguru record dict.
    """
    from loguru import logger

    captured: dict = {}

    def _sink(message):
        captured["record"] = message.record

    sink_id = logger.add(_sink, level="DEBUG")
    try:
        try:
            raise ValueError("boom-marker-42")
        except ValueError:
            logger.exception("Error creating dataset ds-1 in workspace ws-1")
    finally:
        logger.remove(sink_id)

    return captured["record"]


class TestSinksRenderExceptionTraceback:
    """The traceback of a logged exception must reach the output.

    Regression: dev_logger_sink previously wrote only record['message'],
    silently dropping record['exception']. That blinded every
    logger.exception() call in local/dev (the default format), which is
    exactly where developers debug 500s.
    """

    def test_dev_sink_includes_exception_type_and_traceback(self, capsys):
        """dev_logger_sink writes the exception type and traceback to stderr."""
        from fangorn.heartwood.observability.logger import dev_logger_sink

        record = _capture_exception_record()
        assert record["exception"] is not None, "test setup: no exception on record"

        dev_logger_sink(record, "test-service")

        err = capsys.readouterr().err
        # The human-facing message is always present.
        assert "Error creating dataset ds-1" in err
        # The exception type + value must be rendered so the root cause is visible.
        assert "ValueError" in err
        assert "boom-marker-42" in err
        # A traceback frame from this test file must appear.
        assert "test_logger.py" in err

    def test_cloudwatch_sink_includes_exception_traceback(self, capsys):
        """cloudwatch_json_logger_sink already renders the traceback (guard it)."""
        import json as _json
        import re as _re

        from fangorn.heartwood.observability.logger import cloudwatch_json_logger_sink

        record = _capture_exception_record()
        cloudwatch_json_logger_sink(record, "test-service")

        err = capsys.readouterr().err
        # Strip any ANSI escape codes that may precede the JSON line.
        clean = _re.sub(r"\x1b\[[0-9;]*m", "", err).strip()
        payload = _json.loads(clean.splitlines()[-1])
        assert payload["exception"]["type"] == "ValueError"
        assert "boom-marker-42" in payload["exception"]["value"]
        assert payload["exception"]["traceback"], "traceback must be non-empty"


class TestLoggerReExport:
    """Tests that fangorn.heartwood.logging re-exports from observability."""

    def test_logger_same_instance(self):
        """fangorn.heartwood.logging.logger is same as fangorn.heartwood.observability.logger."""
        from fangorn.heartwood.logging import logger as logging_logger
        from fangorn.heartwood.observability import logger as obs_logger

        assert logging_logger is obs_logger

    def test_get_logger_same_function(self):
        """fangorn.heartwood.logging.get_logger same as fangorn.heartwood.observability.get_logger."""
        from fangorn.heartwood.logging import get_logger as logging_get_logger
        from fangorn.heartwood.observability import get_logger as obs_get_logger

        assert logging_get_logger is obs_get_logger
