"""Tests for BuildRunner, driven through the real ml namespace and invoker."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from fangorn.entmoot.application.builds import BuildRunner
from fangorn.entmoot.application.local_tools.results import err, ok
from fangorn.entmoot.domain.models.build import (
    BuildCompleted,
    BuildFailed,
    BuildSpec,
    BuildStage,
    InferenceScript,
    MetricRegression,
)
from fangorn.heartwood.models.gateway import ToolContent, ToolInvocationResult
from fangorn.heartwood.utils.context import RequestContext
from fangorn.heartwood.utils.naming import MAX_CAPABILITY_NAME_LENGTH

ENDPOINT = "mlops-serve-weather-abc123"


class _Gateway:
    """Returns scripted responses per tool, repeating the last one, and records calls."""

    def __init__(self, responses: dict[str, list[Any]]) -> None:
        self._responses = responses
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def invoke_tool(
        self,
        qualified_name: str,
        arguments: dict[str, Any],
        tool_call_id: str | None = None,
    ) -> ToolInvocationResult:
        self.calls.append((qualified_name, arguments))
        queue = self._responses.get(qualified_name, [{}])
        response = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(response, str):
            return ToolInvocationResult(is_error=True, error_message=response)
        if isinstance(response, tuple):
            message, code = response
            return ToolInvocationResult(
                is_error=True, error_message=message, error_code=code
            )
        return ToolInvocationResult(
            content=[ToolContent.from_text(json.dumps(response))]
        )

    def args_of(self, tool: str) -> list[dict[str, Any]]:
        return [args for name, args in self.calls if name == tool]


class _LocalTools:
    """Serves the script verbs, recording each call and the execution id it carried."""

    def __init__(self, *, fail: bool = False) -> None:
        self._fail = fail
        self.calls: list[tuple[str, dict[str, Any], str | None]] = []

    def handles(self, qualified_name: str) -> bool:
        return qualified_name.startswith("entmoot-local_")

    async def invoke(
        self,
        qualified_name: str,
        arguments: dict[str, Any],
        context: RequestContext,
        *,
        execution_id: str | None = None,
    ) -> ToolInvocationResult:
        self.calls.append((qualified_name, arguments, execution_id))
        if self._fail:
            return err("the script store is down")
        return ok({"id": "script-1", "name": arguments.get("name"), "created": True})


SCRIPT = InferenceScript(
    code="raw = data.sources.weather(where=$params.where)",
    params={"where": "temperature > 0"},
    description="Scores weather readings.",
)


def _with_script(spec: BuildSpec) -> BuildSpec:
    recipe = spec.recipe.model_copy(update={"inference_script": SCRIPT})
    return spec.model_copy(update={"recipe": recipe})


def _trained_build_responses() -> dict[str, list[Any]]:
    return {
        "roots-mlops-training_Train": [
            {"job_id": "job-1", "model_name": "ws__weather"}
        ],
        "roots-mlops-training_GetTrainingJobStatus": [
            {"job_id": "job-1", "status": "Running"},
            {
                "job_id": "job-1",
                "status": "Succeeded",
                "model_uri": "models:/ws__weather/3",
                "model_version": "3",
                "run_id": "run-3",
            },
        ],
        "roots-mlops-training_GetTrainingMetrics": [
            {"metrics": {"accuracy": 0.9, "baseline_accuracy": 0.5}}
        ],
        "roots-mlops-training_Deploy": [
            {"capability_name": "weather", "endpoint_name": ENDPOINT, "model_name": "m"}
        ],
        "roots-mlops-kserve_GetEndpoint": [{"status": "READY", "ready": True}],
        "roots-mlops-capabilities_RegisterCapability": [
            {"capability_id": "cap-1", "discoverable": True, "created": True}
        ],
    }


def _spec(task_type: str = "classification") -> BuildSpec:
    trained = task_type != "compute"
    return BuildSpec(
        objective="Predict the weather.",
        capability_name="weather",
        task_type=task_type,
        dataset_id="ds-1" if trained else None,
        target="weather" if trained else None,
        primary_metric="accuracy" if trained else None,
        recipe={
            "training_code": "train()" if trained else None,
            "predictor_code": None if trained else "def predict(payload): ...",
            "input_schema": {"type": "object"},
            "output_schema": {"type": "object"},
            "sample_input": {"temperature": 21.0},
            "description": "Predicts the weather.",
            "instructions": "Pass temperature.",
        },
    )


async def _never() -> bool:
    return False


async def _eventually(condition: Callable[[], object], timeout_s: float = 5.0) -> None:
    """Wait for something the build thread does on its own schedule."""
    deadline = asyncio.get_running_loop().time() + timeout_s
    while not condition():
        assert asyncio.get_running_loop().time() < deadline, "condition never held"
        await asyncio.sleep(0.01)


async def _run(
    gateway: _Gateway,
    spec: BuildSpec,
    *,
    train_timeout_s: float = 60.0,
    is_cancelled: Callable[[], Awaitable[bool]] = _never,
    local_tools: _LocalTools | None = None,
) -> BuildCompleted | BuildFailed:
    # A zero deploy budget still takes one readiness check, so a ready endpoint
    # passes and a pending one fails without the test waiting.
    runner = BuildRunner(
        gateway,
        train_timeout_s=train_timeout_s,
        deploy_timeout_s=0.0,
        poll_interval_s=0.0,
        local_tools=local_tools,
    )
    context = RequestContext(principal_id="u-1", workspace_id="ws", auth_token="t")
    return await runner.run("build-1", spec, context, is_cancelled=is_cancelled)


class TestBuildRunner:
    async def test_trained_build_registers_the_model_with_its_metric(self) -> None:
        gateway = _Gateway(_trained_build_responses())

        result = await _run(gateway, _spec())

        assert result == BuildCompleted(
            build_id="build-1",
            capability_name="weather",
            capability_id="cap-1",
            endpoint_name=ENDPOINT,
            model_uri="models:/ws__weather/3",
            primary_metric="accuracy",
            metric_value=0.9,
            baseline_value=0.5,
            created=True,
        )
        assert gateway.args_of("roots-mlops-training_Deploy")[0]["model_uri"] == (
            "models:/ws__weather/3"
        )
        register = gateway.args_of("roots-mlops-capabilities_RegisterCapability")[0]
        assert register["eval_metrics"] == {"accuracy": 0.9}

    async def test_compute_build_deploys_code_without_training(self) -> None:
        gateway = _Gateway(_trained_build_responses())

        result = await _run(gateway, _spec("compute"))

        assert isinstance(result, BuildCompleted)
        assert result.model_uri is None
        assert not gateway.args_of("roots-mlops-training_Train")
        deploy = gateway.args_of("roots-mlops-training_Deploy")[0]
        assert deploy["code"] == "def predict(payload): ..."
        assert "model_uri" not in deploy

    async def test_a_spec_without_its_interface_deploys_nothing(self) -> None:
        # Submit fills a retrain's schemas from its capability; one queued
        # without them never reached that step, so the worker cannot guess.
        gateway = _Gateway(_trained_build_responses())
        spec = _spec("compute")
        recipe = spec.recipe.model_copy(update={"input_schema": None})

        result = await _run(gateway, spec.model_copy(update={"recipe": recipe}))

        assert isinstance(result, BuildFailed)
        assert result.stage is BuildStage.DEPLOY
        assert "input_schema" in result.error
        assert not gateway.args_of("roots-mlops-training_Deploy")

    async def test_failed_training_reports_the_log_tail(self) -> None:
        responses = _trained_build_responses()
        responses["roots-mlops-training_GetTrainingJobStatus"] = [
            {
                "status": "Failed",
                "error": "BackoffLimitExceeded",
                "log_tail": "KeyError",
            }
        ]
        gateway = _Gateway(responses)

        result = await _run(gateway, _spec())

        assert result == BuildFailed(
            build_id="build-1",
            stage=BuildStage.TRAIN,
            error="BackoffLimitExceeded",
            log_tail="KeyError",
        )
        assert not gateway.args_of("roots-mlops-training_Deploy")

    async def test_training_that_registered_no_model_fails_at_train(self) -> None:
        responses = _trained_build_responses()
        responses["roots-mlops-training_GetTrainingJobStatus"] = [
            {"status": "Succeeded", "model_error": "none of its MLflow runs"}
        ]
        gateway = _Gateway(responses)

        result = await _run(gateway, _spec())

        assert isinstance(result, BuildFailed)
        assert result.stage is BuildStage.TRAIN
        assert "none of its MLflow runs" in result.error
        assert not gateway.args_of("roots-mlops-training_Deploy")

    async def test_training_past_the_budget_is_cancelled(self) -> None:
        responses = _trained_build_responses()
        responses["roots-mlops-training_GetTrainingJobStatus"] = [{"status": "Running"}]
        gateway = _Gateway(responses)

        result = await _run(gateway, _spec(), train_timeout_s=0.0)

        assert isinstance(result, BuildFailed)
        assert result.stage is BuildStage.TRAIN
        assert gateway.args_of("roots-mlops-training_CancelTrainingJob") == [
            {"job_id": "job-1"}
        ]

    async def test_training_past_the_budget_says_why_its_pod_never_started(
        self,
    ) -> None:
        responses = _trained_build_responses()
        responses["roots-mlops-training_GetTrainingJobStatus"] = [
            {"status": "Pending", "pending_reason": "Unschedulable: no room"}
        ]

        result = await _run(_Gateway(responses), _spec(), train_timeout_s=0.0)

        assert isinstance(result, BuildFailed)
        assert result.error.endswith("its pod never started (Unschedulable: no room)")

    async def test_cancel_during_training_stops_the_job_and_deploys_nothing(
        self,
    ) -> None:
        checks = 0

        async def cancelled_after_submit() -> bool:
            nonlocal checks
            checks += 1
            return checks > 1

        gateway = _Gateway(_trained_build_responses())

        result = await _run(gateway, _spec(), is_cancelled=cancelled_after_submit)

        assert isinstance(result, BuildFailed)
        assert result.stage is BuildStage.TRAIN
        assert result.error == "the build was cancelled"
        assert gateway.args_of("roots-mlops-training_CancelTrainingJob") == [
            {"job_id": "job-1"}
        ]
        assert not gateway.args_of("roots-mlops-training_Deploy")

    async def test_abandoning_the_run_stops_the_build_thread(self) -> None:
        responses = _trained_build_responses()
        responses["roots-mlops-training_GetTrainingJobStatus"] = [{"status": "Running"}]
        gateway = _Gateway(responses)
        runner = BuildRunner(
            gateway, train_timeout_s=60.0, deploy_timeout_s=0.0, poll_interval_s=0.0
        )
        context = RequestContext(principal_id="u-1", workspace_id="ws", auth_token="t")
        task = asyncio.create_task(
            runner.run("build-1", _spec(), context, is_cancelled=_never)
        )
        await _eventually(lambda: gateway.args_of("roots-mlops-training_Train"))

        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task
        await _eventually(
            lambda: gateway.args_of("roots-mlops-training_CancelTrainingJob")
        )
        assert not gateway.args_of("roots-mlops-training_Deploy")

    async def test_cancel_while_the_endpoint_starts_stops_the_wait(self) -> None:
        responses = _trained_build_responses()
        responses["roots-mlops-kserve_GetEndpoint"] = [
            {"status": "PENDING", "ready": False}
        ]
        gateway = _Gateway(responses)

        async def cancelled_after_deploy() -> bool:
            return bool(gateway.args_of("roots-mlops-training_Deploy"))

        # Far longer than the test takes, so only the cancel can end the wait.
        runner = BuildRunner(
            gateway, train_timeout_s=60.0, deploy_timeout_s=5.0, poll_interval_s=0.0
        )
        context = RequestContext(principal_id="u-1", workspace_id="ws", auth_token="t")

        result = await runner.run(
            "build-1", _spec(), context, is_cancelled=cancelled_after_deploy
        )

        assert isinstance(result, BuildFailed)
        assert result.stage is BuildStage.DEPLOY
        assert result.error == "the build was cancelled"
        assert not result.cluster
        assert gateway.args_of("roots-mlops-capabilities_DeleteEndpoint") == [
            {"endpoint_name": ENDPOINT}
        ]

    async def test_missing_metric_fails_evaluation_before_deploying(self) -> None:
        responses = _trained_build_responses()
        responses["roots-mlops-training_GetTrainingMetrics"] = [
            {"metrics": {"f1": 0.8}}
        ]
        gateway = _Gateway(responses)

        result = await _run(gateway, _spec())

        assert isinstance(result, BuildFailed)
        assert result.stage is BuildStage.EVALUATE
        assert "'accuracy'" in result.error and "f1" in result.error
        assert not gateway.args_of("roots-mlops-training_Deploy")

    @pytest.mark.parametrize(
        ("metrics", "error"),
        [
            ({"accuracy": 0.5, "baseline_accuracy": 0.5}, "(0.5) does not beat"),
            ({"accuracy": 0.4, "baseline_accuracy": 0.5}, "(0.4) does not beat"),
            ({"accuracy": 0.9}, "no 'baseline_accuracy' metric"),
        ],
        ids=["ties-the-baseline", "below-the-baseline", "logs-no-baseline"],
    )
    async def test_a_model_that_does_not_beat_random_guessing_is_not_deployed(
        self, metrics: dict[str, float], error: str
    ) -> None:
        responses = _trained_build_responses()
        responses["roots-mlops-training_GetTrainingMetrics"] = [{"metrics": metrics}]
        gateway = _Gateway(responses)

        result = await _run(gateway, _spec())

        assert isinstance(result, BuildFailed)
        assert result.stage is BuildStage.EVALUATE
        assert error in result.error
        assert not gateway.args_of("roots-mlops-training_Deploy")

    @pytest.mark.parametrize(
        ("task_type", "metric", "baselined"),
        [
            ("regression", "r2", True),
            ("anomaly_detection", "anomaly_rate", False),
        ],
    )
    async def test_only_tasks_with_labels_need_a_baseline(
        self, task_type: str, metric: str, baselined: bool
    ) -> None:
        responses = _trained_build_responses()
        responses["roots-mlops-training_GetTrainingMetrics"] = [
            {"metrics": {metric: 0.8}}
        ]
        spec = _spec().model_copy(
            update={"task_type": task_type, "primary_metric": metric}
        )

        result = await _run(_Gateway(responses), spec)

        if baselined:
            assert isinstance(result, BuildFailed)
            assert f"no 'baseline_{metric}' metric" in result.error
        else:
            assert isinstance(result, BuildCompleted)
            assert result.baseline_value is None

    async def test_a_completed_build_saves_its_inference_script(self) -> None:
        local = _LocalTools()

        result = await _run(
            _Gateway(_trained_build_responses()),
            _with_script(_spec()),
            local_tools=local,
        )

        assert isinstance(result, BuildCompleted)
        assert result.inference_script_id == "script-1"
        assert result.inference_script_error is None
        [(tool, args, execution_id)] = local.calls
        assert tool == "entmoot-local_SaveScript"
        assert args["name"] == "weather-inference"
        assert args["code"] == SCRIPT.code
        assert args["params"] == SCRIPT.params
        assert execution_id == "build-1"

    async def test_a_build_that_fails_saves_no_script(self) -> None:
        local = _LocalTools()
        responses = _trained_build_responses()
        responses["roots-mlops-capabilities_RegisterCapability"] = ["smoke call failed"]

        result = await _run(
            _Gateway(responses), _with_script(_spec()), local_tools=local
        )

        assert isinstance(result, BuildFailed)
        assert local.calls == []

    @pytest.mark.parametrize("store", ["fails", "missing"])
    async def test_a_script_that_cannot_be_saved_does_not_fail_the_build(
        self, store: str
    ) -> None:
        gateway = _Gateway(_trained_build_responses())
        local = _LocalTools(fail=True) if store == "fails" else None

        result = await _run(gateway, _with_script(_spec()), local_tools=local)

        assert isinstance(result, BuildCompleted)
        assert result.inference_script_id is None
        assert result.inference_script_error
        assert not [name for name, _ in gateway.calls if "Delete" in name]

    async def test_discard_removes_the_inference_script_too(self) -> None:
        gateway = _Gateway({})
        local = _LocalTools()
        runner = BuildRunner(
            gateway, train_timeout_s=60.0, deploy_timeout_s=0.0, local_tools=local
        )
        completed = BuildCompleted(
            build_id="build-1",
            capability_name="weather",
            capability_id="cap-1",
            endpoint_name=ENDPOINT,
            created=True,
            inference_script_id="script-1",
        )
        context = RequestContext(principal_id="u-1", workspace_id="ws", auth_token="t")

        await runner.discard(completed, context)

        assert local.calls == [
            ("entmoot-local_DeleteScript", {"script_id": "script-1"}, None)
        ]
        # Deleting the capability deletes its endpoint.
        assert [name for name, _ in gateway.calls] == [
            "roots-mlops-capabilities_DeleteCapability",
        ]

    @pytest.mark.parametrize(
        ("tool", "response", "stage"),
        [
            (
                "roots-mlops-kserve_GetEndpoint",
                {"status": "PENDING", "ready": False, "status_message": "ImagePull"},
                BuildStage.DEPLOY,
            ),
            (
                "roots-mlops-capabilities_RegisterCapability",
                "smoke call did not match output_schema",
                BuildStage.REGISTER,
            ),
        ],
        ids=["endpoint-not-ready", "register-error"],
    )
    async def test_failure_after_deploy_deletes_only_the_new_endpoint(
        self, tool: str, response: dict[str, Any] | str, stage: BuildStage
    ) -> None:
        responses = _trained_build_responses()
        responses[tool] = [response]
        gateway = _Gateway(responses)

        result = await _run(gateway, _spec())

        assert isinstance(result, BuildFailed)
        assert result.stage is stage
        assert gateway.args_of("roots-mlops-capabilities_DeleteEndpoint") == [
            {"endpoint_name": ENDPOINT}
        ]
        assert not gateway.args_of("roots-mlops-capabilities_DeleteCapability")

    @pytest.mark.parametrize(
        ("tool", "response", "train_timeout_s", "cluster"),
        [
            (
                "roots-mlops-training_GetTrainingJobStatus",
                {"status": "Failed", "error": "BackoffLimitExceeded", "log_tail": "x"},
                60.0,
                False,
            ),
            (
                "roots-mlops-training_GetTrainingJobStatus",
                {"status": "Failed", "error": "Evicted"},
                60.0,
                True,
            ),
            (
                "roots-mlops-training_GetTrainingJobStatus",
                {"status": "Running"},
                0.0,
                True,
            ),
            (
                "roots-mlops-training_GetTrainingJobStatus",
                ("Training job 'job-1' does not exist.", "TRAINING_JOB_NOT_FOUND"),
                60.0,
                True,
            ),
            (
                "roots-mlops-training_GetTrainingJobStatus",
                {"status": "Succeeded", "model_error": "registered no version"},
                60.0,
                False,
            ),
            (
                "roots-mlops-training_GetTrainingMetrics",
                {"metrics": {"accuracy": 0.4, "baseline_accuracy": 0.5}},
                60.0,
                False,
            ),
            (
                "roots-mlops-kserve_GetEndpoint",
                {"ready": False, "status": "FAILED", "not_ready_cause": "unscheduled"},
                60.0,
                True,
            ),
            (
                "roots-mlops-kserve_GetEndpoint",
                {"ready": False, "status": "FAILED", "not_ready_cause": "crashed"},
                60.0,
                False,
            ),
            (
                "roots-mlops-kserve_GetEndpoint",
                {"ready": False, "status": "FAILED", "not_ready_cause": "starting"},
                60.0,
                True,
            ),
            (
                "roots-mlops-kserve_GetEndpoint",
                "roots-mlops-kserve is down",
                60.0,
                True,
            ),
            (
                "roots-mlops-capabilities_RegisterCapability",
                (
                    "Smoke test failed for 'weather' at endpoint 'e': HTTP 500",
                    "INVOCATION_ERROR",
                ),
                60.0,
                False,
            ),
            (
                "roots-mlops-capabilities_RegisterCapability",
                (
                    "Smoke test could not reach endpoint 'e' for 'weather', but its "
                    "InferenceService EXISTS (commonly a CrashLoopBackOff)",
                    "INVOCATION_ERROR",
                ),
                60.0,
                False,
            ),
            (
                "roots-mlops-capabilities_RegisterCapability",
                (
                    "Smoke test could not reach endpoint 'e', so 'weather' keeps "
                    "serving",
                    "CAPABILITY_NOT_READY",
                ),
                60.0,
                True,
            ),
        ],
        ids=[
            "train-traceback",
            "train-never-logged",
            "train-timeout",
            "train-job-deleted",
            "train-registered-no-model",
            "below-baseline",
            "predictor-never-scheduled",
            "predictor-crash-loops",
            "predictor-still-starting",
            "endpoint-status-unreadable",
            "smoke-answered-wrongly",
            "smoke-unanswered-while-crash-looping",
            "endpoint-missing",
        ],
    )
    async def test_a_failure_is_the_clusters_only_when_the_spec_never_ran(
        self,
        tool: str,
        response: dict[str, Any] | str | tuple[str, str],
        train_timeout_s: float,
        cluster: bool,
    ) -> None:
        responses = _trained_build_responses()
        responses[tool] = [response]

        result = await _run(
            _Gateway(responses), _spec(), train_timeout_s=train_timeout_s
        )

        assert isinstance(result, BuildFailed)
        assert result.cluster is cluster

    @pytest.mark.parametrize("discoverable", [True, False])
    async def test_a_retrain_completes_and_deletes_nothing(
        self, discoverable: bool
    ) -> None:
        responses = _trained_build_responses()
        responses["roots-mlops-capabilities_RegisterCapability"] = [
            {"capability_id": "cap-1", "discoverable": discoverable, "created": False}
        ]
        gateway = _Gateway(responses)

        result = await _run(gateway, _spec())

        assert isinstance(result, BuildCompleted)
        assert result.created is False
        assert not [name for name, _ in gateway.calls if "Delete" in name]

    async def test_a_retrain_whose_republish_fails_completes(self) -> None:
        responses = _trained_build_responses()
        responses["roots-mlops-capabilities_RegisterCapability"] = [
            {"capability_id": "cap-1", "discoverable": False, "created": False},
            "gateway unavailable",
        ]
        gateway = _Gateway(responses)

        result = await _run(gateway, _spec())

        assert isinstance(result, BuildCompleted)
        assert result.created is False
        assert not [name for name, _ in gateway.calls if "Delete" in name]

    @pytest.mark.parametrize(
        ("created", "deletes"),
        [
            (
                True,
                [("roots-mlops-capabilities_DeleteCapability", {"name": "weather"})],
            ),
            (False, []),
            (None, []),
        ],
        ids=["created", "retrained", "unreported"],
    )
    async def test_discard_removes_only_a_capability_the_build_created(
        self, created: bool | None, deletes: list[tuple[str, dict[str, Any]]]
    ) -> None:
        gateway = _Gateway({})
        runner = BuildRunner(gateway, train_timeout_s=60.0, deploy_timeout_s=0.0)
        completed = BuildCompleted(
            build_id="build-1",
            capability_name="weather",
            capability_id="cap-1",
            endpoint_name=ENDPOINT,
            created=created,
        )
        context = RequestContext(principal_id="u-1", workspace_id="ws", auth_token="t")

        await runner.discard(completed, context)

        assert gateway.calls == deletes

    async def test_a_capability_published_on_the_retry_is_reported_created(
        self,
    ) -> None:
        responses = _trained_build_responses()
        responses["roots-mlops-capabilities_RegisterCapability"] = [
            {"capability_id": "cap-1", "discoverable": False, "created": True},
            {"capability_id": "cap-1", "discoverable": True, "created": False},
        ]
        gateway = _Gateway(responses)

        result = await _run(gateway, _spec())

        assert isinstance(result, BuildCompleted)
        assert result.created is True

    async def test_undiscoverable_capability_is_removed_after_one_republish(
        self,
    ) -> None:
        # The republish registers the same endpoint again, so roots reports it
        # as an update.
        responses = _trained_build_responses()
        responses["roots-mlops-capabilities_RegisterCapability"] = [
            {"capability_id": "cap-1", "discoverable": False, "created": True},
            {"capability_id": "cap-1", "discoverable": False, "created": False},
        ]
        gateway = _Gateway(responses)

        result = await _run(gateway, _spec())

        assert isinstance(result, BuildFailed)
        assert result.stage is BuildStage.REGISTER
        assert len(gateway.args_of("roots-mlops-capabilities_RegisterCapability")) == 2
        deletes = [(name, args) for name, args in gateway.calls if "Delete" in name]
        assert deletes == [
            ("roots-mlops-capabilities_DeleteCapability", {"name": "weather"}),
        ]


HOLDOUT = "s3://bucket/workspaces/ws/data/mlops/holdouts/job-1.parquet"
TRAINING_IMAGE = {"image": "fangorn/training:1", "image_id": "sha256:train"}
ENVIRONMENT = {
    "release": "abc123",
    "python_version": "3.12.4",
    "sklearn_version": "1.5.2",
    "packages_sha256": "sha256:pkgs",
}
DATASET = {
    "id": "ds-1",
    "location": "s3://bucket/workspaces/ws/data/ds-1/",
    "manifest_sha256": "sha256:manifest",
    "manifest_uri": "s3://bucket/manifests/ds-1.json",
}
ARTIFACTS = {"model": {"uri": "s3://bucket/models/3/", "model_uri": "models:/m/3"}}
EVALUATION = {
    "endpoint_name": ENDPOINT,
    "holdout_location": HOLDOUT,
    "target": "weather",
    "primary_metric": "accuracy",
    "metric_value": 0.88,
    "baseline_value": 0.5,
    "rows": 40,
    "evaluated_at": "2026-11-18T10:00:00Z",
}


def _candidate(change: str = "new", **extra: Any) -> dict[str, Any]:
    return {
        "status": "candidate",
        "name": "weather",
        "capability_id": "cap-1",
        "version_id": "ver-2",
        "version": 2,
        "schema": {"hash": "h", "change": change, "reasons": []},
        "smoke_test": {"ok": True},
        "provenance_missing": [],
        **extra,
    }


def _published(**extra: Any) -> dict[str, Any]:
    return {
        "status": "published",
        "name": "weather",
        "capability_id": "cap-1",
        "version_id": "ver-2",
        "version": 2,
        "endpoint_name": ENDPOINT,
        "evaluation": EVALUATION,
        "discoverable": True,
        "published_by": "u-1",
        **extra,
    }


def _candidate_build_responses() -> dict[str, list[Any]]:
    """A trained build whose Job wrote a holdout and reported its provenance."""
    responses = _trained_build_responses()
    responses["roots-mlops-training_Train"] = [
        {"job_id": "job-1", "model_name": "ws__weather", "dataset": DATASET}
    ]
    responses["roots-mlops-training_GetTrainingJobStatus"] = [
        {
            "job_id": "job-1",
            "status": "Succeeded",
            "model_uri": "models:/ws__weather/3",
            "model_version": "3",
            "run_id": "run-3",
            "training_image": TRAINING_IMAGE,
            "environment": ENVIRONMENT,
            "holdout": {"location": HOLDOUT, "bytes": 2048},
        }
    ]
    responses["roots-mlops-training_Deploy"] = [
        {
            "capability_name": "weather",
            "endpoint_name": ENDPOINT,
            "model_name": "m",
            "kind": "tabular",
            "artifacts": ARTIFACTS,
        }
    ]
    responses["roots-mlops-capabilities_RegisterCapability"] = [_candidate()]
    responses["roots-mlops-capabilities_EvaluateCapabilityVersion"] = [
        {"name": "weather", "version": 2, "evaluation": EVALUATION}
    ]
    responses["roots-mlops-capabilities_PublishCapabilityVersion"] = [_published()]
    return responses


_DIRECT = {
    "capability_id": "cap-1",
    "discoverable": True,
    "created": True,
    "version": 1,
}


def _deletes(gateway: _Gateway) -> list[tuple[str, dict[str, Any]]]:
    return [(name, args) for name, args in gateway.calls if "Delete" in name]


class TestCandidateBuild:
    async def test_a_cancel_during_evaluation_publishes_nothing(self) -> None:
        gateway = _Gateway(_candidate_build_responses())

        async def cancelled_once_evaluated() -> bool:
            return bool(
                gateway.args_of("roots-mlops-capabilities_EvaluateCapabilityVersion")
            )

        result = await _run(gateway, _spec(), is_cancelled=cancelled_once_evaluated)

        assert isinstance(result, BuildFailed)
        assert result.stage is BuildStage.PUBLISH
        assert result.error == "the build was cancelled"
        assert not gateway.args_of("roots-mlops-capabilities_PublishCapabilityVersion")
        assert [name for name, _ in _deletes(gateway)] == [
            "roots-mlops-capabilities_DeleteEndpoint"
        ]

    async def test_registers_a_candidate_then_evaluates_and_publishes_it(
        self,
    ) -> None:
        gateway = _Gateway(_candidate_build_responses())

        result = await _run(gateway, _spec())

        assert result == BuildCompleted(
            build_id="build-1",
            capability_name="weather",
            capability_id="cap-1",
            endpoint_name=ENDPOINT,
            model_uri="models:/ws__weather/3",
            primary_metric="accuracy",
            metric_value=0.9,
            baseline_value=0.5,
            created=True,
            version=2,
            published_via="candidate",
            evaluation=EVALUATION,
            schema_change="new",
        )
        [register] = gateway.args_of("roots-mlops-capabilities_RegisterCapability")
        assert register["candidate"] is True
        assert register["eval_metrics"] == {"accuracy": 0.9}
        assert register["provenance"] == {
            "artifacts": ARTIFACTS,
            "training": {
                "run_id": "run-3",
                "model_uri": "models:/ws__weather/3",
                "training_image": TRAINING_IMAGE,
                "environment": ENVIRONMENT,
                "dataset": DATASET,
            },
        }
        assert gateway.args_of(
            "roots-mlops-capabilities_EvaluateCapabilityVersion"
        ) == [
            {
                "name": "weather",
                "version": 2,
                "holdout_location": HOLDOUT,
                "primary_metric": "accuracy",
                "target": "weather",
            }
        ]
        assert gateway.args_of("roots-mlops-capabilities_PublishCapabilityVersion") == [
            {"name": "weather", "version": 2}
        ]
        assert not _deletes(gateway)

    @pytest.mark.parametrize(
        ("previous", "worse"), [(0.95, True), (0.8, False)], ids=["worse", "better"]
    )
    async def test_a_retrain_reports_roots_comparison_without_blocking(
        self, previous: float, worse: bool
    ) -> None:
        responses = _candidate_build_responses()
        responses["roots-mlops-capabilities_RegisterCapability"] = [
            _candidate("compatible")
        ]
        responses["roots-mlops-capabilities_PublishCapabilityVersion"] = [
            _published(
                replaced={
                    "version": 1,
                    "endpoint_name": "mlops-serve-weather-old",
                    "evaluation": {**EVALUATION, "metric_value": previous},
                },
                replaced_endpoint_drain_seconds=300,
                regression={
                    "metric": "accuracy",
                    "previous": previous,
                    "current": 0.88,
                    "worse": worse,
                },
            )
        ]
        gateway = _Gateway(responses)

        result = await _run(gateway, _spec())

        assert isinstance(result, BuildCompleted)
        assert result.created is False
        assert result.schema_change == "compatible"
        assert result.replaced_version == 1
        assert result.regression == MetricRegression(
            metric="accuracy", previous=previous, current=0.88, worse=worse
        )
        assert not _deletes(gateway)

    async def test_a_retrain_whose_replaced_version_was_not_evaluated_reports_none(
        self,
    ) -> None:
        responses = _candidate_build_responses()
        responses["roots-mlops-capabilities_RegisterCapability"] = [_candidate("none")]
        responses["roots-mlops-capabilities_PublishCapabilityVersion"] = [
            _published(
                replaced={"version": 1, "endpoint_name": "e", "evaluation": None},
                regression=None,
            )
        ]

        result = await _run(_Gateway(responses), _spec())

        assert isinstance(result, BuildCompleted)
        assert result.replaced_version == 1
        assert result.regression is None

    async def test_a_breaking_change_stops_before_evaluating_and_keeps_the_old(
        self,
    ) -> None:
        responses = _candidate_build_responses()
        responses["roots-mlops-capabilities_RegisterCapability"] = [
            _candidate(
                "breaking",
                schema={
                    "hash": "h",
                    "change": "breaking",
                    "reasons": ["input property 'pressure' was removed"],
                },
            )
        ]
        gateway = _Gateway(responses)

        result = await _run(gateway, _spec())

        assert isinstance(result, BuildFailed)
        assert result.stage is BuildStage.PUBLISH
        assert result.cluster is False
        assert "input property 'pressure' was removed" in result.error
        assert "'weather_v2'" in result.error
        assert not gateway.args_of("roots-mlops-capabilities_EvaluateCapabilityVersion")
        assert not gateway.args_of("roots-mlops-capabilities_PublishCapabilityVersion")
        assert _deletes(gateway) == [
            ("roots-mlops-capabilities_DeleteEndpoint", {"endpoint_name": ENDPOINT})
        ]

    @pytest.mark.parametrize(
        ("name", "suggestion"),
        [
            ("weather_v2", "'weather_v3'"),
            (
                "w" * MAX_CAPABILITY_NAME_LENGTH,
                f"'{'w' * (MAX_CAPABILITY_NAME_LENGTH - 3)}_v2'",
            ),
        ],
        ids=["versioned", "at-the-name-limit"],
    )
    async def test_a_breaking_change_suggests_a_new_name_that_fits(
        self, name: str, suggestion: str
    ) -> None:
        responses = _candidate_build_responses()
        responses["roots-mlops-capabilities_RegisterCapability"] = [
            _candidate("breaking", name=name)
        ]

        result = await _run(
            _Gateway(responses), _spec().model_copy(update={"capability_name": name})
        )

        assert isinstance(result, BuildFailed)
        assert suggestion in result.error

    async def test_missing_provenance_is_the_platforms_and_skips_evaluation(
        self,
    ) -> None:
        responses = _candidate_build_responses()
        responses["roots-mlops-capabilities_RegisterCapability"] = [
            _candidate(provenance_missing=["serving_images", "release"])
        ]
        gateway = _Gateway(responses)

        result = await _run(gateway, _spec())

        assert isinstance(result, BuildFailed)
        assert result.stage is BuildStage.PUBLISH
        assert result.cluster is True
        assert "serving_images, release" in result.error
        assert not gateway.args_of("roots-mlops-capabilities_EvaluateCapabilityVersion")
        assert _deletes(gateway) == [
            ("roots-mlops-capabilities_DeleteEndpoint", {"endpoint_name": ENDPOINT})
        ]

    @pytest.mark.parametrize(
        ("tool", "code", "cluster"),
        [
            (
                "roots-mlops-capabilities_EvaluateCapabilityVersion",
                "VALIDATION_ERROR",
                False,
            ),
            (
                "roots-mlops-capabilities_EvaluateCapabilityVersion",
                "CAPABILITY_NOT_READY",
                True,
            ),
            (
                "roots-mlops-capabilities_PublishCapabilityVersion",
                "VALIDATION_ERROR",
                False,
            ),
            (
                "roots-mlops-capabilities_PublishCapabilityVersion",
                "CAPABILITY_NOT_READY",
                True,
            ),
        ],
        ids=[
            "evaluation-refused",
            "evaluation-endpoint-not-ready",
            "publish-refused",
            "publish-endpoint-not-ready",
        ],
    )
    async def test_a_refusal_after_registering_discards_only_the_candidate(
        self, tool: str, code: str, cluster: bool
    ) -> None:
        responses = _candidate_build_responses()
        responses["roots-mlops-capabilities_RegisterCapability"] = [
            _candidate("compatible")
        ]
        responses[tool] = [("refused", code)]
        gateway = _Gateway(responses)

        result = await _run(gateway, _spec())

        assert isinstance(result, BuildFailed)
        assert result.stage is BuildStage.PUBLISH
        assert result.cluster is cluster
        assert _deletes(gateway) == [
            ("roots-mlops-capabilities_DeleteEndpoint", {"endpoint_name": ENDPOINT})
        ]

    async def test_a_refused_candidate_registration_fails_at_register(self) -> None:
        responses = _candidate_build_responses()
        responses["roots-mlops-capabilities_RegisterCapability"] = [
            ("Smoke test failed for 'weather'", "INVOCATION_ERROR")
        ]
        gateway = _Gateway(responses)

        result = await _run(gateway, _spec())

        assert isinstance(result, BuildFailed)
        assert result.stage is BuildStage.REGISTER
        assert result.cluster is False
        assert not gateway.args_of("roots-mlops-capabilities_EvaluateCapabilityVersion")

    @pytest.mark.parametrize(
        ("republished", "completed"), [(True, True), (False, False)]
    )
    async def test_a_new_capability_the_gateway_missed_is_published_once_more(
        self, republished: bool, completed: bool
    ) -> None:
        responses = _candidate_build_responses()
        responses["roots-mlops-capabilities_PublishCapabilityVersion"] = [
            _published(discoverable=False),
            _published(discoverable=republished, already_published=True),
        ]
        gateway = _Gateway(responses)

        result = await _run(gateway, _spec())

        assert (
            len(gateway.args_of("roots-mlops-capabilities_PublishCapabilityVersion"))
            == 2
        )
        if completed:
            assert isinstance(result, BuildCompleted)
            assert result.created is True
            assert not _deletes(gateway)
        else:
            assert isinstance(result, BuildFailed)
            assert result.stage is BuildStage.PUBLISH
            assert result.cluster is True
            assert _deletes(gateway) == [
                ("roots-mlops-capabilities_DeleteCapability", {"name": "weather"})
            ]

    async def test_an_anomaly_build_is_evaluated_without_a_target(self) -> None:
        responses = _candidate_build_responses()
        responses["roots-mlops-training_GetTrainingMetrics"] = [
            {"metrics": {"anomaly_rate": 0.05}}
        ]
        spec = _spec().model_copy(
            update={"task_type": "anomaly_detection", "primary_metric": "anomaly_rate"}
        )
        gateway = _Gateway(responses)

        await _run(gateway, spec)

        [evaluate] = gateway.args_of(
            "roots-mlops-capabilities_EvaluateCapabilityVersion"
        )
        assert evaluate["primary_metric"] == "anomaly_rate"
        assert "target" not in evaluate

    @pytest.mark.parametrize("change", ["no-holdout", "compute"])
    async def test_registers_directly_when_there_is_no_holdout_to_score(
        self, change: str
    ) -> None:
        responses = _candidate_build_responses()
        responses["roots-mlops-capabilities_RegisterCapability"] = [_DIRECT]
        spec = _spec("compute") if change == "compute" else _spec()
        if change == "no-holdout":
            status = responses["roots-mlops-training_GetTrainingJobStatus"][0]
            status["holdout"] = None
            status["holdout_error"] = "the Job wrote no holdout"
        gateway = _Gateway(responses)

        result = await _run(gateway, spec)

        assert isinstance(result, BuildCompleted)
        assert result.published_via == "direct"
        assert result.version == 1
        assert result.evaluation is None
        [register] = gateway.args_of("roots-mlops-capabilities_RegisterCapability")
        assert "candidate" not in register and "provenance" not in register
        assert not gateway.args_of("roots-mlops-capabilities_EvaluateCapabilityVersion")
        assert not gateway.args_of("roots-mlops-capabilities_PublishCapabilityVersion")

    async def test_registers_directly_when_roots_refuses_an_unevaluable_candidate(
        self,
    ) -> None:
        responses = _candidate_build_responses()
        responses["roots-mlops-capabilities_RegisterCapability"] = [
            (
                "A capability whose input includes a dataset handle cannot be "
                "evaluated from a row holdout yet.",
                "CAPABILITY_NOT_EVALUABLE",
            ),
            _DIRECT,
        ]
        gateway = _Gateway(responses)

        result = await _run(gateway, _spec())

        assert isinstance(result, BuildCompleted)
        assert result.published_via == "direct"
        assert result.version == 1
        assert result.evaluation is None
        candidate, direct = gateway.args_of(
            "roots-mlops-capabilities_RegisterCapability"
        )
        assert candidate["candidate"] is True
        assert "candidate" not in direct and "provenance" not in direct
        assert not gateway.args_of("roots-mlops-capabilities_EvaluateCapabilityVersion")
        assert not gateway.args_of("roots-mlops-capabilities_PublishCapabilityVersion")
