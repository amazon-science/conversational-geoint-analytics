"""Tests for staging a model artifact into the predictor-readable prefix.

The failure this guards against is not hypothetical: pointing a model-backed
compute deployment straight at the MLflow artifact URI produced an endpoint
whose pod crash-looped on ``HeadObject ... 403 Forbidden``, because the scoped
``fangorn-predictor`` role can list the whole bucket but read objects only under
the predictor prefix.
"""

from __future__ import annotations

import hashlib

import pytest
from botocore.exceptions import ClientError

from fangorn.roots.mlops.training.services import predictor_artifact
from fangorn.roots.mlops.training.services.predictor_artifact import (
    predictor_code_prefix,
    predictor_model_prefix,
    stage_model_for_predictor,
    staged_model_prefix,
    upload_predictor_code,
)

from ._fake_s3 import FakeS3

_SRC_PREFIX = "mlflow/204/models/m-abc/artifacts"
_SRC_URI = f"s3://data-bucket/{_SRC_PREFIX}"
_DEST = "predictors/_models/ws-1/vessel_behavior"
_FILES = {
    "MLmodel": b"flavors: {}",
    "model.pkl": b"pickle bytes",
    "conda.yaml": b"deps",
}


def _sha256sum_digest(files: dict[str, bytes]) -> str:
    """SHA-256 of the files' `sha256sum` listing, sorted by path."""
    listing = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {path}\n"
        for path, data in sorted(files.items())
    )
    return hashlib.sha256(listing.encode()).hexdigest()


def _artifact(files: dict[str, bytes], bucket: str = "data-bucket") -> FakeS3:
    return FakeS3({(bucket, f"{_SRC_PREFIX}/{p}"): d for p, d in files.items()})


class TestPredictorModelPrefix:
    def test_is_not_a_child_of_the_capability_source_prefix(self):
        """A child would be swept into the pod by the storage initializer.

        ``STORAGE_URI`` is the capability's source prefix and KServe downloads
        everything under it, so a nested model would be fetched twice on every
        pod start — once by the initializer, once by the harness.
        """
        source_prefix = "predictors/ws-1/vessel_behavior"
        staged = predictor_model_prefix("predictors", "ws-1", "vessel_behavior")

        assert not staged.startswith(source_prefix)

    def test_cannot_be_prefix_matched_by_a_capability_source_prefix(self):
        """KServe prefix-matches without a trailing slash, so a sibling named
        ``<capability>-model`` would be pulled in by the source prefix too."""
        staged = predictor_model_prefix("predictors", "ws-1", "vessel_behavior")
        assert staged == "predictors/_models/ws-1/vessel_behavior"
        # The segment that would have to collide holds a workspace id.
        assert not staged.startswith("predictors/ws-1")

    def test_stays_inside_the_granted_predictor_prefix(self):
        """The whole point: no IAM change. The role grants s3:GetObject on
        ``<prefix>/*`` and the staged copy must land inside it."""
        staged = predictor_model_prefix("predictors", "ws-1", "vessel_behavior")
        assert staged.startswith("predictors/")


class TestStagedModelPrefix:
    def test_the_same_model_stages_to_the_same_prefix(self):
        """So a redeploy finds its copy already there."""
        first = staged_model_prefix("predictors", "ws-1", "cap", _SRC_URI)
        again = staged_model_prefix("predictors", "ws-1", "cap", f"{_SRC_URI}/")
        assert first == again
        assert first.startswith("predictors/_models/ws-1/cap/")

    def test_another_model_stages_elsewhere(self):
        """A retrain must not replace the copy a running endpoint reads."""
        retrained = _SRC_URI.replace("m-abc", "m-def")
        assert staged_model_prefix(
            "predictors", "ws-1", "cap", _SRC_URI
        ) != staged_model_prefix("predictors", "ws-1", "cap", retrained)


class TestPredictorCodePrefix:
    def test_no_version_prefixes_another(self):
        """KServe downloads every key STORAGE_URI prefixes, so one version's
        prefix must not be the start of another's."""
        short = predictor_code_prefix("predictors", "ws-1", "cap", "a" * 64)
        other = predictor_code_prefix("predictors", "ws-1", "cap", "a" * 63 + "b")
        assert not other.startswith(short)
        assert short == f"predictors/ws-1/cap/{'a' * 64}"


class TestUploadPredictorCode:
    async def _upload(self, s3: FakeS3, code: str):
        return await upload_predictor_code(
            s3,
            code,
            bucket="b",
            predictor_s3_prefix="predictors",
            workspace_id="ws-1",
            capability_name="cap",
        )

    @pytest.mark.asyncio
    async def test_it_is_written_under_its_digest(self):
        s3 = FakeS3()
        code = "def predict(p):\n    return p\n"
        served = await self._upload(s3, code)
        digest = _sha256sum_digest({"predictor.py": code.encode()})
        assert served.sha256 == digest
        assert served.uri == f"s3://b/predictors/ws-1/cap/{digest}"
        assert s3.objects[("b", f"predictors/ws-1/cap/{digest}/predictor.py")] == (
            code.encode()
        )

    @pytest.mark.asyncio
    async def test_the_same_code_again_writes_nothing(self):
        s3 = FakeS3()
        first = await self._upload(s3, "def predict(p):\n    return p\n")
        second = await self._upload(s3, "def predict(p):\n    return p\n")
        assert second == first
        assert [w["landed"] for w in s3.writes] == [True, False]
        assert all(w["IfNoneMatch"] == "*" for w in s3.writes)

    @pytest.mark.asyncio
    async def test_changed_code_leaves_the_old_version_in_place(self):
        s3 = FakeS3()
        first = await self._upload(s3, "def predict(p):\n    return 1\n")
        second = await self._upload(s3, "def predict(p):\n    return 2\n")
        assert second.uri != first.uri
        old_key = first.uri.removeprefix("s3://b/") + "/predictor.py"
        assert s3.objects[("b", old_key)] == b"def predict(p):\n    return 1\n"


