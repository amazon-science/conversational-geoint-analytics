"""Tests for Roots Text Analysis worker configuration.

Tests the TextAnalysisWorkerConfig model and environment variable loading.
"""

import pytest
from pydantic import ValidationError

from fangorn.roots.text.documents.config import TextAnalysisWorkerConfig

# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def clean_env(monkeypatch):
    """Remove Text Analysis-related environment variables for clean testing."""
    env_vars_to_remove = [
        "ROOTS_TEXT_ANALYSIS_SERVER_NAME",
        "ROOTS_TEXT_ANALYSIS_S3_BUCKET",
        "ROOTS_TEXT_ANALYSIS_S3_PREFIX",
        "ROOTS_TEXT_ANALYSIS_WARDEN_URL",
        "ROOTS_TEXT_ANALYSIS_AWS_REGION",
    ]
    for var in env_vars_to_remove:
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def required_env(monkeypatch, clean_env):
    """Set required environment variables."""
    monkeypatch.setenv("ROOTS_TEXT_ANALYSIS_S3_BUCKET", "test-bucket")
    monkeypatch.setenv("ROOTS_TEXT_ANALYSIS_WARDEN_URL", "http://localhost:8010")
    monkeypatch.setenv("ROOTS_TEXT_ANALYSIS_AWS_REGION", "us-east-1")


# ============================================================================
# TextAnalysisWorkerConfig Tests
# ============================================================================


