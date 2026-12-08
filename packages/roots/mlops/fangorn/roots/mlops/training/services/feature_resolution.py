"""Resolving which dataset columns to feed a model at batch-scoring time.

``ScoreDataset`` used to require the caller's ``input_schema`` to name the
model's feature columns. That holds only for a model whose features are the
raw measured columns. A capability that engineers its own features advertises
a *dataset reference* instead — it names no columns at all — so the schema
stops being a usable source and the model artifact becomes the authority.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fangorn.heartwood.logging import logger
from fangorn.roots.mlops.common.capability_transport import (
    _feature_order,
    is_dataset_ref_schema,
)
from fangorn.roots.mlops.training.services.mlflow_signature import schemas_for_model_uri

__all__ = ["is_dataset_ref_schema", "resolve_feature_order"]


async def resolve_feature_order(
    input_schema: dict[str, Any],
    model: Any,
    model_uri: str,
) -> tuple[list[str], dict[str, Any]]:
    """Resolve the columns to feed the model, and the schema describing them.

    Three sources, tried in order, stopping at the first that names columns:

    1. ``input_schema`` itself — unless it describes a dataset handle, which
       names no columns (see :func:`is_dataset_ref_schema`).
    2. The MLflow signature on the artifact. For a pipeline that engineers its
       own features this is the list of RAW source columns, which is exactly
       what should be selected out of the dataset.
    3. ``feature_names_in_`` on the fitted model, for an artifact logged
       without a signature.

    Returns ``([], {})`` when none of them answer. The caller turns that into
    an error rather than guessing at column order, because a wrong order
    scores silently and plausibly.

    Args:
        input_schema: The caller-supplied JSON Schema (may name no columns).
        model: The loaded, fitted model.
        model_uri: S3 URI of the MLflow artifact, read for its signature.

    Returns:
        ``(feature_order, schema_describing_those_columns)``. The second
        element feeds ``build_arrow_udf``'s type mapping and may be ``{}``
        when only names are known.
    """
    if not is_dataset_ref_schema(input_schema):
        declared = _feature_order(input_schema)
        if declared:
            return declared, input_schema

    signature_schema, _ = await asyncio.to_thread(schemas_for_model_uri, model_uri)
    from_signature = _feature_order(signature_schema)
    if from_signature:
        logger.info(
            "ScoreDataset: input_schema named no feature columns; using the "
            f"model's MLflow signature ({len(from_signature)} columns)"
        )
        return from_signature, signature_schema

    fitted = getattr(model, "feature_names_in_", None)
    if fitted is not None and len(fitted) > 0:
        names = [str(name) for name in fitted]
        logger.info(
            "ScoreDataset: no signature on the artifact; using the model's "
            f"fitted feature names ({len(names)} columns)"
        )
        # No types to go with the names — build_arrow_udf defaults every
        # unknown column to DOUBLE, which is right for a fitted matrix.
        return names, {}

    return [], {}
