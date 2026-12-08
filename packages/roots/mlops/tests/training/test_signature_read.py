"""Tests for ``read_mlmodel_signature`` — the S3-direct replacement for
``mlflow.models.get_model_info``.

The old path resolved ``model_uri`` via MLflow's registry client, which
on recent MLflow versions raises ``Logged model with ID 'm-xxx' not
found`` for artifacts under ``s3://.../{experiment_id}/models/m-xxx/artifacts``.
Reading ``MLmodel`` yaml directly from S3 avoids the registry
dependency and keeps the signature read deterministic.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from fangorn.roots.mlops.training.schemas import read_mlmodel_signature


def _mock_s3_client_with_body(body_bytes: bytes) -> MagicMock:
    """Return a mock boto3 S3 client whose ``get_object`` yields ``body_bytes``."""
    body = MagicMock()
    body.read.return_value = body_bytes
    client = MagicMock()
    client.get_object.return_value = {"Body": body}
    return client


class TestReadMLmodelSignature:
    def test_parses_signature_from_mlmodel_yaml(self):
        mlmodel_yaml = b"""
flavors:
  sklearn:
    pickled_model: model.pkl
signature:
  inputs: '[{"name": "temperature", "type": "double"}]'
  outputs: '[{"name": "label", "type": "string"}]'
"""
        client = _mock_s3_client_with_body(mlmodel_yaml)
        with patch("boto3.client", return_value=client):
            sig = read_mlmodel_signature(
                "s3://fangorn-dev-local-alice/mlflow/193/models/m-abc/artifacts"
            )

        assert sig.get("inputs") is not None
        assert sig.get("outputs") is not None
        client.get_object.assert_called_once_with(
            Bucket="fangorn-dev-local-alice",
            Key="mlflow/193/models/m-abc/artifacts/MLmodel",
        )

    def test_empty_yaml_returns_empty_dict(self):
        client = _mock_s3_client_with_body(b"")
        with patch("boto3.client", return_value=client):
            sig = read_mlmodel_signature("s3://b/prefix")
        assert sig == {}

    def test_missing_signature_section_returns_empty_dict(self):
        mlmodel_yaml = b"""
flavors:
  sklearn: {}
"""
        client = _mock_s3_client_with_body(mlmodel_yaml)
        with patch("boto3.client", return_value=client):
            sig = read_mlmodel_signature("s3://b/prefix")
        assert sig == {}

    def test_non_s3_uri_raises(self):
        """Defensive: anything other than s3:// isn't something we know how
        to fetch. The caller silently swallows the exception — but we want
        an explicit failure so it shows up in the warning log rather than
        silently returning an empty schema."""
        with pytest.raises(ValueError, match="Unsupported model_uri scheme"):
            read_mlmodel_signature("file:///tmp/model")

    def test_trailing_slash_on_uri_handled(self):
        mlmodel_yaml = b"signature:\n  inputs: '[]'\n"
        client = _mock_s3_client_with_body(mlmodel_yaml)
        with patch("boto3.client", return_value=client):
            sig = read_mlmodel_signature("s3://bucket/prefix/")
        assert sig == {"inputs": "[]"}
        client.get_object.assert_called_once_with(
            Bucket="bucket",
            Key="prefix/MLmodel",
        )

    def test_result_is_shaped_for_signature_to_json_schemas(self):
        """End-to-end round trip: MLmodel yaml → signature dict →
        ``signature_to_json_schemas`` → JSON Schema."""
        from fangorn.roots.mlops.training.schemas import signature_to_json_schemas

        mlmodel_yaml = b"""
signature:
  inputs: '[{"name": "temperature", "type": "double"}, {"name": "humidity", "type": "long"}]'
  outputs: '[{"name": "label", "type": "string"}]'
"""
        client = _mock_s3_client_with_body(mlmodel_yaml)
        with patch("boto3.client", return_value=client):
            sig = read_mlmodel_signature("s3://b/prefix")

        input_schema, output_schema = signature_to_json_schemas(sig)

        assert input_schema.get("type") == "object"
        props = input_schema.get("properties", {})
        assert set(props.keys()) == {"temperature", "humidity"}
        assert output_schema.get("type") == "object"
