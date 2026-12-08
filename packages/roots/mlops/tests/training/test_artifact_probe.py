"""Tests for probe_model_artifact — the empty-storageUri guard.

An MLflow-2 run-artifact prefix (``.../<run-id>/artifacts/model``) is a
well-formed s3:// URI with nothing under it. Shipping it to KServe leaves
the predictor in Init:CrashLoopBackOff forever. The probe HEADs
``<prefix>/MLmodel`` to tell a real model directory from an empty one.

The probe must never raise — the resolver tries several candidate
prefixes and needs to keep going after a miss — and must distinguish
"definitely absent" from "could not check", because those warrant
different messages to the agent.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.roots.mlops.training.services.artifact_probe import probe_model_artifact

_LOGGED_MODEL_URI = "s3://bucket/mlflow/699/models/m-abc123/artifacts"
_RUN_ARTIFACT_URI = "s3://bucket/mlflow/699/run-abc123/artifacts/model"


def _client_error(code: str) -> Exception:
    """A botocore-shaped ClientError stand-in (duck-typed on .response)."""
    err = Exception(f"An error occurred ({code})")
    err.response = {"Error": {"Code": code, "Message": "nope"}}  # type: ignore[attr-defined]
    return err


def _s3_session(*, head_raises: Exception | None = None) -> tuple[MagicMock, AsyncMock]:
    """An aiobotocore-style session whose head_object succeeds or raises."""
    s3 = AsyncMock()
    if head_raises is not None:
        s3.head_object = AsyncMock(side_effect=head_raises)
    else:
        s3.head_object = AsyncMock(return_value={"ContentLength": 512})

    session = MagicMock()
    client_cm = MagicMock()
    client_cm.__aenter__ = AsyncMock(return_value=s3)
    client_cm.__aexit__ = AsyncMock(return_value=False)
    session.create_client = MagicMock(return_value=client_cm)
    return session, s3


class TestFound:
    @pytest.mark.asyncio
    async def test_mlmodel_present_is_found(self):
        session, s3 = _s3_session()

        result = await probe_model_artifact(session, _LOGGED_MODEL_URI)

        assert result.found is True
        assert result.conclusive is True
        assert result.detail == ""
        s3.head_object.assert_awaited_once_with(
            Bucket="bucket",
            Key="mlflow/699/models/m-abc123/artifacts/MLmodel",
        )

    @pytest.mark.asyncio
    async def test_trailing_slash_does_not_double_separator(self):
        """A trailing slash on the prefix must not produce '…//MLmodel',
        which is a different (nonexistent) S3 key."""
        session, s3 = _s3_session()

        await probe_model_artifact(session, _LOGGED_MODEL_URI + "/")

        key = s3.head_object.await_args.kwargs["Key"]
        assert "//" not in key
        assert key.endswith("/artifacts/MLmodel")


class TestAbsent:
    @pytest.mark.parametrize("code", ["404", "NotFound", "NoSuchKey"])
    @pytest.mark.asyncio
    async def test_missing_mlmodel_is_conclusively_absent(self, code):
        """The bug being fixed: the empty MLflow-2 run-artifact prefix."""
        session, _ = _s3_session(head_raises=_client_error(code))

        result = await probe_model_artifact(session, _RUN_ARTIFACT_URI)

        assert result.found is False
        assert result.conclusive is True
        assert "MLmodel" in result.detail
        # The message must name the key we looked for, so an operator can
        # check the bucket by hand.
        assert "run-abc123/artifacts/model/MLmodel" in result.detail

    @pytest.mark.asyncio
    async def test_probe_never_raises_on_missing(self):
        session, _ = _s3_session(head_raises=_client_error("404"))
        # No pytest.raises — reaching the assert is the assertion.
        result = await probe_model_artifact(session, _RUN_ARTIFACT_URI)
        assert result.found is False


class TestInconclusive:
    @pytest.mark.asyncio
    async def test_access_denied_is_inconclusive(self):
        """403 means we could not check, not that the model is missing —
        the resolver reports those differently (S3 access vs bad model)."""
        session, _ = _s3_session(head_raises=_client_error("AccessDenied"))

        result = await probe_model_artifact(session, _LOGGED_MODEL_URI)

        assert result.found is False
        assert result.conclusive is False
        assert "could not verify" in result.detail

    @pytest.mark.asyncio
    async def test_non_botocore_error_is_inconclusive(self):
        """A connection failure has no .response — must not be mistaken
        for a 404."""
        session, _ = _s3_session(head_raises=OSError("connection reset"))

        result = await probe_model_artifact(session, _LOGGED_MODEL_URI)

        assert result.found is False
        assert result.conclusive is False
        assert "OSError" in result.detail


class TestMalformedUri:
    @pytest.mark.asyncio
    async def test_non_s3_uri_rejected_without_calling_s3(self):
        session, s3 = _s3_session()

        result = await probe_model_artifact(session, "models:/foo/1")

        assert result.found is False
        assert result.conclusive is True
        s3.head_object.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_bucketless_uri_rejected(self):
        session, s3 = _s3_session()

        result = await probe_model_artifact(session, "s3://")

        assert result.found is False
        assert result.conclusive is True
        assert "bucket" in result.detail
        s3.head_object.assert_not_awaited()
