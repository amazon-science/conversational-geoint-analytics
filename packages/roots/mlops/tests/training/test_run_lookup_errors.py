"""GetRun / ListRuns tell "MLflow could not be asked" from "no such thing".

A blanket ``except Exception`` turned a timeout into "not found" and then
"access denied" — the agent was told it lacked permission for a run the server
never got to check.
"""

import os
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from fangorn.heartwood.exceptions import ErrorCode

os.environ.setdefault("ROOTS_MLOPS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_MLOPS_WARDEN_URL", "http://localhost:8010")


def _tc(workspace_id: str = "ws-1") -> AsyncMock:
    """A tool-context mock whose raise_error raises the code it was given."""
    tc = AsyncMock()
    tc.workspace_id = workspace_id
    tc.text_response = lambda text: [MagicMock(text=text)]

    def _raise(message: str, error_code: ErrorCode):
        raise RuntimeError(f"{error_code.value}: {message}")

    tc.raise_error = MagicMock(side_effect=_raise)
    return tc


def _http_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "http://mlflow/api")
    return httpx.HTTPStatusError(
        "status", request=request, response=httpx.Response(status, request=request)
    )


def _scope(module: str):
    return patch(f"fangorn.roots.mlops.training.tools.{module}.tool_scope")


async def _call_get_run(tc: AsyncMock):
    from fangorn.roots.mlops.training.tools.get_run import get_run

    with _scope("get_run") as scope:
        scope.return_value.__aenter__ = AsyncMock(return_value=tc)
        scope.return_value.__aexit__ = AsyncMock(return_value=False)
        return await get_run(MagicMock(), run_id="run-1")


async def _call_list_runs(tc: AsyncMock, experiment: str = "exp"):
    from fangorn.roots.mlops.training.tools.list_runs import list_runs

    with _scope("list_runs") as scope:
        scope.return_value.__aenter__ = AsyncMock(return_value=tc)
        scope.return_value.__aexit__ = AsyncMock(return_value=False)
        return await list_runs(MagicMock(), experiment=experiment, max_results=5)


class TestGetRun:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("failure", "code"),
        [
            (httpx.ConnectTimeout("slow"), "TIMEOUT"),
            (httpx.ConnectError("refused"), "CONNECTION_ERROR"),
            (_http_error(503), "SERVICE_UNAVAILABLE"),
            (_http_error(429), "RATE_LIMITED"),
        ],
        ids=["timeout", "refused", "503", "429"],
    )
    async def test_run_fetch_failure_uses_the_shared_roots_classification(
        self, failure, code
    ):
        tc = _tc()
        tc.mlflow.get_run = AsyncMock(side_effect=failure)

        with pytest.raises(RuntimeError, match=code):
            await _call_get_run(tc)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [401, 403, 409])
    async def test_refusal_status_is_not_retryable(self, status):
        """A refusal MLflow answered would fail again, so it is not 'unavailable'."""
        tc = _tc()
        tc.mlflow.get_run = AsyncMock(side_effect=_http_error(status))

        with pytest.raises(RuntimeError, match="INVOCATION_ERROR"):
            await _call_get_run(tc)

    @pytest.mark.asyncio
    async def test_missing_run_is_not_service_unavailable(self):
        tc = _tc()
        tc.mlflow.get_run = AsyncMock(side_effect=_http_error(404))

        with pytest.raises(RuntimeError, match="INVOCATION_ERROR: Run not found"):
            await _call_get_run(tc)

    @pytest.mark.asyncio
    async def test_experiment_transport_failure_is_not_access_denied(self):
        tc = _tc()
        tc.mlflow.get_run = AsyncMock(return_value=MagicMock(experiment_id="1"))
        tc.mlflow.get_experiment = AsyncMock(side_effect=httpx.ReadTimeout("slow"))

        with pytest.raises(RuntimeError) as raised:
            await _call_get_run(tc)

        assert "TIMEOUT" in str(raised.value)
        assert "WORKSPACE_ACCESS_DENIED" not in str(raised.value)

    @pytest.mark.asyncio
    async def test_foreign_experiment_is_still_access_denied(self):
        tc = _tc()
        tc.mlflow.get_run = AsyncMock(return_value=MagicMock(experiment_id="1"))
        exp = MagicMock()
        exp.name = "ws-other/exp"
        tc.mlflow.get_experiment = AsyncMock(return_value=exp)

        with pytest.raises(RuntimeError, match="WORKSPACE_ACCESS_DENIED"):
            await _call_get_run(tc)


class TestListRuns:
    @pytest.mark.asyncio
    async def test_numeric_lookup_transport_failure_is_connection_error(self):
        tc = _tc()
        tc.mlflow.get_experiment = AsyncMock(side_effect=httpx.ConnectError("x"))

        with pytest.raises(RuntimeError, match="CONNECTION_ERROR"):
            await _call_list_runs(tc, experiment="42")

    @pytest.mark.asyncio
    async def test_by_name_lookup_timeout_is_timeout(self):
        tc = _tc()
        tc.mlflow.get_experiment_by_name = AsyncMock(
            side_effect=httpx.ReadTimeout("slow")
        )

        with pytest.raises(RuntimeError, match="TIMEOUT"):
            await _call_list_runs(tc)

    @pytest.mark.asyncio
    async def test_unknown_experiment_is_still_not_found(self):
        tc = _tc()
        tc.mlflow.get_experiment_by_name = AsyncMock(return_value=None)

        with pytest.raises(RuntimeError, match="INVOCATION_ERROR: Experiment"):
            await _call_list_runs(tc)

    @pytest.mark.asyncio
    async def test_numeric_id_miss_falls_back_to_name_lookup(self):
        tc = _tc()
        tc.mlflow.get_experiment = AsyncMock(side_effect=_http_error(404))
        tc.mlflow.get_experiment_by_name = AsyncMock(return_value=None)

        with pytest.raises(RuntimeError, match="INVOCATION_ERROR: Experiment"):
            await _call_list_runs(tc, experiment="42")
        tc.mlflow.get_experiment_by_name.assert_awaited_once()


async def _call_get_experiment(tc: AsyncMock, experiment: str = "exp"):
    from fangorn.roots.mlops.training.tools.get_experiment import get_experiment

    with _scope("get_experiment") as scope:
        scope.return_value.__aenter__ = AsyncMock(return_value=tc)
        scope.return_value.__aexit__ = AsyncMock(return_value=False)
        return await get_experiment(MagicMock(), experiment=experiment)


class TestGetExperiment:
    @pytest.mark.asyncio
    async def test_by_name_timeout_is_not_reported_as_missing(self):
        tc = _tc()
        tc.mlflow.get_experiment_by_name = AsyncMock(
            side_effect=httpx.ReadTimeout("slow")
        )

        with pytest.raises(RuntimeError, match="TIMEOUT"):
            await _call_get_experiment(tc)

    @pytest.mark.asyncio
    async def test_numeric_lookup_connect_failure_is_not_reported_as_missing(self):
        tc = _tc()
        tc.mlflow.get_experiment = AsyncMock(side_effect=httpx.ConnectError("x"))

        with pytest.raises(RuntimeError, match="CONNECTION_ERROR"):
            await _call_get_experiment(tc, experiment="42")

    @pytest.mark.asyncio
    async def test_unknown_experiment_is_still_not_found(self):
        tc = _tc()
        tc.mlflow.get_experiment_by_name = AsyncMock(return_value=None)

        with pytest.raises(RuntimeError, match="INVOCATION_ERROR: Experiment"):
            await _call_get_experiment(tc)
