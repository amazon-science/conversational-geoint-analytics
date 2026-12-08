"""Unit tests for ``resolve_model_uri``.

These tests pin the deploy-time defense-in-depth behaviour that
prevents two review-cluster regressions:

1. A ``models:/...`` URI that MLflow cannot resolve must NEVER reach
   KServe's storage-initializer (which would crash-loop the predictor
   pod with ``Cannot recognize storage type``).
2. A well-formed but *empty* ``s3://`` prefix must never reach it
   either. The MLflow-2 run-artifact path
   (``.../<run-id>/artifacts/model``) is empty under mlflow>=3, and
   shipping it produces ``Init:CrashLoopBackOff`` with
   ``No model found in <uri>`` — an ISVC that looks created but can
   never serve.

Every failure mode below has to raise an MCP tool error; passing the URI
through is a regression.

Note the two artifact-path constants: ``S3_LOGGED_MODEL`` is where
mlflow>=3 actually writes the model, ``S3_RUN_ARTIFACT`` is the legacy
path the registry can still hand back. An earlier revision of this file
used the run-artifact shape as the expected *success* value, which is
why the bug shipped green — the resolver was asserted to return exactly
the URI that crash-loops.

Which registry field holds which shape was settled by measurement, not
assumption — see ``TestMlflow3SourceShape``. Mocks can't discover that,
so if MLflow is upgraded, re-run the live check rather than trusting
these fixtures to still describe reality.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from mcp.shared.exceptions import McpError

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.roots.mlops.training.models.registry import ModelStage, ModelVersion
from fangorn.roots.mlops.training.services.model_resolver import (
    ResolvedModelArtifact,
    resolve_model_uri,
)

WORKSPACE_ID = "ws-abc123"
SCOPED_NAME = f"{WORKSPACE_ID}__classify_weather"

# MLflow 3 logged-model path — where log_model actually writes.
S3_LOGGED_MODEL = "s3://fangorn-data/mlflow/699/models/m-abc123/artifacts"
# MLflow 2 run-artifact path — well-formed, and empty under mlflow>=3.
S3_RUN_ARTIFACT = "s3://fangorn-data/mlflow/699/run-abc123/artifacts/model"


def _mlflow_mock(
    *,
    download_uri: str | None = S3_LOGGED_MODEL,
    download_raises: Exception | None = None,
    versions: list[ModelVersion] | None = None,
    versions_raises: Exception | None = None,
    version_obj: ModelVersion | None = None,
    version_raises: Exception | None = None,
) -> AsyncMock:
    """Build a minimal MLflowClient mock matching the resolver's contract."""
    client = AsyncMock()
    if download_raises is not None:
        client.get_model_version_download_uri.side_effect = download_raises
    else:
        client.get_model_version_download_uri.return_value = download_uri or ""
    if versions_raises is not None:
        client.get_latest_versions.side_effect = versions_raises
    else:
        client.get_latest_versions.return_value = versions or []
    # get_model_version backs the ``source`` preference. Default None so an
    # unstubbed test exercises the download-URI-only path rather than a
    # MagicMock leaking in as a URI.
    if version_raises is not None:
        client.get_model_version.side_effect = version_raises
    else:
        client.get_model_version.return_value = version_obj
    return client


def _s3_mock(
    present: set[str] | None = None, *, head_raises: Exception | None = None
) -> MagicMock:
    """An aiobotocore-style session where only ``present`` prefixes hold MLmodel.

    ``present`` holds artifact-root URIs (not keys); head_object succeeds
    for ``<root>/MLmodel`` and 404s otherwise. ``None`` means every
    prefix is populated (the happy path). ``head_raises`` overrides both
    to simulate an inconclusive probe (403, network failure).
    """
    s3 = AsyncMock()

    async def _head_object(*, Bucket: str, Key: str):
        if head_raises is not None:
            raise head_raises
        if present is None:
            return {"ContentLength": 512}
        root = f"s3://{Bucket}/{Key}".removesuffix("/MLmodel")
        if root in present:
            return {"ContentLength": 512}
        err = Exception("An error occurred (404)")
        err.response = {"Error": {"Code": "404"}}  # type: ignore[attr-defined]
        raise err

    s3.head_object = AsyncMock(side_effect=_head_object)

    session = MagicMock()
    client_cm = MagicMock()
    client_cm.__aenter__ = AsyncMock(return_value=s3)
    client_cm.__aexit__ = AsyncMock(return_value=False)
    session.create_client = MagicMock(return_value=client_cm)
    return session


