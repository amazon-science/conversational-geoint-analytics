"""Tests for STAC server configuration."""

import pytest

from fangorn.roots.geospatial.stac.config import StacConfig


class TestStacConfig:
    def test_default_values(self, monkeypatch):
        monkeypatch.setenv("ROOTS_STAC_S3_BUCKET", "test-bucket")
        monkeypatch.setenv("ROOTS_STAC_WARDEN_URL", "http://warden:8010")
        monkeypatch.setenv(
            "ROOTS_STAC_CATALOG_URL", "https://earth-search.aws.element84.com/v1"
        )

        config = StacConfig()

        assert config.server_name == "roots-geospatial-stac"
        assert config.s3_bucket == "test-bucket"
        assert config.s3_prefix == "xylem"
        assert config.warden_url == "http://warden:8010"
        assert config.catalog_url == "https://earth-search.aws.element84.com/v1"
        assert config.request_timeout == 30.0
        assert config.port == 8000

    def test_custom_timeout(self, monkeypatch):
        monkeypatch.setenv("ROOTS_STAC_S3_BUCKET", "bucket")
        monkeypatch.setenv("ROOTS_STAC_WARDEN_URL", "http://warden:8010")
        monkeypatch.setenv("ROOTS_STAC_CATALOG_URL", "https://stac.example.com")
        monkeypatch.setenv("ROOTS_STAC_REQUEST_TIMEOUT", "60.0")

        config = StacConfig()

        assert config.request_timeout == 60.0

    def test_missing_required_field(self, monkeypatch):
        monkeypatch.setenv("ROOTS_STAC_S3_BUCKET", "bucket")
        monkeypatch.setenv("ROOTS_STAC_WARDEN_URL", "http://warden:8010")
        monkeypatch.delenv("ROOTS_STAC_CATALOG_URL", raising=False)

        with pytest.raises(Exception):
            StacConfig()

    def test_mtls_both_set(self, monkeypatch):
        monkeypatch.setenv("ROOTS_STAC_S3_BUCKET", "bucket")
        monkeypatch.setenv("ROOTS_STAC_WARDEN_URL", "http://warden:8010")
        monkeypatch.setenv("ROOTS_STAC_CATALOG_URL", "https://stac.example.com")
        monkeypatch.setenv("ROOTS_STAC_CLIENT_CERT_PATH", "/certs/client.crt")
        monkeypatch.setenv("ROOTS_STAC_CLIENT_KEY_PATH", "/certs/client.key")

        config = StacConfig()

        assert config.client_cert_path == "/certs/client.crt"
        assert config.client_key_path == "/certs/client.key"

    def test_mtls_neither_set(self, monkeypatch):
        monkeypatch.setenv("ROOTS_STAC_S3_BUCKET", "bucket")
        monkeypatch.setenv("ROOTS_STAC_WARDEN_URL", "http://warden:8010")
        monkeypatch.setenv("ROOTS_STAC_CATALOG_URL", "https://stac.example.com")
        monkeypatch.delenv("ROOTS_STAC_CLIENT_CERT_PATH", raising=False)
        monkeypatch.delenv("ROOTS_STAC_CLIENT_KEY_PATH", raising=False)

        config = StacConfig()

        assert config.client_cert_path is None
        assert config.client_key_path is None

    def test_mtls_only_cert_raises(self, monkeypatch):
        monkeypatch.setenv("ROOTS_STAC_S3_BUCKET", "bucket")
        monkeypatch.setenv("ROOTS_STAC_WARDEN_URL", "http://warden:8010")
        monkeypatch.setenv("ROOTS_STAC_CATALOG_URL", "https://stac.example.com")
        monkeypatch.setenv("ROOTS_STAC_CLIENT_CERT_PATH", "/certs/client.crt")
        monkeypatch.delenv("ROOTS_STAC_CLIENT_KEY_PATH", raising=False)

        with pytest.raises(Exception, match="both be set or both unset"):
            StacConfig()

    def test_mtls_only_key_raises(self, monkeypatch):
        monkeypatch.setenv("ROOTS_STAC_S3_BUCKET", "bucket")
        monkeypatch.setenv("ROOTS_STAC_WARDEN_URL", "http://warden:8010")
        monkeypatch.setenv("ROOTS_STAC_CATALOG_URL", "https://stac.example.com")
        monkeypatch.delenv("ROOTS_STAC_CLIENT_CERT_PATH", raising=False)
        monkeypatch.setenv("ROOTS_STAC_CLIENT_KEY_PATH", "/certs/client.key")

        with pytest.raises(Exception, match="both be set or both unset"):
            StacConfig()

    def test_client_cert_helper_returns_tuple_or_none(self, monkeypatch):
        # The shared MCPServerSettings.client_cert() helper the lifespan passes to
        # httpx — a set pair becomes a (cert, key) tuple, unset becomes None.
        monkeypatch.setenv("ROOTS_STAC_S3_BUCKET", "bucket")
        monkeypatch.setenv("ROOTS_STAC_WARDEN_URL", "http://warden:8010")
        monkeypatch.setenv("ROOTS_STAC_CATALOG_URL", "https://stac.example.com")

        monkeypatch.delenv("ROOTS_STAC_CLIENT_CERT_PATH", raising=False)
        monkeypatch.delenv("ROOTS_STAC_CLIENT_KEY_PATH", raising=False)
        assert StacConfig().client_cert() is None

        monkeypatch.setenv("ROOTS_STAC_CLIENT_CERT_PATH", "/certs/client.crt")
        monkeypatch.setenv("ROOTS_STAC_CLIENT_KEY_PATH", "/certs/client.key")
        assert StacConfig().client_cert() == ("/certs/client.crt", "/certs/client.key")
