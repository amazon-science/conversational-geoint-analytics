"""Tests for CapabilityRollbackRunner, driven through the real ml namespace and invoker."""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Callable
from typing import Any

import pytest

from fangorn.entmoot.application.capability_rollback import (
    CapabilityRollbackCancelled,
    CapabilityRollbackError,
    CapabilityRollbackRunner,
)
from fangorn.entmoot.domain.models.capability_rollback import (
    CapabilityRollbackJobPayload,
)
from fangorn.heartwood.models.gateway import ToolContent, ToolInvocationResult
from fangorn.heartwood.utils.context import RequestContext

NEW_ENDPOINT = "mlops-serve-weather-new123"
OLD_ENDPOINT = "mlops-serve-weather-old111"
CODE_URI = "s3://bucket/predictors/ws-1/weather/" + "c" * 64
CODE_SHA = "c" * 64
MODEL_URI = "models:/ws-1__weather/1"
HOLDOUT = "s3://bucket/xylem/ws-1/holdouts/job-1/holdout.parquet"
TRAINING = {
    "run_id": "run-1",
    "model_uri": MODEL_URI,
    "training_image": {"image": "trainer:1", "image_id": "sha256:t"},
    "environment": {"release": "r1", "sklearn_version": "1.6", "packages_sha256": "p"},
    "dataset": {"id": "ds-1", "manifest_sha256": "m"},
}
INFO = {
    "name": "weather",
    "endpoint_name": OLD_ENDPOINT,
    "model_name": "ws-1__weather",
    "model_ref": MODEL_URI,
    "description": "Predicts the weather.",
    "instructions": "## Invocation\nPass temperature.",
    "input_schema": {"type": "object", "properties": {"t": {"type": "number"}}},
    "output_schema": {"type": "object"},
    "dataset_ids": ["ds-1"],
    "kind": "compute",
    "sample_input": {"t": 21.0},
    "eval_metrics": None,
}
EVALUATION = {
    "endpoint_name": OLD_ENDPOINT,
    "holdout_location": HOLDOUT,
    "target": "weather",
    "primary_metric": "accuracy",
    "metric_value": 0.91,
    "rows": 200,
}
NEW_ARTIFACTS = {
    "code": {"uri": CODE_URI, "sha256": CODE_SHA},
    "model": {"uri": "s3://bucket/predictors/_models/x", "model_uri": MODEL_URI},
}


def _v1(**overrides: Any) -> dict[str, Any]:
    """A retired, model-backed version with code, an evaluation and provenance."""
    version = {
        "id": "v-1",
        "version": 1,
        "state": "retired",
        "info": copy.deepcopy(INFO),
        "evaluation": copy.deepcopy(EVALUATION),
        "provenance": {
            "artifacts": copy.deepcopy(NEW_ARTIFACTS),
            "training": copy.deepcopy(TRAINING),
            "serving_images": [
                {"container": "kserve-container", "image": "predictor:1"}
            ],
            "release": "r1",
        },
    }
    version.update(overrides)
    return version


def _v2() -> dict[str, Any]:
    return {**_v1(), "id": "v-2", "version": 2, "state": "active"}


class _Gateway:
    """Returns scripted responses per tool and records calls."""

    def __init__(self, overrides: dict[str, Any] | None = None) -> None:
        self.responses: dict[str, Any] = {
            "roots-mlops-capabilities_ListCapabilityVersions": [_v2(), _v1()],
            # Deploy echoes what it was deployed with, as roots does.
            "roots-mlops-training_Deploy": {
                "capability_name": "weather",
                "endpoint_name": NEW_ENDPOINT,
                "model_name": "ws-1__weather",
                "input_schema": INFO["input_schema"],
                "output_schema": INFO["output_schema"],
                "kind": "compute",
                "model_uri": MODEL_URI,
                "sample_input": INFO["sample_input"],
                "artifacts": NEW_ARTIFACTS,
            },
            "roots-mlops-kserve_GetEndpoint": {"status": "READY", "ready": True},
            "roots-mlops-capabilities_RegisterCapability": {
                "status": "candidate",
                "version": 3,
                "version_id": "v-3",
            },
            "roots-mlops-capabilities_EvaluateCapabilityVersion": {
                "name": "weather",
                "version": 3,
                "evaluation": {**EVALUATION, "endpoint_name": NEW_ENDPOINT},
            },
            "roots-mlops-capabilities_PublishCapabilityVersion": {
                "status": "published",
                "version": 3,
                "discoverable": True,
                "replaced": {"version": 2},
            },
            "roots-mlops-capabilities_DeleteEndpoint": {"deleted": True},
            **(overrides or {}),
        }
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def invoke_tool(
        self,
        qualified_name: str,
        arguments: dict[str, Any],
        tool_call_id: str | None = None,
    ) -> ToolInvocationResult:
        self.calls.append((qualified_name, arguments))
        response = self.responses.get(qualified_name, {})
        if isinstance(response, str):
            return ToolInvocationResult(is_error=True, error_message=response)
        return ToolInvocationResult(
            content=[ToolContent.from_text(json.dumps(response))]
        )

    def args_of(self, tool: str) -> list[dict[str, Any]]:
        return [args for name, args in self.calls if name == tool]

    def tools(self) -> list[str]:
        return [name for name, _ in self.calls]


