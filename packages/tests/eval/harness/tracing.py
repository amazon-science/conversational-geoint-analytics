"""OTEL integration for eval trace capture.

Provides two modes:
- In-memory capture (default): fast local iteration, no infra needed
- Pipeline passthrough (--otel-export): also sends spans to OTEL Collector
"""

from __future__ import annotations

from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
)
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter


class EvalTraceCapture:
    """Manages OTEL trace capture for eval runs.

    Creates an isolated TracerProvider with InMemorySpanExporter so that
    Strands agent spans are captured locally without affecting the global
    tracer provider used by production services.
    """

    def __init__(self, otel_export: bool = False) -> None:
        self._memory_exporter = InMemorySpanExporter()
        self._otel_export = otel_export
        self._provider: TracerProvider | None = None

    def setup(self, run_id: str, model_id: str) -> None:
        """Configure the tracer provider for an eval run.

        Must be called before agent invocation. Sets the global tracer
        provider so Strands' built-in tracer picks it up.
        """
        resource = Resource.create({
            "service.name": "fangorn-eval",
            "service.namespace": "fangorn",
            "eval.run_id": run_id,
            "eval.model_id": model_id,
        })

        self._provider = TracerProvider(resource=resource)
        self._provider.add_span_processor(SimpleSpanProcessor(self._memory_exporter))

        if self._otel_export:
            from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import (
                OTLPSpanExporter,
            )

            otlp_exporter = OTLPSpanExporter()
            self._provider.add_span_processor(BatchSpanProcessor(otlp_exporter))

        trace.set_tracer_provider(self._provider)

    def get_spans(self) -> list[dict[str, Any]]:
        """Extract captured spans as serializable dicts."""
        spans = self._memory_exporter.get_finished_spans()
        return [_serialize_span(span) for span in spans]

    def clear(self) -> None:
        """Clear captured spans (between scenarios)."""
        self._memory_exporter.clear()

    def get_trace_id(self) -> str | None:
        """Get the trace ID from the first captured span."""
        spans = self._memory_exporter.get_finished_spans()
        if spans:
            return format(spans[0].context.trace_id, "032x")
        return None

    def shutdown(self) -> None:
        """Flush and shutdown the tracer provider."""
        if self._provider:
            self._provider.shutdown()
            self._provider = None


def _serialize_span(span: Any) -> dict[str, Any]:
    """Convert an OTEL ReadableSpan to a JSON-serializable dict."""
    return {
        "name": span.name,
        "trace_id": format(span.context.trace_id, "032x"),
        "span_id": format(span.context.span_id, "016x"),
        "parent_span_id": (
            format(span.parent.span_id, "016x") if span.parent else None
        ),
        "start_time_ns": span.start_time,
        "end_time_ns": span.end_time,
        "duration_ms": (
            (span.end_time - span.start_time) / 1_000_000
            if span.end_time and span.start_time
            else 0
        ),
        "attributes": dict(span.attributes) if span.attributes else {},
        "status": span.status.status_code.name if span.status else "UNSET",
        "events": [
            {
                "name": e.name,
                "timestamp": e.timestamp,
                "attributes": dict(e.attributes or {}),
            }
            for e in (span.events or [])
        ],
    }
