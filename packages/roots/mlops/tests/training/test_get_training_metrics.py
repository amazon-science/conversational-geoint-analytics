"""Tests for the get_training_metrics tool.

Covers the model_name -> latest registered version -> run_id -> metrics
chain, and the failure modes along that chain (no registered version, a
version with no run_id, or the run itself not found).
"""

import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

os.environ.setdefault("ROOTS_MLOPS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_MLOPS_WARDEN_URL", "http://localhost:8010")


def _tc(workspace_id: str = "ws-1") -> AsyncMock:
    """A tool-context mock with a raise_error that actually raises, matching
    the real (NoReturn) behavior so guards short-circuit in tests."""
    tc = AsyncMock()
    tc.workspace_id = workspace_id
    tc.text_response = lambda text: [MagicMock(text=text)]
    tc.raise_error = MagicMock(side_effect=RuntimeError("guard fired"))
    return tc


def _job(model_name: str) -> dict:
    """A Job in ws-1 that trains ``model_name``."""
    env = [{"name": "FANGORN_MODEL_NAME", "value": model_name}]
    return {
        "metadata": {"labels": {"fangorn.dev/workspace-id": "ws-1"}},
        "spec": {"template": {"spec": {"containers": [{"env": env}]}}},
    }


def _patch_scope():
    return patch("fangorn.roots.mlops.training.tools.get_training_metrics.tool_scope")