CONTEXT = RequestContext(
    principal_id="user-1", workspace_id="ws-1", auth_token="tok", scopes=["manage"]
)


def _payload(to_version: int = 1) -> CapabilityRollbackJobPayload:
    return CapabilityRollbackJobPayload(
        execution_id="rb-1",
        workspace_id="ws-1",
        user_id="user-1",
        capability_name="weather",
        to_version=to_version,
        reason="v2 misclassifies storms",
    )


async def _eventually(condition: Callable[[], object], timeout_s: float = 5.0) -> None:
    """Wait for something the rollback thread does on its own schedule."""
    deadline = asyncio.get_running_loop().time() + timeout_s
    while not condition():
        assert asyncio.get_running_loop().time() < deadline, "condition never held"
        await asyncio.sleep(0.01)


async def _run(gateway: _Gateway, to_version: int = 1):
    runner = CapabilityRollbackRunner(
        gateway, deploy_timeout_s=30.0, poll_interval_s=0.0
    )
    return await runner.run(_payload(to_version), CONTEXT)


class TestRollback:
    @pytest.mark.asyncio
    async def test_restores_the_exact_model_and_code_as_a_new_published_version(
        self,
    ):
        gateway = _Gateway()

        result = await _run(gateway)

        [deploy] = gateway.args_of("roots-mlops-training_Deploy")
        assert "code" not in deploy
        assert (deploy["code_uri"], deploy["code_sha256"]) == (CODE_URI, CODE_SHA)
        assert deploy["model_uri"] == MODEL_URI
        assert deploy["capability_name"] == "weather"
        assert deploy["input_schema"] == INFO["input_schema"]
        assert deploy["output_schema"] == INFO["output_schema"]
        assert (deploy["kind"], deploy["sample_input"]) == ("compute", {"t": 21.0})
        [register] = gateway.args_of("roots-mlops-capabilities_RegisterCapability")
        assert register["candidate"] is True
        assert register["endpoint_name"] == NEW_ENDPOINT
        assert register["provenance"] == {
            "artifacts": NEW_ARTIFACTS,
            "training": TRAINING,
        }
        assert (register["rolled_back_from"], register["rollback_reason"]) == (
            1,
            "v2 misclassifies storms",
        )
        for field in (
            "description",
            "instructions",
            "input_schema",
            "output_schema",
            "kind",
            "sample_input",
            "dataset_ids",
        ):
            assert register[field] == INFO[field], field
        assert register["model_name"] == INFO["model_name"]
        assert register["model_ref"] == MODEL_URI
        assert "eval_metrics" not in register
        assert gateway.args_of(
            "roots-mlops-capabilities_EvaluateCapabilityVersion"
        ) == [
            {
                "name": "weather",
                "version": 3,
                "holdout_location": HOLDOUT,
                "primary_metric": "accuracy",
                "target": "weather",
            }
        ]
        assert gateway.args_of("roots-mlops-capabilities_PublishCapabilityVersion") == [
            {"name": "weather", "version": 3}
        ]
        assert "roots-mlops-capabilities_DeleteEndpoint" not in gateway.tools()
        assert result.model_dump(exclude={"duration_ms"}) == {
            "capability_name": "weather",
            "rolled_back_from": 1,
            "version": 3,
            "endpoint_name": NEW_ENDPOINT,
            "model_uri": MODEL_URI,
            "code_sha256": CODE_SHA,
            "evaluation": {**EVALUATION, "endpoint_name": NEW_ENDPOINT},
            "replaced_version": 2,
            "discoverable": True,
        }

    @pytest.mark.asyncio
    @pytest.mark.parametrize("framework", ["xgboost", "sklearn", "pytorch"])
    async def test_a_bare_model_is_deployed_with_the_framework_it_recorded(
        self, framework: str
    ):
        v1 = _v1()
        del v1["provenance"]["artifacts"]["code"]
        v1["provenance"]["artifacts"]["model"]["framework"] = framework
        gateway = _Gateway({"roots-mlops-capabilities_ListCapabilityVersions": [v1]})

        await _run(gateway)

        [deploy] = gateway.args_of("roots-mlops-training_Deploy")
        assert "code_uri" not in deploy and "code_sha256" not in deploy
        assert deploy["framework"] == framework


