"""Tests for job_model_version: the model version a training Job registered."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from fangorn.roots.mlops.training.models import ModelVersion, Run
from fangorn.roots.mlops.training.services.job_model import job_model_version

MODEL = "ws-1__weather"
JOB = "weather-20261111-120000"


def _mlflow(versions: dict[str, str | None], run_jobs: dict[str, str]) -> AsyncMock:
    """MLflow with ``versions`` (version → run id) and runs tagged with a job."""
    mlflow = AsyncMock()
    mlflow.search_model_versions = AsyncMock(
        return_value=[
            ModelVersion(name=MODEL, version=v, run_id=run_id)
            for v, run_id in versions.items()
        ]
    )

    async def _get_run(run_id: str) -> Run:
        tags = {"fangorn.job_id": run_jobs[run_id]} if run_id in run_jobs else {}
        return Run(run_id=run_id, experiment_id="1", status="FINISHED", tags=tags)

    mlflow.get_run = AsyncMock(side_effect=_get_run)
    return mlflow


class TestJobModelVersion:
    @pytest.mark.asyncio
    async def test_a_newer_version_from_another_job_is_skipped(self):
        """The case "latest" got wrong: another build registered after this one."""
        mlflow = _mlflow(
            {"7": "run-other", "6": "run-ours", "5": "run-old"},
            {"run-other": "other-job", "run-ours": JOB, "run-old": "old-job"},
        )

        version = await job_model_version(mlflow, MODEL, JOB)

        assert version.version == "6"
        assert version.run_id == "run-ours"

    @pytest.mark.asyncio
    async def test_of_two_versions_from_the_job_the_highest_wins(self):
        # Numeric, not lexicographic: "10" sorts before "9" as a string.
        mlflow = _mlflow({"9": "run-a", "10": "run-b"}, {"run-a": JOB, "run-b": JOB})

        version = await job_model_version(mlflow, MODEL, JOB)

        assert version.version == "10"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "versions",
        [{}, {"3": "run-other"}, {"3": None}, {"3": "run-untagged"}],
        ids=["no-versions", "other-job", "no-run", "untagged-run"],
    )
    async def test_none_when_the_job_registered_nothing(self, versions):
        mlflow = _mlflow(versions, {"run-other": "other-job"})

        assert await job_model_version(mlflow, MODEL, JOB) is None

    @pytest.mark.asyncio
    async def test_it_reads_the_newest_versions_of_the_jobs_model(self):
        mlflow = _mlflow({}, {})

        await job_model_version(mlflow, MODEL, JOB)

        (filter_string,) = mlflow.search_model_versions.await_args.args
        assert filter_string == f"name = '{MODEL}'"
        assert mlflow.search_model_versions.await_args.kwargs["order_by"] == [
            "version_number DESC"
        ]
