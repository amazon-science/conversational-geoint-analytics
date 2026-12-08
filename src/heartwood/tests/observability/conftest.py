"""Shared fixtures for observability tests.

This module provides test fixtures that properly handle OTEL's global state
constraints. The tracer provider can only be set once per process, so we
attach an InMemorySpanExporter to whatever provider is active — whether it
was set by this conftest or by application code that ran earlier in the
test session (e.g. ``fangorn.entmoot.api.main.create_app`` calling
``configure_tracing``).
"""

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

# Module-level exporter that persists across tests
_test_exporter: InMemorySpanExporter | None = None
_provider_initialized = False


def _ensure_test_provider() -> InMemorySpanExporter:
    """Ensure an InMemorySpanExporter is attached to the active provider.

    If a TracerProvider already exists (set by application code earlier in
    the process), we attach our exporter to it instead of trying to replace
    it — ``trace.set_tracer_provider`` silently ignores a second call.
    If no SDK provider exists yet, we create one and set it as global.
    """
    global _test_exporter, _provider_initialized

    if not _provider_initialized:
        _test_exporter = InMemorySpanExporter()
        processor = SimpleSpanProcessor(_test_exporter)

        existing = trace.get_tracer_provider()
        if isinstance(existing, TracerProvider):
            # A provider was already set (e.g. by create_app → configure_tracing
            # in an earlier test module). Attach our exporter to it.
            existing.add_span_processor(processor)
        else:
            # No SDK provider yet — create one and register it globally.
            provider = TracerProvider()
            provider.add_span_processor(processor)
            trace.set_tracer_provider(provider)

        _provider_initialized = True

    return _test_exporter


@pytest.fixture
def span_exporter():
    """Provide access to the test span exporter with automatic cleanup.

    This fixture ensures spans are cleared before and after each test,
    providing test isolation while working within OTEL's global state
    constraints.
    """
    exporter = _ensure_test_provider()
    exporter.clear()

    yield exporter

    exporter.clear()
