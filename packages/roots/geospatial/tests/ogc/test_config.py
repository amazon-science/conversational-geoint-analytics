"""Tests for OGC MCP server configuration.

Tests the OGCMCPServerConfig model and environment variable loading.
"""

import pytest
from pydantic import ValidationError

from fangorn.roots.geospatial.ogc.models import OGCMCPServerConfig
from fangorn.roots.geospatial.ogc.models.types import SpatialFilterFunction

# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def clean_env(monkeypatch):
    """Remove OGC-related environment variables for clean testing."""
    env_vars_to_remove = [
        "ROOTS_OGC_WFS_URL",
        "ROOTS_OGC_TOOL_MODE",
        "ROOTS_OGC_SERVER_NAME",
        "ROOTS_OGC_WARDEN_URL",
        "ROOTS_OGC_S3_BUCKET",
    ]
    for var in env_vars_to_remove:
        monkeypatch.delenv(var, raising=False)


# ============================================================================
# OGCMCPServerConfig Tests
# ============================================================================


class TestOGCMCPServerConfig:
    """Tests for OGCMCPServerConfig."""

    def test_tool_mode_default_is_per_layer(self, clean_env, monkeypatch):
        """Test that tool_mode defaults to 'per-layer'."""
        monkeypatch.setenv("ROOTS_OGC_WFS_URL", "https://example.com/wfs")
        monkeypatch.setenv("ROOTS_OGC_WARDEN_URL", "http://localhost:8001")
        monkeypatch.setenv("ROOTS_OGC_S3_BUCKET", "test-bucket")
        config = OGCMCPServerConfig()
        assert config.tool_mode == "per-layer"

    def test_tool_mode_per_layer_from_env(self, clean_env, monkeypatch):
        """Test loading tool_mode='per-layer' from environment."""
        monkeypatch.setenv("ROOTS_OGC_WFS_URL", "https://example.com/wfs")
        monkeypatch.setenv("ROOTS_OGC_WARDEN_URL", "http://localhost:8001")
        monkeypatch.setenv("ROOTS_OGC_S3_BUCKET", "test-bucket")
        monkeypatch.setenv("ROOTS_OGC_TOOL_MODE", "per-layer")
        config = OGCMCPServerConfig()
        assert config.tool_mode == "per-layer"

    def test_tool_mode_search_from_env(self, clean_env, monkeypatch):
        """Test loading tool_mode='search' from environment."""
        monkeypatch.setenv("ROOTS_OGC_WFS_URL", "https://example.com/wfs")
        monkeypatch.setenv("ROOTS_OGC_WARDEN_URL", "http://localhost:8001")
        monkeypatch.setenv("ROOTS_OGC_S3_BUCKET", "test-bucket")
        monkeypatch.setenv("ROOTS_OGC_TOOL_MODE", "search")
        config = OGCMCPServerConfig()
        assert config.tool_mode == "search"

    def test_tool_mode_invalid_value_raises_error(self, clean_env, monkeypatch):
        """Test that invalid tool_mode value raises validation error."""
        monkeypatch.setenv("ROOTS_OGC_WFS_URL", "https://example.com/wfs")
        monkeypatch.setenv("ROOTS_OGC_WARDEN_URL", "http://localhost:8001")
        monkeypatch.setenv("ROOTS_OGC_S3_BUCKET", "test-bucket")
        monkeypatch.setenv("ROOTS_OGC_TOOL_MODE", "invalid")
        with pytest.raises(Exception):  # Pydantic ValidationError
            OGCMCPServerConfig()

    def test_spatial_predicate_defaults_to_bbox(self, clean_env, monkeypatch):
        """BBOX keeps a large layer answerable; see ROOTS_OGC_WFS_SPATIAL_PREDICATE."""
        monkeypatch.setenv("ROOTS_OGC_WFS_URL", "https://example.com/wfs")
        monkeypatch.setenv("ROOTS_OGC_WARDEN_URL", "http://localhost:8001")
        monkeypatch.setenv("ROOTS_OGC_S3_BUCKET", "test-bucket")
        config = OGCMCPServerConfig()
        assert config.wfs_spatial_predicate is SpatialFilterFunction.BBOX

    def test_spatial_predicate_can_be_set_to_an_exact_test(
        self, clean_env, monkeypatch
    ):
        """An operator who can afford exactness must be able to ask for it."""
        monkeypatch.setenv("ROOTS_OGC_WFS_URL", "https://example.com/wfs")
        monkeypatch.setenv("ROOTS_OGC_WARDEN_URL", "http://localhost:8001")
        monkeypatch.setenv("ROOTS_OGC_S3_BUCKET", "test-bucket")
        monkeypatch.setenv("ROOTS_OGC_WFS_SPATIAL_PREDICATE", "INTERSECTS")
        config = OGCMCPServerConfig()
        assert config.wfs_spatial_predicate is SpatialFilterFunction.INTERSECTS

    def test_wfs_url_required(self, clean_env, monkeypatch):
        """Test that wfs_url is required."""
        monkeypatch.setenv("ROOTS_OGC_WARDEN_URL", "http://localhost:8001")
        monkeypatch.setenv("ROOTS_OGC_S3_BUCKET", "test-bucket")
        with pytest.raises(Exception):  # Pydantic ValidationError
            OGCMCPServerConfig()

    def test_warden_url_required(self, clean_env, monkeypatch):
        """Test that warden_url is required."""
        monkeypatch.setenv("ROOTS_OGC_WFS_URL", "https://example.com/wfs")
        monkeypatch.setenv("ROOTS_OGC_S3_BUCKET", "test-bucket")
        with pytest.raises(Exception):  # Pydantic ValidationError
            OGCMCPServerConfig()

    def test_s3_bucket_required(self, clean_env, monkeypatch):
        """Test that s3_bucket is required."""
        monkeypatch.setenv("ROOTS_OGC_WFS_URL", "https://example.com/wfs")
        monkeypatch.setenv("ROOTS_OGC_WARDEN_URL", "http://localhost:8001")
        with pytest.raises(Exception):  # Pydantic ValidationError
            OGCMCPServerConfig()

    def test_config_loads_all_fields(self, clean_env, monkeypatch):
        """Test that config loads all fields correctly."""
        monkeypatch.setenv("ROOTS_OGC_WFS_URL", "https://example.com/wfs")
        monkeypatch.setenv("ROOTS_OGC_WARDEN_URL", "http://localhost:8001")
        monkeypatch.setenv("ROOTS_OGC_S3_BUCKET", "test-bucket")
        monkeypatch.setenv("ROOTS_OGC_TOOL_MODE", "search")
        monkeypatch.setenv("ROOTS_OGC_SERVER_NAME", "test-server")
        config = OGCMCPServerConfig()
        assert config.wfs_url == "https://example.com/wfs"
        assert config.warden_url == "http://localhost:8001"
        assert config.s3_bucket == "test-bucket"
        assert config.tool_mode == "search"
        assert config.server_name == "test-server"

    def test_the_row_cap_is_configurable_and_bounded_below(
        self, clean_env, monkeypatch
    ):
        """The cap is the knob an operator tunes, so it has to come from env."""
        monkeypatch.setenv("ROOTS_OGC_WFS_URL", "https://example.com/wfs")
        monkeypatch.setenv("ROOTS_OGC_WARDEN_URL", "http://localhost:8001")
        monkeypatch.setenv("ROOTS_OGC_S3_BUCKET", "test-bucket")
        monkeypatch.setenv("ROOTS_OGC_MAX_OUTPUT", "250")

        assert OGCMCPServerConfig().max_output == 250

        monkeypatch.setenv("ROOTS_OGC_MAX_OUTPUT", "0")
        with pytest.raises(ValidationError):
            OGCMCPServerConfig()
