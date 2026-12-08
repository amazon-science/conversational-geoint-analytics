"""Shared MLflow ``ModelSignature`` access and JSON-Schema conversion.

There are two consumers of the MLflow signature:

* ``roots-mlops-training`` reads the signature right after training so the
  ``train + deploy`` response can advertise the endpoint's input and
  output shape back to the agent.
* ``roots-mlops-capabilities`` reads it again at ``RegisterCapability`` time
  so the register-time smoke test is driven by the authoritative shape
  (not a caller-supplied copy that may have round-tripped through
  Pydantic and lost its ``required`` flags or type annotations).

Both paths need the same yaml read and the same ColSpec/TensorSpec →
JSON Schema translation, so the logic lives here rather than in either
service. This keeps the smoke test and the agent-facing response in
lockstep: if one changes the interpretation of an MLflow type, the
other changes with it.

The conversion is a pure function over ``ModelSignature.to_dict()``,
which makes it trivially testable without an MLflow tracking server.
"""

from __future__ import annotations

import json
import urllib.parse
from typing import Any

# MLflow DataType name → JSON Schema primitive type.
# See https://mlflow.org/docs/latest/python_api/mlflow.types.html
_MLFLOW_TO_JSONSCHEMA: dict[str, str] = {
    "boolean": "boolean",
    "integer": "integer",
    "long": "integer",
    "float": "number",
    "double": "number",
    "string": "string",
    "binary": "string",  # base64-encoded
    "datetime": "string",  # ISO-8601
}


def _col_to_property(col: dict[str, Any]) -> dict[str, Any]:
    """Convert one MLflow ``ColSpec`` dict to a JSON Schema property."""
    raw_type = col.get("type", "string")
    prop: dict[str, Any] = {
        "type": _MLFLOW_TO_JSONSCHEMA.get(raw_type, "string"),
    }
    if raw_type == "datetime":
        prop["format"] = "date-time"
    elif raw_type == "binary":
        prop["contentEncoding"] = "base64"
    return prop


def _cols_to_object_schema(cols: list[dict[str, Any]]) -> dict[str, Any]:
    """Convert a list of ``ColSpec`` dicts to an ``object`` JSON Schema."""
    properties: dict[str, Any] = {}
    required: list[str] = []
    for idx, col in enumerate(cols):
        name = col.get("name") or f"col_{idx}"
        properties[name] = _col_to_property(col)
        if col.get("required", True):
            required.append(name)
    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


def _tensor_to_schema(tensor: dict[str, Any]) -> dict[str, Any]:
    """Convert an MLflow ``TensorSpec`` dict to a JSON Schema array.

    MLflow ``TensorSpec`` carries ``dtype`` and ``shape`` (``-1`` marks
    the variable batch dimension). We project an array of the inner
    dtype; each non-batch dimension becomes a nested ``array`` wrapper.
    """
    dtype = (
        tensor.get("tensor-spec", {}).get("dtype") or tensor.get("dtype") or "double"
    )
    shape = tensor.get("tensor-spec", {}).get("shape") or tensor.get("shape") or []
    inner_type = _MLFLOW_TO_JSONSCHEMA.get(str(dtype), "number")
    schema: dict[str, Any] = {"type": inner_type}
    for _ in range(len(shape) if shape else 1):
        schema = {"type": "array", "items": schema}
    return schema


def _convert_one(
    serialized: list[dict[str, Any]] | dict[str, Any] | None,
) -> dict[str, Any]:
    """Convert one side of a serialized signature to JSON Schema.

    MLflow serializes a ``Schema`` as a JSON list where each element is
    either a ColSpec (``{"type": "<primitive>", "name": ...}``) or a
    TensorSpec (``{"type": "tensor", "tensor-spec": {...}}``). Mixed
    tabular + tensor signatures aren't a thing MLflow emits today, so
    we pick the axis from the first element.
    """
    if not serialized:
        return {}
    if isinstance(serialized, dict):
        if serialized.get("type") == "tensor" or "tensor-spec" in serialized:
            return _tensor_to_schema(serialized)
        if "dtype" in serialized:
            return _tensor_to_schema(serialized)
        return _cols_to_object_schema([serialized])
    if serialized and serialized[0].get("type") == "tensor":
        # Tensor signatures carry a single spec; convert just the first.
        return _tensor_to_schema(serialized[0])
    return _cols_to_object_schema(serialized)


def signature_to_json_schemas(
    signature_dict: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Convert an MLflow ``ModelSignature.to_dict()`` output to JSON Schemas.

    Args:
        signature_dict: The result of
            ``mlflow.models.ModelSignature.to_dict()``. Its ``inputs`` and
            ``outputs`` keys hold JSON strings (MLflow's serialization
            format) or pre-parsed lists of column specs / tensor specs.

    Returns:
        ``(input_schema, output_schema)`` as JSON Schema dicts. Either
        may be an empty dict when the corresponding side of the signature
        is missing.
    """

    def _parse(side: str) -> list[dict] | dict[str, Any] | None:
        raw = signature_dict.get(side)
        if raw is None:
            return None
        if isinstance(raw, str):
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                return None
        return raw

    return _convert_one(_parse("inputs")), _convert_one(_parse("outputs"))


def read_mlmodel_signature(model_uri: str) -> dict[str, Any]:
    """Fetch ``<model_uri>/MLmodel`` from S3 and return its ``signature`` dict.

    We go direct to S3 instead of calling ``mlflow.models.get_model_info``
    because the latter resolves the URI through MLflow's registry client,
    which on recent MLflow versions raises ``Logged model with ID
    'm-xxx' not found`` for artifacts under
    ``s3://.../{experiment_id}/models/m-xxx/artifacts`` — the path shape
    ``train + deploy`` produces. Reading the yaml directly has no
    registry dependency and keeps the signature read deterministic.

    The ``signature`` key is serialized in the same shape
    ``ModelSignature.to_dict()`` emits, so callers can hand the result
    straight to :func:`signature_to_json_schemas`.

    Raises:
        ValueError: If ``model_uri`` isn't an ``s3://`` URI (caller can
            decide to swallow or surface).
    """
    import boto3  # noqa: PLC0415
    import yaml  # noqa: PLC0415

    parsed = urllib.parse.urlparse(model_uri)
    if parsed.scheme != "s3" or not parsed.netloc:
        raise ValueError(f"Unsupported model_uri scheme: {model_uri}")
    bucket = parsed.netloc
    key_prefix = parsed.path.lstrip("/").rstrip("/")
    mlmodel_key = f"{key_prefix}/MLmodel" if key_prefix else "MLmodel"

    s3 = boto3.client("s3")
    body = s3.get_object(Bucket=bucket, Key=mlmodel_key)["Body"].read()
    doc = yaml.safe_load(body) or {}
    sig = doc.get("signature") or {}
    if not isinstance(sig, dict):
        return {}
    return sig


def schemas_for_model_uri(
    model_uri: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read the MLflow signature from ``model_uri`` and return JSON Schemas.

    Convenience wrapper over :func:`read_mlmodel_signature` +
    :func:`signature_to_json_schemas`. Returns ``({}, {})`` on any
    failure so callers can treat "no signature" and "failed to read"
    uniformly — the smoke test path can fall back to the caller-supplied
    schema without distinguishing.
    """
    try:
        signature_dict = read_mlmodel_signature(model_uri)
    except Exception:
        return {}, {}
    return signature_to_json_schemas(signature_dict)
