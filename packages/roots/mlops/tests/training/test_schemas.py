"""Tests for ``fangorn.roots.mlops.training.schemas.signature_to_json_schemas``.

Exercised via the actual MLflow ``ModelSignature`` pathway to catch
serialization shifts in upstream MLflow without requiring a running
tracking server.
"""

import numpy as np
import pandas as pd
import pytest
from mlflow.models import ModelSignature, infer_signature
from mlflow.types.schema import ColSpec, Schema, TensorSpec

from fangorn.roots.mlops.training.schemas import signature_to_json_schemas


class TestTabularSignatures:
    """sklearn-style tabular signatures — the common case."""

    def test_multi_column_input_single_column_output(self):
        X = pd.DataFrame({
            "temperature": [22.1, 18.3, 30.5],
            "humidity": [45, 78, 30],
        })
        y = pd.Series([0, 1, 0], name="weather")
        sig = infer_signature(X, y)

        inp, out = signature_to_json_schemas(sig.to_dict())

        assert inp["type"] == "object"
        assert set(inp["properties"].keys()) == {"temperature", "humidity"}
        assert inp["properties"]["temperature"]["type"] == "number"
        # integer columns stay integer
        assert inp["properties"]["humidity"]["type"] in ("integer", "number")
        assert set(inp["required"]) == {"temperature", "humidity"}

        assert out["type"] == "object"
        assert "weather" in out["properties"]

    def test_string_column_projects_to_string_schema(self):
        X = pd.DataFrame({"city": ["SEA", "PDX", "SFO"]})
        y = pd.Series([0, 1, 0])
        sig = infer_signature(X, y)

        inp, _ = signature_to_json_schemas(sig.to_dict())
        assert inp["properties"]["city"]["type"] == "string"

    def test_boolean_column(self):
        X = pd.DataFrame({"is_weekend": [True, False, True]})
        y = pd.Series([0, 1, 0])
        sig = infer_signature(X, y)

        inp, _ = signature_to_json_schemas(sig.to_dict())
        assert inp["properties"]["is_weekend"]["type"] == "boolean"

    def test_manual_colspec_signature(self):
        sig = ModelSignature(
            inputs=Schema([
                ColSpec("double", "x"),
                ColSpec("double", "y"),
                ColSpec("string", "label"),
            ]),
            outputs=Schema([ColSpec("double", "score")]),
        )

        inp, out = signature_to_json_schemas(sig.to_dict())
        assert inp["properties"]["x"]["type"] == "number"
        assert inp["properties"]["label"]["type"] == "string"
        assert out["properties"]["score"]["type"] == "number"

    def test_optional_column_omitted_from_required(self):
        sig = ModelSignature(
            inputs=Schema([
                ColSpec("double", "x"),
                ColSpec("double", "y", required=False),
            ]),
        )
        inp, _ = signature_to_json_schemas(sig.to_dict())
        assert inp["required"] == ["x"]


class TestTensorSignatures:
    """PyTorch / image-style signatures — TensorSpec-based."""

    def test_2d_tensor_input_1d_tensor_output(self):
        X = np.array([[1.0, 2.0, 3.0]], dtype=np.float32)
        y = np.array([0.5], dtype=np.float32)
        sig = infer_signature(X, y)

        inp, out = signature_to_json_schemas(sig.to_dict())

        # 2-D input → nested arrays of numbers
        assert inp["type"] == "array"
        assert inp["items"]["type"] == "array"
        assert inp["items"]["items"]["type"] == "number"

        # 1-D output → single-level array
        assert out["type"] == "array"
        assert out["items"]["type"] == "number"

    def test_manual_tensorspec(self):
        sig = ModelSignature(
            inputs=Schema([TensorSpec(np.dtype("float64"), (-1, 10))]),
        )
        inp, _ = signature_to_json_schemas(sig.to_dict())
        # 2 dims → array of arrays of numbers
        assert inp["type"] == "array"
        assert inp["items"]["type"] == "array"


class TestMissingSignature:
    def test_empty_signature_returns_empty_schemas(self):
        inp, out = signature_to_json_schemas({})
        assert inp == {}
        assert out == {}

    def test_inputs_only(self):
        sig = ModelSignature(
            inputs=Schema([ColSpec("double", "x")]),
        )
        inp, out = signature_to_json_schemas(sig.to_dict())
        assert inp["properties"]["x"]["type"] == "number"
        assert out == {}

    def test_malformed_json_string_yields_empty(self):
        inp, out = signature_to_json_schemas({
            "inputs": "not-valid-json",
            "outputs": None,
        })
        assert inp == {}
        assert out == {}


@pytest.mark.parametrize(
    "mlflow_type,json_type",
    [
        ("boolean", "boolean"),
        ("integer", "integer"),
        ("long", "integer"),
        ("float", "number"),
        ("double", "number"),
        ("string", "string"),
    ],
)
def test_type_mappings(mlflow_type, json_type):
    sig = ModelSignature(
        inputs=Schema([ColSpec(mlflow_type, "v")]),
    )
    inp, _ = signature_to_json_schemas(sig.to_dict())
    assert inp["properties"]["v"]["type"] == json_type
