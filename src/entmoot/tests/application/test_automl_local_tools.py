"""Tests for the automl local tool suite and its place in the verb table."""

import asyncio
import json
import threading
from typing import Any
from unittest.mock import MagicMock

import pytest

from fangorn.entmoot.application.builds import BuildRequestError
from fangorn.entmoot.application.local_tools import LocalToolHandler
from fangorn.entmoot.application.local_tools.results import ok
from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.local_tool_suites import (
    AUTOML_STATUS_INVOKE_TIMEOUT,
    AUTOML_SUITE,
)
from fangorn.entmoot.domain.models.build import (
    BUILD_STATUS_MAX_WAIT_S,
    BuildSpec,
    BuildStatus,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    SCRIPT_DENIED_TOOL_PATTERNS,
    SDKToolInvoker,
)
from fangorn.heartwood import RequestContext

CONTEXT = RequestContext(
    principal_id="u-1",
    workspace_id="ws-1",
    auth_token="t",
    scopes=["read", "write", "execute"],
)
SPEC: dict[str, Any] = {
    "objective": "Predict the weather.",
    "capability_name": "weather",
    "task_type": "classification",
    "dataset_id": "ds-1",
    "target": "weather",
    "primary_metric": "accuracy",
    "recipe": {
        "training_code": "train()",
        "input_schema": {"type": "object"},
        "output_schema": {
            "type": "object",
            "properties": {"predictions": {"type": "array"}},
        },
        "sample_input": {"temperature": 21.0},
        "description": "Predicts the weather.",
        "instructions": "Pass temperature.",
    },
}


class _Builds:
    """Records the calls a suite makes and answers with a queued build."""

    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._error = error

    async def _answer(self, verb: str, **kwargs: Any) -> BuildStatus:
        self.calls.append((verb, kwargs))
        if self._error is not None:
            raise self._error
        return BuildStatus(
            build_id="b-1", status="queued", spec=BuildSpec.model_validate(SPEC)
        )

    async def submit(self, spec: BuildSpec, context: Any, **kwargs: Any) -> Any:
        return await self._answer("submit", spec=spec, **kwargs)

    async def status(self, context: Any, **kwargs: Any) -> Any:
        return await self._answer("status", **kwargs)

    async def cancel(self, context: Any, **kwargs: Any) -> Any:
        return await self._answer("cancel", **kwargs)


def _handler(builds: Any) -> LocalToolHandler:
    return LocalToolHandler(MagicMock(), MagicMock(), builds=builds)


async def _call(handler: LocalToolHandler, verb: str, args: dict[str, Any]) -> Any:
    return await handler.invoke(
        f"entmoot-local_{verb}", args, CONTEXT, execution_id="turn-1"
    )


class TestSubmit:
    @pytest.mark.asyncio
    async def test_a_valid_spec_is_submitted_for_the_calling_turn(self) -> None:
        builds = _Builds()

        result = await _call(_handler(builds), "SubmitBuild", {"spec": SPEC})

        verb, kwargs = builds.calls[0]
        assert verb == "submit"
        assert kwargs["spec"].capability_name == "weather"
        assert kwargs["execution_id"] == "turn-1"
        body = json.loads(result.content[0].text)
        assert body["status"] == "queued"
        assert "recipe" not in body["spec"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("spec", "problem"),
        [
            (
                {**SPEC, "recipe": {**SPEC["recipe"], "input_schema": "humidity"}},
                "recipe.input_schema: Input should be a valid dictionary",
            ),
            ({**SPEC, "target": None}, "spec: Value error, missing target"),
            (
                {
                    **SPEC,
                    "recipe": {
                        **SPEC["recipe"],
                        "output_schema": {
                            "type": "object",
                            "required": ["status"],
                            "properties": {"status": {"enum": ["alert", "ok"]}},
                        },
                    },
                },
                'recipe.output_schema: callers receive {"predictions": [...]}',
            ),
        ],
        ids=["wrong-type", "missing-field", "no-predictions-envelope"],
    )
    async def test_an_invalid_spec_is_refused_with_its_problem(
        self, spec: dict[str, Any], problem: str
    ) -> None:
        builds = _Builds()

        result = await _call(_handler(builds), "SubmitBuild", {"spec": spec})

        assert result.is_error
        assert problem in result.error_message
        assert not builds.calls

    @pytest.mark.asyncio
    async def test_a_refusal_reaches_the_agent_as_its_message(self) -> None:
        builds = _Builds(BuildRequestError("Build b-0 is still in progress."))

        result = await _call(_handler(builds), "SubmitBuild", {"spec": SPEC})

        assert result.is_error
        assert result.error_message == "Build b-0 is still in progress."


class TestStatusAndCancel:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(("requested", "expected"), [(None, 0.0), ("30", 30.0)])
    async def test_the_wait_reaches_the_service_in_seconds(
        self, requested: Any, expected: float
    ) -> None:
        builds = _Builds()

        await _call(_handler(builds), "GetBuildStatus", {"wait_s": requested})

        assert builds.calls[0] == (
            "status",
            {"execution_id": "turn-1", "build_id": None, "wait_s": expected},
        )

    @pytest.mark.asyncio
    async def test_cancel_targets_the_named_build(self) -> None:
        builds = _Builds()

        await _call(_handler(builds), "CancelBuild", {"build_id": "b-1"})

        assert builds.calls[0] == (
            "cancel",
            {"execution_id": "turn-1", "build_id": "b-1"},
        )

    @pytest.mark.asyncio
    async def test_no_build_service_is_an_actionable_error(self) -> None:
        result = await _call(_handler(None), "GetBuildStatus", {})

        assert result.error_code == "SERVER_UNREACHABLE"


class TestVerbPolicy:
    def test_saved_scripts_cannot_reach_any_build_verb(self) -> None:
        assert {spec.tool for spec in AUTOML_SUITE} <= set(SCRIPT_DENIED_TOOL_PATTERNS)

    def test_the_status_wait_fits_inside_the_bridge_and_the_step(self) -> None:
        step_s = EntmootConfig().chat_sandbox_timeout_ms / 1000

        assert BUILD_STATUS_MAX_WAIT_S < AUTOML_STATUS_INVOKE_TIMEOUT < step_s

    def test_an_identical_status_poll_is_never_replayed(self) -> None:
        statuses = iter(["running", "running", "running", "completed"])

        class _Local:
            def handles(self, name: str) -> bool:
                return name == "entmoot-local_GetBuildStatus"

            async def invoke(self, *args: Any, **kwargs: Any) -> Any:
                return ok({"status": next(statuses)})

        loop = asyncio.new_event_loop()
        thread = threading.Thread(target=loop.run_forever, daemon=True)
        thread.start()
        try:
            invoker = SDKToolInvoker(
                MagicMock(), loop, request_context=CONTEXT, local_tools=_Local()
            )
            seen = [
                invoker.invoke("entmoot-local_GetBuildStatus", {})["status"]
                for _ in range(4)
            ]
        finally:
            loop.call_soon_threadsafe(loop.stop)
            thread.join(timeout=5)
            loop.close()

        assert seen == ["running", "running", "running", "completed"]
