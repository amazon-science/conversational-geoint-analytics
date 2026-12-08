"""Verify that a resolved ``storageUri`` actually holds a model.

KServe's storage-initializer downloads ``storageUri`` and then looks for
a model to load. If the prefix is *empty* it fails with

    RuntimeError: Failed to fetch model. No model found in <uri>

and the predictor pod sits in ``Init:CrashLoopBackOff`` forever —
Ready=False, restart count climbing, no signal back to the agent that
submitted the deploy. The ISVC looks created; it is simply never
servable.

That is reachable because MLflow has *two* artifact path shapes and only
one of them holds the model in our setup:

  * MLflow 2 run-artifact path — ``.../mlflow/<exp>/<run-id>/artifacts/model``
  * MLflow 3 logged-model path — ``.../mlflow/<exp>/models/m-<id>/artifacts``

``mlflow==3.13`` writes the logged-model path, but the registry's
``get-download-uri`` endpoint can still hand back the legacy run path,
which under MLflow 3 has nothing under it. Both are well-formed
``s3://`` URIs, so a scheme check cannot tell them apart.

Hence this module: an ``MLmodel`` object is present at the root of every
MLflow model artifact directory, so a single HEAD for it distinguishes
"real model artifact" from "empty prefix" without downloading anything.
:func:`probe_model_artifact` never raises — it reports — because the
resolver probes several candidate prefixes and needs to keep going after
a miss. The resolver owns turning a total miss into a tool error.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from fangorn.roots.mlops.training.services.s3_uri import split_s3_uri

# Every MLflow model artifact root contains this file — it is the
# manifest MLflow itself reads to load the model (flavors, signature).
# Its presence is the cheapest available proof the prefix is a model
# directory and not an empty one.
_MLMODEL_FILENAME = "MLmodel"

# S3 error codes meaning "definitively absent" rather than "could not
# check". head_object surfaces 404 as ``404``/``NotFound``; ``NoSuchKey``
# comes from get_object-style paths. Anything else (403, throttling,
# connection failure) is an inconclusive probe, which we report
# separately so the caller can say so instead of blaming the model.
_NOT_FOUND_CODES = frozenset({"404", "NotFound", "NoSuchKey"})


class ArtifactProbe(BaseModel):
    """Outcome of checking one candidate prefix for an ``MLmodel``."""

    uri: str = Field(description="The candidate S3 prefix that was probed.")
    found: bool = Field(
        description="True only if an MLmodel object exists at the prefix root."
    )
    conclusive: bool = Field(
        description=(
            "True when the probe definitively determined presence or absence. "
            "False when S3 could not be reached or denied the check — in that "
            "case ``found`` is False but the artifact may well exist."
        )
    )
    detail: str = Field(
        default="",
        description="Why the probe failed; empty when the artifact was found.",
    )


def _s3_error_code(exc: Exception) -> str:
    """Extract botocore's ``Error.Code``, or "" for non-botocore errors.

    Duck-typed on the ``response`` attribute so this module needs no
    botocore import and stays unit-testable with a plain mock.
    """
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return ""
    error = response.get("Error")
    if not isinstance(error, dict):
        return ""
    return str(error.get("Code", ""))


async def probe_model_artifact(
    s3_session: Any,
    s3_uri: str,
    *,
    region: str | None = None,
) -> ArtifactProbe:
    """Check whether ``s3_uri`` is the root of an MLflow model artifact.

    Issues a single ``head_object`` for ``<s3_uri>/MLmodel``. Cheap
    enough to run on every deploy: one metadata request, no download.

    Never raises. A missing object, an unreachable bucket, and a
    malformed URI all come back as an :class:`ArtifactProbe` with
    ``found=False``; ``conclusive`` distinguishes "the model is not
    there" from "we could not tell".

    Args:
        s3_session: An aiobotocore ``AioSession``.
        s3_uri: Candidate ``s3://`` prefix to check.
        region: Optional region override for the S3 client.

    Returns:
        An :class:`ArtifactProbe` describing what was found.
    """
    if not s3_uri.startswith("s3://"):
        return ArtifactProbe(
            uri=s3_uri,
            found=False,
            conclusive=True,
            detail=f"not an s3:// URI: {s3_uri!r}",
        )

    bucket, prefix = split_s3_uri(s3_uri)
    if not bucket:
        return ArtifactProbe(
            uri=s3_uri,
            found=False,
            conclusive=True,
            detail=f"s3 URI has no bucket: {s3_uri!r}",
        )
    key = f"{prefix}/{_MLMODEL_FILENAME}" if prefix else _MLMODEL_FILENAME

    client_kwargs = {"region_name": region} if region else {}
    try:
        async with s3_session.create_client("s3", **client_kwargs) as s3:
            await s3.head_object(Bucket=bucket, Key=key)
    except Exception as e:  # noqa: BLE001 — every failure is reported, not raised
        if _s3_error_code(e) in _NOT_FOUND_CODES:
            return ArtifactProbe(
                uri=s3_uri,
                found=False,
                conclusive=True,
                detail=f"no {_MLMODEL_FILENAME} object at s3://{bucket}/{key}",
            )
        return ArtifactProbe(
            uri=s3_uri,
            found=False,
            conclusive=False,
            detail=(f"could not verify s3://{bucket}/{key}: {type(e).__name__}: {e}"),
        )

    return ArtifactProbe(uri=s3_uri, found=True, conclusive=True)