class TestRefusals:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("versions", "to_version", "message"),
        [
            ([_v2(), _v1()], 7, "there is no version 7"),
            ([_v1(state="candidate")], 1, "only a version that served"),
            ([_v1(state="failed")], 1, "only a version that served"),
            (
                [_v1(provenance={"artifacts": {"code": NEW_ARTIFACTS["code"]}})],
                1,
                "serves only code cannot be rolled back",
            ),
            (
                [_v1(provenance={"artifacts": NEW_ARTIFACTS})],
                1,
                "with a recorded training run",
            ),
            ([_v1(evaluation=None)], 1, "no evaluation to repeat"),
            (
                [
                    _v1(
                        provenance={
                            "artifacts": {
                                "code": {"uri": CODE_URI},
                                "model": NEW_ARTIFACTS["model"],
                            },
                            "training": TRAINING,
                        }
                    )
                ],
                1,
                "without a digest",
            ),
            (
                [
                    _v1(
                        provenance={
                            "artifacts": {"model": NEW_ARTIFACTS["model"]},
                            "training": TRAINING,
                        }
                    )
                ],
                1,
                "did not record the framework",
            ),
        ],
        ids=[
            "unknown",
            "candidate",
            "failed",
            "code-only",
            "no-training",
            "no-evaluation",
            "code-without-digest",
            "no-framework",
        ],
    )
    async def test_a_version_that_cannot_be_rebuilt_deploys_nothing(
        self, versions: list[dict[str, Any]], to_version: int, message: str
    ):
        gateway = _Gateway({
            "roots-mlops-capabilities_ListCapabilityVersions": versions
        })

        with pytest.raises(CapabilityRollbackError, match=message):
            await _run(gateway, to_version)

        assert gateway.tools() == ["roots-mlops-capabilities_ListCapabilityVersions"]

    @pytest.mark.asyncio
    async def test_an_unknown_capability_fails_cleanly(self):
        gateway = _Gateway({
            "roots-mlops-capabilities_ListCapabilityVersions": (
                "Capability 'weather' not found in this workspace."
            )
        })

        with pytest.raises(CapabilityRollbackError, match="not found"):
            await _run(gateway)

        assert gateway.tools() == ["roots-mlops-capabilities_ListCapabilityVersions"]

    @pytest.mark.asyncio
    async def test_code_that_fails_verification_deploys_nothing(self):
        gateway = _Gateway({
            "roots-mlops-training_Deploy": "The code at s3://... hashes to x, not the recorded"
        })

        with pytest.raises(CapabilityRollbackError, match="not the recorded"):
            await _run(gateway)

        assert gateway.tools()[-1] == "roots-mlops-training_Deploy"
        assert "roots-mlops-capabilities_RegisterCapability" not in gateway.tools()


