"""Tests for Roots Location worker configuration.

Tests the LocationWorkerConfig model and environment variable loading.
"""

import pytest
from pydantic import ValidationError

from fangorn.roots.geospatial.location.config import LocationWorkerConfig

# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def clean_env(monkeypatch):
    """Remove Location-related environment variables for clean testing."""
    env_vars_to_remove = [
        "ROOTS_LOCATION_SERVER_NAME",
        "ROOTS_LOCATION_S3_BUCKET",
        "ROOTS_LOCATION_S3_PREFIX",
        "ROOTS_LOCATION_WARDEN_URL",
        "ROOTS_LOCATION_AWS_REGION",
    ]
    for var in env_vars_to_remove:
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def required_env(monkeypatch, clean_env):
    """Set required environment variables."""
    monkeypatch.setenv("ROOTS_LOCATION_S3_BUCKET", "test-bucket")
    monkeypatch.setenv("ROOTS_LOCATION_WARDEN_URL", "http://localhost:8010")
    monkeypatch.setenv("ROOTS_LOCATION_AWS_REGION", "us-east-1")


# ============================================================================
# LocationWorkerConfig Tests
# ============================================================================


class TestLocationWorkerConfig:
    """Tests for LocationWorkerConfig."""

    def test_defaults(self, required_env):
        """Test default values are applied correctly."""
        config = LocationWorkerConfig()
        assert config.server_name == "roots-geospatial-location"
        assert config.s3_bucket == "test-bucket"
        assert config.s3_prefix == "xylem"
        assert config.warden_url == "http://localhost:8010"

    def test_aws_region_is_required(self, clean_env, monkeypatch):
        """Region has no default and no None: unset fails rather than guessing."""
        monkeypatch.setenv("ROOTS_LOCATION_S3_BUCKET", "test-bucket")
        monkeypatch.setenv("ROOTS_LOCATION_WARDEN_URL", "http://localhost:8010")
        for var in ("AWS_REGION", "AWS_DEFAULT_REGION"):
            monkeypatch.delenv(var, raising=False)
        with pytest.raises(ValidationError, match="AWS_REGION"):
            LocationWorkerConfig()

    def test_aws_region_reads_ambient(self, clean_env, monkeypatch):
        """The single source: the ambient AWS_REGION a pod already carries."""
        monkeypatch.setenv("ROOTS_LOCATION_S3_BUCKET", "test-bucket")
        monkeypatch.setenv("ROOTS_LOCATION_WARDEN_URL", "http://localhost:8010")
        monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
        monkeypatch.setenv("AWS_REGION", "us-east-2")
        assert LocationWorkerConfig().aws_region == "us-east-2"

    def test_custom_region(self, required_env, monkeypatch):
        """Test custom AWS region from environment."""
        monkeypatch.setenv("ROOTS_LOCATION_AWS_REGION", "eu-west-1")
        config = LocationWorkerConfig()
        assert config.aws_region == "eu-west-1"

    def test_s3_bucket_required(self, clean_env, monkeypatch):
        """Test that s3_bucket is required."""
        monkeypatch.setenv("ROOTS_LOCATION_WARDEN_URL", "http://localhost:8010")
        with pytest.raises(Exception):
            LocationWorkerConfig()

    def test_warden_url_required(self, clean_env, monkeypatch):
        """Test that warden_url is required."""
        monkeypatch.setenv("ROOTS_LOCATION_S3_BUCKET", "test-bucket")
        with pytest.raises(Exception):
            LocationWorkerConfig()

    def test_config_loads_all_fields(self, required_env, monkeypatch):
        """Test that config loads all fields correctly."""
        monkeypatch.setenv("ROOTS_LOCATION_SERVER_NAME", "my-location-server")
        monkeypatch.setenv("ROOTS_LOCATION_S3_PREFIX", "custom-prefix")
        monkeypatch.setenv("ROOTS_LOCATION_AWS_REGION", "ap-southeast-1")
        config = LocationWorkerConfig()
        assert config.server_name == "my-location-server"
        assert config.s3_prefix == "custom-prefix"
        assert config.aws_region == "ap-southeast-1"
