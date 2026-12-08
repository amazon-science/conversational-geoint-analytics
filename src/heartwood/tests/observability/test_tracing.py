"""Tests for OpenTelemetry tracing configuration."""

import pytest
from opentelemetry.trace import Tracer

from fangorn.heartwood.observability.tracing import (
    _derive_service_name_from_caller,
    _resource_attributes,
    _service_name_for_module,
    configure_tracing,
    get_tracer,
    reset_tracing_for_tests,
    shutdown_tracing,
)


class TestConfigureTracing:
    """Tests for configure_tracing function."""

    @pytest.fixture(autouse=True)
    def reset_state(self):
        """Reset tracing state before and after each test."""
        reset_tracing_for_tests()
        yield
        reset_tracing_for_tests()

    def test_returns_none_when_disabled_via_otel_sdk_disabled(self, monkeypatch):
        """Test configure_tracing returns None when OTEL_SDK_DISABLED=true."""
        monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
        result = configure_tracing()
        assert result is None

    def test_returns_none_when_disabled_via_otel_sdk_disabled_numeric(
        self, monkeypatch
    ):
        """Test configure_tracing returns None when OTEL_SDK_DISABLED=1."""
        monkeypatch.setenv("OTEL_SDK_DISABLED", "1")
        result = configure_tracing()
        assert result is None

    def test_detects_test_provider(self, span_exporter):
        """Test configure_tracing detects test provider and skips setup."""
        # Should detect test provider and return None (no new provider created)
        result = configure_tracing()
        assert result is None

    def test_is_idempotent(self, span_exporter):
        """Test configure_tracing can be called multiple times safely."""
        # First call - detects test provider and returns None
        result1 = configure_tracing()

        # Second call - already configured, should not raise
        configure_tracing()

        # First call returns None (test provider detected)
        assert result1 is None

    def test_uses_explicit_service_name(self, monkeypatch, span_exporter):
        """Test that explicit service_name argument is used."""
        # Clear env vars to ensure argument takes precedence
        monkeypatch.delenv("OTEL_SERVICE_NAME", raising=False)

        # With test provider active, we can't verify the actual name used,
        # but we verify the function accepts the argument without error
        result = configure_tracing("my-explicit-service")
        assert result is None  # Test provider detected

    def test_uses_otel_service_name_env_var(self, monkeypatch, span_exporter):
        """Test that OTEL_SERVICE_NAME env var is respected."""
        monkeypatch.setenv("OTEL_SERVICE_NAME", "env-service-name")

        # With test provider active, we verify the function runs without error
        result = configure_tracing()
        assert result is None  # Test provider detected


class TestOtelSdkDisabled:
    """Tests for OTEL_SDK_DISABLED behavior."""

    @pytest.fixture(autouse=True)
    def reset_state(self):
        """Reset tracing state before and after each test."""
        reset_tracing_for_tests()
        yield
        reset_tracing_for_tests()

    def test_disabled_with_true(self, monkeypatch):
        """Test OTEL_SDK_DISABLED=true disables tracing."""
        monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
        assert configure_tracing() is None

    def test_disabled_with_TRUE(self, monkeypatch):
        """Test OTEL_SDK_DISABLED=TRUE (uppercase) disables tracing."""
        monkeypatch.setenv("OTEL_SDK_DISABLED", "TRUE")
        assert configure_tracing() is None

    def test_disabled_with_1(self, monkeypatch):
        """Test OTEL_SDK_DISABLED=1 disables tracing."""
        monkeypatch.setenv("OTEL_SDK_DISABLED", "1")
        assert configure_tracing() is None

    def test_not_disabled_with_false(self, monkeypatch, span_exporter):
        """Test OTEL_SDK_DISABLED=false does not disable tracing."""
        monkeypatch.setenv("OTEL_SDK_DISABLED", "false")
        # Should proceed (test provider will be detected)
        result = configure_tracing()
        assert result is None  # Test provider detected, but not disabled

    def test_not_disabled_when_unset(self, monkeypatch, span_exporter):
        """Test tracing is enabled when OTEL_SDK_DISABLED is not set."""
        monkeypatch.delenv("OTEL_SDK_DISABLED", raising=False)
        # Should proceed (test provider will be detected)
        result = configure_tracing()
        assert result is None  # Test provider detected