class TestCleanup:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("overrides", "message"),
        [
            (
                {
                    "roots-mlops-kserve_GetEndpoint": {
                        "ready": False,
                        "status_message": "OOM",
                    }
                },
                "OOM",
            ),
            (
                {"roots-mlops-capabilities_RegisterCapability": "Smoke test failed"},
                "Smoke",
            ),
            (
                {
                    "roots-mlops-capabilities_EvaluateCapabilityVersion": "holdout unreadable"
                },
                "holdout unreadable",
            ),
            (
                {
                    "roots-mlops-capabilities_PublishCapabilityVersion": "breaking change"
                },
                "breaking change",
            ),
        ],
        ids=["not-ready", "register", "evaluate", "publish"],
    )
    async def test_a_failure_after_the_deploy_deletes_the_new_endpoint(
        self, overrides: dict[str, Any], message: str
    ):
        gateway = _Gateway(overrides)
        runner = CapabilityRollbackRunner(
            gateway, deploy_timeout_s=0.0, poll_interval_s=0.0
        )

        with pytest.raises(CapabilityRollbackError, match=message):
            await runner.run(_payload(), CONTEXT)

        assert gateway.args_of("roots-mlops-capabilities_DeleteEndpoint") == [
            {"endpoint_name": NEW_ENDPOINT}
        ]

    @pytest.mark.asyncio
    async def test_a_breaking_interface_stops_before_the_evaluation(self):
        gateway = _Gateway({
            "roots-mlops-capabilities_RegisterCapability": {
                "status": "candidate",
                "version": 3,
                "version_id": "v-3",
                "schema": {
                    "hash": "h",
                    "change": "breaking",
                    "reasons": ["output_schema changed"],
                },
            }
        })

        with pytest.raises(
            CapabilityRollbackError,
            match=r"version 1's interface differs .*\(output_schema changed\)",
        ):
            await _run(gateway)

        assert (
            "roots-mlops-capabilities_EvaluateCapabilityVersion" not in gateway.tools()
        )
        assert (
            "roots-mlops-capabilities_PublishCapabilityVersion" not in gateway.tools()
        )
        assert gateway.args_of("roots-mlops-capabilities_DeleteEndpoint") == [
            {"endpoint_name": NEW_ENDPOINT}
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("change", ["none", "compatible"])
    async def test_a_compatible_interface_is_evaluated_and_published(self, change: str):
        gateway = _Gateway({
            "roots-mlops-capabilities_RegisterCapability": {
                "status": "candidate",
                "version": 3,
                "version_id": "v-3",
                "schema": {"hash": "h", "change": change, "reasons": []},
            }
        })

        result = await _run(gateway)

        assert result.version == 3
        assert "roots-mlops-capabilities_DeleteEndpoint" not in gateway.tools()

    @pytest.mark.asyncio
    async def test_a_cleanup_that_fails_still_reports_the_first_failure(self):
        gateway = _Gateway({
            "roots-mlops-capabilities_PublishCapabilityVersion": "breaking change",
            "roots-mlops-capabilities_DeleteEndpoint": "kserve unreachable",
        })

        with pytest.raises(CapabilityRollbackError, match="breaking change"):
            await _run(gateway)


class TestCancellation:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("checks_before_cancel", "called", "not_called", "deleted"),
        [
            (0, [], ["roots-mlops-training_Deploy"], []),
            (
                1,
                ["roots-mlops-training_Deploy"],
                ["roots-mlops-capabilities_RegisterCapability"],
                [NEW_ENDPOINT],
            ),
            (
                2,
                [
                    "roots-mlops-capabilities_RegisterCapability",
                    "roots-mlops-capabilities_EvaluateCapabilityVersion",
                ],
                ["roots-mlops-capabilities_PublishCapabilityVersion"],
                [NEW_ENDPOINT],
            ),
        ],
        ids=["before-deploy", "before-register", "before-publish"],
    )
    async def test_a_cancelled_rollback_publishes_nothing_and_leaves_nothing(
        self, checks_before_cancel, called, not_called, deleted
    ):
        gateway = _Gateway()
        checks = 0

        async def is_cancelled() -> bool:
            nonlocal checks
            checks += 1
            return checks > checks_before_cancel

        runner = CapabilityRollbackRunner(
            gateway, deploy_timeout_s=30.0, poll_interval_s=0.0
        )

        with pytest.raises(CapabilityRollbackCancelled):
            await runner.run(_payload(), CONTEXT, is_cancelled=is_cancelled)

        for tool in called:
            assert gateway.args_of(tool), tool
        for tool in not_called:
            assert not gateway.args_of(tool), tool
        assert [
            a["endpoint_name"]
            for a in gateway.args_of("roots-mlops-capabilities_DeleteEndpoint")
        ] == deleted

    @pytest.mark.asyncio
    async def test_a_cancel_while_the_endpoint_starts_stops_the_wait(self):
        gateway = _Gateway({
            "roots-mlops-kserve_GetEndpoint": {"status": "PENDING", "ready": False}
        })

        async def is_cancelled() -> bool:
            return bool(gateway.args_of("roots-mlops-training_Deploy"))

        # Far longer than the test takes, so only the cancel can end the wait.
        runner = CapabilityRollbackRunner(
            gateway, deploy_timeout_s=5.0, poll_interval_s=0.0
        )

        with pytest.raises(CapabilityRollbackCancelled, match="the registration"):
            await runner.run(_payload(), CONTEXT, is_cancelled=is_cancelled)

        assert "roots-mlops-capabilities_RegisterCapability" not in gateway.tools()
        assert gateway.args_of("roots-mlops-capabilities_DeleteEndpoint") == [
            {"endpoint_name": NEW_ENDPOINT}
        ]

    @pytest.mark.asyncio
    async def test_abandoning_the_run_stops_the_thread_before_it_publishes(self):
        gateway = _Gateway({
            "roots-mlops-kserve_GetEndpoint": {"status": "PENDING", "ready": False}
        })
        runner = CapabilityRollbackRunner(
            gateway, deploy_timeout_s=5.0, poll_interval_s=0.01
        )
        task = asyncio.create_task(runner.run(_payload(), CONTEXT))
        await _eventually(lambda: gateway.args_of("roots-mlops-kserve_GetEndpoint"))

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # A thread that carried on would now see the endpoint ready and publish.
        gateway.responses["roots-mlops-kserve_GetEndpoint"] = {
            "status": "READY",
            "ready": True,
        }

        await _eventually(
            lambda: gateway.args_of("roots-mlops-capabilities_DeleteEndpoint")
        )
        assert "roots-mlops-capabilities_RegisterCapability" not in gateway.tools()
        assert (
            "roots-mlops-capabilities_PublishCapabilityVersion" not in gateway.tools()
        )
