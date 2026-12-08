"""Tests for MLOps configuration."""

import os

import pytest
from pydantic import ValidationError

from fangorn.roots.mlops.training.config import MLOpsConfig


class TestMLOpsConfig:
    def test_defaults(self, monkeypatch):
        monkeypatch.setenv("ROOTS_MLOPS_S3_BUCKET", "test-bucket")
        monkeypatch.setenv("ROOTS_MLOPS_WARDEN_URL", "http://warden:8010")
        monkeypatch.setenv("AWS_REGION", "us-east-1")

        config = MLOpsConfig()
        assert config.server_name == "roots-mlops-training"
        assert config.s3_bucket == "test-bucket"
        assert config.s3_prefix == "xylem"
        assert (
            config.mlflow_tracking_uri
            == "http://fangorn-mlflow.fangorn-mlops.svc.cluster.local:5000"
        )
        assert config.training_namespace == "fangorn-mlops"
        assert config.training_timeout_seconds == 3600
        assert config.training_aws_secret == ""
        assert config.kserve_namespace == "fangorn-mlops"

    def test_custom_values(self, monkeypatch):
        monkeypatch.setenv("ROOTS_MLOPS_S3_BUCKET", "custom-bucket")
        monkeypatch.setenv("ROOTS_MLOPS_WARDEN_URL", "http://warden:9999")
        monkeypatch.setenv("ROOTS_MLOPS_MLFLOW_TRACKING_URI", "http://mlflow:5555")
        monkeypatch.setenv("ROOTS_MLOPS_TRAINING_IMAGE", "my-image:v2")
        monkeypatch.setenv("AWS_REGION", "us-east-1")
        config = MLOpsConfig()
        assert config.s3_bucket == "custom-bucket"
        assert config.mlflow_tracking_uri == "http://mlflow:5555"
        assert config.training_image == "my-image:v2"

    def test_required_fields(self, monkeypatch):
        # Clear ROOTS_MLOPS_* but supply a region, so the raise isolates the
        # missing bucket/warden rather than the (separately tested) region.
        for key in list(os.environ.keys()):
            if key.startswith("ROOTS_MLOPS_"):
                monkeypatch.delenv(key, raising=False)
        monkeypatch.setenv("AWS_REGION", "us-east-1")

        with pytest.raises(Exception):
            MLOpsConfig()

    def test_aws_region_is_required(self, monkeypatch):
        # Region has no default and no None: with none provided anywhere,
        # constructing the config fails rather than guessing.
        monkeypatch.setenv("ROOTS_MLOPS_S3_BUCKET", "test-bucket")
        monkeypatch.setenv("ROOTS_MLOPS_WARDEN_URL", "http://warden:8010")
        for var in ("ROOTS_MLOPS_AWS_REGION", "AWS_REGION", "AWS_DEFAULT_REGION"):
            monkeypatch.delenv(var, raising=False)
        with pytest.raises(ValidationError, match="AWS_REGION"):
            MLOpsConfig()

    def test_aws_region_reads_ambient(self, monkeypatch):
        monkeypatch.setenv("ROOTS_MLOPS_S3_BUCKET", "test-bucket")
        monkeypatch.setenv("ROOTS_MLOPS_WARDEN_URL", "http://warden:8010")
        for var in ("ROOTS_MLOPS_AWS_REGION", "AWS_DEFAULT_REGION"):
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv("AWS_REGION", "eu-west-1")
        assert MLOpsConfig().aws_region == "eu-west-1"

    def test_prefixed_override_wins(self, monkeypatch):
        monkeypatch.setenv("ROOTS_MLOPS_S3_BUCKET", "test-bucket")
        monkeypatch.setenv("ROOTS_MLOPS_WARDEN_URL", "http://warden:8010")
        monkeypatch.setenv("AWS_REGION", "us-east-1")
        monkeypatch.setenv("ROOTS_MLOPS_AWS_REGION", "ap-southeast-2")
        assert MLOpsConfig().aws_region == "ap-southeast-2"

    def test_release_reads_the_platform_variable(self, monkeypatch):
        monkeypatch.setenv("ROOTS_MLOPS_S3_BUCKET", "test-bucket")
        monkeypatch.setenv("ROOTS_MLOPS_WARDEN_URL", "http://warden:8010")
        monkeypatch.setenv("AWS_REGION", "us-east-1")
        monkeypatch.delenv("FANGORN_RELEASE", raising=False)
        assert MLOpsConfig().release == ""
        monkeypatch.setenv("FANGORN_RELEASE", "4260aa8bd")
        assert MLOpsConfig().release == "4260aa8bd"
