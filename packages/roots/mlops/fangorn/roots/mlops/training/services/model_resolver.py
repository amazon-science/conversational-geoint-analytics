"""Model URI resolution — defense-in-depth for KServe deploy.

KServe's storage-initializer only handles a fixed set of URI schemes
(``s3://``, ``gs://``, ``file://``, ``http(s)://``, ``hf://``). It
*does not* understand MLflow's ``models:/`` registry scheme. If we
hand it a ``models:/...`` URI, the predictor pod's init container
crash-loops with ``Cannot recognize storage type``.

This module owns the conversion. ``resolve_model_uri`` accepts the
free-form string the agent passed and returns a typed
``ResolvedModelArtifact`` whose ``s3_uri`` is guaranteed to start with
``s3://`` **and** to contain an ``MLmodel`` object. The deploy tool
constructs this *before* calling KServe; if construction fails (URI
doesn't resolve, model not registered, wrong workspace, unknown scheme,
empty prefix), the tool surfaces a structured error instead of shipping
an unservable URI to the cluster.

Two failure modes, two guards:

1. **Wrong scheme** — a ``models:/`` URI reaching KServe. Guarded by
   the scheme conversion plus ``ResolvedModelArtifact``'s validator.
2. **Right scheme, empty prefix** — a well-formed ``s3://`` URI with
   nothing under it. KServe fails with ``No model found in <uri>`` and
   the predictor sits in ``Init:CrashLoopBackOff`` indefinitely.
   Guarded by the ``MLmodel`` probe (``services.artifact_probe``).

Guard 2 exists because MLflow has two artifact path shapes and only one
holds the model under ``mlflow==3.13``:

  * MLflow 2 run-artifact path — ``.../mlflow/<exp>/<run-id>/artifacts/model``
  * MLflow 3 logged-model path — ``.../mlflow/<exp>/models/m-<id>/artifacts``

Both are valid ``s3://`` URIs, so they cannot be told apart without
looking in the bucket. Do **not** trust either registry field by name.
Measured against ``mlflow==3.13`` with an S3 artifact root:

  * ``get_model_version_download_uri`` returns the **logged-model
    path** — the populated one.
  * the model version's ``source`` is ``models:/m-<id>``: a logged-model
    *reference*, not a storage path, so it is never usable as a
    ``storageUri`` at all.

Earlier revisions of this module had that backwards and preferred
``source``. So the order below is an optimisation, not a correctness
argument: we probe the download URI first, fall back to ``source``
(which did record an S3 path on older registries), and return the first
location that actually contains an ``MLmodel``. If none do, we fail
loudly. The probe is the only thing that decides.

This file is the single chokepoint. Three callers:

  * :mod:`fangorn.roots.mlops.training.tools.deploy`           (`Deploy` tool)
  * :mod:`fangorn.roots.mlops.training.tools.deploy_registered_model` (legacy path)
  * :mod:`fangorn.roots.mlops.training.tools.score_dataset` (`ScoreDataset`, which
    passes only ``models:/`` URIs so the workspace check always runs)

All three must go through here. Adding a caller that bypasses
this module re-opens the bug — flag in code review.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field, field_validator

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import raise_tool_error
from fangorn.roots.mlops.training.clients.mlflow_client import MLflowClient
from fangorn.roots.mlops.training.services.artifact_probe import (
    ArtifactProbe,
    probe_model_artifact,
)
from fangorn.roots.mlops.training.services.scoping import model_prefix

# KServe's storage-initializer (kserve_storage.py:Storage.download) only
# recognises these schemes. ``models:/`` is *not* in this list — that's the
# whole point of this module.
_KSERVE_SUPPORTED_SCHEMES: tuple[str, ...] = (
    "s3://",
    "gs://",
    "file://",
    "http://",
    "https://",
    "hf://",
)

# MLflow 3's logged-model artifact path — verified against a live
# mlflow==3.13 tracking server writing to S3. When MLflow offers several
# candidate locations we try this shape first: it is where ``log_model``
# writes under mlflow>=3, so it's the one most likely to hold the model.
# Preference only — the ``MLmodel`` probe is what actually decides.
_LOGGED_MODEL_PATH = re.compile(r"/models/m-[^/]+/artifacts/?$")


class ResolvedModelArtifact(BaseModel):
    """A model artifact location KServe can actually load.

    ``s3_uri`` is what the deploy tool hands to KServe via
    ``storageUri``. The validator enforces that it starts with
    ``s3://`` because the rest of Fangorn's MLflow setup writes
    artifacts to S3 — if MLflow ever returns a non-S3 URI, that's a
    misconfiguration we want to catch loudly rather than ship to
    KServe.

    The scheme is all the validator can check. That the prefix is
    non-empty (contains an ``MLmodel``) is enforced by
    ``resolve_model_uri``'s probe, which needs I/O and so cannot live
    in a validator.
    """

    s3_uri: str = Field(
        description="S3 URI of the model artifact root (contains MLmodel)."
    )
    registered_name: str | None = Field(
        default=None,
        description=(
            "MLflow registered-model name the URI was resolved from, if any. "
            "Useful for audit logs."
        ),
    )
    version: str | None = Field(
        default=None,
        description="MLflow model version the URI was resolved to, if known.",
    )

    @field_validator("s3_uri")
    @classmethod
    def _must_be_s3(cls, v: str) -> str:
        if not v.startswith("s3://"):
            raise ValueError(
                f"ResolvedModelArtifact.s3_uri must start with s3://; got {v!r}. "
                "MLflow returned a non-S3 artifact URI — check the tracking "
                "server's artifact root configuration."
            )
        return v


# ``models:/<name>[/<version>]`` — version is optional and may be a digit
# or a stage label like ``Production``. We only support digit versions
# in resolution (latest if absent).
_MODELS_URI = re.compile(r"^models:/(?P<name>[^/]+)(?:/(?P<version>[^/]+))?/?$")


def _rank_candidates(*uris: str) -> list[str]:
    """De-duplicate candidate artifact URIs, logged-model shape first.

    Order matters: the first candidate holding an ``MLmodel`` wins, so
    putting the MLflow-3 logged-model path first means the common case
    resolves on the first probe. The sort is stable, so candidates
    within a shape group keep their argument order.
    """
    seen: set[str] = set()
    ranked: list[str] = []
    for uri in uris:
        if not uri or uri in seen:
            continue
        seen.add(uri)
        ranked.append(uri)
    ranked.sort(key=lambda u: 0 if _LOGGED_MODEL_PATH.search(u) else 1)
    return ranked


async def _version_source(
    mlflow: MLflowClient, registered_name: str, version: str
) -> str:
    """The model version's recorded ``source``, or "" if unavailable.

    A *fallback* candidate, not a preferred one: under ``mlflow==3.13``
    this is a ``models:/m-<id>`` reference that gets discarded as non-S3.
    It earns its keep only on older registries, where ``source`` recorded
    an actual S3 path. Callers should therefore treat a "" return as
    routine rather than exceptional.

    Deliberately swallows every error — if this lookup fails we still
    have the download URI, and the probe decides which location is real.
    Letting a failure here abort a resolvable deploy would trade one bug
    for another.
    """
    try:
        version_obj = await mlflow.get_model_version(registered_name, version)
    except Exception as e:  # noqa: BLE001 — preference lookup, never fatal
        logger.debug(
            f"Could not read source for {registered_name!r} v{version}: {e}. "
            "Falling back to the registry download URI."
        )
        return ""
    return (version_obj.source or "") if version_obj else ""


async def _first_verified(
    s3_session: Any, candidates: list[str], probes: list[ArtifactProbe]
) -> str:
    """First candidate whose prefix holds an ``MLmodel``, or "".

    Appends an :class:`ArtifactProbe` to ``probes`` for every candidate
    actually checked, so the caller can build a diagnostic naming each
    prefix tried. Candidates already present in ``probes`` are skipped —
    the fallback pass must not re-probe (or re-report) a prefix the first
    pass already rejected.
    """
    checked = {p.uri for p in probes}
    for candidate in candidates:
        if candidate in checked:
            continue
        probe = await probe_model_artifact(s3_session, candidate)
        probes.append(probe)
        if probe.found:
            return candidate
    return ""


def _no_artifact_error(model_uri: str, probes: list[ArtifactProbe]) -> str:
    """Build the message for "no candidate prefix held a model"."""
    tried = "; ".join(f"{p.uri} ({p.detail})" for p in probes) or "no candidates"
    inconclusive = [p for p in probes if not p.conclusive]
    if inconclusive:
        return (
            f"Could not verify the model artifact for {model_uri!r}: {tried}. "
            "S3 could not confirm whether the artifact exists, so the deploy "
            "was stopped rather than risk shipping an unservable storageUri. "
            "Check the platform's S3 access (credentials, bucket policy, "
            "region) and retry."
        )
    return (
        f"Resolved artifact prefix for {model_uri!r} contains no MLmodel — "
        f"deploying it would leave the predictor in Init:CrashLoopBackOff. "
        f"Tried: {tried}. This usually means the training run logged its "
        "model to a different path than the registry recorded (the MLflow 2 "
        "run-artifact path vs the MLflow 3 logged-model path). Confirm the "
        "training script called mlflow.<flavor>.log_model(..., "
        "registered_model_name=...) and that the run succeeded, then retrain "
        "or deploy a version whose artifacts are present."
    )


async def resolve_model_uri(
    model_uri: str,
    *,
    workspace_id: str,
    mlflow: MLflowClient,
    s3_session: Any,
) -> ResolvedModelArtifact:
    """Resolve a free-form ``model_uri`` into something KServe can load.

    Three branches:

    1. ``s3://...`` — the caller resolved it upstream, but we still
       verify the prefix holds an ``MLmodel``; a pre-resolved URI is
       exactly how an empty MLflow-2 run path used to reach KServe.
    2. ``models:/<name>[/<version>]`` — looked up via MLflow. The
       ``<name>`` MUST carry the workspace prefix (e.g.
       ``ws-abc__classify_weather``); otherwise we reject with
       ``WORKSPACE_ACCESS_DENIED``. If MLflow returns 404 or yields a
       non-S3 URI, we raise ``INVOCATION_ERROR`` — *never* fall through
       to ``models:/`` reaching KServe.
    3. Anything else — rejected as ``QUERY_ERROR``.

    The contract for callers: this function either returns a usable
    ``ResolvedModelArtifact`` or raises an MCP tool error. There is no
    "best effort" mode. Note that this includes the artifact probe: if
    S3 cannot be reached to verify the prefix, the deploy fails rather
    than proceeding unverified.

    Args:
        model_uri: The agent-supplied ``s3://`` or ``models:/`` URI.
        workspace_id: Calling workspace, for prefix enforcement.
        mlflow: MLflow REST client.
        s3_session: aiobotocore ``AioSession`` used to probe for ``MLmodel``.
    """
    if not model_uri:
        raise_tool_error(
            "model_uri is required.",
            ErrorCode.QUERY_ERROR,
        )

    # Branch 1 — already an S3 URI. Trusted for *scheme*, not for
    # contents: verify before handing it to KServe.
    if model_uri.startswith("s3://"):
        probe = await probe_model_artifact(s3_session, model_uri)
        if not probe.found:
            raise_tool_error(
                _no_artifact_error(model_uri, [probe]),
                ErrorCode.INVOCATION_ERROR,
            )
        return ResolvedModelArtifact(s3_uri=model_uri)

    if any(model_uri.startswith(s) for s in _KSERVE_SUPPORTED_SCHEMES):
        # KServe handles it but we can't deploy from non-S3 today —
        # the rest of the platform writes/reads S3 only. Reject early
        # rather than half-supporting.
        raise_tool_error(
            f"model_uri scheme is unsupported for deployment: {model_uri!r}. "
            "Only s3:// and models:/ are accepted.",
            ErrorCode.QUERY_ERROR,
        )

    # Branch 2 — MLflow registry URI. Anything else falls through to
    # branch 3's reject.
    match = _MODELS_URI.match(model_uri)
    if not match:
        raise_tool_error(
            f"model_uri must be s3://… or models:/<name>[/<version>]; "
            f"got {model_uri!r}.",
            ErrorCode.QUERY_ERROR,
        )

    registered_name = match.group("name")
    raw_version = match.group("version")

    # Workspace-prefix enforcement. The training Job registers models
    # under ``<workspace_id>__<capability>``; if the agent typed a name
    # without that prefix, it's either trying to deploy from another
    # workspace (denied) or it dropped the prefix by mistake (still
    # denied — failing loud here is better than silently 404'ing
    # against MLflow).
    expected_prefix = model_prefix(workspace_id)
    if not registered_name.startswith(expected_prefix):
        raise_tool_error(
            f"Registered model name {registered_name!r} is not scoped to "
            f"workspace {workspace_id!r} (expected prefix "
            f"{expected_prefix!r}). The agent likely dropped the workspace "
            "prefix — pass the model_name verbatim from the training result.",
            ErrorCode.WORKSPACE_ACCESS_DENIED,
        )

    # Resolve to a concrete version, then gather the artifact locations
    # MLflow knows about for it. ``source`` (recorded at registration)
    # and the registry download URI disagree across MLflow 2/3 path
    # shapes, so we keep both and let the probe pick.
    source_uri = ""
    try:
        if raw_version and raw_version.isdigit():
            version = raw_version
        else:
            versions = await mlflow.get_latest_versions(registered_name)
            if not versions:
                raise_tool_error(
                    f"MLflow has no versions registered for model "
                    f"{registered_name!r} yet. The training job is still "
                    "running, failed, or registered under a different name — "
                    "check ml.job_status(job_id) before deploying.",
                    ErrorCode.QUERY_ERROR,
                )
            version = str(versions[0].version)
            # The latest-versions response already carries source — no
            # extra REST round-trip needed on this path.
            source_uri = versions[0].source or ""
        artifact_uri = await mlflow.get_model_version_download_uri(
            registered_name, version
        )
    except Exception as e:
        # If we already raised a tool error above, don't double-wrap —
        # ``raise_tool_error`` raises an McpError that ``tool_scope``
        # passes through unchanged.
        if e.__class__.__name__ == "McpError":
            raise
        raise_tool_error(
            f"Failed to resolve model_uri {model_uri!r}: {e}. "
            "MLflow may not have the model registered (check that the "
            "training script called log_model with registered_model_name), "
            "or the version does not exist.",
            ErrorCode.INVOCATION_ERROR,
        )

    # Probe the download URI first — under mlflow>=3 it is the populated
    # logged-model path, so this resolves on the first HEAD. On the
    # latest-version path ``source`` arrived free with the listing, so
    # include it immediately; on the explicit-version path it costs an
    # extra REST call and is deferred until the download URI has actually
    # failed (see below).
    probes: list[ArtifactProbe] = []
    candidates = _rank_candidates(artifact_uri, source_uri)
    verified = await _first_verified(
        s3_session, [c for c in candidates if c.startswith("s3://")], probes
    )

    if not verified and not source_uri:
        # The deferred lookup, now that it's earned: the download URI did
        # not hold a model. Tolerates its own failure — a dead ``source``
        # lookup must surface the artifact diagnostic below, not a raw
        # exception from the registry.
        source_uri = await _version_source(mlflow, registered_name, version)
        if source_uri:
            candidates = _rank_candidates(*candidates, source_uri)
            verified = await _first_verified(
                s3_session, [c for c in candidates if c.startswith("s3://")], probes
            )

    if verified:
        if verified != artifact_uri:
            logger.info(
                "Resolved model artifact from the registered version's source "
                f"rather than the registry download URI: {verified} "
                f"(download URI was {artifact_uri!r}, which held no MLmodel)",
                registered_name=registered_name,
                version=version,
            )
        return ResolvedModelArtifact(
            s3_uri=verified,
            registered_name=registered_name,
            version=version,
        )

    if not candidates:
        raise_tool_error(
            f"MLflow returned an empty artifact URI for "
            f"{registered_name!r} version {version!r}.",
            ErrorCode.INVOCATION_ERROR,
        )

    if not any(c.startswith("s3://") for c in candidates):
        # Everything MLflow offered is non-S3 — e.g. a bare
        # ``models:/m-<id>`` reference with no download URI to pair it
        # with. Route through the Pydantic gate so the caller gets the
        # canonical "must start with s3://" diagnostic, not a bespoke one.
        try:
            return ResolvedModelArtifact(
                s3_uri=candidates[0],
                registered_name=registered_name,
                version=version,
            )
        except ValueError as e:
            raise_tool_error(str(e), ErrorCode.INVOCATION_ERROR)

    raise_tool_error(
        _no_artifact_error(model_uri, probes),
        ErrorCode.INVOCATION_ERROR,
    )


def exact_model_uri(artifact: ResolvedModelArtifact) -> str:
    """The exact model an artifact is: ``models:/<name>/<version>`` when it was
    resolved from the registry, else the ``s3://`` URI it was given as.

    Args:
        artifact: A resolved artifact.

    Returns:
        The URI.
    """
    if artifact.registered_name and artifact.version:
        return f"models:/{artifact.registered_name}/{artifact.version}"
    return artifact.s3_uri
