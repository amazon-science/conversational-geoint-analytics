"""Tests for the Train tool — focused on input validation at the boundary."""

import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from mcp.shared.exceptions import McpError

from fangorn.roots.mlops.training.services import training_dataset

from ._fake_s3 import FakeS3

# Set required env vars before importing the tool module.
os.environ.setdefault("ROOTS_MLOPS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_MLOPS_WARDEN_URL", "http://localhost:8010")

BUCKET = "test-bucket"
TABLE = "xylem/iceberg/ws_1/roots_weather"


def _raise(message, error_code):  # mimic tc.raise_error → raises
    raise RuntimeError(f"{error_code}: {message}")


def _submitting_tc(s3_session: object) -> AsyncMock:
    tc = AsyncMock()
    tc.workspace_id = "ws-1"
    tc.worker = MagicMock(execution_id="")
    tc.service_account = "fangorn-platform"
    tc.env_from = []
    tc.s3_session = s3_session
    tc.jobs = AsyncMock()
    tc.jobs.create_job = AsyncMock(
        return_value={"metadata": {"name": "weather-classifier-20260101-000000"}}
    )
    tc.text_response = lambda text: [MagicMock(text=text)]
    tc.raise_error = MagicMock(side_effect=_raise)
    return tc


async def _train(tc: AsyncMock, dataset: dict) -> list:
    from fangorn.roots.mlops.training.tools.train import train

    with patch("fangorn.roots.mlops.training.tools.train.tool_scope") as scope:
        scope.return_value.__aenter__ = AsyncMock(return_value=tc)
        scope.return_value.__aexit__ = AsyncMock(return_value=False)
        return await train(
            MagicMock(),
            code="print('train')",
            capability_name="weather_classifier",
            dataset=dataset,
            resources=None,
            framework="sklearn",
        )


def _run_context(tc: AsyncMock) -> dict:
    manifest = tc.jobs.create_job.await_args.args[0]
    env = manifest["spec"]["template"]["spec"]["containers"][0]["env"]
    return json.loads(
        next(e["value"] for e in env if e["name"] == "MLFLOW_RUN_CONTEXT")
    )