def _err_payload(exc: McpError) -> dict:
    return json.loads(exc.error.message)


class TestPassthroughS3:
    """An ``s3://`` URI skips MLflow but is still artifact-verified."""

    @pytest.mark.asyncio
    async def test_s3_uri_returns_unchanged(self):
        mlflow = _mlflow_mock()
        result = await resolve_model_uri(
            S3_LOGGED_MODEL,
            workspace_id=WORKSPACE_ID,
            mlflow=mlflow,
            s3_session=_s3_mock(),
        )
        assert isinstance(result, ResolvedModelArtifact)
        assert result.s3_uri == S3_LOGGED_MODEL
        assert result.registered_name is None
        mlflow.get_latest_versions.assert_not_called()
        mlflow.get_model_version_download_uri.assert_not_called()

    @pytest.mark.asyncio
    async def test_empty_s3_prefix_rejected(self):
        """The exact review4 defect: a pre-resolved s3:// URI pointing at
        an empty MLflow-2 run-artifact prefix. Previously passed straight
        through to KServe."""
        mlflow = _mlflow_mock()
        with pytest.raises(McpError) as exc:
            await resolve_model_uri(
                S3_RUN_ARTIFACT,
                workspace_id=WORKSPACE_ID,
                mlflow=mlflow,
                s3_session=_s3_mock(present=set()),
            )
        body = _err_payload(exc.value)
        assert body["error_code"] == ErrorCode.INVOCATION_ERROR.value
        assert "MLmodel" in body["message"]
        assert "CrashLoopBackOff" in body["message"]