class TestGetTrainingMetrics:
    @pytest.mark.asyncio
    async def test_returns_metrics_for_latest_version(self):
        from fangorn.roots.mlops.training.tools.get_training_metrics import (
            get_training_metrics,
        )

        tc = _tc()
        tc.mlflow.get_latest_versions = AsyncMock(
            return_value=[MagicMock(version="1", run_id="run-1")]
        )
        tc.mlflow.get_run = AsyncMock(
            return_value=MagicMock(
                run_id="run-1",
                metrics=[
                    MagicMock(key="f1", value=0.91),
                    MagicMock(key="precision", value=0.88),
                ],
            )
        )

        with _patch_scope() as mock_scope:
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await get_training_metrics(
                MagicMock(), model_name="weather_clf", job_id=None
            )

        text = result[0].text
        assert '"run_id": "run-1"' in text
        assert '"f1": 0.91' in text
        assert '"precision": 0.88' in text
        tc.mlflow.get_run.assert_awaited_once_with("run-1")

    @pytest.mark.asyncio
    async def test_run_with_no_metrics_logged_returns_empty_dict(self):
        """A run that succeeded but logged no metrics (e.g. a script that
        registers a model without calling mlflow.log_metrics) must return
        gracefully -- an empty metrics dict and the "no metrics" note, not
        an error or a crash on an empty list."""
        from fangorn.roots.mlops.training.tools.get_training_metrics import (
            get_training_metrics,
        )

        tc = _tc()
        tc.mlflow.get_latest_versions = AsyncMock(
            return_value=[MagicMock(version="1", run_id="run-1")]
        )
        tc.mlflow.get_run = AsyncMock(
            return_value=MagicMock(run_id="run-1", metrics=[])
        )

        with _patch_scope() as mock_scope:
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await get_training_metrics(
                MagicMock(), model_name="weather_clf", job_id=None
            )

        text = result[0].text
        assert '"metrics": {}' in text
        assert "No metrics logged for this run" in text
        tc.raise_error.assert_not_called()

    @pytest.mark.asyncio
    async def test_picks_highest_version_number(self):
        from fangorn.roots.mlops.training.tools.get_training_metrics import (
            get_training_metrics,
        )

        tc = _tc()
        # Out of order and non-contiguous on purpose - must sort numerically,
        # not lexicographically ("10" < "2" as strings).
        tc.mlflow.get_latest_versions = AsyncMock(
            return_value=[
                MagicMock(version="2", run_id="run-2"),
                MagicMock(version="10", run_id="run-10"),
            ]
        )
        tc.mlflow.get_run = AsyncMock(
            return_value=MagicMock(run_id="run-10", metrics=[])
        )

        with _patch_scope() as mock_scope:
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            await get_training_metrics(
                MagicMock(), model_name="weather_clf", job_id=None
            )

        tc.mlflow.get_run.assert_awaited_once_with("run-10")

    @pytest.mark.asyncio
    async def test_no_registered_version_raises_invocation_error(self):
        from fangorn.heartwood.exceptions import ErrorCode
        from fangorn.roots.mlops.training.tools.get_training_metrics import (
            get_training_metrics,
        )

        tc = _tc()
        tc.mlflow.get_latest_versions = AsyncMock(return_value=[])

        with _patch_scope() as mock_scope:
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            with pytest.raises(RuntimeError, match="guard fired"):
                await get_training_metrics(
                    MagicMock(), model_name="weather_clf", job_id=None
                )

        msg, code = tc.raise_error.call_args[0]
        assert "No registered version" in msg
        assert code == ErrorCode.INVOCATION_ERROR

    @pytest.mark.asyncio
    async def test_version_without_run_id_raises_invocation_error(self):
        from fangorn.heartwood.exceptions import ErrorCode
        from fangorn.roots.mlops.training.tools.get_training_metrics import (
            get_training_metrics,
        )

        tc = _tc()
        tc.mlflow.get_latest_versions = AsyncMock(
            return_value=[MagicMock(version="1", run_id=None)]
        )

        with _patch_scope() as mock_scope:
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            with pytest.raises(RuntimeError, match="guard fired"):
                await get_training_metrics(
                    MagicMock(), model_name="weather_clf", job_id=None
                )

        msg, code = tc.raise_error.call_args[0]
        assert "no associated MLflow run" in msg
        assert code == ErrorCode.INVOCATION_ERROR

    @pytest.mark.asyncio
    async def test_run_not_found_raises_invocation_error(self):
        from fangorn.heartwood.exceptions import ErrorCode
        from fangorn.roots.mlops.training.tools.get_training_metrics import (
            get_training_metrics,
        )

        tc = _tc()
        tc.mlflow.get_latest_versions = AsyncMock(
            return_value=[MagicMock(version="1", run_id="run-1")]
        )
        tc.mlflow.get_run = AsyncMock(side_effect=Exception("not found"))

        with _patch_scope() as mock_scope:
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            with pytest.raises(RuntimeError, match="guard fired"):
                await get_training_metrics(
                    MagicMock(), model_name="weather_clf", job_id=None
                )

        msg, code = tc.raise_error.call_args[0]
        assert "Run not found" in msg
        assert code == ErrorCode.INVOCATION_ERROR

    @pytest.mark.asyncio
    async def test_scopes_model_name_to_workspace(self):
        from fangorn.roots.mlops.training.tools.get_training_metrics import (
            get_training_metrics,
        )

        tc = _tc(workspace_id="ws-42")
        tc.mlflow.get_latest_versions = AsyncMock(
            return_value=[MagicMock(version="1", run_id="run-1")]
        )
        tc.mlflow.get_run = AsyncMock(
            return_value=MagicMock(run_id="run-1", metrics=[])
        )

        with _patch_scope() as mock_scope:
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            await get_training_metrics(
                MagicMock(), model_name="weather_clf", job_id=None
            )

        scoped_name = tc.mlflow.get_latest_versions.call_args[0][0]
        assert scoped_name == "ws-42__weather_clf"

    @pytest.mark.asyncio
    async def test_neither_model_name_nor_job_id_raises_query_error(self):
        from fangorn.heartwood.exceptions import ErrorCode
        from fangorn.roots.mlops.training.tools.get_training_metrics import (
            get_training_metrics,
        )

        tc = _tc()

        with _patch_scope() as mock_scope:
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            with pytest.raises(RuntimeError, match="guard fired"):
                await get_training_metrics(MagicMock())

        msg, code = tc.raise_error.call_args[0]
        assert "exactly one" in msg
        assert code == ErrorCode.QUERY_ERROR

    @pytest.mark.asyncio
    async def test_both_model_name_and_job_id_raises_query_error(self):
        from fangorn.heartwood.exceptions import ErrorCode
        from fangorn.roots.mlops.training.tools.get_training_metrics import (
            get_training_metrics,
        )

        tc = _tc()

        with _patch_scope() as mock_scope:
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            with pytest.raises(RuntimeError, match="guard fired"):
                await get_training_metrics(
                    MagicMock(), model_name="weather_clf", job_id="job-1"
                )

        msg, code = tc.raise_error.call_args[0]
        assert "exactly one" in msg
        assert code == ErrorCode.QUERY_ERROR

    @pytest.mark.asyncio
    async def test_a_job_id_reads_the_run_of_the_version_that_job_registered(self):
        """Not the latest version's: another build may have registered since."""
        from fangorn.roots.mlops.training.tools.get_training_metrics import (
            get_training_metrics,
        )

        tc = _tc(workspace_id="ws-1")
        tc.jobs.get_job = AsyncMock(return_value=_job("ws-1__weather_clf"))
        tc.mlflow.get_run = AsyncMock(
            return_value=MagicMock(run_id="run-3", metrics=[])
        )
        with (
            _patch_scope() as mock_scope,
            patch(
                "fangorn.roots.mlops.training.tools.get_training_metrics.job_model_version",
                AsyncMock(return_value=MagicMock(version="3", run_id="run-3")),
            ) as lookup,
        ):
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await get_training_metrics(
                MagicMock(), model_name=None, job_id="train-job-1"
            )

        tc.jobs.get_job.assert_awaited_once_with("train-job-1")
        lookup.assert_awaited_once_with(tc.mlflow, "ws-1__weather_clf", "train-job-1")
        tc.mlflow.get_latest_versions.assert_not_awaited()
        tc.mlflow.get_run.assert_awaited_once_with("run-3")
        assert '"version": "3"' in result[0].text

    @pytest.mark.asyncio
    async def test_a_job_that_registered_nothing_raises_invocation_error(self):
        from fangorn.heartwood.exceptions import ErrorCode
        from fangorn.roots.mlops.training.tools.get_training_metrics import (
            get_training_metrics,
        )

        tc = _tc(workspace_id="ws-1")
        tc.jobs.get_job = AsyncMock(return_value=_job("ws-1__weather_clf"))
        with (
            _patch_scope() as mock_scope,
            patch(
                "fangorn.roots.mlops.training.tools.get_training_metrics.job_model_version",
                AsyncMock(return_value=None),
            ),
        ):
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)
            with pytest.raises(RuntimeError, match="guard fired"):
                await get_training_metrics(
                    MagicMock(), model_name=None, job_id="train-job-1"
                )

        msg, code = tc.raise_error.call_args[0]
        assert "No registered version found by job 'train-job-1'" in msg
        assert code == ErrorCode.INVOCATION_ERROR

    @pytest.mark.asyncio
    async def test_job_not_found_raises_invocation_error(self):
        from fangorn.heartwood.exceptions import ErrorCode
        from fangorn.roots.mlops.training.tools.get_training_metrics import (
            get_training_metrics,
        )

        tc = _tc()
        tc.jobs.get_job = AsyncMock(side_effect=Exception("404"))

        with _patch_scope() as mock_scope:
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            with pytest.raises(RuntimeError, match="guard fired"):
                await get_training_metrics(
                    MagicMock(), model_name=None, job_id="train-job-1"
                )

        msg, code = tc.raise_error.call_args[0]
        assert "Job not found" in msg
        assert code == ErrorCode.INVOCATION_ERROR

    @pytest.mark.asyncio
    async def test_job_without_model_name_raises_invocation_error(self):
        from fangorn.heartwood.exceptions import ErrorCode
        from fangorn.roots.mlops.training.tools.get_training_metrics import (
            get_training_metrics,
        )

        tc = _tc()
        tc.jobs.get_job = AsyncMock(
            return_value={
                "metadata": {"labels": {"fangorn.dev/workspace-id": "ws-1"}},
                "spec": {"template": {"spec": {"containers": [{"env": []}]}}},
            }
        )

        with _patch_scope() as mock_scope:
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            with pytest.raises(RuntimeError, match="guard fired"):
                await get_training_metrics(
                    MagicMock(), model_name=None, job_id="train-job-1"
                )

        msg, code = tc.raise_error.call_args[0]
        assert "no associated model name" in msg
        assert code == ErrorCode.INVOCATION_ERROR

    @pytest.mark.asyncio
    async def test_job_id_from_other_workspace_raises_access_denied(self):
        from mcp.shared.exceptions import McpError

        from fangorn.roots.mlops.training.tools.get_training_metrics import (
            get_training_metrics,
        )

        tc = _tc(workspace_id="ws-1")
        tc.jobs.get_job = AsyncMock(
            return_value={
                "metadata": {"labels": {"fangorn.dev/workspace-id": "ws-2"}},
                "spec": {
                    "template": {
                        "spec": {
                            "containers": [
                                {
                                    "env": [
                                        {
                                            "name": "FANGORN_MODEL_NAME",
                                            # Belongs to a different workspace.
                                            "value": "ws-2__weather_clf",
                                        }
                                    ]
                                }
                            ]
                        }
                    }
                },
            }
        )

        with _patch_scope() as mock_scope:
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            # require_job_workspace raises via raise_tool_error directly (not
            # tc.raise_error), so the real McpError propagates here before
            # any MLflow call.
            with pytest.raises(McpError, match="does not belong to workspace") as exc:
                await get_training_metrics(
                    MagicMock(), model_name=None, job_id="train-job-1"
                )

        assert "ws-2" not in str(exc.value)
        tc.mlflow.get_latest_versions.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_own_job_naming_other_workspace_model_is_denied(self):
        from mcp.shared.exceptions import McpError

        from fangorn.roots.mlops.training.tools.get_training_metrics import (
            get_training_metrics,
        )

        tc = _tc(workspace_id="ws-1")
        tc.jobs.get_job = AsyncMock(
            return_value={
                "metadata": {"labels": {"fangorn.dev/workspace-id": "ws-1"}},
                "spec": {
                    "template": {
                        "spec": {
                            "containers": [
                                {
                                    "env": [
                                        {
                                            "name": "FANGORN_MODEL_NAME",
                                            "value": "ws-2__weather_clf",
                                        }
                                    ]
                                }
                            ]
                        }
                    }
                },
            }
        )

        with _patch_scope() as mock_scope:
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            with pytest.raises(McpError, match="does not belong to workspace"):
                await get_training_metrics(
                    MagicMock(), model_name=None, job_id="train-job-1"
                )

        tc.mlflow.get_latest_versions.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_invalid_job_id_rejected_before_k8s_call(self):
        from mcp.shared.exceptions import McpError

        from fangorn.roots.mlops.training.tools.get_training_metrics import (
            get_training_metrics,
        )

        tc = _tc(workspace_id="ws-1")
        tc.jobs.get_job = AsyncMock()

        with _patch_scope() as mock_scope:
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            with pytest.raises(McpError) as exc_info:
                await get_training_metrics(
                    MagicMock(), model_name=None, job_id="../../../api/v1/pods"
                )

        assert exc_info.value.error.data == {"error_code": "VALIDATION_ERROR"}
        tc.jobs.get_job.assert_not_awaited()