class TestStageModelForPredictor:
    @pytest.mark.asyncio
    async def test_copies_every_object_preserving_layout_without_reading_it(self):
        """``MLmodel`` locates the pickled model by relative name, so a flattened
        copy would load nothing. The copy is server-side: no model bytes pass
        through the deploy."""
        s3 = _artifact(_FILES)

        staged = await stage_model_for_predictor(
            s3, _SRC_URI, bucket="data-bucket", prefix=_DEST
        )

        assert staged == f"s3://data-bucket/{_DEST}"
        assert set(s3.written_keys()) == {f"{_DEST}/{p}" for p in _FILES}
        assert all(w["IfNoneMatch"] == "*" for w in s3.writes)
        assert not s3.reads

    @pytest.mark.asyncio
    async def test_a_redeploy_writes_nothing(self):
        s3 = _artifact(_FILES)
        await stage_model_for_predictor(
            s3, _SRC_URI, bucket="data-bucket", prefix=_DEST
        )
        s3.writes.clear()

        await stage_model_for_predictor(
            s3, _SRC_URI, bucket="data-bucket", prefix=_DEST
        )

        assert s3.writes and not s3.written_keys()

    @pytest.mark.asyncio
    async def test_copies_across_buckets(self):
        """The MLflow artifact root is configurable and need not be the data
        bucket, so the source bucket comes from the URI, not the destination."""
        s3 = _artifact({"MLmodel": b"m"}, bucket="mlflow-bucket")

        await stage_model_for_predictor(
            s3,
            f"s3://mlflow-bucket/{_SRC_PREFIX}",
            bucket="data-bucket",
            prefix=_DEST,
        )

        (write,) = s3.writes
        assert write["CopySource"]["Bucket"] == "mlflow-bucket"
        assert write["Bucket"] == "data-bucket"

    @pytest.mark.asyncio
    async def test_preserves_nested_paths(self):
        s3 = _artifact({"MLmodel": b"m", "model/data/model.pkl": b"p"})

        await stage_model_for_predictor(
            s3, _SRC_URI, bucket="data-bucket", prefix=_DEST
        )

        assert f"{_DEST}/model/data/model.pkl" in s3.written_keys()

    @pytest.mark.asyncio
    async def test_an_empty_artifact_raises_instead_of_returning_a_uri(self):
        """Returning a URI for a prefix with nothing in it would defer the
        failure to the predictor, which reports it as an unreadable model."""
        with pytest.raises(ValueError, match="No objects found"):
            await stage_model_for_predictor(
                FakeS3(), _SRC_URI, bucket="data-bucket", prefix=_DEST
            )

    @pytest.mark.asyncio
    async def test_a_non_s3_uri_raises(self):
        with pytest.raises(ValueError, match="must be an s3:// URI"):
            await stage_model_for_predictor(
                _artifact(_FILES),
                "models:/vessel/1",
                bucket="data-bucket",
                prefix=_DEST,
            )

    @pytest.mark.asyncio
    async def test_staging_onto_itself_is_a_no_op(self):
        """Guards the self-nesting copy if source and destination ever coincide."""
        s3 = _artifact({"MLmodel": b"m"})

        staged = await stage_model_for_predictor(
            s3, _SRC_URI, bucket="data-bucket", prefix=_SRC_PREFIX
        )

        assert staged == _SRC_URI
        assert not s3.writes

    @pytest.mark.asyncio
    async def test_an_oversized_object_names_itself(self, monkeypatch):
        """A single-part copy over the limit fails with an S3 InvalidRequest that
        does not say which file, so the size is checked before the call."""
        monkeypatch.setattr(predictor_artifact, "MAX_COPY_BYTES", 4)

        with pytest.raises(ValueError, match="model.pkl is larger than"):
            await stage_model_for_predictor(
                _artifact({"model.pkl": b"12345"}),
                _SRC_URI,
                bucket="data-bucket",
                prefix=_DEST,
            )

    @pytest.mark.asyncio
    async def test_directory_markers_are_skipped(self):
        """A zero-byte key ending in "/" is a console-created folder marker, not
        an object the harness can load."""
        s3 = FakeS3({
            ("data-bucket", f"{_SRC_PREFIX}/"): b"",
            ("data-bucket", f"{_SRC_PREFIX}/model/"): b"",
            ("data-bucket", f"{_SRC_PREFIX}/MLmodel"): b"m",
        })

        await stage_model_for_predictor(
            s3, _SRC_URI, bucket="data-bucket", prefix=_DEST
        )

        assert s3.written_keys() == [f"{_DEST}/MLmodel"]

    @pytest.mark.asyncio
    async def test_a_failed_copy_is_not_taken_for_an_existing_one(self, monkeypatch):
        """Only a 412 means the copy is already there."""
        s3 = _artifact(_FILES)

        async def _denied(**_request):
            raise ClientError({"Error": {"Code": "AccessDenied"}}, "CopyObject")

        monkeypatch.setattr(s3, "copy_object", _denied)
        with pytest.raises(ClientError, match="AccessDenied"):
            await stage_model_for_predictor(
                s3, _SRC_URI, bucket="data-bucket", prefix=_DEST
            )
