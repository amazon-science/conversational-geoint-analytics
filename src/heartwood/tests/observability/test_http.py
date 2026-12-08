"""Tests for HTTP client instrumentation."""

import pytest
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

from fangorn.heartwood.observability.http import instrument_http_clients


class TestInstrumentHttpClients:
    """Tests for instrument_http_clients function."""

    @pytest.fixture(autouse=True)
    def cleanup_instrumentation(self):
        """Ensure instrumentation is cleaned up after each test."""
        yield
        # Uninstrument after test to allow re-instrumentation in next test
        instrumentor = HTTPXClientInstrumentor()
        if instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.uninstrument()

    def test_instruments_httpx(self):
        """Test that instrument_http_clients instruments HTTPX."""
        instrumentor = HTTPXClientInstrumentor()

        # Ensure not instrumented initially (cleanup from previous test)
        if instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.uninstrument()

        assert not instrumentor.is_instrumented_by_opentelemetry

        instrument_http_clients()

        assert instrumentor.is_instrumented_by_opentelemetry

    def test_is_idempotent(self):
        """Test that calling instrument_http_clients multiple times is safe."""
        instrumentor = HTTPXClientInstrumentor()

        # Ensure not instrumented initially
        if instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.uninstrument()

        # Call multiple times - should not raise
        instrument_http_clients()
        instrument_http_clients()
        instrument_http_clients()

        # Should still be instrumented
        assert instrumentor.is_instrumented_by_opentelemetry

    @pytest.mark.asyncio
    async def test_traces_httpx_requests(self, span_exporter):
        """Test that HTTPX requests are traced after instrumentation."""
        import httpx

        instrument_http_clients()

        # Make a request (will fail but span should still be created)
        async with httpx.AsyncClient() as client:
            try:
                await client.get("http://localhost:1/nonexistent", timeout=0.1)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                pass  # Expected - we just want to verify span creation

        spans = span_exporter.get_finished_spans()

        # Should have at least one HTTP span
        http_spans = [s for s in spans if "HTTP" in s.name or "GET" in s.name]
        assert len(http_spans) >= 1
