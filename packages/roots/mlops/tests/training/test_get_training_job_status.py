"""Tests for GetTrainingJobStatus tool — workspace ownership of training Jobs."""

import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from mcp.shared.exceptions import McpError

from fangorn.heartwood.mcp import raise_tool_error
from fangorn.roots.mlops.training.models import ModelVersion, Run

from ._fake_s3 import FakeS3

# Set required env vars before importing the tool module
os.environ.setdefault("ROOTS_MLOPS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_MLOPS_WARDEN_URL", "http://localhost:8010")

JOB_ID = "classify-fishing-20260604-123456"


def _failed_job(labels: dict[str, str] | None) -> dict:
    metadata: dict = {"name": JOB_ID}
    if labels is not None:
        metadata["labels"] = labels
    return {
        "metadata": metadata,
        "status": {"failed": 1, "conditions": [{"type": "Failed"}]},
    }


def _active_job() -> dict:
    return {
        "metadata": {"name": JOB_ID, "labels": {"fangorn.dev/workspace-id": "ws-1"}},
        "status": {"active": 1, "startTime": "2026-11-06T10:00:00Z"},
    }


def _pod(phase: str, **status: object) -> dict:
    return {
        "metadata": {"name": f"{JOB_ID}-abcde"},
        "status": {"phase": phase, **status},
    }


def _succeeded_job() -> dict:
    return {
        "metadata": {
            "name": JOB_ID,
            "labels": {"fangorn.dev/workspace-id": "ws-1"},
        },
        "spec": {
            "template": {
                "spec": {
                    "containers": [
                        {"env": [{"name": "FANGORN_MODEL_NAME", "value": "ws-1__fish"}]}
                    ]
                }
            }
        },
        "status": {"succeeded": 1},
    }


def _status(result: list) -> dict:
    return json.loads(result[0].text.split("\n", 1)[0])


def _make_tc(job: dict) -> AsyncMock:
    tc = AsyncMock()
    tc.workspace_id = "ws-1"
    tc.jobs = AsyncMock()
    tc.jobs.get_job = AsyncMock(return_value=job)
    tc.jobs.get_pod_logs = AsyncMock(return_value="SECRET LOG LINE")
    tc.jobs.list_pods = AsyncMock(return_value=[])
    tc.mlflow.get_run = AsyncMock(
        return_value=Run(
            run_id="run-4",
            experiment_id="1",
            status="FINISHED",
            tags={
                "fangorn.release": "abc123",
                "fangorn.python_version": "3.13.18",
                "fangorn.sklearn_version": "1.6.1",
                "fangorn.packages_sha256": "f" * 64,
            },
        )
    )
    tc.raise_error = MagicMock(side_effect=raise_tool_error)
    tc.text_response = lambda text: [MagicMock(text=text)]
    return tc


async def _call(tc: AsyncMock, job_id: str = JOB_ID) -> list:
    from fangorn.roots.mlops.training.tools.get_training_job_status import (
        get_training_job_status,
    )

    with patch(
        "fangorn.roots.mlops.training.tools.get_training_job_status.tool_scope"
    ) as scope:
        scope.return_value.__aenter__ = AsyncMock(return_value=tc)
        scope.return_value.__aexit__ = AsyncMock(return_value=False)
        return await get_training_job_status(MagicMock(), job_id=job_id)


