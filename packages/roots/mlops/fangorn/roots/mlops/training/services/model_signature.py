"""Read an MLflow model signature and convert it to JSON Schemas.

Pulled out of ``train + deploy`` so unit tests can exercise the
signature-to-JSON-Schema path without standing up a K8s Job + KServe.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fangorn.heartwood.logging import logger
from fangorn.roots.mlops.training.schemas import (
    read_mlmodel_signature,
    signature_to_json_schemas,
)


async def schemas_for_model(
    model_uri: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read the MLflow signature from ``<model_uri>/MLmodel`` and convert
    to ``(input_schema, output_schema)`` JSON Schemas.

    We read ``MLmodel`` yaml straight from S3 instead of going through
    ``mlflow.models.get_model_info``. That helper resolves the URI via
    MLflow's registry client, which on recent MLflow versions fails
    with ``Logged model with ID 'm-xxx' not found`` for artifacts under
    ``s3://.../{experiment_id}/models/m-xxx/artifacts`` — the shape
    the training K8s Job produces. Reading the yaml directly is more
    reliable and has no registry dependency.

    Returns ``({}, {})`` on any failure — capabilities can still
    register without schemas (the agent can populate them afterwards
    via ``ml.register_endpoint``) and we prefer that to failing the
    build.
    """
    try:
        signature_dict = await asyncio.to_thread(read_mlmodel_signature, model_uri)
    except Exception as e:
        logger.warning(f"Could not read model signature from {model_uri}: {e}")
        return {}, {}

    return signature_to_json_schemas(signature_dict)
