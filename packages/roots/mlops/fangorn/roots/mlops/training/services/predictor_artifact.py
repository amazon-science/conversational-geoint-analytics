"""Stage a model artifact where a scoped predictor pod is allowed to read it.

A model-backed compute deployment runs user-supplied capability code, so its
pod uses the deliberately-narrow ``fangorn-predictor`` Pod Identity role, whose
``s3:GetObject`` covers only the predictor-source prefix. MLflow artifacts live
under a different prefix entirely, so the harness's in-process download of
``FANGORN_MODEL_URI`` was denied — and denied in the least legible way possible:
the role's ``s3:ListBucket`` is bucket-wide, so listing the artifact succeeded
and only the per-object ``HeadObject`` returned ``403 Forbidden``, leaving the
predictor crash-looping on a model it could see but not read.

Copying the artifact into the prefix the predictor can already read fixes that
without widening the role. The alternative — adding the MLflow prefix to the
role — would let capability code in one workspace read every other workspace's
models, since MLflow artifact paths are experiment/run-keyed and cannot be
workspace-scoped in IAM.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from fangorn.heartwood.logging import logger
from fangorn.roots.mlops.training.models import ServedArtifact
from fangorn.roots.mlops.training.services.artifact_digest import (
    list_artifact,
    manifest_digest,
    write_once,
)
from fangorn.roots.mlops.training.services.s3_uri import split_s3_uri

# Objects are copied server-side. ``copy_object`` tops out at 5 GiB per object;
# a larger single file would need multipart and is not supported here. Sklearn
# and XGBoost artifacts are orders of magnitude below it, and the failure is a
# clear S3 error at deploy time rather than a silent truncation.
MAX_COPY_BYTES = 5 * 1024**3

# The predictor harness loads its source from this file in STORAGE_URI.
_CODE_FILE = "predictor.py"

# Deploy accepts at most this much predictor source, so stored code that is
# larger was not written by it.
MAX_CODE_BYTES = 100_000

_DIGEST = re.compile(r"[0-9a-f]{64}")


class PredictorCodeRefusedError(ValueError):
    """Stored predictor code that a deploy must not serve."""


def predictor_model_prefix(
    predictor_s3_prefix: str, workspace_id: str, capability_name: str
) -> str:
    """Key prefix for one capability's staged model artifact.

    A *sibling* of the capability's source prefix, not a child, for two
    reasons. KServe's storage initializer downloads everything under
    ``STORAGE_URI`` — which is the source prefix — with a plain prefix match and
    no trailing slash, so a child would be fetched into the pod a second time
    on every start, and a sibling named ``<capability>-model`` would be swept in
    by the prefix match too. Sitting under ``<prefix>/_models/`` avoids both:
    it cannot be a prefix-extension of any capability's source path, because
    the segment it occupies otherwise holds a workspace UUID.

    The capability's copies go under it, one per model (see
    ``staged_model_prefix``).
    """
    return f"{predictor_s3_prefix}/_models/{workspace_id}/{capability_name}"


def staged_model_prefix(
    predictor_s3_prefix: str, workspace_id: str, capability_name: str, source_uri: str
) -> str:
    """Key prefix for one model's staged copy, named by where MLflow wrote it.

    MLflow writes each logged model to a folder of its own and never rewrites
    it, so the same model always stages to the same prefix (a redeploy writes
    nothing) and a retrained model to a new one (a running endpoint's copy is
    never replaced). A registry version number alone could repeat: versions
    restart at 1 when a registered model is deleted and created again.

    Args:
        predictor_s3_prefix: The predictor key prefix.
        workspace_id: The owning workspace.
        capability_name: The capability.
        source_uri: The ``s3://`` folder MLflow wrote the model to.

    Returns:
        The key prefix.
    """
    source = hashlib.sha256(source_uri.rstrip("/").encode()).hexdigest()[:16]
    model_prefix = predictor_model_prefix(
        predictor_s3_prefix, workspace_id, capability_name
    )
    return f"{model_prefix}/{source}"


def predictor_code_prefix(
    predictor_s3_prefix: str, workspace_id: str, capability_name: str, digest: str
) -> str:
    """Key prefix for one version of a capability's predictor source.

    The predictor's ``STORAGE_URI``. KServe downloads every key it prefixes,
    and a fixed-length digest as the last segment prefixes no other version's.
    """
    return f"{predictor_s3_prefix}/{workspace_id}/{capability_name}/{digest}"


async def upload_predictor_code(
    s3_session: Any,
    code: str,
    *,
    bucket: str,
    predictor_s3_prefix: str,
    workspace_id: str,
    capability_name: str,
) -> ServedArtifact:
    """Write the predictor source once, under a prefix named by its digest.

    Args:
        s3_session: aiobotocore session.
        code: The predictor source.
        bucket: The predictor-readable bucket.
        predictor_s3_prefix: The predictor key prefix.
        workspace_id: The owning workspace.
        capability_name: The capability.

    Returns:
        The source's prefix, the predictor's ``STORAGE_URI``, and its digest.
    """
    body = code.encode("utf-8")
    digest = manifest_digest({_CODE_FILE: hashlib.sha256(body).hexdigest()})
    prefix = predictor_code_prefix(
        predictor_s3_prefix, workspace_id, capability_name, digest
    )
    async with s3_session.create_client("s3") as s3:
        await write_once(
            s3.put_object,
            Bucket=bucket,
            Key=f"{prefix}/{_CODE_FILE}",
            Body=body,
            ContentType="text/x-python",
        )
    return ServedArtifact(uri=f"s3://{bucket}/{prefix}", sha256=digest)


async def verify_predictor_code(
    s3_session: Any,
    code_uri: str,
    code_sha256: str,
    *,
    bucket: str,
    predictor_s3_prefix: str,
    workspace_id: str,
    capability_name: str,
) -> ServedArtifact:
    """Check that stored predictor code is this capability's and still unchanged.

    ``code_uri`` must be a prefix ``upload_predictor_code`` wrote for this
    workspace and capability. Its files are read back and digested again, and
    the digest must equal both ``code_sha256`` and the prefix's last segment,
    so code replaced in storage after it was recorded is never served.

    Args:
        s3_session: aiobotocore session.
        code_uri: The ``s3://`` prefix holding the code.
        code_sha256: The digest recorded for it.
        bucket: The predictor-readable bucket.
        predictor_s3_prefix: The predictor key prefix.
        workspace_id: The calling workspace.
        capability_name: The capability being deployed.

    Returns:
        The code's prefix and its verified digest.

    Raises:
        PredictorCodeRefusedError: The prefix is outside this capability's
            predictor code, holds no code or too much, or its files do not
            hash to ``code_sha256``.
    """
    uri_bucket, key_prefix = split_s3_uri(code_uri)
    parent, _, digest_segment = key_prefix.rpartition("/")
    capability_dir, _, capability_segment = parent.rpartition("/")
    # Code is stored under the name the deploy was given, and capabilities fold
    # '-' to '_', so a capability's code may sit under either spelling.
    if (
        not code_uri.startswith("s3://")
        or uri_bucket != bucket
        or capability_dir != f"{predictor_s3_prefix}/{workspace_id}"
        or capability_segment.replace("-", "_") != capability_name.replace("-", "_")
        or not _DIGEST.fullmatch(digest_segment)
    ):
        raise PredictorCodeRefusedError(
            f"{code_uri} is not predictor code of capability {capability_name!r} "
            "in this workspace."
        )
    async with s3_session.create_client("s3") as s3:
        objects = await list_artifact(s3, bucket, key_prefix)
        if _CODE_FILE not in objects:
            raise PredictorCodeRefusedError(f"{code_uri} holds no {_CODE_FILE}.")
        if sum(obj.get("Size", 0) for obj in objects.values()) > MAX_CODE_BYTES:
            raise PredictorCodeRefusedError(
                f"{code_uri} holds more than {MAX_CODE_BYTES} bytes of code."
            )
        file_sha256s = {}
        for rel, obj in objects.items():
            response = await s3.get_object(Bucket=bucket, Key=obj["Key"])
            file_sha256s[rel] = hashlib.sha256(
                await response["Body"].read()
            ).hexdigest()
    digest = manifest_digest(file_sha256s)
    if digest != code_sha256 or digest != digest_segment:
        raise PredictorCodeRefusedError(
            f"The code at {code_uri} hashes to {digest}, not the recorded "
            f"{code_sha256}."
        )
    return ServedArtifact(uri=f"s3://{bucket}/{key_prefix}", sha256=digest)


async def stage_model_for_predictor(
    s3_session: Any,
    model_uri: str,
    *,
    bucket: str,
    prefix: str,
    region: str | None = None,
) -> str:
    """Copy an MLflow artifact to ``s3://bucket/prefix`` and return that URI.

    Relative paths under the artifact root are preserved, so ``MLmodel`` and the
    pickled model keep the layout the harness expects. The copy is server-side
    and each object is written once: one that is already there is left as it
    is, so ``prefix`` must name the model (see ``staged_model_prefix``).

    Failure is fatal: falling back to the original URI here would hand the
    predictor a location its role cannot read, turning a clear deploy-time
    error into a crash-looping endpoint whose logs blame S3.

    Args:
        s3_session: aiobotocore session used for the copy.
        model_uri: Source ``s3://`` artifact root, already resolved and verified.
        bucket: Destination bucket (the predictor-readable one).
        prefix: Destination key prefix.
        region: Optional region override for the S3 client.

    Returns:
        The ``s3://`` URI of the staged copy.

    Raises:
        ValueError: If ``model_uri`` is not an ``s3://`` URI or holds no objects.
    """
    if not model_uri.startswith("s3://"):
        raise ValueError(f"model_uri must be an s3:// URI, got: {model_uri}")

    src_bucket, src_prefix = split_s3_uri(model_uri)
    dest_prefix = prefix.strip("/")
    if src_bucket == bucket and src_prefix == dest_prefix:
        # Already staged (or configured to stage in place); copying a prefix
        # onto itself would be a no-op at best and a self-nesting loop at worst.
        return model_uri

    client_kwargs = {"region_name": region} if region else {}
    async with s3_session.create_client("s3", **client_kwargs) as s3:
        objects = await list_artifact(s3, src_bucket, src_prefix)
        if not objects:
            raise ValueError(f"No objects found under {model_uri}")
        for obj in objects.values():
            if obj.get("Size", 0) > MAX_COPY_BYTES:
                # Named rather than left to S3: a single-part copy of an
                # oversized object fails with an InvalidRequest that says
                # nothing about which file or why.
                raise ValueError(
                    f"{obj['Key']} is larger than the {MAX_COPY_BYTES} byte "
                    "single-part copy limit; staging it for the predictor "
                    "would need a multipart copy."
                )
        for rel, obj in objects.items():
            await write_once(
                s3.copy_object,
                Bucket=bucket,
                CopySource={"Bucket": src_bucket, "Key": obj["Key"]},
                Key=f"{dest_prefix}/{rel}",
            )

    staged_uri = f"s3://{bucket}/{dest_prefix}"
    logger.info(
        f"Staged {len(objects)} model artifact object(s) from {model_uri} to "
        f"{staged_uri} so the scoped predictor role can read them."
    )
    return staged_uri