class TestGetTrainingJobStatusOwnership:
    @pytest.mark.asyncio
    async def test_own_workspace_returns_status_and_logs(self):
        tc = _make_tc(_failed_job({"fangorn.dev/workspace-id": "ws-1"}))

        result = await _call(tc)

        assert "Failed" in result[0].text
        assert "SECRET LOG LINE" in result[0].text
        tc.jobs.get_pod_logs.assert_awaited_once_with(JOB_ID, tail=30)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "labels",
        [
            {"fangorn.dev/workspace-id": "ws-other"},
            {"fangorn.dev/workspace-id": ""},
            {"app.kubernetes.io/managed-by": "fangorn-mlops"},
            None,
        ],
        ids=["other-workspace", "empty-label", "unlabelled", "no-labels-key"],
    )
    async def test_foreign_or_unlabelled_job_is_denied(self, labels):
        tc = _make_tc(_failed_job(labels))

        with pytest.raises(McpError) as exc_info:
            await _call(tc)

        assert exc_info.value.error.data == {"error_code": "WORKSPACE_ACCESS_DENIED"}
        assert "ws-other" not in str(exc_info.value)
        tc.jobs.get_pod_logs.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_caller_without_workspace_is_denied(self):
        # "" == "" would pass a bare label comparison; the guard must refuse it.
        tc = _make_tc(_failed_job({"fangorn.dev/workspace-id": ""}))
        tc.workspace_id = ""

        with pytest.raises(McpError) as exc_info:
            await _call(tc)

        assert exc_info.value.error.data == {"error_code": "WORKSPACE_ACCESS_DENIED"}
        tc.jobs.get_pod_logs.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "job_id",
        ["../pods/x", "job,job-name!=y", "Upper-Case", "", "a" * 64, "-lead"],
    )
    async def test_invalid_job_id_rejected_before_k8s_call(self, job_id):
        tc = _make_tc(_failed_job({"fangorn.dev/workspace-id": "ws-1"}))

        with pytest.raises(McpError) as exc_info:
            await _call(tc, job_id=job_id)

        assert exc_info.value.error.data == {"error_code": "VALIDATION_ERROR"}
        tc.jobs.get_job.assert_not_awaited()


class TestAJobThatCannotBeRead:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("status_code", "error_code"),
        [(404, "TRAINING_JOB_NOT_FOUND"), (500, "INVOCATION_ERROR")],
        ids=["deleted", "api-error"],
    )
    async def test_only_a_deleted_job_is_reported_as_not_found(
        self, status_code: int, error_code: str
    ):
        request = httpx.Request("GET", f"https://k8s/apis/batch/v1/jobs/{JOB_ID}")
        tc = _make_tc(_active_job())
        tc.jobs.get_job = AsyncMock(
            side_effect=httpx.HTTPStatusError(
                "error",
                request=request,
                response=httpx.Response(status_code, request=request),
            )
        )

        with pytest.raises(McpError) as exc_info:
            await _call(tc)

        assert exc_info.value.error.data == {"error_code": error_code}


class TestAJobWhosePodHasNotStarted:
    @pytest.mark.asyncio
    async def test_a_job_whose_pod_waits_is_pending_with_the_reason(self):
        tc = _make_tc(_active_job())
        tc.jobs.list_pods = AsyncMock(
            return_value=[
                _pod(
                    "Pending",
                    conditions=[
                        {
                            "type": "PodScheduled",
                            "status": "False",
                            "reason": "Unschedulable",
                            "message": "0/1 nodes are available: 1 Insufficient cpu.",
                        }
                    ],
                )
            ]
        )

        result = await _call(tc)

        status = json.loads(result[0].text.split("\n")[0])
        assert status["status"] == "Pending"
        assert status["pending_reason"] == (
            "Unschedulable: 0/1 nodes are available: 1 Insufficient cpu."
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "list_pods",
        [
            {"return_value": [_pod("Running")]},
            {"return_value": []},
            {"side_effect": httpx.ConnectError("no API server")},
        ],
        ids=["running", "no-pod-yet", "pods-unreadable"],
    )
    async def test_otherwise_the_status_is_the_jobs(self, list_pods: dict):
        tc = _make_tc(_active_job())
        tc.jobs.list_pods = AsyncMock(**list_pods)

        result = await _call(tc)

        status = json.loads(result[0].text.split("\n")[0])
        assert status["status"] == "Running"
        assert "pending_reason" not in status


