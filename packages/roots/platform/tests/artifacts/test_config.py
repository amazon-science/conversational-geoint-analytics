"""Tests for Artifacts server configuration."""

import pytest

from fangorn.roots.platform.artifacts.config import ArtifactServerConfig


@pytest.fixture
def clean_env(monkeypatch):
    """Remove Artifacts-related environment variables for clean testing."""
    env_vars_to_remove = [
        "ROOTS_ARTIFACTS_SERVER_NAME",
        "ROOTS_ARTIFACTS_S3_BUCKET",
        "ROOTS_ARTIFACTS_S3_PREFIX",
        "ROOTS_ARTIFACTS_WARDEN_URL",
        "ROOTS_ARTIFACTS_XYLEM_URL",
        "ROOTS_ARTIFACTS_HOST",
        "ROOTS_ARTIFACTS_PORT",
    ]
    for var in env_vars_to_remove:
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def required_env(clean_env, monkeypatch):
    """Set required environment variables for valid config."""
    monkeypatch.setenv("ROOTS_ARTIFACTS_S3_BUCKET", "test-bucket")
    monkeypatch.setenv("ROOTS_ARTIFACTS_WARDEN_URL", "http://warden:8010")


class TestArtifactConfigDefaults:
    """Test default configuration values."""

    def test_defaults(self, required_env):
        config = ArtifactServerConfig()
        assert config.server_name == "roots-platform-artifacts"
        assert config.s3_prefix == "xylem"
        assert config.xylem_url == "http://fangorn-xylem:8000"

    def test_required_fields(self, required_env):
        config = ArtifactServerConfig()
        assert config.s3_bucket == "test-bucket"
        assert config.warden_url == "http://warden:8010"


class TestArtifactConfigEnvOverrides:
    """Test environment variable overrides."""

    def test_custom_server_name(self, required_env, monkeypatch):
        monkeypatch.setenv("ROOTS_ARTIFACTS_SERVER_NAME", "my-artifacts")
        config = ArtifactServerConfig()
        assert config.server_name == "my-artifacts"

    def test_custom_xylem_url(self, required_env, monkeypatch):
        monkeypatch.setenv("ROOTS_ARTIFACTS_XYLEM_URL", "http://xylem:9000")
        config = ArtifactServerConfig()
        assert config.xylem_url == "http://xylem:9000"


class TestArtifactConfigValidation:
    """Test configuration validation."""

    def test_missing_s3_bucket_raises(self, clean_env, monkeypatch):
        monkeypatch.setenv("ROOTS_ARTIFACTS_WARDEN_URL", "http://warden:8010")
        with pytest.raises(Exception):
            ArtifactServerConfig()

    def test_missing_warden_url_raises(self, clean_env, monkeypatch):
        monkeypatch.setenv("ROOTS_ARTIFACTS_S3_BUCKET", "test-bucket")
        with pytest.raises(Exception):
            ArtifactServerConfig()
