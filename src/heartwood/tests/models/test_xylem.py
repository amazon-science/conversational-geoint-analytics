"""Tests for heartwood xylem configuration models."""

import pytest
from pydantic import ValidationError

from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.heartwood.models.xylem import (
    CorrelationConfig,
    DuckDBConfig,
    XylemConfig,
    XylemServerConfig,
)


class TestXylemConfig:
    def test_default_values(self):
        config = XylemConfig(warden_url="http://localhost:8010")
        assert config.home_dir == "/tmp"
        assert config.s3_bucket is None
        assert config.s3_prefix == "xylem"
        assert config.postgres_pool_size == 10
        assert config.mcp_connection_timeout == TIMEOUTS.mcp_connection
        assert config.mcp_invocation_timeout == TIMEOUTS.gateway_invocation

    def test_postgres_iam_auth_defaults_off(self):
        """IAM DB auth is opt-in per environment; dev/prod stay password-based."""
        config = XylemConfig(warden_url="http://localhost:8010")
        assert config.postgres_iam_auth is False
        assert config.postgres_region is None

    def test_download_url_ttl_is_configurable_and_bounded(self, monkeypatch):
        """A presigned URL is a bearer credential, so its lifetime is an
        environment decision — and never zero or negative, which boto3 would
        turn into an already-dead URL rather than an error."""
        config = XylemConfig(warden_url="http://localhost:8010")
        assert config.download_url_ttl_seconds == 900

        monkeypatch.setenv("XYLEM_DOWNLOAD_URL_TTL_SECONDS", "60")
        assert (
            XylemConfig(warden_url="http://localhost:8010").download_url_ttl_seconds
            == 60
        )

        monkeypatch.setenv("XYLEM_DOWNLOAD_URL_TTL_SECONDS", "0")
        with pytest.raises(ValidationError):
            XylemConfig(warden_url="http://localhost:8010")

    def test_iceberg_iam_auth_defaults_off_and_reaches_the_catalog_config(
        self, monkeypatch
    ):
        """The chart sets XYLEM_ICEBERG_IAM_AUTH beside the passwordless URI;
        a dropped pass-through would leave the catalog on password auth."""
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        base = dict(
            warden_url="http://localhost:8010",
            iceberg_catalog_uri="postgresql://xylem_user@proxy:5432/fangorn",
            iceberg_warehouse="s3://bucket/xylem/iceberg",
        )
        assert XylemConfig(**base).iceberg_iam_auth is False
        assert XylemConfig(**base).iceberg_config().iam_auth is False
        assert XylemConfig(**base, iceberg_iam_auth=True).iceberg_config().iam_auth

    def test_custom_values(self):
        config = XylemConfig(
            warden_url="http://localhost:8010",
            s3_bucket="my-bucket",
            postgres_dsn="postgresql://localhost/fangorn",
            postgres_pool_size=10,
        )
        assert config.s3_bucket == "my-bucket"
        assert config.postgres_pool_size == 10

    def test_embeddings_region_is_required(self, monkeypatch):
        # The embeddings model (Nova Multimodal) is only available in a subset
        # of regions, so the region must be provided — never guessed. With none
        # available anywhere, constructing the config fails loudly rather than
        # silently degrading every embed call to "model identifier is invalid".
        for var in (
            "XYLEM_TOOL_SEARCH_EMBEDDINGS_REGION",
            "AWS_REGION",
            "AWS_DEFAULT_REGION",
        ):
            monkeypatch.delenv(var, raising=False)
        with pytest.raises(ValidationError):
            XylemConfig(warden_url="http://localhost:8010")

    def test_embeddings_region_reads_ambient_aws_region(self, monkeypatch):
        monkeypatch.delenv("XYLEM_TOOL_SEARCH_EMBEDDINGS_REGION", raising=False)
        monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
        monkeypatch.setenv("AWS_REGION", "us-east-1")
        config = XylemConfig(warden_url="http://localhost:8010")
        assert config.tool_search_embeddings_region == "us-east-1"

    def test_embeddings_region_overridable_via_env(self, monkeypatch):
        monkeypatch.setenv("XYLEM_TOOL_SEARCH_EMBEDDINGS_REGION", "eu-west-1")
        config = XylemConfig(warden_url="http://localhost:8010")
        assert config.tool_search_embeddings_region == "eu-west-1"

    def test_embeddings_retry_defaults_to_platform_timeout_tiers(self):
        """Retry/timeout policy is config-driven and defaults to the platform
        timeout tiers, so a Bedrock call rides out a transient blip rather than
        degrading to lexical-only on the first failure."""
        config = XylemConfig(warden_url="http://localhost:8010")
        assert config.tool_search_embeddings_max_attempts == 4
        assert config.tool_search_embeddings_connect_timeout == TIMEOUTS.health_check
        assert config.tool_search_embeddings_read_timeout == TIMEOUTS.external_request

    def test_embeddings_retry_overridable_via_env(self, monkeypatch):
        monkeypatch.setenv("XYLEM_TOOL_SEARCH_EMBEDDINGS_MAX_ATTEMPTS", "1")
        monkeypatch.setenv("XYLEM_TOOL_SEARCH_EMBEDDINGS_CONNECT_TIMEOUT", "2.5")
        monkeypatch.setenv("XYLEM_TOOL_SEARCH_EMBEDDINGS_READ_TIMEOUT", "12")
        config = XylemConfig(warden_url="http://localhost:8010")
        assert config.tool_search_embeddings_max_attempts == 1
        assert config.tool_search_embeddings_connect_timeout == 2.5
        assert config.tool_search_embeddings_read_timeout == 12.0


