"""Every span the platform exports is scrubbed of credentials."""

import importlib

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Status, StatusCode

from fangorn.heartwood.observability.redacting_exporter import RedactingSpanExporter
from fangorn.heartwood.observability.redaction import REDACTED
from fangorn.heartwood.observability.tracing import (
    configure_tracing,
    reset_tracing_for_tests,
)

JWT = (
    "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ1c2VyLTEiLCJ3YXJkZW46aW50ZXJhY3RpdmUiOnRydWV9"
    ".c2lnbmF0dXJlLWJ5dGVz"
)
PRESIGNED = "https://bucket.s3.amazonaws.com/x.json?X-Amz-Signature=mzBwdf%2FQRf"
TRACING_MODULE = importlib.import_module("fangorn.heartwood.observability.tracing")


@pytest.fixture
def exported() -> InMemorySpanExporter:
    return InMemorySpanExporter()


@pytest.fixture
def tracer(exported: InMemorySpanExporter):
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(RedactingSpanExporter(exported)))
    yield provider.get_tracer(__name__)
    provider.shutdown()


@pytest.fixture
def unconfigured_tracing(monkeypatch: pytest.MonkeyPatch):
    reset_tracing_for_tests()
    monkeypatch.setattr(TRACING_MODULE, "_is_test_provider_active", lambda: False)
    monkeypatch.setattr(TRACING_MODULE.trace, "set_tracer_provider", lambda _: None)
    yield
    reset_tracing_for_tests()


class TestRedactingSpanExporter:
    def test_scrubs_the_exception_event_and_status(self, tracer, exported) -> None:
        with tracer.start_as_current_span("mcp.esri.query") as span:
            exc = RuntimeError(f"upstream 401 Authorization: Bearer {JWT}")
            span.record_exception(exc)
            span.set_status(Status(StatusCode.ERROR, str(exc)))

        (finished,) = exported.get_finished_spans()
        event = finished.events[0]
        assert JWT not in event.attributes["exception.message"]
        assert REDACTED in event.attributes["exception.message"]
        assert finished.status.status_code is StatusCode.ERROR
        assert JWT not in finished.status.description

    def test_scrubs_string_attributes_and_keeps_the_rest(
        self, tracer, exported
    ) -> None:
        with tracer.start_as_current_span("http") as span:
            span.set_attribute("url.full", PRESIGNED)
            span.set_attribute("http.request.header.authorization", (f"Basic {JWT}",))
            span.set_attribute("http.response.status_code", 200)

        (finished,) = exported.get_finished_spans()
        assert "mzBwdf" not in finished.attributes["url.full"]
        assert finished.attributes["http.request.header.authorization"] == (
            f"Basic {REDACTED}",
        )
        assert finished.attributes["http.response.status_code"] == 200
        assert finished.name == "http"


class TestConfiguredTracing:
    def test_exports_through_the_redacting_exporter(
        self, unconfigured_tracing: None
    ) -> None:
        provider = configure_tracing("redaction-test")

        processors = provider._active_span_processor._span_processors
        assert any(
            isinstance(processor.span_exporter, RedactingSpanExporter)
            for processor in processors
        )
        provider.shutdown()