class TestResolveModelsUri:
    """``models:/<scoped_name>[/<version>]`` → verified S3 URI via MLflow."""

    @pytest.mark.asyncio
    async def test_explicit_version_resolves(self):
        mlflow = _mlflow_mock(download_uri=S3_LOGGED_MODEL)
        result = await resolve_model_uri(
            f"models:/{SCOPED_NAME}/3",
            workspace_id=WORKSPACE_ID,
            mlflow=mlflow,
            s3_session=_s3_mock(),
        )
        assert result.s3_uri == S3_LOGGED_MODEL
        assert result.registered_name == SCOPED_NAME
        assert result.version == "3"
        mlflow.get_model_version_download_uri.assert_awaited_once_with(SCOPED_NAME, "3")
        mlflow.get_latest_versions.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_version_uses_latest(self):
        mv = ModelVersion(name=SCOPED_NAME, version="7", current_stage=ModelStage.NONE)
        mlflow = _mlflow_mock(versions=[mv], download_uri=S3_LOGGED_MODEL)
        result = await resolve_model_uri(
            f"models:/{SCOPED_NAME}",
            workspace_id=WORKSPACE_ID,
            mlflow=mlflow,
            s3_session=_s3_mock(),
        )
        assert result.s3_uri == S3_LOGGED_MODEL
        assert result.version == "7"
        mlflow.get_latest_versions.assert_awaited_once_with(SCOPED_NAME)
        mlflow.get_model_version_download_uri.assert_awaited_once_with(SCOPED_NAME, "7")

    @pytest.mark.asyncio
    async def test_s3_source_wins_when_download_uri_is_empty(self):
        """Older-registry shape: the download URI is the empty MLflow-2
        run path while ``source`` recorded a populated S3 logged-model
        path. The populated one must win.

        Note this is the *fallback* direction, not the common one. Against
        a live mlflow==3.13 server the download URI is itself the
        logged-model path and ``source`` is a non-S3 ``models:/m-<id>``
        reference — see ``TestMlflow3SourceShape``."""
        mv = ModelVersion(
            name=SCOPED_NAME,
            version="2",
            current_stage=ModelStage.NONE,
            source=S3_LOGGED_MODEL,
        )
        mlflow = _mlflow_mock(versions=[mv], download_uri=S3_RUN_ARTIFACT)
        result = await resolve_model_uri(
            f"models:/{SCOPED_NAME}",
            workspace_id=WORKSPACE_ID,
            mlflow=mlflow,
            s3_session=_s3_mock(present={S3_LOGGED_MODEL}),
        )
        assert result.s3_uri == S3_LOGGED_MODEL
        # The latest-versions response already carried source — no extra
        # round-trip for it.
        mlflow.get_model_version.assert_not_called()

    @pytest.mark.asyncio
    async def test_explicit_version_fetches_source(self):
        """On the explicit-version path source isn't in hand, so it is
        fetched — and preferred when it's the logged-model path."""
        mv = ModelVersion(
            name=SCOPED_NAME,
            version="4",
            current_stage=ModelStage.NONE,
            source=S3_LOGGED_MODEL,
        )
        mlflow = _mlflow_mock(download_uri=S3_RUN_ARTIFACT, version_obj=mv)
        result = await resolve_model_uri(
            f"models:/{SCOPED_NAME}/4",
            workspace_id=WORKSPACE_ID,
            mlflow=mlflow,
            s3_session=_s3_mock(present={S3_LOGGED_MODEL}),
        )
        assert result.s3_uri == S3_LOGGED_MODEL
        mlflow.get_model_version.assert_awaited_once_with(SCOPED_NAME, "4")

    @pytest.mark.asyncio
    async def test_falls_back_to_download_uri_when_source_prefix_is_empty(self):
        """The preference is reversible: when the logged-model path is the
        empty one and only the download URI holds the model, use the
        download URI. The probe, not the path shape, is the decider."""
        mv = ModelVersion(
            name=SCOPED_NAME,
            version="5",
            current_stage=ModelStage.NONE,
            source=S3_LOGGED_MODEL,
        )
        mlflow = _mlflow_mock(versions=[mv], download_uri=S3_RUN_ARTIFACT)
        result = await resolve_model_uri(
            f"models:/{SCOPED_NAME}",
            workspace_id=WORKSPACE_ID,
            mlflow=mlflow,
            s3_session=_s3_mock(present={S3_RUN_ARTIFACT}),
        )
        assert result.s3_uri == S3_RUN_ARTIFACT

    @pytest.mark.asyncio
    async def test_source_lookup_failure_is_not_fatal(self):
        """A ``source`` lookup is a fallback, not a requirement — when it
        raises, the caller must still get the artifact diagnostic rather
        than a raw registry exception."""
        mlflow = _mlflow_mock(
            download_uri=S3_RUN_ARTIFACT,
            version_raises=RuntimeError("registry unavailable"),
        )
        with pytest.raises(McpError) as exc:
            await resolve_model_uri(
                f"models:/{SCOPED_NAME}/9",
                workspace_id=WORKSPACE_ID,
                mlflow=mlflow,
                s3_session=_s3_mock(present=set()),
            )
        body = _err_payload(exc.value)
        assert body["error_code"] == ErrorCode.INVOCATION_ERROR.value
        assert "MLmodel" in body["message"]
        assert "registry unavailable" not in body["message"]

    @pytest.mark.asyncio
    async def test_verified_download_uri_skips_source_lookup(self):
        """Laziness: when the download URI holds the model, the extra
        ``get_model_version`` round-trip must not happen at all. Every
        explicit-version deploy pays it otherwise, for a candidate that
        mlflow>=3 always reports as non-S3."""
        mlflow = _mlflow_mock(download_uri=S3_LOGGED_MODEL)
        result = await resolve_model_uri(
            f"models:/{SCOPED_NAME}/9",
            workspace_id=WORKSPACE_ID,
            mlflow=mlflow,
            s3_session=_s3_mock(present={S3_LOGGED_MODEL}),
        )
        assert result.s3_uri == S3_LOGGED_MODEL
        mlflow.get_model_version.assert_not_called()


