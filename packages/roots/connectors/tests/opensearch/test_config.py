"""Tests for OpenSearch connector configuration — the required KMS region.

``OpenSearchConfig`` builds at module scope in ``server.py``, so an unresolved
region fails the pod at import rather than mid-tool-call. These pin that the
region is required and resolves from the ambient AWS region, with the prefixed
override taking precedence.
"""

import pytest
from pydantic import ValidationError

from fangorn.roots.connectors.opensearch.config import OpenSearchConfig

_REQUIRED = {
    "s3_bucket": "test-bucket",
    "warden_url": "http://localhost:8010",
    "endpoint_url": "http://opensearch:9200",
}


class TestOpenSearchConfigRegion:
    def test_kms_region_is_required(self, monkeypatch):
        for var in ("ROOTS_OPENSEARCH_KMS_REGION", "AWS_REGION", "AWS_DEFAULT_REGION"):
            monkeypatch.delenv(var, raising=False)
        with pytest.raises(ValidationError):
            OpenSearchConfig(**_REQUIRED)

    def test_kms_region_reads_ambient(self, monkeypatch):
        monkeypatch.delenv("ROOTS_OPENSEARCH_KMS_REGION", raising=False)
        monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
        monkeypatch.setenv("AWS_REGION", "eu-west-1")
        assert OpenSearchConfig(**_REQUIRED).kms_region == "eu-west-1"

    def test_prefixed_override_wins(self, monkeypatch):
        monkeypatch.setenv("AWS_REGION", "us-east-1")
        monkeypatch.setenv("ROOTS_OPENSEARCH_KMS_REGION", "ap-southeast-2")
        assert OpenSearchConfig(**_REQUIRED).kms_region == "ap-southeast-2"


class TestTheRowCeilingIsOne:
    """The tool schema advertises `max_results` and the truncation notice checks
    it, so a configured ceiling the backend will not honour would offer rows
    that never arrive and hedge the wrong results."""

    def test_a_get_params_backend_refuses_a_ceiling_it_cannot_honour(self, monkeypatch):
        monkeypatch.setenv("AWS_REGION", "us-east-1")

        with pytest.raises(ValidationError) as raised:
            OpenSearchConfig(
                **_REQUIRED, response_format="get_params", max_results=5000
            )

        assert "2000" in str(raised.value)

    def test_the_limit_is_the_boundary_not_an_exclusion(self, monkeypatch):
        monkeypatch.setenv("AWS_REGION", "us-east-1")

        config = OpenSearchConfig(
            **_REQUIRED, response_format="get_params", max_results=2000
        )

        assert config.max_results == 2000

    def test_a_standard_backend_is_unbounded_by_that_limit(self, monkeypatch):
        """Only the get_params API has the 2000-row cap."""
        monkeypatch.setenv("AWS_REGION", "us-east-1")

        config = OpenSearchConfig(**_REQUIRED, max_results=5000)

        assert config.max_results == 5000