class TestTextAnalysisWorkerConfig:
    """Tests for TextAnalysisWorkerConfig."""

    def test_defaults(self, required_env):
        """Test default values are applied correctly."""
        config = TextAnalysisWorkerConfig()
        assert config.server_name == "roots-text-documents"
        assert config.s3_bucket == "test-bucket"
        assert config.s3_prefix == "xylem"
        assert config.warden_url == "http://localhost:8010"

    def test_aws_region_is_required(self, clean_env, monkeypatch):
        """Region has no default and no None: unset fails rather than guessing."""
        monkeypatch.setenv("ROOTS_TEXT_ANALYSIS_S3_BUCKET", "test-bucket")
        monkeypatch.setenv("ROOTS_TEXT_ANALYSIS_WARDEN_URL", "http://localhost:8010")
        for var in ("AWS_REGION", "AWS_DEFAULT_REGION"):
            monkeypatch.delenv(var, raising=False)
        with pytest.raises(ValidationError, match="AWS_REGION"):
            TextAnalysisWorkerConfig()

    def test_aws_region_reads_ambient(self, clean_env, monkeypatch):
        """The single source: the ambient AWS_REGION a pod already carries."""
        monkeypatch.setenv("ROOTS_TEXT_ANALYSIS_S3_BUCKET", "test-bucket")
        monkeypatch.setenv("ROOTS_TEXT_ANALYSIS_WARDEN_URL", "http://localhost:8010")
        monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
        monkeypatch.setenv("AWS_REGION", "us-east-2")
        assert TextAnalysisWorkerConfig().aws_region == "us-east-2"

    def test_custom_region(self, required_env, monkeypatch):
        """Test custom AWS region from environment."""
        monkeypatch.setenv("ROOTS_TEXT_ANALYSIS_AWS_REGION", "eu-west-1")
        config = TextAnalysisWorkerConfig()
        assert config.aws_region == "eu-west-1"

    def test_s3_bucket_required(self, clean_env, monkeypatch):
        """Test that s3_bucket is required."""
        monkeypatch.setenv("ROOTS_TEXT_ANALYSIS_WARDEN_URL", "http://localhost:8010")
        with pytest.raises(Exception):
            TextAnalysisWorkerConfig()

    def test_warden_url_required(self, clean_env, monkeypatch):
        """Test that warden_url is required."""
        monkeypatch.setenv("ROOTS_TEXT_ANALYSIS_S3_BUCKET", "test-bucket")
        with pytest.raises(Exception):
            TextAnalysisWorkerConfig()

    def test_config_loads_all_fields(self, required_env, monkeypatch):
        """Test that config loads all fields correctly."""
        monkeypatch.setenv("ROOTS_TEXT_ANALYSIS_SERVER_NAME", "my-text-server")
        monkeypatch.setenv("ROOTS_TEXT_ANALYSIS_S3_PREFIX", "custom-prefix")
        monkeypatch.setenv("ROOTS_TEXT_ANALYSIS_AWS_REGION", "ap-southeast-1")
        config = TextAnalysisWorkerConfig()
        assert config.server_name == "my-text-server"
        assert config.s3_prefix == "custom-prefix"
        assert config.aws_region == "ap-southeast-1"

    def test_drain_ceilings_default_to_memory_sized_values(self, required_env):
        """The drain ceilings have defaults sized against the 512Mi pod limit."""
        config = TextAnalysisWorkerConfig()
        assert config.max_result_pages == 200
        assert config.max_result_blocks == 200_000

    def test_drain_ceilings_are_operator_overridable(self, required_env, monkeypatch):
        """An operator raising pod memory can raise the ceilings with it.

        This is the whole reason these are settings and not module constants —
        neither number is imposed by Textract, so hitting one should not
        require a code change and an image rebuild.
        """
        monkeypatch.setenv("ROOTS_TEXT_ANALYSIS_MAX_RESULT_PAGES", "500")
        monkeypatch.setenv("ROOTS_TEXT_ANALYSIS_MAX_RESULT_BLOCKS", "750000")
        config = TextAnalysisWorkerConfig()
        assert config.max_result_pages == 500
        assert config.max_result_blocks == 750_000

    def test_drain_ceilings_reject_non_positive_values(self, required_env, monkeypatch):
        """A zero ceiling would drain nothing; ge=1 rejects it at load."""
        monkeypatch.setenv("ROOTS_TEXT_ANALYSIS_MAX_RESULT_PAGES", "0")
        with pytest.raises(Exception):
            TextAnalysisWorkerConfig()

    def test_sync_document_and_chunk_defaults(self, required_env):
        """Textract's 10 MiB request cap is the default; the source cap is apart."""
        config = TextAnalysisWorkerConfig()
        assert config.max_sync_request_bytes == 10 * 1024 * 1024
        assert config.max_source_document_bytes == 25 * 1024 * 1024
        assert config.read_chunk_bytes == 1024 * 1024

    def test_byte_caps_are_overridable_independently(self, required_env, monkeypatch):
        """The source cap bounds pod memory; the request cap bounds a page."""
        monkeypatch.setenv("ROOTS_TEXT_ANALYSIS_MAX_SOURCE_DOCUMENT_BYTES", "4194304")
        monkeypatch.setenv("ROOTS_TEXT_ANALYSIS_MAX_SYNC_REQUEST_BYTES", "2097152")
        monkeypatch.setenv("ROOTS_TEXT_ANALYSIS_READ_CHUNK_BYTES", "262144")
        config = TextAnalysisWorkerConfig()
        assert config.max_source_document_bytes == 4 * 1024 * 1024
        assert config.max_sync_request_bytes == 2 * 1024 * 1024
        assert config.read_chunk_bytes == 256 * 1024

    def test_concurrency_and_retry_defaults(self, required_env):
        config = TextAnalysisWorkerConfig()
        assert config.analyze_concurrency == 4
        assert config.aws_max_retries == 4

    def test_concurrency_and_retries_are_overridable(self, required_env, monkeypatch):
        monkeypatch.setenv("ROOTS_TEXT_ANALYSIS_ANALYZE_CONCURRENCY", "8")
        monkeypatch.setenv("ROOTS_TEXT_ANALYSIS_AWS_MAX_RETRIES", "0")
        config = TextAnalysisWorkerConfig()
        assert config.analyze_concurrency == 8
        assert config.aws_max_retries == 0

    def test_zero_concurrency_is_rejected(self, required_env, monkeypatch):
        """No slots would deadlock every extraction; ge=1 rejects it at load."""
        monkeypatch.setenv("ROOTS_TEXT_ANALYSIS_ANALYZE_CONCURRENCY", "0")
        with pytest.raises(Exception):
            TextAnalysisWorkerConfig()

    def test_byte_settings_reject_non_positive_values(self, required_env, monkeypatch):
        """A zero chunk size would never advance the stream; ge=1 rejects it."""
        monkeypatch.setenv("ROOTS_TEXT_ANALYSIS_READ_CHUNK_BYTES", "0")
        with pytest.raises(Exception):
            TextAnalysisWorkerConfig()