class TestMlflow3SourceShape:
    """The shape a live ``mlflow==3.13`` server actually reports.

    Measured against the in-cluster tracking server writing to S3:

        version.source : models:/m-6af1fc3369ee4264b121af6eddb24fa0
        download_uri   : s3://…/mlflow/1/models/m-6af1…/artifacts

    So ``source`` is a logged-model *reference*, not a path, and the
    download URI is the populated logged-model path — the opposite of
    what this module's first revision assumed. These tests pin that,
    because getting it backwards is silent: the probe still finds the
    model, just after a wasted lookup and via reasoning that would
    mislead the next reader.
    """

    MLFLOW3_SOURCE = "models:/m-6af1fc3369ee4264b121af6eddb24fa0"

    @pytest.mark.asyncio
    async def test_non_s3_source_is_discarded_not_fatal(self):
        """A ``models:/m-<id>`` source must be dropped as a candidate
        without derailing a deploy the download URI can satisfy."""
        mv = ModelVersion(
            name=SCOPED_NAME,
            version="1",
            current_stage=ModelStage.NONE,
            source=self.MLFLOW3_SOURCE,
        )
        mlflow = _mlflow_mock(versions=[mv], download_uri=S3_LOGGED_MODEL)
        result = await resolve_model_uri(
            f"models:/{SCOPED_NAME}",
            workspace_id=WORKSPACE_ID,
            mlflow=mlflow,
            s3_session=_s3_mock(present={S3_LOGGED_MODEL}),
        )
        assert result.s3_uri == S3_LOGGED_MODEL

    @pytest.mark.asyncio
    async def test_non_s3_source_with_empty_download_uri_reports_artifacts(self):
        """When the only S3 candidate is empty and ``source`` is a
        ``models:/`` reference, the error must be the artifact
        diagnostic — the actionable one — rather than the scheme
        complaint, which would send the reader after the wrong bug."""
        mv = ModelVersion(
            name=SCOPED_NAME,
            version="1",
            current_stage=ModelStage.NONE,
            source=self.MLFLOW3_SOURCE,
        )
        mlflow = _mlflow_mock(versions=[mv], download_uri=S3_RUN_ARTIFACT)
        with pytest.raises(McpError) as exc:
            await resolve_model_uri(
                f"models:/{SCOPED_NAME}",
                workspace_id=WORKSPACE_ID,
                mlflow=mlflow,
                s3_session=_s3_mock(present=set()),
            )
        body = _err_payload(exc.value)
        assert body["error_code"] == ErrorCode.INVOCATION_ERROR.value
        assert "MLmodel" in body["message"]
        assert S3_RUN_ARTIFACT in body["message"]
        # The non-S3 source must not be reported as a probed prefix.
        assert self.MLFLOW3_SOURCE not in body["message"]


