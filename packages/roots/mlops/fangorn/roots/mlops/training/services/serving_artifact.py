"""Prepare an MLflow model artifact dir for a KServe built-in model server.

KServe's built-in model servers (xgbserver, sklearnserver) locate the model by
*globbing the storageUri dir for files matching the framework's model
extensions* and fail hard when more than one matches. MLflow, when a model is
logged with ``input_example=``, writes ``input_example.json`` **and**
``serving_input_example.json`` into the *same flat dir* as the model file
(``model.ubj`` / ``model.joblib``). xgbserver counts ``.json`` as a model
format, so a normally-logged XGBoost model presents three candidates
(``model.ubj`` + the two example JSONs) and the predictor crash-loops:

    RuntimeError: More than one model file is detected, Only one is allowed
    within model_dir: ['input_example.json', 'model.ubj', 'serving_input_example.json']

The example JSONs are dead weight for our serving path: the input/output schema
is read from the ``MLmodel`` *signature* (see ``model_signature.py``), never
from the example files. So we copy the other files to a clean ``serving/kserve/``
prefix inside the artifact dir and point ``storageUri`` there. The original
files are left untouched (MLflow owns them; schema inference still reads its
``MLmodel``). MLflow never rewrites a logged model's folder, so the copy is
written once: a redeploy of the same version writes nothing.

This is deploy-side and framework-general: any file whose name matches an
example-artifact pattern is dropped; the model file, ``MLmodel``, and env files
are copied verbatim. If nothing needs dropping the original URI is served
unchanged (no copy), so the common already-clean case pays only a listing.
"""

from __future__ import annotations

import re
from typing import Any

from fangorn.heartwood.logging import logger
from fangorn.roots.mlops.training.services.artifact_digest import (
    list_artifact,
    write_once,
)
from fangorn.roots.mlops.training.services.s3_uri import split_s3_uri

# Files MLflow writes for documentation/serving-example purposes that KServe's
# extension glob mistakes for model files. Matched by basename; conservative —
# only the well-known MLflow example artifacts, never the model or MLmodel.
_EXAMPLE_ARTIFACT = re.compile(r"(^|.*/)(serving_)?input_example\.json$")

# Where the clean copy goes inside the artifact dir: everything under serving/
# is ours. One level below it, because KServe's storage initializer matches
# storageUri as a plain key prefix: <artifact>/serving would also pull in
# serving_input_example.json, the file this copy exists to leave out.
_SERVING_DIR = "serving"
_SERVING_PREFIX = f"{_SERVING_DIR}/kserve"


async def prepare_serving_uri(
    s3_session: Any,
    model_uri: str,
    *,
    region: str | None = None,
) -> str:
    """Return a storageUri KServe's built-in server can load without collision.

    Lists ``model_uri`` (leaving out our own ``serving/`` copies) and, if it
    contains MLflow example-artifact JSONs that would collide with the
    framework's model-file glob, copies every *other* object to
    ``<model_uri>/serving/kserve/`` and returns that. When the dir is already
    clean, returns ``model_uri`` unchanged (no copy).

    Failure is fatal: the fallback, serving the original URI, crash-loops the
    predictor on exactly the files this copy leaves out.

    Args:
        s3_session: aiobotocore session.
        model_uri: ``s3://`` artifact root, already resolved and verified.
        region: Optional region override for the S3 client.

    Returns:
        The ``s3://`` URI to serve.

    Raises:
        ValueError: If ``model_uri`` is not an ``s3://`` URI or holds no model
            files.
    """
    if not model_uri.startswith("s3://"):
        raise ValueError(f"model_uri must be an s3:// URI, got: {model_uri}")
    bucket, prefix = split_s3_uri(model_uri)
    client_kwargs = {"region_name": region} if region else {}
    async with s3_session.create_client("s3", **client_kwargs) as s3:
        objects = {
            rel: obj
            for rel, obj in (await list_artifact(s3, bucket, prefix)).items()
            if not rel.startswith(f"{_SERVING_DIR}/")
        }
        kept = {
            rel: obj for rel, obj in objects.items() if not _EXAMPLE_ARTIFACT.match(rel)
        }
        if not kept:
            raise ValueError(f"No model files found under {model_uri}")
        if len(kept) == len(objects):
            return model_uri
        serving_prefix = f"{prefix}/{_SERVING_PREFIX}"
        for rel, obj in kept.items():
            # Preserve the sub-path under the artifact root so MLmodel and
            # the model file keep their relative names.
            await write_once(
                s3.copy_object,
                Bucket=bucket,
                CopySource={"Bucket": bucket, "Key": obj["Key"]},
                Key=f"{serving_prefix}/{rel}",
            )
    logger.info(
        "Prepared clean serving artifact for KServe: dropped "
        f"{len(objects) - len(kept)} MLflow example file(s), copied {len(kept)} "
        f"to s3://{bucket}/{serving_prefix} (schema still read from the "
        "original MLmodel)."
    )
    return f"s3://{bucket}/{serving_prefix}"
