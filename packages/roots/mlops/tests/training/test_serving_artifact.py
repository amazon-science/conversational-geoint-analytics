"""Tests for prepare_serving_uri — the KServe xgbserver multi-file fix.

MLflow logs input_example.json + serving_input_example.json into the flat model
dir; xgbserver globs *.json as model files and crashes on >1. prepare_serving_uri
copies the dir minus those example files to a clean serving/kserve/ prefix,
written once.
"""

from __future__ import annotations

import pytest

from fangorn.roots.mlops.training.services.serving_artifact import prepare_serving_uri

from ._fake_s3 import FakeS3

_PREFIX = "mlflow/204/models/m-abc/artifacts"
_URI = f"s3://bucket/{_PREFIX}"
_SERVED = f"{_URI}/serving/kserve"
_MODEL = {"MLmodel": b"flavors: {}", "model.ubj": b"booster", "requirements.txt": b"x"}
_EXAMPLES = {"input_example.json": b"{}", "serving_input_example.json": b"{}"}


def _artifact(files: dict[str, bytes]) -> FakeS3:
    return FakeS3({("bucket", f"{_PREFIX}/{p}"): d for p, d in files.items()})


class TestPrepareServingUri:
    @pytest.mark.asyncio
    async def test_strips_example_files_and_copies_the_rest(self):
        s3 = _artifact({**_MODEL, **_EXAMPLES})

        served = await prepare_serving_uri(s3, _URI)

        assert served == _SERVED
        # MLmodel, model.ubj, requirements.txt, with their relative names, and
        # NOT the example JSONs. Copied server-side, never read.
        assert set(s3.written_keys()) == {
            f"{_PREFIX}/serving/kserve/{p}" for p in _MODEL
        }
        assert all(w["IfNoneMatch"] == "*" for w in s3.writes)
        assert not s3.reads

    @pytest.mark.asyncio
    async def test_the_copy_is_no_prefix_of_an_example_file(self):
        """KServe matches storageUri as a plain key prefix, so the copy's prefix
        must not also match serving_input_example.json."""
        served = await prepare_serving_uri(_artifact({**_MODEL, **_EXAMPLES}), _URI)
        served_prefix = served.removeprefix("s3://bucket/")
        assert not f"{_PREFIX}/serving_input_example.json".startswith(served_prefix)

    @pytest.mark.asyncio
    async def test_redeploy_writes_nothing_and_nests_nothing(self):
        """A second deploy of the same artifact must not nest serving/serving/.

        On redeploy the prefix listing also returns the serving/ subtree written
        on the first run. Those keys must be left out, or the copy would nest a
        fresh tree on every deploy and put a second model file under serving/,
        which reintroduces the glob crash.
        """
        s3 = _artifact({**_MODEL, **_EXAMPLES})
        await prepare_serving_uri(s3, _URI)
        s3.writes.clear()

        assert await prepare_serving_uri(s3, _URI) == _SERVED

        assert s3.writes and not s3.written_keys()
        assert not any("/serving/kserve/serving" in key for _, key in s3.objects)

    @pytest.mark.asyncio
    async def test_an_older_flat_serving_copy_is_left_alone(self):
        """Deploys before the write-once copy wrote serving/<file> directly."""
        s3 = _artifact({**_MODEL, **_EXAMPLES, "serving/model.ubj": b"old"})

        assert await prepare_serving_uri(s3, _URI) == _SERVED

        assert f"{_PREFIX}/serving/kserve/serving/model.ubj" not in s3.written_keys()
        assert s3.objects[("bucket", f"{_PREFIX}/serving/model.ubj")] == b"old"

    @pytest.mark.asyncio
    async def test_already_clean_dir_is_served_where_it_is(self):
        s3 = _artifact({"MLmodel": b"m", "model.joblib": b"j"})

        assert await prepare_serving_uri(s3, _URI) == _URI

        assert not s3.writes
        assert not s3.reads

    @pytest.mark.asyncio
    async def test_an_artifact_with_no_model_files_fails(self):
        """Serving the original URI instead would hand KServe nothing to load."""
        with pytest.raises(ValueError, match="No model files"):
            await prepare_serving_uri(FakeS3(), _URI)

    @pytest.mark.asyncio
    async def test_non_s3_uri_raises(self):
        with pytest.raises(ValueError, match="must be an s3:// URI"):
            await prepare_serving_uri(FakeS3(), "models:/foo/1")
