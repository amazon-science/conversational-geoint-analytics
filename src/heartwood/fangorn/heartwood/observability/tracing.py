"""OpenTelemetry tracing configuration and setup.

This module provides configuration and initialization for distributed
tracing using OpenTelemetry SDK with auto-configuration.

The module relies on OTEL SDK's native environment variable handling:
- OTEL_EXPORTER_OTLP_ENDPOINT: Collector endpoint (SDK auto-reads)
- OTEL_SERVICE_NAME: Service identifier (with fallback to module-derived name)
- OTEL_SDK_DISABLED: Set to "true" to disable tracing entirely

Example:
    from fangorn.heartwood.observability.tracing import configure_tracing, get_tracer

    # Initialize tracing at service startup (uses env vars)
    configure_tracing()

    # Or override service name
    configure_tracing("my-service")

    # Get a tracer for manual instrumentation
    tracer = get_tracer("my-module")
    with tracer.start_as_current_span("operation"):
        do_work()
"""

import inspect
import os
import threading
from typing import TYPE_CHECKING

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import TraceIdRatioBased

from .logger import logger
from .redacting_exporter import RedactingSpanExporter

if TYPE_CHECKING:
    from opentelemetry.trace import Tracer

_tracer_lock = threading.Lock()
_tracer_configured = False
_tracer_shutdown = False  # Track if shutdown was called (cannot reconfigure after)
_provider_reference: TracerProvider | None = None

# OTEL semantic convention attribute names
_SERVICE_NAME = "service.name"
_SERVICE_NAMESPACE = "service.namespace"
_SERVICE_VERSION = "service.version"
_DEPLOYMENT_ENVIRONMENT = "deployment.environment"

# Frames that never name the service: heartwood itself and the server frameworks.
_SKIPPED_MODULE_PREFIXES = (
    "fangorn.heartwood",
    "uvicorn",
    "starlette",
    "fastapi",
    "asyncio",
)


def _is_test_provider_active() -> bool:
    """Check if a test provider (InMemorySpanExporter) is already configured.

    This allows configure_tracing to skip setup when running in test mode,
    avoiding conflicts with test fixtures that set up their own provider.
    """
    provider = trace.get_tracer_provider()
    if not isinstance(provider, TracerProvider):
        return False

    # The provider stores processors in _active_span_processor which may be
    # a SynchronousMultiSpanProcessor or a single processor
    active_processor = getattr(provider, "_active_span_processor", None)
    if active_processor is None:
        return False

    processors = getattr(active_processor, "_span_processors", [active_processor])

    for processor in processors:
        exporter = getattr(processor, "span_exporter", None)
        if exporter and "InMemorySpanExporter" in type(exporter).__name__:
            return True

    return False


def _service_name_for_module(module_name: str) -> str | None:
    """The service a module's code runs as, or None for a frame to skip.

    Fangorn modules are named after their component, the segment below the
    ``fangorn`` namespace (``fangorn.xylem.api`` runs as ``xylem``). A Roots
    capability runs as the server id its module path derives
    (``fangorn.roots.mlops.kserve`` is ``roots-mlops-kserve``), the shared
    contracts as ``roots``. Heartwood, a domain science library (a library its
    servers call, never a service), server-framework frames and ``__main__``
    are skipped.

    Args:
        module_name: A module's ``__name__``.

    Returns:
        The service name, or None if the module does not identify a service.
    """
    if module_name.startswith(_SKIPPED_MODULE_PREFIXES):
        return None
    parts = module_name.split(".")
    if parts[0] != "fangorn":
        top_level = parts[0]
        return top_level if top_level and top_level != "__main__" else None
    if len(parts) < 2:
        return None
    if parts[1] != "roots":
        return parts[1]
    if len(parts) < 3 or parts[2] == "core":
        return "roots"
    if len(parts) < 4:
        return f"roots-{parts[2]}"
    if parts[3] == "science":
        return None
    return f"roots-{parts[2]}-{parts[3]}".replace("_", "-")


def _derive_service_name_from_caller() -> str:
    """Derive service name from the calling module's component.

    Inspects the call stack to find the first frame outside of heartwood and the
    server frameworks, then names the service after that module's component.

    Returns:
        Service name derived from caller's module (e.g., "xylem", "entmoot",
        "roots-geospatial-geoprocessing") or "fangorn-service" if derivation fails.
    """
    try:
        for frame_info in inspect.stack():
            module = inspect.getmodule(frame_info.frame)
            if module is None:
                continue
            service_name = _service_name_for_module(module.__name__)
            if service_name is not None:
                return service_name

        return "fangorn-service"
    except Exception:
        return "fangorn-service"


def _resource_attributes(service_name: str) -> dict[str, str]:
    """The resource attributes every span of this process carries.

    ``service.version`` is the commit the platform was deployed from
    (FANGORN_RELEASE), left out when the deploy set none.

    Args:
        service_name: The service identifier.

    Returns:
        The attributes for ``Resource.create``.
    """
    attributes = {
        _SERVICE_NAME: service_name,
        _SERVICE_NAMESPACE: "fangorn",
        _DEPLOYMENT_ENVIRONMENT: os.environ.get("FANGORN_ENV", "development").lower(),
    }
    release = os.environ.get("FANGORN_RELEASE")
    if release:
        attributes[_SERVICE_VERSION] = release
    return attributes