class TestDuckDBConfig:
    def test_default_values(self):
        config = DuckDBConfig()
        assert config.pool_size == 2
        assert config.thread_limit == 4
        assert config.memory_limit_gb == 8
        assert config.temp_dir_limit_gb == 10
        assert config.queue_wait_time == int(TIMEOUTS.query_queue_wait)
        assert config.query_timeout == int(TIMEOUTS.query_execution)
        assert config.max_queued == 100
        assert config.extensions == ["aws", "httpfs", "spatial"]
        assert config.s3_region is None
        assert config.s3_endpoint is None
        assert config.s3_use_ssl is None
        assert config.s3_ca_cert_file is None
        assert config.setup_statements == []

    def test_custom_values(self):
        config = DuckDBConfig(pool_size=4, memory_limit_gb=8)
        assert config.pool_size == 4
        assert config.memory_limit_gb == 8

    def test_s3_ssl_env_override(self, monkeypatch):
        monkeypatch.setenv("XYLEM_DUCKDB_S3_USE_SSL", "true")
        config = DuckDBConfig()
        assert config.s3_use_ssl is True

    def test_s3_ca_cert_file_reads_global_ssl_cert_file(self, monkeypatch):
        monkeypatch.setenv("SSL_CERT_FILE", "/etc/ssl/certs/customer-ca.pem")
        config = DuckDBConfig()
        assert config.s3_ca_cert_file == "/etc/ssl/certs/customer-ca.pem"


class TestXylemServerConfig:
    def test_default_values(self):
        config = XylemServerConfig()
        assert config.host == "0.0.0.0"
        assert config.port == 8000
        assert config.debug is False

    def test_custom_values(self):
        config = XylemServerConfig(host="127.0.0.1", port=9000, debug=True)
        assert config.host == "127.0.0.1"
        assert config.port == 9000
        assert config.debug is True

    def test_port_validation(self):
        with pytest.raises(Exception):
            XylemServerConfig(port=0)


class TestCorrelationConfig:
    def test_default_values(self):
        config = CorrelationConfig()
        assert config.max_items == 10_000_000
        assert config.transitive_time_windows is True

    def test_custom_values(self):
        config = CorrelationConfig(max_items=1000, transitive_time_windows=False)
        assert config.max_items == 1000
        assert config.transitive_time_windows is False