class TestTrainInputValidation:
    @pytest.mark.asyncio
    async def test_missing_dataset_fails_fast_without_submitting_job(self):
        """ml.train() without a dataset must raise a clear, actionable error at
        the boundary — NOT submit a Job that crashes ~30s later deep in the
        generated script with `KeyError: 'FANGORN_INPUT_TRAIN_LOCATION'` (the
        training wrapper exports inputs as FANGORN_INPUT_<NAME>_LOCATION; with no
        inputs the script's `os.environ[...]` read explodes). Observed live on
        review5 as repeated Failed training pods."""
        from fangorn.roots.mlops.training.tools.train import train

        mock_ctx = MagicMock()
        mock_tc = AsyncMock()
        mock_tc.workspace_id = "ws-1"
        mock_tc.worker = MagicMock(execution_id="exec-1")
        mock_tc.jobs = AsyncMock()
        mock_tc.jobs.create_job = AsyncMock()
        mock_tc.raise_error = MagicMock(side_effect=_raise)

        with patch("fangorn.roots.mlops.training.tools.train.tool_scope") as mock_scope:
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=mock_tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            with pytest.raises(RuntimeError, match="requires a `dataset`"):
                await train(
                    mock_ctx,
                    code="print('train')",
                    capability_name="weather_classifier",
                    dataset=None,
                    resources=None,
                    framework="sklearn",
                )

        # The guard must fire BEFORE any Job is built/submitted.
        mock_tc.jobs.create_job.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_dataset_with_empty_location_fails_fast(self):
        """A dataset dict whose `location` is missing/blank is just as fatal as
        no dataset: the wrapper exports FANGORN_INPUT_TRAIN_LOCATION="" and the
        script dies with `FileNotFoundError: ... ''`. Observed live on review5
        (weather-classifier-rf pods). The guard must catch the empty location,
        not only the absent-dataset case."""
        from fangorn.roots.mlops.training.tools.train import train

        mock_ctx = MagicMock()
        mock_tc = AsyncMock()
        mock_tc.workspace_id = "ws-1"
        mock_tc.worker = MagicMock(execution_id="exec-empty")
        mock_tc.jobs = AsyncMock()
        mock_tc.jobs.create_job = AsyncMock()
        mock_tc.raise_error = MagicMock(side_effect=_raise)

        with patch("fangorn.roots.mlops.training.tools.train.tool_scope") as mock_scope:
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=mock_tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            with pytest.raises(RuntimeError, match="non-empty `location`"):
                await train(
                    mock_ctx,
                    code="print('train')",
                    capability_name="weather_classifier",
                    dataset={"table_name": "weather"},  # no location key
                    resources=None,
                    framework="sklearn",
                )

        mock_tc.jobs.create_job.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_local_path_location_fails_fast(self):
        """A local notebook path (the /mnt/ thrash, #584) can't be read by the
        training Job pod — it shares no filesystem with the notebook. Reject it
        at the boundary and name the workspace.save fix, instead of submitting a
        Job that dies ~19 min into a retry loop with FileNotFoundError."""
        from fangorn.roots.mlops.training.tools.train import train

        mock_ctx = MagicMock()
        mock_tc = AsyncMock()
        mock_tc.workspace_id = "ws-1"
        mock_tc.worker = MagicMock(execution_id="exec-mnt")
        mock_tc.jobs = AsyncMock()
        mock_tc.jobs.create_job = AsyncMock()
        mock_tc.raise_error = MagicMock(side_effect=_raise)

        with patch("fangorn.roots.mlops.training.tools.train.tool_scope") as mock_scope:
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=mock_tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            with pytest.raises(RuntimeError, match="workspace.save"):
                await train(
                    mock_ctx,
                    code="print('train')",
                    capability_name="weather_classifier",
                    dataset={"location": "/mnt/weather_events.parquet"},
                    resources=None,
                    framework="sklearn",
                )

        mock_tc.jobs.create_job.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_bare_unresolved_id_location_fails_fast(self):
        """A bare dataset id passed as a string means the gateway never resolved
        it to an s3:// ref (dataset not found). It becomes {"location": "<id>"}
        — non-empty but not s3:// — so the empty guard misses it; the scheme
        guard must catch it before a Job is submitted (#584)."""
        from fangorn.roots.mlops.training.tools.train import train

        mock_ctx = MagicMock()
        mock_tc = AsyncMock()
        mock_tc.workspace_id = "ws-1"
        mock_tc.worker = MagicMock(execution_id="exec-bareid")
        mock_tc.jobs = AsyncMock()
        mock_tc.jobs.create_job = AsyncMock()
        mock_tc.raise_error = MagicMock(side_effect=_raise)

        with patch("fangorn.roots.mlops.training.tools.train.tool_scope") as mock_scope:
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=mock_tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            with pytest.raises(RuntimeError, match="s3://"):
                await train(
                    mock_ctx,
                    code="print('train')",
                    capability_name="weather_classifier",
                    dataset="dataset-isolation-seed-9a0f19e8",  # bare id, unresolved
                    resources=None,
                    framework="sklearn",
                )

        mock_tc.jobs.create_job.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_dataset_provided_proceeds_to_submit(self):
        """With a dataset, train wires FANGORN_INPUT_TRAIN_* and submits the
        Job — proving the new guard doesn't block the happy path."""
        from fangorn.roots.mlops.training.tools.train import train

        mock_ctx = MagicMock()
        mock_tc = AsyncMock()
        mock_tc.workspace_id = "ws-1"
        mock_tc.worker = MagicMock(execution_id="exec-2")
        mock_tc.service_account = "fangorn-platform"
        mock_tc.env_from = []
        mock_tc.jobs = AsyncMock()
        mock_tc.jobs.create_job = AsyncMock(
            return_value={"metadata": {"name": "weather-classifier-20260101-000000"}}
        )
        mock_tc.text_response = lambda text: [MagicMock(text=text)]
        mock_tc.raise_error = MagicMock(side_effect=_raise)
        mock_tc.s3_session = FakeS3({
            (BUCKET, "xylem/ws-1/weather/part-0.parquet"): b"rows"
        })

        with patch("fangorn.roots.mlops.training.tools.train.tool_scope") as mock_scope:
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=mock_tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await train(
                mock_ctx,
                code="print('train')",
                capability_name="weather_classifier",
                dataset={
                    "location": f"s3://{BUCKET}/xylem/ws-1/weather/",
                    "table_name": "weather",
                },
                resources=None,
                framework="sklearn",
            )

        mock_tc.jobs.create_job.assert_awaited_once()
        # The submitted manifest must carry the TRAIN input env the script reads.
        manifest = mock_tc.jobs.create_job.await_args.args[0]
        env = manifest["spec"]["template"]["spec"]["containers"][0]["env"]
        env_names = {e["name"] for e in env}
        assert "FANGORN_INPUT_TRAIN_LOCATION" in env_names
        assert "submitted" in result[0].text