class TestRejection:
    """Every failure mode the original bugs went through MUST raise."""

    @pytest.mark.asyncio
    async def test_unscoped_model_name_denied(self):
        """Without the ws-…__ prefix, deploy is cross-workspace —
        rejected at the resolver, never reaches MLflow."""
        mlflow = _mlflow_mock()
        with pytest.raises(McpError) as exc:
            await resolve_model_uri(
                "models:/classify_weather/1",
                workspace_id=WORKSPACE_ID,
                mlflow=mlflow,
                s3_session=_s3_mock(),
            )
        body = _err_payload(exc.value)
        assert body["error_code"] == ErrorCode.WORKSPACE_ACCESS_DENIED.value
        assert "workspace" in body["message"].lower()
        # Critical: we must NOT have called MLflow with the unscoped name.
        mlflow.get_model_version_download_uri.assert_not_called()
        mlflow.get_latest_versions.assert_not_called()

    @pytest.mark.asyncio
    async def test_404_raises_does_not_fallback_to_models_uri(self):
        """The original bug: 404 was silently swallowed and the raw
        ``models:/...`` URI was passed to KServe. Now it raises."""
        mlflow = _mlflow_mock(
            download_raises=RuntimeError("404 Not Found"),
        )
        with pytest.raises(McpError) as exc:
            await resolve_model_uri(
                f"models:/{SCOPED_NAME}/56",
                workspace_id=WORKSPACE_ID,
                mlflow=mlflow,
                s3_session=_s3_mock(),
            )
        body = _err_payload(exc.value)
        assert body["error_code"] == ErrorCode.INVOCATION_ERROR.value
        # Failure message must point at the actual cause.
        assert "models:/" in body["message"] or "registered" in body["message"]

    @pytest.mark.asyncio
    async def test_no_versions_raises_with_actionable_message(self):
        """No versions → user gets the fix instructions, not a 500."""
        mlflow = _mlflow_mock(versions=[])
        with pytest.raises(McpError) as exc:
            await resolve_model_uri(
                f"models:/{SCOPED_NAME}",
                workspace_id=WORKSPACE_ID,
                mlflow=mlflow,
                s3_session=_s3_mock(),
            )
        body = _err_payload(exc.value)
        assert body["error_code"] == ErrorCode.QUERY_ERROR.value
        assert "ml.job_status" in body["message"]

    @pytest.mark.asyncio
    async def test_non_s3_artifact_uri_rejected(self):
        """If MLflow ever returns a non-S3 URI, we don't ship it.
        ResolvedModelArtifact's validator catches it and the resolver
        translates the ValueError into a structured tool error."""
        mlflow = _mlflow_mock(download_uri="gs://elsewhere/model")
        with pytest.raises(McpError) as exc:
            await resolve_model_uri(
                f"models:/{SCOPED_NAME}/1",
                workspace_id=WORKSPACE_ID,
                mlflow=mlflow,
                s3_session=_s3_mock(),
            )
        body = _err_payload(exc.value)
        assert body["error_code"] == ErrorCode.INVOCATION_ERROR.value
        assert "s3://" in body["message"]

    @pytest.mark.asyncio
    async def test_empty_artifact_uri_rejected(self):
        mlflow = _mlflow_mock(download_uri="")
        with pytest.raises(McpError) as exc:
            await resolve_model_uri(
                f"models:/{SCOPED_NAME}/1",
                workspace_id=WORKSPACE_ID,
                mlflow=mlflow,
                s3_session=_s3_mock(),
            )
        body = _err_payload(exc.value)
        assert body["error_code"] == ErrorCode.INVOCATION_ERROR.value
        assert "empty artifact URI" in body["message"]

    @pytest.mark.asyncio
    async def test_all_candidates_empty_rejected(self):
        """Neither source nor download URI holds a model — fail loudly
        with both prefixes named, rather than deploying one of them."""
        mv = ModelVersion(
            name=SCOPED_NAME,
            version="2",
            current_stage=ModelStage.NONE,
            source=S3_LOGGED_MODEL,
        )
        mlflow = _mlflow_mock(versions=[mv], download_uri=S3_RUN_ARTIFACT)
        with pytest.raises(McpError) as exc:
            await resolve_model_uri(
                f"models:/{SCOPED_NAME}",
                workspace_id=WORKSPACE_ID,
                mlflow=mlflow,
                s3_session=_s3_mock(present=set()),
            )
        body = _err_payload(exc.value)
        assert body["error_code"] == ErrorCode.INVOCATION_ERROR.value
        assert S3_LOGGED_MODEL in body["message"]
        assert S3_RUN_ARTIFACT in body["message"]

    @pytest.mark.asyncio
    async def test_unverifiable_prefix_reports_s3_access(self):
        """An inconclusive probe (403 / network) must blame S3 access, not
        the model — otherwise the agent retrains to fix a permissions bug."""
        err = Exception("An error occurred (AccessDenied)")
        err.response = {"Error": {"Code": "AccessDenied"}}  # type: ignore[attr-defined]
        s3 = _s3_mock(head_raises=err)
        mlflow = _mlflow_mock(download_uri=S3_LOGGED_MODEL)
        with pytest.raises(McpError) as exc:
            await resolve_model_uri(
                f"models:/{SCOPED_NAME}/1",
                workspace_id=WORKSPACE_ID,
                mlflow=mlflow,
                s3_session=s3,
            )
        body = _err_payload(exc.value)
        assert body["error_code"] == ErrorCode.INVOCATION_ERROR.value
        assert "S3 access" in body["message"]

    @pytest.mark.asyncio
    async def test_unknown_scheme_rejected(self):
        mlflow = _mlflow_mock()
        with pytest.raises(McpError) as exc:
            await resolve_model_uri(
                "ftp://nope/model",
                workspace_id=WORKSPACE_ID,
                mlflow=mlflow,
                s3_session=_s3_mock(),
            )
        body = _err_payload(exc.value)
        assert body["error_code"] == ErrorCode.QUERY_ERROR.value

    @pytest.mark.asyncio
    async def test_kserve_supported_non_s3_scheme_rejected(self):
        """gs:// and http:// are KServe-supported but not Fangorn-supported.
        Reject early instead of half-supporting."""
        mlflow = _mlflow_mock()
        for uri in ("gs://bucket/model", "https://example.com/model.tar"):
            with pytest.raises(McpError) as exc:
                await resolve_model_uri(
                    uri,
                    workspace_id=WORKSPACE_ID,
                    mlflow=mlflow,
                    s3_session=_s3_mock(),
                )
            body = _err_payload(exc.value)
            assert body["error_code"] == ErrorCode.QUERY_ERROR.value

    @pytest.mark.asyncio
    async def test_empty_uri_rejected(self):
        mlflow = _mlflow_mock()
        with pytest.raises(McpError) as exc:
            await resolve_model_uri(
                "",
                workspace_id=WORKSPACE_ID,
                mlflow=mlflow,
                s3_session=_s3_mock(),
            )
        body = _err_payload(exc.value)
        assert body["error_code"] == ErrorCode.QUERY_ERROR.value


class TestArtifactModel:
    """The Pydantic gate is the final line of defense."""

    def test_must_start_with_s3(self):
        with pytest.raises(ValueError, match="s3://"):
            ResolvedModelArtifact(s3_uri="models:/x/1")

    def test_accepts_s3(self):
        a = ResolvedModelArtifact(s3_uri="s3://bucket/key")
        assert a.s3_uri == "s3://bucket/key"