class TestGetTrainingJobStatusModel:
    """A succeeded Job reports the exact version it registered, never "latest"."""

    @pytest.mark.asyncio
    async def test_the_jobs_own_version_and_run(self):
        tc = _make_tc(_succeeded_job())
        version = ModelVersion(name="ws-1__fish", version="4", run_id="run-4")
        with patch(
            "fangorn.roots.mlops.training.tools.get_training_job_status.job_model_version",
            AsyncMock(return_value=version),
        ) as lookup:
            status = _status(await _call(tc))

        lookup.assert_awaited_once_with(tc.mlflow, "ws-1__fish", JOB_ID)
        assert status["model_uri"] == "models:/ws-1__fish/4"
        assert status["model_version"] == "4"
        assert status["run_id"] == "run-4"
        assert "model_error" not in status

    @pytest.mark.asyncio
    async def test_no_version_from_the_job_is_a_model_error(self):
        tc = _make_tc(_succeeded_job())
        with patch(
            "fangorn.roots.mlops.training.tools.get_training_job_status.job_model_version",
            AsyncMock(return_value=None),
        ):
            status = _status(await _call(tc))

        assert status["status"] == "Succeeded"
        assert "model_uri" not in status
        assert "registered_model_name" in status["model_error"]


class TestGetTrainingJobStatusEnvironment:
    """The status carries the environment the version's run recorded."""

    @pytest.mark.asyncio
    async def test_the_runs_recorded_environment(self):
        tc = _make_tc(_succeeded_job())
        version = ModelVersion(name="ws-1__fish", version="4", run_id="run-4")
        with patch(
            "fangorn.roots.mlops.training.tools.get_training_job_status.job_model_version",
            AsyncMock(return_value=version),
        ):
            status = _status(await _call(tc))

        tc.mlflow.get_run.assert_awaited_once_with("run-4")
        assert status["environment"] == {
            "release": "abc123",
            "python_version": "3.13.18",
            "sklearn_version": "1.6.1",
            "packages_sha256": "f" * 64,
        }

    @pytest.mark.asyncio
    async def test_an_unreadable_run_is_reported_not_raised(self):
        tc = _make_tc(_succeeded_job())
        tc.mlflow.get_run.side_effect = RuntimeError("mlflow down")
        version = ModelVersion(name="ws-1__fish", version="4", run_id="run-4")
        with patch(
            "fangorn.roots.mlops.training.tools.get_training_job_status.job_model_version",
            AsyncMock(return_value=version),
        ):
            status = _status(await _call(tc))

        assert status["model_uri"] == "models:/ws-1__fish/4"
        assert "environment" not in status
        assert "mlflow down" in status["environment_error"]


class TestGetTrainingJobStatusImage:
    """A succeeded Job reports the image digest its code ran in."""

    @pytest.mark.asyncio
    async def test_the_digest_its_pod_pulled(self):
        tc = _make_tc(_succeeded_job())
        main = {"name": "main", "image": "fangorn-python:dev", "imageID": "sha256:1f"}
        tc.jobs.list_pods = AsyncMock(
            return_value=[_pod("Succeeded", containerStatuses=[main])]
        )
        with patch(
            "fangorn.roots.mlops.training.tools.get_training_job_status.job_model_version",
            AsyncMock(return_value=None),
        ):
            status = _status(await _call(tc))

        assert status["training_image"] == {
            "image": "fangorn-python:dev",
            "image_id": "sha256:1f",
        }
        assert "training_image_error" not in status

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("list_pods", "error"),
        [
            ({"return_value": []}, "No pod"),
            ({"side_effect": httpx.ConnectError("no API server")}, "no API server"),
        ],
        ids=["pod-gone", "pods-unreadable"],
    )
    async def test_otherwise_says_why_and_still_reports_success(
        self, list_pods: dict, error: str
    ):
        tc = _make_tc(_succeeded_job())
        tc.jobs.list_pods = AsyncMock(**list_pods)
        with patch(
            "fangorn.roots.mlops.training.tools.get_training_job_status.job_model_version",
            AsyncMock(return_value=None),
        ):
            status = _status(await _call(tc))

        assert status["status"] == "Succeeded"
        assert "training_image" not in status
        assert error in status["training_image_error"]


_MAIN = {"name": "main", "image": "fangorn-python:dev", "imageID": "sha256:1f"}
_VERSION = ModelVersion(name="ws-1__fish", version="4", run_id="run-4")


async def _status_with(tc: AsyncMock, version: ModelVersion | None) -> dict:
    with patch(
        "fangorn.roots.mlops.training.tools.get_training_job_status.job_model_version",
        AsyncMock(return_value=version),
    ):
        return _status(await _call(tc))