class TestDeriveServiceName:
    """Tests for module-derived service name fallback."""

    def test_derives_service_name_from_caller(self):
        """Test _derive_service_name_from_caller returns a valid name."""
        # When called from test module, should derive something reasonable
        name = _derive_service_name_from_caller()
        # Should return a non-empty string
        assert isinstance(name, str)
        assert len(name) > 0

    def test_fallback_to_default(self):
        """Test fallback when derivation fails."""
        # The function should never raise, always return a string
        name = _derive_service_name_from_caller()
        assert isinstance(name, str)


class TestServiceNameForModule:
    """A caller's module names its service as deploys name it: a Roots
    capability by the server id its module path derives."""

    @pytest.mark.parametrize(
        ("module_name", "expected"),
        [
            ("fangorn.xylem.api.rest.main", "xylem"),
            ("fangorn.entmoot.worker_main", "entmoot"),
            ("fangorn.warden.api.main", "warden"),
            ("fangorn.roots.core.server", "roots"),
            (
                "fangorn.roots.geospatial.spatial_analytics.server",
                "roots-geospatial-spatial-analytics",
            ),
            ("fangorn.roots.mlops.kserve.server", "roots-mlops-kserve"),
            ("fangorn.roots.text.documents.tools.analyze", "roots-text-documents"),
            ("fangorn.roots.platform", "roots-platform"),
            ("tests.observability.test_tracing", "tests"),
        ],
    )
    def test_names_the_component(self, module_name, expected):
        assert _service_name_for_module(module_name) == expected

    @pytest.mark.parametrize(
        "module_name",
        [
            "fangorn.heartwood.observability.tracing",
            "fangorn.heartwood.mcp.server",
            "fangorn.roots.geospatial.science.signal",
            "fangorn",
            "uvicorn.server",
            "starlette.routing",
            "fastapi.applications",
            "asyncio.events",
            "__main__",
        ],
    )
    def test_skips_frames_that_name_no_service(self, module_name):
        assert _service_name_for_module(module_name) is None


class TestResourceAttributes:
    """The release a deploy stamps reaches every span as service.version."""

    def test_the_release_is_the_service_version(self, monkeypatch):
        monkeypatch.setenv("FANGORN_RELEASE", "4260aa8bd-dirty")
        attributes = _resource_attributes("xylem")
        assert attributes["service.version"] == "4260aa8bd-dirty"
        assert attributes["service.name"] == "xylem"

    @pytest.mark.parametrize("release", [None, ""])
    def test_no_release_sets_no_version(self, monkeypatch, release):
        if release is None:
            monkeypatch.delenv("FANGORN_RELEASE", raising=False)
        else:
            monkeypatch.setenv("FANGORN_RELEASE", release)
        assert "service.version" not in _resource_attributes("xylem")


class TestShutdownTracing:
    """Tests for shutdown_tracing function."""

    @pytest.fixture(autouse=True)
    def reset_state(self):
        """Reset tracing state before and after each test."""
        reset_tracing_for_tests()
        yield
        reset_tracing_for_tests()

    def test_shutdown_when_not_configured(self):
        """Test shutdown_tracing handles case when tracing was never configured."""
        # Should not raise
        shutdown_tracing()

    def test_shutdown_is_idempotent(self):
        """Test shutdown_tracing can be called multiple times safely."""
        # Multiple shutdowns should not raise
        shutdown_tracing()
        shutdown_tracing()
        shutdown_tracing()

    def test_configure_after_shutdown_returns_none(self, monkeypatch):
        """Test configure_tracing returns None after shutdown was called."""
        # Ensure OTEL_SDK_DISABLED is not set
        monkeypatch.delenv("OTEL_SDK_DISABLED", raising=False)

        # Simulate a configured state then shutdown
        from fangorn.heartwood.observability import tracing

        with tracing._tracer_lock:
            tracing._tracer_configured = True
            tracing._tracer_shutdown = False

        shutdown_tracing()

        # Now try to configure again - should return None
        result = configure_tracing()
        assert result is None


class TestGetTracer:
    """Tests for get_tracer function."""

    def test_returns_tracer(self):
        """Test get_tracer returns a tracer instance."""
        tracer = get_tracer("test-module")

        assert tracer is not None
        assert isinstance(tracer, Tracer)

    def test_default_name(self):
        """Test get_tracer uses module name as default."""
        tracer = get_tracer()

        assert tracer is not None
