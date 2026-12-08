"""Tests for the Roots Analytics worker configuration."""

from fangorn.roots.platform.analytics.config import AnalyticsWorkerConfig


class TestAnalyticsWorkerConfig:
    def test_duckdb_s3_ssl_env_override(self, monkeypatch):
        monkeypatch.setenv("ROOTS_ANALYTICS_S3_BUCKET", "test-bucket")
        monkeypatch.setenv("ROOTS_ANALYTICS_WARDEN_URL", "http://warden:8010")
        monkeypatch.setenv("ROOTS_ANALYTICS_DUCKDB_S3_USE_SSL", "true")

        config = AnalyticsWorkerConfig()

        assert config.duckdb_s3_use_ssl is True

    def test_max_inline_result_bytes_defaults_and_overrides(self, monkeypatch):
        """RunSQLQuery reads this off app.config to bound what it inlines.

        The default is a budget against entmoot's namespace cap and worker memory
        (see MCPServerSettings), and it is inherited rather than declared here —
        so pin both that the inherited default arrives and that this server's
        prefix overrides it independently.
        """
        monkeypatch.setenv("ROOTS_ANALYTICS_S3_BUCKET", "test-bucket")
        monkeypatch.setenv("ROOTS_ANALYTICS_WARDEN_URL", "http://warden:8010")

        assert AnalyticsWorkerConfig().max_inline_result_bytes == 4 * 1024 * 1024

        monkeypatch.setenv("ROOTS_ANALYTICS_MAX_INLINE_RESULT_BYTES", "1048576")

        assert AnalyticsWorkerConfig().max_inline_result_bytes == 1024 * 1024

    def test_duckdb_ca_cert_file_reads_global_ssl_cert_file(self, monkeypatch):
        monkeypatch.setenv("ROOTS_ANALYTICS_S3_BUCKET", "test-bucket")
        monkeypatch.setenv("ROOTS_ANALYTICS_WARDEN_URL", "http://warden:8010")
        monkeypatch.setenv("SSL_CERT_FILE", "/etc/ssl/certs/customer-ca.pem")

        config = AnalyticsWorkerConfig()

        assert config.ca_bundle_path == "/etc/ssl/certs/customer-ca.pem"
