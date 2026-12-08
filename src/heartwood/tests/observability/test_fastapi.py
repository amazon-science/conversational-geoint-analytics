"""Tests for FastAPI instrumentation and middleware."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.heartwood.observability.constants import (
    ATTR_EXECUTION_ID,
    ATTR_WORKSPACE_ID,
)
from fangorn.heartwood.observability.fastapi import instrument_fastapi
from fangorn.heartwood.observability.tracing import reset_tracing_for_tests
from fangorn.heartwood.utils.constants import HEADER_EXECUTION_ID, HEADER_WORKSPACE_ID


@pytest.fixture
def app():
    """Create a test FastAPI application."""
    test_app = FastAPI()

    @test_app.get("/test")
    async def test_endpoint():
        return {"status": "ok"}

    return test_app


class TestInstrumentFastapi:
    """Tests for instrument_fastapi function."""

    def test_adds_middleware_to_app(self, app, span_exporter):
        """Test that instrument_fastapi adds middleware to the app."""
        initial_middleware_count = len(app.user_middleware)

        instrument_fastapi(app)

        assert len(app.user_middleware) > initial_middleware_count

    def test_extracts_execution_id_header(self, app, span_exporter):
        """Test middleware extracts X-Fangorn-Execution header to span."""
        instrument_fastapi(app)

        client = TestClient(app)
        response = client.get(
            "/test",
            headers={HEADER_EXECUTION_ID: "exec-123"},
        )

        assert response.status_code == 200

        spans = span_exporter.get_finished_spans()
        request_spans = [
            s for s in spans if s.attributes and ATTR_EXECUTION_ID in s.attributes
        ]
        assert len(request_spans) >= 1
        assert request_spans[0].attributes[ATTR_EXECUTION_ID] == "exec-123"

    def test_extracts_workspace_id_header(self, app, span_exporter):
        """Test middleware extracts X-Fangorn-Workspace header to span."""
        instrument_fastapi(app)

        client = TestClient(app)
        response = client.get(
            "/test",
            headers={HEADER_WORKSPACE_ID: "ws-456"},
        )

        assert response.status_code == 200

        spans = span_exporter.get_finished_spans()
        request_spans = [
            s for s in spans if s.attributes and ATTR_WORKSPACE_ID in s.attributes
        ]
        assert len(request_spans) >= 1
        assert request_spans[0].attributes[ATTR_WORKSPACE_ID] == "ws-456"

    def test_extracts_both_headers(self, app, span_exporter):
        """Test middleware extracts both Fangorn headers."""
        instrument_fastapi(app)

        client = TestClient(app)
        response = client.get(
            "/test",
            headers={
                HEADER_EXECUTION_ID: "exec-789",
                HEADER_WORKSPACE_ID: "ws-012",
            },
        )

        assert response.status_code == 200

        spans = span_exporter.get_finished_spans()
        request_spans = [
            s
            for s in spans
            if s.attributes
            and ATTR_EXECUTION_ID in s.attributes
            and ATTR_WORKSPACE_ID in s.attributes
        ]
        assert len(request_spans) >= 1
        assert request_spans[0].attributes[ATTR_EXECUTION_ID] == "exec-789"
        assert request_spans[0].attributes[ATTR_WORKSPACE_ID] == "ws-012"

    def test_missing_headers_no_error(self, app, span_exporter):
        """Test that missing headers don't cause errors."""
        instrument_fastapi(app)

        client = TestClient(app)
        response = client.get("/test")

        assert response.status_code == 200

    def test_request_completes_without_tracing(self, app):
        """Test that requests work even without tracing configured."""
        reset_tracing_for_tests()
        instrument_fastapi(app)

        client = TestClient(app)
        response = client.get("/test")

        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
