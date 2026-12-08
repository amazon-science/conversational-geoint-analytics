"""Credential scrubbing for every span the platform exports.

Spans carry the same untrusted text as log lines: an exception's message and
traceback, a status description built from ``str(exc)``, a URL attribute an
HTTP instrumentation records with its query string. :class:`RedactingSpanExporter`
sits in front of the real exporter, so every span leaves the process through
:func:`~fangorn.heartwood.observability.redaction.redact`, whatever recorded it.
"""

from collections.abc import Sequence

from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.trace import Status
from opentelemetry.util.types import Attributes, AttributeValue

from fangorn.heartwood.observability.redaction import redact


class RedactingSpanExporter(SpanExporter):
    """Export spans through ``exporter`` with every string attribute redacted.

    Span attributes, event attributes (``exception.message``,
    ``exception.stacktrace``) and the status description are scrubbed.

    Args:
        exporter: The exporter that ships the scrubbed spans.
    """

    def __init__(self, exporter: SpanExporter) -> None:
        self._exporter = exporter

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        """Redact ``spans`` and hand them to the wrapped exporter.

        Args:
            spans: Finished spans from the span processor.

        Returns:
            The wrapped exporter's result.
        """
        return self._exporter.export([_redact_span(span) for span in spans])

    def shutdown(self) -> None:
        """Shut the wrapped exporter down."""
        self._exporter.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        """Flush the wrapped exporter.

        Args:
            timeout_millis: How long the wrapped exporter may take.

        Returns:
            Whether the wrapped exporter flushed in time.
        """
        return self._exporter.force_flush(timeout_millis)


def _redact_span(span: ReadableSpan) -> ReadableSpan:
    status = span.status
    return ReadableSpan(
        name=span.name,
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes=_redact_attributes(span.attributes),
        events=[
            Event(event.name, _redact_attributes(event.attributes), event.timestamp)
            for event in span.events
        ],
        links=span.links,
        kind=span.kind,
        status=Status(
            status.status_code,
            redact(status.description) if status.description else None,
        ),
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


def _redact_attributes(attributes: Attributes) -> Attributes:
    if not attributes:
        return attributes
    return {key: _redact_attribute(value) for key, value in attributes.items()}


def _redact_attribute(value: AttributeValue) -> AttributeValue:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, Sequence):
        return tuple(redact(item) if isinstance(item, str) else item for item in value)
    return value
