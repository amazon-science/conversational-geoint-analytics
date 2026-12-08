"""Tests for Loguru-OTEL logging bridge."""

from opentelemetry import trace

from fangorn.heartwood.observability.log_context import get_trace_context


class TestGetTraceContext:
    """Tests for get_trace_context function."""

    def test_returns_empty_dict_when_no_span(self):
        """Test returns empty dict when no active span."""
        result = get_trace_context()

        assert result == {}

    def test_returns_trace_context_with_active_span(self, span_exporter):
        """Test returns trace_id and span_id with active span."""
        # Use the test provider set up by span_exporter fixture
        tracer = trace.get_tracer(__name__)

        with tracer.start_as_current_span("test-span"):
            result = get_trace_context()

            assert "trace_id" in result
            assert "span_id" in result
            assert len(result["trace_id"]) == 32  # 128-bit hex
            assert len(result["span_id"]) == 16  # 64-bit hex

    def test_returns_empty_dict_outside_span(self):
        """Test returns empty dict when outside of span context."""
        # Outside any span
        result = get_trace_context()

        assert result == {}
