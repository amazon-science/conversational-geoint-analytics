"""Tests for KServe inference models."""

import json

from fangorn.roots.mlops.kserve.models.inference import (
    InferenceEndpoint,
    InferenceResult,
)


class TestInferenceEndpoint:
    def test_ready_with_url(self):
        ep = InferenceEndpoint(
            name="serve-flood",
            model_name="flood",
            url="http://serve-flood.ns.svc.cluster.local",
            status="READY",
        )
        assert ep.is_ready is True

    def test_ready_without_url(self):
        ep = InferenceEndpoint(
            name="serve-flood",
            model_name="flood",
            url=None,
            status="READY",
        )
        assert ep.is_ready is False

    def test_not_ready(self):
        ep = InferenceEndpoint(
            name="serve-flood",
            model_name="flood",
            url="http://serve-flood.ns.svc.cluster.local",
            status="PENDING",
        )
        assert ep.is_ready is False

    def test_defaults(self):
        ep = InferenceEndpoint(name="x", model_name="y")
        assert ep.status == "UNKNOWN"
        assert ep.framework == "sklearn"
        assert ep.workspace_id == ""
        assert ep.model_version == ""
        assert ep.url is None
        assert ep.created_at is None
        assert ep.model_metadata == {}
        assert ep.feature_columns is None
        assert ep.target_column is None
        assert ep.training_dataset_id is None

    def test_feature_columns_from_metadata(self):
        ep = InferenceEndpoint(
            name="x",
            model_name="y",
            model_metadata={
                "fangorn.feature_columns": json.dumps(["temp", "humidity"]),
                "fangorn.target_column": "flood_risk",
                "fangorn.training_dataset_id": "dataset-abc-123",
            },
        )
        assert ep.feature_columns == ["temp", "humidity"]
        assert ep.target_column == "flood_risk"
        assert ep.training_dataset_id == "dataset-abc-123"

    def test_feature_columns_invalid_json(self):
        ep = InferenceEndpoint(
            name="x",
            model_name="y",
            model_metadata={"fangorn.feature_columns": "not-json"},
        )
        assert ep.feature_columns is None

    def test_feature_columns_non_list_json(self):
        ep = InferenceEndpoint(
            name="x",
            model_name="y",
            model_metadata={"fangorn.feature_columns": '"a string"'},
        )
        assert ep.feature_columns is None

    def test_model_metadata_preserves_arbitrary_keys(self):
        ep = InferenceEndpoint(
            name="x",
            model_name="y",
            model_metadata={
                "fangorn.input_format": "image/png",
                "fangorn.input_shape": "[224, 224, 3]",
            },
        )
        assert ep.model_metadata["fangorn.input_format"] == "image/png"
        assert ep.feature_columns is None
        assert ep.target_column is None


class TestInferenceResult:
    def test_full_result(self):
        result = InferenceResult(
            total_rows=100,
            features_used=5,
            model_name="flood",
            model_version="3",
            endpoint_name="serve-flood",
            unique_predictions=3,
        )
        assert result.total_rows == 100
        assert result.unique_predictions == 3

    def test_minimal_result(self):
        result = InferenceResult(
            total_rows=50,
            features_used=2,
            model_name="flood",
            model_version="1",
            endpoint_name="ep",
        )
        assert result.unique_predictions is None
