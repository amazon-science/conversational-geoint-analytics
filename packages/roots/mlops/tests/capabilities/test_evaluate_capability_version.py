"""EvaluateCapabilityVersion handler tests."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import numpy as np
import pandas as pd
import pytest
from mcp.shared.exceptions import McpError

from fangorn.heartwood.enums import CapabilityKind
from fangorn.heartwood.mcp import WorkerContext

WORKSPACE_ID = "ws-evaluation"
HOLDOUT = "s3://bucket/xylem/ws-evaluation/roots-mlops-training/holdouts/job.parquet"
INPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "temperature": {"type": "number"},
        "humidity": {"type": "number"},
    },
    "x-fangorn-feature-order": ["temperature", "humidity"],
}


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ROOTS_CAPABILITIES_POSTGRES_DSN", "postgresql://u@h/db")
    monkeypatch.setenv("ROOTS_CAPABILITIES_WARDEN_URL", "http://warden:8010")


def _candidate(
    *,
    evaluation: Any = None,
    state: str = "candidate",
    kind: CapabilityKind = CapabilityKind.TABULAR,
    input_schema: dict[str, Any] | None = None,
) -> Any:
    from fangorn.heartwood.models import CapabilityInfo
    from fangorn.roots.mlops.capabilities.store import CapabilityVersion, VersionState

    return CapabilityVersion(
        id="version-id",
        capability_id="capability-id",
        version=2,
        state=VersionState(state),
        info=CapabilityInfo(
            name="weather",
            endpoint_name="weather-candidate",
            model_name="weather-model",
            description="Forecast weather.",
            instructions="Pass weather observations.",
            input_schema=input_schema or INPUT_SCHEMA,
            output_schema={},
            kind=kind,
        ),
        evaluation=evaluation,
    )


async def _evaluate(
    monkeypatch: pytest.MonkeyPatch,
    *,
    candidate: Any,
    frame: pd.DataFrame | None = None,
    responses: list[dict[str, Any]] | None = None,
    target: str | None = "weather",
    primary_metric: str = "accuracy",
    holdout_location: str = HOLDOUT,
    verifier_error: Exception | None = None,
    calls: list[dict[str, Any]] | None = None,
    batch_size: int = 2,
    max_rows: int = 10_000,
    read_error: Exception | None = None,
    predict_error: Exception | None = None,
) -> tuple[dict[str, Any], SimpleNamespace, list[dict[str, Any]]]:
    from fangorn.roots.mlops.capabilities.app import app
    from fangorn.roots.mlops.capabilities.store import CapabilityEvaluation
    from fangorn.roots.mlops.capabilities.tools import (
        evaluate_capability_version as tool,
    )

    recorded: list[CapabilityEvaluation] = []
    store = MagicMock(get_version=AsyncMock(return_value=candidate))

    async def record_evaluation(*args: Any) -> Any:
        evaluation = args[-1]
        recorded.append(evaluation)
        return candidate.model_copy(
            update={
                "evaluation": evaluation.model_copy(
                    update={"evaluated_at": "2026-11-17T12:00:00+00:00"}
                )
            }
        )

    store.record_evaluation = AsyncMock(side_effect=record_evaluation)
    mocks = SimpleNamespace(
        store=store,
        predict=MagicMock(),
        verifier=MagicMock(verify_belongs_to=AsyncMock(side_effect=verifier_error)),
        xylem=MagicMock(),
    )
    app.state.store = mocks.store
    app.state.predict = mocks.predict
    app.state.verifier = mocks.verifier
    app.state.xylem_refresh = mocks.xylem
    monkeypatch.setattr(
        tool,
        "config",
        SimpleNamespace(
            s3_bucket="bucket",
            data_prefix="xylem",
            invoke_ready_timeout=0.0,
            invoke_poll_interval=0.1,
            evaluation_batch_size=batch_size,
            evaluation_max_rows=max_rows,
        ),
    )
    monkeypatch.setattr(
        tool,
        "_read_holdout",
        AsyncMock(
            side_effect=read_error,
            return_value=(
                frame
                if frame is not None
                else pd.DataFrame({
                    "temperature": [17.0, 19.0],
                    "humidity": [0.2, 0.8],
                    "weather": ["clear", "rain"],
                })
            ),
        ),
    )
    requests = calls if calls is not None else []
    queued = iter(responses or [{"predictions": ["clear", "rain"]}])

    async def predict_until_ready(**kwargs: Any) -> dict[str, Any]:
        requests.append(kwargs)
        if predict_error is not None:
            raise predict_error
        return next(queued)

    monkeypatch.setattr(tool, "predict_until_ready", predict_until_ready)
    request_context = MagicMock(workspace_id=WORKSPACE_ID)
    request_context.to_headers.return_value = {}
    worker = WorkerContext(
        workspace_id=WORKSPACE_ID,
        tool_call_id="tool-call",
        request_context=request_context,
    )
    with patch("fangorn.heartwood.mcp.tool.get_worker_context", return_value=worker):
        result = await tool.evaluate_capability_version(
            ctx=MagicMock(),
            name="weather",
            version=2,
            holdout_location=holdout_location,
            primary_metric=primary_metric,
            target=target,
        )
    return json.loads(result[0].text), mocks, requests


class TestEvaluateCapabilityVersion:
    async def test_scores_holdout_rows_in_one_bounded_batch(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        body, mocks, requests = await _evaluate(monkeypatch, candidate=_candidate())

        evaluation = body["evaluation"]
        assert (body["name"], body["version"]) == ("weather", 2)
        assert (evaluation["metric_value"], evaluation["baseline_value"]) == (
            1.0,
            1.0,
        )
        assert evaluation["rows"] == 2
        assert evaluation["endpoint_name"] == "weather-candidate"
        mocks.verifier.verify_belongs_to.assert_awaited_once_with(
            "weather-candidate", WORKSPACE_ID
        )
        assert [request["body"] for request in requests] == [
            {
                "instances": [
                    {"temperature": [17.0], "humidity": [0.2]},
                    {"temperature": [19.0], "humidity": [0.8]},
                ]
            }
        ]
        assert mocks.store.record_evaluation.await_args.args[:3] == (
            WORKSPACE_ID,
            "weather",
            2,
        )

    async def test_uses_multiple_batches_without_reordering_predictions(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        frame = pd.DataFrame({
            "temperature": [17.0, 19.0, 21.0],
            "humidity": [0.2, 0.8, 0.3],
            "weather": ["clear", "rain", "storm"],
        })
        body, _, requests = await _evaluate(
            monkeypatch,
            candidate=_candidate(),
            frame=frame,
            batch_size=2,
            responses=[
                {"predictions": ["clear", "rain"]},
                {"predictions": ["storm"]},
            ],
        )

        assert body["evaluation"]["metric_value"] == 1.0
        assert body["evaluation"]["rows"] == 3
        assert [len(request["body"]["instances"]) for request in requests] == [2, 1]
        assert requests[1]["body"]["instances"] == [
            {"temperature": [21.0], "humidity": [0.3]}
        ]

    async def test_reads_a_code_endpoints_per_row_batch_answer(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The predictor harness answers a batch with each row's own response."""
        body, _, _ = await _evaluate(
            monkeypatch,
            candidate=_candidate(),
            responses=[
                {"predictions": [{"predictions": ["clear"]}, {"predictions": ["rain"]}]}
            ],
        )

        assert body["evaluation"]["metric_value"] == 1.0

    @pytest.mark.parametrize(
        "response",
        [
            {"predictions": ["clear"]},
            {"predictions": [{"label": "clear"}, {"label": "rain"}]},
            {"outputs": ["clear", "rain"]},
        ],
        ids=["too-few", "not-scalar", "no-predictions"],
    )
    async def test_refuses_a_batch_answer_that_does_not_match_its_rows(
        self, monkeypatch: pytest.MonkeyPatch, response: dict[str, Any]
    ) -> None:
        from fangorn.roots.mlops.capabilities.app import app

        with pytest.raises(McpError) as raised:
            await _evaluate(monkeypatch, candidate=_candidate(), responses=[response])

        assert (
            json.loads(raised.value.error.message)["error_code"] == "VALIDATION_ERROR"
        )
        app.state.store.record_evaluation.assert_not_awaited()

    async def test_refuses_batches_whose_counts_only_agree_in_total(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A short batch then a long one would shift every later prediction."""
        from fangorn.roots.mlops.capabilities.app import app

        frame = pd.DataFrame({
            "temperature": [17.0, 19.0, 21.0],
            "humidity": [0.2, 0.8, 0.3],
            "weather": ["clear", "rain", "storm"],
        })

        with pytest.raises(McpError) as raised:
            await _evaluate(
                monkeypatch,
                candidate=_candidate(),
                frame=frame,
                batch_size=2,
                responses=[
                    {"predictions": ["clear"]},
                    {"predictions": ["rain", "storm"]},
                ],
            )

        assert (
            json.loads(raised.value.error.message)["error_code"] == "VALIDATION_ERROR"
        )
        app.state.store.record_evaluation.assert_not_awaited()

    async def test_refuses_an_oversized_holdout_before_predicting(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        frame = pd.DataFrame({
            "temperature": [17.0, 19.0, 21.0],
            "humidity": [0.2, 0.8, 0.3],
            "weather": ["clear", "rain", "storm"],
        })
        calls: list[dict[str, Any]] = []

        with pytest.raises(McpError) as raised:
            await _evaluate(
                monkeypatch,
                candidate=_candidate(),
                frame=frame,
                max_rows=2,
                calls=calls,
            )

        assert (
            json.loads(raised.value.error.message)["error_code"] == "VALIDATION_ERROR"
        )
        assert calls == []

    async def test_returns_the_matching_immutable_evaluation_without_predicting(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from fangorn.roots.mlops.capabilities.store import CapabilityEvaluation

        existing = CapabilityEvaluation(
            endpoint_name="weather-candidate",
            holdout_location=HOLDOUT,
            target="weather",
            primary_metric="accuracy",
            metric_value=0.9,
            baseline_value=0.5,
            rows=10,
            evaluated_at="2026-11-17T12:00:00+00:00",
        )
        body, mocks, requests = await _evaluate(
            monkeypatch, candidate=_candidate(evaluation=existing)
        )

        assert body["evaluation"] == existing.model_dump(mode="json")
        assert requests == []
        mocks.store.record_evaluation.assert_not_awaited()

    @pytest.mark.parametrize(
        ("state", "error_code"),
        [("active", "VALIDATION_ERROR"), ("failed", "VALIDATION_ERROR")],
    )
    async def test_refuses_a_version_that_is_not_a_candidate(
        self, monkeypatch: pytest.MonkeyPatch, state: str, error_code: str
    ) -> None:
        with pytest.raises(McpError) as raised:
            await _evaluate(monkeypatch, candidate=_candidate(state=state))

        assert json.loads(raised.value.error.message)["error_code"] == error_code

    async def test_refuses_a_location_that_is_not_a_training_holdout(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with pytest.raises(McpError) as raised:
            await _evaluate(
                monkeypatch,
                candidate=_candidate(),
                holdout_location="s3://bucket/xylem/ws-evaluation/data/weather.parquet",
            )

        from fangorn.roots.mlops.capabilities.app import app

        assert (
            json.loads(raised.value.error.message)["error_code"] == "VALIDATION_ERROR"
        )
        app.state.store.get_version.assert_not_awaited()

    async def test_refuses_an_endpoint_outside_the_workspace(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from fangorn.roots.mlops.capabilities.clients import EndpointVerificationError

        with pytest.raises(McpError) as raised:
            await _evaluate(
                monkeypatch,
                candidate=_candidate(),
                verifier_error=EndpointVerificationError("wrong workspace"),
            )

        assert (
            json.loads(raised.value.error.message)["error_code"]
            == "WORKSPACE_ACCESS_DENIED"
        )

    async def test_refuses_an_unsupported_metric_before_predicting(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[dict[str, Any]] = []

        with pytest.raises(McpError) as raised:
            await _evaluate(
                monkeypatch,
                candidate=_candidate(),
                primary_metric="precision",
                calls=calls,
            )

        assert (
            json.loads(raised.value.error.message)["error_code"] == "VALIDATION_ERROR"
        )
        assert calls == []


COMPUTE_SCHEMA = {
    "type": "object",
    "properties": {
        "temperature": {"type": "number"},
        "humidity": {"type": "number"},
        "station": {"type": "string"},
    },
    "required": ["temperature", "humidity"],
}


class TestComputeCandidates:
    async def test_sends_each_row_as_a_caller_would_and_reads_per_row_answers(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Compute rows go unwrapped; the optional input the holdout lacks is left out."""
        body, _, requests = await _evaluate(
            monkeypatch,
            candidate=_candidate(
                kind=CapabilityKind.COMPUTE, input_schema=COMPUTE_SCHEMA
            ),
            responses=[
                {"predictions": [{"predictions": ["clear"]}, {"predictions": ["rain"]}]}
            ],
        )

        assert body["evaluation"]["metric_value"] == 1.0
        assert [request["body"] for request in requests] == [
            {
                "instances": [
                    {"temperature": 17.0, "humidity": 0.2},
                    {"temperature": 19.0, "humidity": 0.8},
                ]
            }
        ]

    async def test_sends_an_array_column_as_a_json_list(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        schema = {
            "type": "object",
            "properties": {"signal": {"type": "array", "items": {"type": "number"}}},
            "required": ["signal"],
        }
        frame = pd.DataFrame({
            "signal": [np.array([1.0, 2.0]), np.array([3.0])],
            "weather": ["clear", "rain"],
        })

        _, _, requests = await _evaluate(
            monkeypatch,
            candidate=_candidate(kind=CapabilityKind.COMPUTE, input_schema=schema),
            frame=frame,
        )

        instances = requests[0]["body"]["instances"]
        assert instances == [{"signal": [1.0, 2.0]}, {"signal": [3.0]}]
        assert json.loads(json.dumps(requests[0]["body"])) == requests[0]["body"]

    @pytest.mark.parametrize(
        ("kind", "input_schema", "frame"),
        [
            (
                CapabilityKind.COMPUTE,
                COMPUTE_SCHEMA,
                pd.DataFrame({"temperature": [17.0], "weather": ["clear"]}),
            ),
            (
                CapabilityKind.TABULAR,
                INPUT_SCHEMA,
                pd.DataFrame({"temperature": [17.0], "weather": ["clear"]}),
            ),
        ],
        ids=["compute-required", "tabular-any-declared"],
    )
    async def test_refuses_a_holdout_missing_an_input_it_must_send(
        self,
        monkeypatch: pytest.MonkeyPatch,
        kind: CapabilityKind,
        input_schema: dict[str, Any],
        frame: pd.DataFrame,
    ) -> None:
        calls: list[dict[str, Any]] = []

        with pytest.raises(McpError) as raised:
            await _evaluate(
                monkeypatch,
                candidate=_candidate(kind=kind, input_schema=input_schema),
                frame=frame,
                calls=calls,
            )

        error = json.loads(raised.value.error.message)
        assert error["error_code"] == "VALIDATION_ERROR"
        assert "humidity" in error["message"]
        assert calls == []

    @pytest.mark.parametrize(
        "kind", [CapabilityKind.TENSOR, CapabilityKind.TEXT, CapabilityKind.BYTES]
    )
    async def test_refuses_a_kind_whose_input_is_not_a_row(
        self, monkeypatch: pytest.MonkeyPatch, kind: CapabilityKind
    ) -> None:
        calls: list[dict[str, Any]] = []

        with pytest.raises(McpError) as raised:
            await _evaluate(monkeypatch, candidate=_candidate(kind=kind), calls=calls)

        assert (
            json.loads(raised.value.error.message)["error_code"] == "VALIDATION_ERROR"
        )
        assert calls == []


def _error(raised: pytest.ExceptionInfo[McpError]) -> dict[str, Any]:
    return json.loads(raised.value.error.message)


class TestFailures:
    """Each failure reaches the caller with its own code and cause."""

    async def test_a_holdout_that_cannot_be_read_names_the_cause(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from fangorn.roots.mlops.capabilities.app import app

        with pytest.raises(McpError) as raised:
            await _evaluate(
                monkeypatch,
                candidate=_candidate(),
                read_error=OSError("connection reset by S3"),
            )

        error = _error(raised)
        assert error["error_code"] == "INVOCATION_ERROR"
        assert "connection reset by S3" in error["message"]
        app.state.store.record_evaluation.assert_not_awaited()

    async def test_a_row_the_transport_cannot_build_is_a_validation_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from fangorn.roots.mlops.capabilities.tools import (
            evaluate_capability_version as tool,
        )
        from fangorn.roots.mlops.common.capability_transport import TransportBuildError

        class Unbuildable:
            def to_wire(self, input_schema: Any, payload: Any) -> Any:
                raise TransportBuildError("no features in this row")

        monkeypatch.setattr(tool, "get_transport", lambda kind: Unbuildable())

        with pytest.raises(McpError) as raised:
            await _evaluate(monkeypatch, candidate=_candidate())

        error = _error(raised)
        assert error["error_code"] == "VALIDATION_ERROR"
        assert "no features in this row" in error["message"]

    async def test_an_endpoint_error_keeps_its_capability_code(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        request = httpx.Request("POST", "http://predictor")
        failure = httpx.HTTPStatusError(
            "500", request=request, response=httpx.Response(500, request=request)
        )

        with pytest.raises(McpError) as raised:
            await _evaluate(monkeypatch, candidate=_candidate(), predict_error=failure)

        assert _error(raised)["error_code"] == "CAPABILITY_MODEL_ERROR"


class TestReadHoldout:
    async def test_a_missing_file_says_the_job_wrote_none(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from contextlib import asynccontextmanager

        from botocore.exceptions import ClientError

        from fangorn.roots.mlops.capabilities.evaluation import EvaluationInputError
        from fangorn.roots.mlops.capabilities.tools import (
            evaluate_capability_version as tool,
        )

        workspaces: list[str] = []

        class Missing:
            async def get_object(self, **_request: Any) -> Any:
                raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")

        @asynccontextmanager
        async def workspace_s3_client(workspace_id: str):
            workspaces.append(workspace_id)
            yield Missing()

        monkeypatch.setattr(tool, "workspace_s3_client", workspace_s3_client)

        with pytest.raises(EvaluationInputError, match="wrote none"):
            await tool._read_holdout(HOLDOUT, WORKSPACE_ID)

        assert workspaces == [WORKSPACE_ID]

    async def test_an_unreadable_file_is_not_taken_for_a_missing_one(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from contextlib import asynccontextmanager

        from botocore.exceptions import ClientError

        from fangorn.roots.mlops.capabilities.tools import (
            evaluate_capability_version as tool,
        )

        class Forbidden:
            async def get_object(self, **_request: Any) -> Any:
                raise ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject")

        @asynccontextmanager
        async def workspace_s3_client(workspace_id: str):
            yield Forbidden()

        monkeypatch.setattr(tool, "workspace_s3_client", workspace_s3_client)

        with pytest.raises(ClientError):
            await tool._read_holdout(HOLDOUT, WORKSPACE_ID)
