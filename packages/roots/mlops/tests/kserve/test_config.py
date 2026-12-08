"""Tests for KServe inference server configuration."""

import os
from unittest.mock import patch

import pytest

from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.roots.mlops.kserve.config import KServeConfig


class TestKServeConfig:
    def test_defaults(self):
        env = {
            "ROOTS_KSERVE_S3_BUCKET": "test-bucket",
            "ROOTS_KSERVE_WARDEN_URL": "http://warden:8010",
        }
        with patch.dict(os.environ, env, clear=False):
            config = KServeConfig()

        assert config.server_name == "roots-mlops-kserve"
        assert config.s3_bucket == "test-bucket"
        assert config.s3_prefix == "xylem"
        assert config.warden_url == "http://warden:8010"
        assert config.namespace == "fangorn-mlops"
        assert config.request_timeout == TIMEOUTS.llm_invocation
        assert config.duckdb_memory_limit_gb == 8
        assert config.duckdb_pool_size == 2
        assert config.port == 8000

    def test_env_override(self):
        env = {
            "ROOTS_KSERVE_S3_BUCKET": "my-bucket",
            "ROOTS_KSERVE_WARDEN_URL": "http://warden:9999",
            "ROOTS_KSERVE_NAMESPACE": "ml-serving",
            "ROOTS_KSERVE_REQUEST_TIMEOUT": "300",
            "ROOTS_KSERVE_SERVER_NAME": "custom-kserve",
            "ROOTS_KSERVE_PORT": "9000",
        }
        with patch.dict(os.environ, env, clear=False):
            config = KServeConfig()

        assert config.s3_bucket == "my-bucket"
        assert config.namespace == "ml-serving"
        assert config.request_timeout == 300.0
        assert config.server_name == "custom-kserve"
        assert config.port == 9000

    def test_s3_bucket_required(self):
        env = {"ROOTS_KSERVE_WARDEN_URL": "http://warden:8010"}
        with patch.dict(os.environ, env, clear=False):
            with pytest.raises(Exception):
                KServeConfig()

    def test_warden_url_required(self):
        env = {"ROOTS_KSERVE_S3_BUCKET": "test-bucket"}
        with patch.dict(os.environ, env, clear=False):
            with pytest.raises(Exception):
                KServeConfig()

    def test_request_timeout_minimum(self):
        env = {
            "ROOTS_KSERVE_S3_BUCKET": "test-bucket",
            "ROOTS_KSERVE_WARDEN_URL": "http://warden:8010",
            "ROOTS_KSERVE_REQUEST_TIMEOUT": "1",
        }
        with patch.dict(os.environ, env, clear=False):
            with pytest.raises(Exception):
                KServeConfig()
