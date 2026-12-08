"""Tests for fangorn.heartwood.config.base module."""

import pytest
from pydantic import Field

from fangorn.heartwood.config.base import BaseLoadableSettings


class SampleConfig(BaseLoadableSettings):
    """Sample config for testing."""

    host: str = Field(default="localhost")
    port: int = Field(default=8080)
    debug: bool = Field(default=False)


class TestBaseLoadableSettings:
    """Tests for BaseLoadableSettings."""

    def test_default_values(self):
        """Config uses default values when no env vars set."""
        config = SampleConfig()
        assert config.host == "localhost"
        assert config.port == 8080
        assert config.debug is False

    def test_env_vars_override_defaults(self, monkeypatch):
        """Environment variables override default values."""
        monkeypatch.setenv("HOST", "0.0.0.0")
        monkeypatch.setenv("PORT", "9000")
        monkeypatch.setenv("DEBUG", "true")

        config = SampleConfig()
        assert config.host == "0.0.0.0"
        assert config.port == 9000
        assert config.debug is True

    def test_init_values_used_when_no_env(self):
        """Init values are used when no env vars are set."""
        config = SampleConfig(host="from-init", port=3000)
        assert config.host == "from-init"
        assert config.port == 3000

    def test_type_coercion(self, monkeypatch):
        """String env vars are coerced to correct types."""
        monkeypatch.setenv("PORT", "3000")
        monkeypatch.setenv("DEBUG", "1")

        config = SampleConfig()
        assert config.port == 3000
        assert isinstance(config.port, int)
        assert config.debug is True

    def test_invalid_type_raises_error(self, monkeypatch):
        """Invalid type in env var raises validation error."""
        monkeypatch.setenv("PORT", "not-a-number")

        with pytest.raises(Exception):  # ValidationError
            SampleConfig()


class PrefixedConfig(BaseLoadableSettings):
    """Config with env prefix for testing."""

    model_config = {"env_prefix": "MYAPP_"}

    api_key: str = Field(default="")
    timeout: int = Field(default=30)


class TestPrefixedConfig:
    """Tests for configs with env_prefix."""

    def test_env_prefix(self, monkeypatch):
        """Config respects env_prefix setting."""
        monkeypatch.setenv("MYAPP_API_KEY", "secret123")
        monkeypatch.setenv("MYAPP_TIMEOUT", "60")

        config = PrefixedConfig()
        assert config.api_key == "secret123"
        assert config.timeout == 60

    def test_unprefixed_env_ignored(self, monkeypatch):
        """Env vars without prefix are ignored."""
        monkeypatch.setenv("API_KEY", "wrong")
        monkeypatch.setenv("MYAPP_API_KEY", "correct")

        config = PrefixedConfig()
        assert config.api_key == "correct"