HOLDOUT_KEY = f"xylem/ws-1/roots-mlops-training/holdouts/{JOB_ID}.parquet"


def _job_given_a_holdout() -> dict:
    job = _succeeded_job()
    container = job["spec"]["template"]["spec"]["containers"][0]
    container["env"].append({
        "name": "FANGORN_OUTPUT_HOLDOUT_LOCATION",
        "value": f"s3://test-bucket/{HOLDOUT_KEY}",
    })
    return job


async def _status_of(job: dict, s3_session: object) -> dict:
    tc = _make_tc(job)
    tc.s3_session = s3_session
    with patch(
        "fangorn.roots.mlops.training.tools.get_training_job_status.job_model_version",
        AsyncMock(return_value=None),
    ):
        return _status(await _call(tc))


class TestTheTrainingImageIsRecordedOnTheRun:
    """The Job and its pod are deleted an hour after it finishes; the run of the
    version it registered keeps the image."""

    @pytest.mark.asyncio
    async def test_the_versions_run_is_tagged_with_the_image_and_digest(self):
        tc = _make_tc(_succeeded_job())
        tc.jobs.list_pods = AsyncMock(
            return_value=[_pod("Succeeded", containerStatuses=[_MAIN])]
        )

        status = await _status_with(tc, _VERSION)

        tc.mlflow.set_run_tags.assert_awaited_once_with(
            "run-4",
            {
                "fangorn.training_image": "fangorn-python:dev",
                "fangorn.training_image_id": "sha256:1f",
            },
        )
        assert "training_image_record_error" not in status

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("pods", "version"),
        [([], _VERSION), ([_pod("Succeeded", containerStatuses=[_MAIN])], None)],
        ids=["no-digest", "no-version"],
    )
    async def test_nothing_is_written_without_a_digest_and_a_version(
        self, pods: list, version: ModelVersion | None
    ):
        tc = _make_tc(_succeeded_job())
        tc.jobs.list_pods = AsyncMock(return_value=pods)

        await _status_with(tc, version)

        tc.mlflow.set_run_tags.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_failed_write_is_reported_and_the_status_still_returns(self):
        tc = _make_tc(_succeeded_job())
        tc.jobs.list_pods = AsyncMock(
            return_value=[_pod("Succeeded", containerStatuses=[_MAIN])]
        )
        tc.mlflow.set_run_tags = AsyncMock(side_effect=httpx.ConnectError("down"))

        status = await _status_with(tc, _VERSION)

        assert status["status"] == "Succeeded"
        assert status["training_image"]["image_id"] == "sha256:1f"
        assert "run-4" in status["training_image_record_error"]
        assert "down" in status["training_image_record_error"]


class TestGetTrainingJobStatusHoldout:
    """A succeeded Job reports the holdout its training code wrote."""

    @pytest.mark.asyncio
    async def test_the_holdout_it_wrote(self):
        s3 = FakeS3({("test-bucket", HOLDOUT_KEY): b"PAR1rows"})

        status = await _status_of(_job_given_a_holdout(), s3)

        assert status["holdout"] == {
            "location": f"s3://test-bucket/{HOLDOUT_KEY}",
            "bytes": 8,
        }
        assert "holdout_error" not in status

    @pytest.mark.asyncio
    async def test_no_holdout_names_where_to_write_it(self):
        status = await _status_of(_job_given_a_holdout(), FakeS3())

        assert status["status"] == "Succeeded"
        assert "holdout" not in status
        assert "FANGORN_OUTPUT_HOLDOUT_LOCATION" in status["holdout_error"]

    @pytest.mark.asyncio
    async def test_an_unreadable_holdout_says_why(self):
        session = MagicMock()
        session.create_client.side_effect = RuntimeError("no credentials")

        status = await _status_of(_job_given_a_holdout(), session)

        assert status["status"] == "Succeeded"
        assert "no credentials" in status["holdout_error"]

    @pytest.mark.asyncio
    async def test_a_job_given_no_holdout_location_reports_nothing(self):
        """A Job submitted before Jobs were given one."""
        session = MagicMock()

        status = await _status_of(_succeeded_job(), session)

        assert "holdout" not in status
        assert "holdout_error" not in status
        session.create_client.assert_not_called()
