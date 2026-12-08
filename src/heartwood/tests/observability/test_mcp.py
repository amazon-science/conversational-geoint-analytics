"""Tests for MCP call tracing."""

import pytest
from opentelemetry.trace import StatusCode

from fangorn.heartwood.observability.mcp import trace_mcp_call
from fangorn.heartwood.utils.context import RequestContext


@pytest.fixture
def request_context() -> RequestContext:
    """Create a test request context."""
    return RequestContext(
        principal_id="test-user",
        principal_type="user",
        workspace_id="ws-123",
        execution_id="exec-456",
        auth_token="test-token",
    )


class TestTraceMcpCall:
    """Tests for trace_mcp_call context manager."""

    def test_creates_span_with_correct_name(
        self, span_exporter, request_context: RequestContext
    ):
        """Test that trace_mcp_call creates a span with the expected name."""
        with trace_mcp_call(
            server="esri", tool="query_features", context=request_context
        ):
            pass

        spans = span_exporter.get_finished_spans()
        assert len(spans) == 1
        assert spans[0].name == "mcp.esri.query_features"

    def test_sets_mcp_attributes(self, span_exporter, request_context: RequestContext):
        """Test that MCP-specific attributes are set on the span."""
        with trace_mcp_call(server="ogc", tool="get_feature", context=request_context):
            pass

        spans = span_exporter.get_finished_spans()
        assert len(spans) == 1

        attrs = dict(spans[0].attributes)
        assert attrs["mcp.server"] == "ogc"
        assert attrs["mcp.tool"] == "get_feature"
        assert attrs["rpc.system"] == "mcp"

    def test_sets_fangorn_context_attributes(
        self, span_exporter, request_context: RequestContext
    ):
        """Test that Fangorn context attributes are set when provided."""
        with trace_mcp_call(
            server="esri",
            tool="query",
            context=request_context,
        ):
            pass

        spans = span_exporter.get_finished_spans()
        assert len(spans) == 1

        attrs = dict(spans[0].attributes)
        assert attrs["fangorn.workspace_id"] == "ws-123"
        assert attrs["fangorn.execution_id"] == "exec-456"

    def test_sets_ok_status_on_success(
        self, span_exporter, request_context: RequestContext
    ):
        """Test that OK status is set on successful completion."""
        with trace_mcp_call(server="esri", tool="query", context=request_context):
            pass

        spans = span_exporter.get_finished_spans()
        assert len(spans) == 1
        assert spans[0].status.status_code == StatusCode.OK

    def test_records_exception_on_error(
        self, span_exporter, request_context: RequestContext
    ):
        """Test that exceptions are recorded on the span."""
        with pytest.raises(ValueError, match="test error"):
            with trace_mcp_call(server="esri", tool="query", context=request_context):
                raise ValueError("test error")

        spans = span_exporter.get_finished_spans()
        assert len(spans) == 1

        span = spans[0]
        assert span.status.status_code == StatusCode.ERROR
        assert "test error" in span.status.description

        events = span.events
        exception_events = [e for e in events if e.name == "exception"]
        assert len(exception_events) >= 1

    def test_omits_execution_id_when_none(self, span_exporter):
        """Test that execution_id is omitted when None in context."""
        context = RequestContext(
            principal_id="test-user",
            principal_type="user",
            workspace_id="ws-123",
            execution_id=None,
            auth_token="test-token",
        )

        with trace_mcp_call(server="esri", tool="query", context=context):
            pass

        spans = span_exporter.get_finished_spans()
        attrs = dict(spans[0].attributes)
        assert attrs["fangorn.workspace_id"] == "ws-123"
        assert "fangorn.execution_id" not in attrs

    @pytest.mark.asyncio
    async def test_works_with_async_code(
        self, span_exporter, request_context: RequestContext
    ):
        """Test that sync context manager works correctly with async code."""
        import asyncio

        async def async_operation():
            await asyncio.sleep(0.001)
            return "result"

        with trace_mcp_call(server="esri", tool="async_query", context=request_context):
            result = await async_operation()

        assert result == "result"
        spans = span_exporter.get_finished_spans()
        assert len(spans) == 1
        assert spans[0].name == "mcp.esri.async_query"
        assert spans[0].status.status_code == StatusCode.OK