class TestTrainingDatasetIdentity:
    """Train records what the Job reads, and every run the Job starts names it."""

    @pytest.mark.asyncio
    async def test_the_job_and_its_runs_name_the_objects_it_reads(self):
        s3 = FakeS3({
            (BUCKET, f"{TABLE}/data/a.parquet"): b"aa",
            (BUCKET, f"{TABLE}/data/b.parquet"): b"b",
            (BUCKET, f"{TABLE}/metadata/v2.metadata.json"): b"{}",
        })
        tc = _submitting_tc(s3)

        result = await _train(
            tc,
            {
                "id": "ds-9",
                "location": f"s3://{BUCKET}/{TABLE}",
                "table_format": "iceberg",
            },
        )

        dataset = json.loads(result[0].text.split("\n")[0])["dataset"]
        assert dataset["id"] == "ds-9"
        assert dataset["location"] == f"s3://{BUCKET}/{TABLE}/data/"
        assert (dataset["objects"], dataset["bytes"]) == (2, 3)
        manifest_key = f"mlops/manifests/ws-1/{dataset['manifest_sha256']}.txt"
        assert dataset["manifest_uri"] == f"s3://{BUCKET}/{manifest_key}"
        assert (BUCKET, manifest_key) in s3.objects
        run_context = _run_context(tc)
        for field, value in dataset.items():
            assert run_context[f"fangorn.dataset.{field}"] == str(value)

    @pytest.mark.asyncio
    async def test_the_job_is_given_a_holdout_location_in_its_workspace(self):
        s3 = FakeS3({(BUCKET, "xylem/ws-1/weather/part-0.parquet"): b"rows"})
        tc = _submitting_tc(s3)

        result = await _train(tc, {"location": f"s3://{BUCKET}/xylem/ws-1/weather/"})

        manifest = tc.jobs.create_job.await_args.args[0]
        job_name = manifest["metadata"]["name"]
        container = manifest["spec"]["template"]["spec"]["containers"][0]
        env = {e["name"]: e["value"] for e in container["env"]}
        expected = (
            f"s3://{BUCKET}/xylem/ws-1/roots-mlops-training/holdouts/{job_name}.parquet"
        )
        assert env["FANGORN_OUTPUT_HOLDOUT_LOCATION"] == expected
        response = json.loads(result[0].text.split("\n")[0])
        assert response["holdout_location"] == expected

    @pytest.mark.asyncio
    async def test_a_location_with_nothing_to_read_is_refused_first(self):
        tc = _submitting_tc(FakeS3())

        with pytest.raises(RuntimeError, match="QUERY_ERROR.*nothing to read"):
            await _train(tc, {"location": f"s3://{BUCKET}/xylem/ws-1/empty/"})

        tc.mlflow.ensure_registered_model.assert_not_awaited()
        tc.jobs.create_job.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_more_objects_than_a_manifest_records_are_refused(self, monkeypatch):
        monkeypatch.setattr(training_dataset, "MAX_INPUT_OBJECTS", 1)
        s3 = FakeS3({(BUCKET, f"xylem/ws-1/d/{n}.parquet"): b"x" for n in range(2)})
        tc = _submitting_tc(s3)

        with pytest.raises(RuntimeError, match="QUERY_ERROR.*more than"):
            await _train(tc, {"location": f"s3://{BUCKET}/xylem/ws-1/d/"})

        tc.jobs.create_job.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "location",
        [
            f"s3://{BUCKET}/xylem/ws-2/up/theirs.parquet",
            "s3://another-bucket/xylem/ws-1/up/d.parquet",
            f"s3://{BUCKET}/",
        ],
        ids=["another-workspace", "another-bucket", "bucket-root"],
    )
    async def test_a_location_outside_the_workspace_is_never_listed(
        self, location: str
    ):
        session = MagicMock()
        tc = _submitting_tc(session)

        with pytest.raises(McpError) as exc_info:
            await _train(tc, {"location": location})

        assert exc_info.value.error.data == {"error_code": "VALIDATION_ERROR"}
        session.create_client.assert_not_called()
        tc.jobs.create_job.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_key_a_manifest_cannot_hold_is_refused(self):
        s3 = FakeS3({(BUCKET, "xylem/ws-1/d/a\nb.parquet"): b"x"})
        tc = _submitting_tc(s3)

        with pytest.raises(RuntimeError, match="QUERY_ERROR.*line break"):
            await _train(tc, {"location": f"s3://{BUCKET}/xylem/ws-1/d/"})

        tc.jobs.create_job.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_dataset_that_cannot_be_listed_fails_the_submission(self):
        session = MagicMock()
        session.create_client.side_effect = RuntimeError("no credentials")
        tc = _submitting_tc(session)

        with pytest.raises(RuntimeError, match="INVOCATION_ERROR.*no credentials"):
            await _train(tc, {"location": f"s3://{BUCKET}/xylem/ws-1/d/"})

        tc.jobs.create_job.assert_not_awaited()