def configure_tracing(service_name: str | None = None) -> TracerProvider | None:
    """Configure and initialize OpenTelemetry tracing.

    Uses OTEL SDK auto-configuration for exporter settings. The SDK reads
    OTEL_EXPORTER_OTLP_ENDPOINT automatically when creating the exporter.

    Service name priority:
        1. Explicit argument (if provided)
        2. OTEL_SERVICE_NAME environment variable
        3. Module-derived name from call stack

    Set OTEL_SDK_DISABLED=true to disable tracing entirely (standard OTEL way).

    This function is thread-safe and idempotent - calling it multiple times
    will only configure tracing once. If a test provider is already active
    (detected by InMemorySpanExporter), configuration is skipped to avoid
    conflicts with test fixtures.

    Note: Once shutdown_tracing() is called, tracing cannot be reconfigured
    in the same process (OTEL limitation). This function will return None
    after shutdown.

    Args:
        service_name: Override service name (optional)

    Returns:
        TracerProvider if tracing is enabled, None otherwise
    """
    global _tracer_configured, _tracer_shutdown, _provider_reference

    if os.environ.get("OTEL_SDK_DISABLED", "").lower() in ("true", "1"):
        logger.debug("OTEL tracing disabled via OTEL_SDK_DISABLED")
        return None

    with _tracer_lock:
        # Cannot reconfigure after shutdown (OTEL limitation)
        if _tracer_shutdown:
            logger.debug("OTEL tracing was previously shutdown, cannot reconfigure")
            return None

        if _tracer_configured:
            if _provider_reference is not None:
                return _provider_reference
            provider = trace.get_tracer_provider()
            if isinstance(provider, TracerProvider):
                return provider
            return None

        if _is_test_provider_active():
            logger.debug("Test provider detected, skipping OTEL configuration")
            _tracer_configured = True
            return None

        effective_service_name = (
            service_name
            or os.environ.get("OTEL_SERVICE_NAME")
            or _derive_service_name_from_caller()
        )

        # Sample rate defaults to 1.0 (100%); use lower values in production
        # (e.g. 0.1 = 10%)
        sample_rate_str = os.environ.get("OTEL_TRACES_SAMPLER_ARG", "1.0")
        try:
            sample_rate = float(sample_rate_str)
            sample_rate = max(0.0, min(1.0, sample_rate))
        except ValueError:
            logger.warning(
                f"Invalid OTEL_TRACES_SAMPLER_ARG '{sample_rate_str}', using 1.0"
            )
            sample_rate = 1.0

        sampler = TraceIdRatioBased(sample_rate)

        resource = Resource.create(_resource_attributes(effective_service_name))

        provider = TracerProvider(resource=resource, sampler=sampler)

        # Configure OTLP exporter - SDK auto-reads OTEL_EXPORTER_OTLP_ENDPOINT
        # Note: OTLPSpanExporter doesn't connect at initialization - connections
        # happen when spans are exported. BatchSpanProcessor handles export failures
        # gracefully by logging errors and dropping spans, so services won't crash
        # if the collector is unavailable.
        exporter = RedactingSpanExporter(OTLPSpanExporter())
        processor = BatchSpanProcessor(exporter)
        provider.add_span_processor(processor)

        endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "default")
        logger.info(
            f"OTEL tracing configured for {effective_service_name} (endpoint={endpoint})"
        )

        trace.set_tracer_provider(provider)
        _tracer_configured = True
        _provider_reference = provider

        return provider


def shutdown_tracing() -> None:
    """Shutdown the tracer provider and flush pending spans.

    Should be called during service shutdown to ensure all spans
    are exported before the process exits. This function is thread-safe.

    Note: After shutdown, the global tracer provider cannot be reconfigured
    in the same process (OTEL limitation). This is fine for production where
    shutdown means process exit. For tests, use reset_tracing_for_tests().
    """
    global _tracer_configured, _tracer_shutdown, _provider_reference

    with _tracer_lock:
        if not _tracer_configured:
            return

        try:
            provider = _provider_reference or trace.get_tracer_provider()
            if isinstance(provider, TracerProvider):
                provider.shutdown()
                logger.debug("OTEL tracing shutdown complete")
        except Exception as e:
            logger.warning(f"Error during tracing shutdown: {e}")
        finally:
            _tracer_configured = False
            _tracer_shutdown = True
            _provider_reference = None


def reset_tracing_for_tests() -> None:
    """Reset tracing state for test isolation.

    This function is intended for use in test fixtures only. It resets
    the module state to allow reconfiguration in tests.

    Note: This only resets the module's internal state. The global OTEL
    tracer provider cannot be reset (OTEL limitation). Test fixtures should
    set up their own provider once per process and clear spans between tests.

    WARNING: Do not use in production code.
    """
    global _tracer_configured, _tracer_shutdown, _provider_reference

    with _tracer_lock:
        _tracer_configured = False
        _tracer_shutdown = False
        _provider_reference = None


def get_tracer(name: str = __name__) -> "Tracer":
    """Get a tracer instance for manual instrumentation.

    Args:
        name: Tracer name, typically the module name

    Returns:
        Tracer instance (no-op tracer if tracing not configured)
    """
    return trace.get_tracer(name)
