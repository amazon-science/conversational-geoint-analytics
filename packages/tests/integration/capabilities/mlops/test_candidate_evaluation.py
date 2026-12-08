"""Integration test: the server scores candidate endpoints on their holdout.

The path a build will take, without an LLM:

    seed a tabular dataset → Train (writes its holdout)
      → Deploy the exact model twice: bare on KServe's sklearn server (tabular),
        and with predictor code that calls it (compute), as a build with
        predictor code deploys it
      → RegisterCapability(candidate=true) for each → EvaluateCapabilityVersion
      → PublishCapabilityVersion for the tabular one

The holdout has more rows than one evaluation batch, so each serving runtime
answers several batched requests, and a near-perfect accuracy on separable data
shows the predictions came back in row order.

The training holdout and the MLflow model stay behind, as they do for
``test_deploy_model_backed.py``: no tool deletes either.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/mlops/test_candidate_evaluation.py -v
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from conftest import (
    cleanup_error,
    create_mcp_session,
    get_mcp_text,
    xylem_gateway_mcp_url,
)
from pydantic import BaseModel

pytestmark = [
    pytest.mark.asyncio(loop_scope="module"),
    pytest.mark.capability,
    # A training Job (image pull + fit) and two fresh predictor pods.
    pytest.mark.timeout(1500),
]

CLASSES = (("clear", 0.0), ("rain", 10.0), ("storm", 20.0))
ROWS_PER_CLASS = 200
# A quarter of 600 rows is held out: 150, more than one 128-row batch.
HOLDOUT_ROWS = len(CLASSES) * ROWS_PER_CLASS // 4
KINDS = ("tabular", "compute")

TRAINING_SCRIPT = """\
import os

import mlflow
import mlflow.sklearn
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import train_test_split
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

frame = pd.read_parquet(os.environ["FANGORN_INPUT_TRAIN_LOCATION"])
features = frame[["temperature", "humidity"]]
labels = frame["weather"]
x_train, x_test, y_train, y_test = train_test_split(
    features, labels, test_size=0.25, random_state=42, stratify=labels
)
model = Pipeline(
    [("scale", StandardScaler()), ("clf", LogisticRegression(max_iter=1000))]
)
model.fit(x_train, y_train)
holdout = x_test.copy()
holdout["weather"] = y_test
holdout.to_parquet(os.environ["FANGORN_OUTPUT_HOLDOUT_LOCATION"], index=False)

mlflow.set_experiment(os.environ["FANGORN_EXPERIMENT_NAME"])
with mlflow.start_run() as run:
    mlflow.log_metric("accuracy", float(model.score(x_test, y_test)))
    mlflow.sklearn.log_model(
        model,
        name="model",
        registered_model_name=os.environ["FANGORN_MODEL_NAME"],
        serialization_format=mlflow.sklearn.SERIALIZATION_FORMAT_CLOUDPICKLE,
        input_example=x_train.head(2),
    )
    print(f"run_id={run.info.run_id}")
"""

# The compute endpoint receives each row as a caller sends it; the harness binds
# the trained model as ``model``.
PREDICTOR_CODE = """\
import pandas as pd


def predict(payload):
    return {"predictions": model.predict(pd.DataFrame([payload])).tolist()}
"""

INPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "temperature": {"type": "number"},
        "humidity": {"type": "number"},
    },
    "required": ["temperature", "humidity"],
}
OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "predictions": {
            "type": "array",
            "items": {"type": "string", "enum": [label for label, _ in CLASSES]},
        }
    },
    "required": ["predictions"],
}


class EvaluatedCandidate(BaseModel):
    """One candidate the module fixture built, and the evaluation it got back."""

    kind: str
    version: int
    version_id: str
    endpoint_name: str
    request: dict
    evaluation: dict


class Evaluated(BaseModel):
    """Both candidates of one capability, evaluated on one holdout."""

    workspace_id: str
    capability_name: str
    holdout_location: str
    candidates: dict[str, EvaluatedCandidate]


def _rows() -> list[dict]:
    """Three well-separated weather classes, so the model scores near 1.0."""
    return [
        {
            "temperature": centre + i / 100,
            "humidity": centre + i / 100,
            "weather": label,
        }
        for label, centre in CLASSES
        for i in range(ROWS_PER_CLASS)
    ]


def _first_json(text: str) -> dict:
    return json.loads(text.split("\n")[0])


async def _headers(auth_provider, workspace_id: str) -> dict[str, str]:
    token = await auth_provider.get_token("analyst")
    return {"Authorization": f"Bearer {token}", "X-Fangorn-Workspace": workspace_id}


async def _call(session, tool: str, arguments: dict) -> str:
    result = await session.call_tool(tool, arguments)
    text = get_mcp_text(result)
    assert not result.isError, f"{tool} failed: {text}"
    return text


async def _wait_ready(session, endpoint_names: list[str]) -> None:
    """Wait up to 5 minutes for every endpoint to report READY."""
    pending = set(endpoint_names)
    last: dict[str, str] = {}
    for _ in range(60):
        await asyncio.sleep(5)
        for name in sorted(pending):
            last[name] = get_mcp_text(
                await session.call_tool(
                    "roots-mlops-kserve_GetEndpoint", {"endpoint_name": name}
                )
            )
            if "**Status:** READY" in last[name]:
                pending.discard(name)
        if not pending:
            return
    pytest.fail(
        "Endpoints did not become READY within 5 min: "
        + "; ".join(f"{name}: {last.get(name)}" for name in sorted(pending))
    )


def _deploy_arguments(kind: str, cap_name: str, model_uri: str) -> dict[str, Any]:
    arguments: dict[str, Any] = {
        "model_uri": model_uri,
        "capability_name": cap_name,
        "input_schema": INPUT_SCHEMA,
        "output_schema": OUTPUT_SCHEMA,
        "kind": kind,
        "framework": "sklearn",
    }
    if kind == "compute":
        arguments["code"] = PREDICTOR_CODE
    return arguments


@pytest.fixture(scope="module")
def xylem_url_mod() -> str:
    from fixtures.services import GATEWAY_URL

    return f"{GATEWAY_URL}/xylem/api/v1"


@pytest.fixture(scope="module")
async def evaluated(
    require_component_module, auth_provider, xylem_url_mod: str
) -> AsyncIterator[Evaluated]:
    """Seed → train → deploy twice → register candidates → evaluate, then tear down."""
    from fixtures.auth import _resolve_workspace

    await require_component_module(
        "roots_mlops_training", "roots_mlops_kserve", "roots_mlops_capabilities"
    )
    token = await auth_provider.get_token("analyst")
    async with httpx.AsyncClient(timeout=30.0) as client:
        workspace_id = await _resolve_workspace(client, token, "analyst")
    mcp_url = xylem_gateway_mcp_url(xylem_url_mod)
    suffix = uuid.uuid4().hex[:8]
    dataset_id = f"candidate-evaluation-{suffix}"
    cap_name = f"candidate_evaluation_{suffix}"
    job_id: str | None = None
    endpoints: dict[str, str] = {}
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            seeded = await client.post(
                f"{xylem_url_mod}/datasets",
                json={
                    "dataset_id": dataset_id,
                    "source": "capability-test",
                    "title": "Separable weather classes",
                    "description": (
                        "Numeric temperature and humidity with a weather label "
                        "(clear, rain or storm), for candidate evaluation tests."
                    ),
                    "data": _rows(),
                },
                headers=await _headers(auth_provider, workspace_id),
            )
            assert seeded.status_code == 201, seeded.text
            # Through the gateway session, Train takes a dataset handle, not an id.
            registered = await client.get(
                f"{xylem_url_mod}/datasets/{dataset_id}",
                headers=await _headers(auth_provider, workspace_id),
            )
            assert registered.status_code == 200, registered.text
        dataset = {"id": dataset_id, "location": registered.json()["location"]}

        async with create_mcp_session(
            mcp_url, await _headers(auth_provider, workspace_id)
        ) as session:
            submission = _first_json(
                await _call(
                    session,
                    "roots-mlops-training_Train",
                    {
                        "code": TRAINING_SCRIPT,
                        "capability_name": cap_name,
                        "dataset": dataset,
                        "framework": "sklearn",
                    },
                )
            )
            job_id = submission["job_id"]

            for _ in range(120):
                await asyncio.sleep(5)
                status = _first_json(
                    await _call(
                        session,
                        "roots-mlops-training_GetTrainingJobStatus",
                        {"job_id": job_id},
                    )
                )
                if status["status"] in ("Succeeded", "Failed"):
                    break
            else:
                pytest.fail(f"Training job {job_id} did not finish within 10 min")
            assert status["status"] == "Succeeded", status
            assert status.get("holdout"), status
            holdout_location = status["holdout"]["location"]

            deployments = {}
            for kind in KINDS:
                deployments[kind] = _first_json(
                    await _call(
                        session,
                        "roots-mlops-training_Deploy",
                        _deploy_arguments(kind, cap_name, status["model_uri"]),
                    )
                )
                endpoints[kind] = deployments[kind]["endpoint_name"]
            await _wait_ready(session, list(endpoints.values()))

            candidates: dict[str, EvaluatedCandidate] = {}
            for kind in KINDS:
                candidate = json.loads(
                    await _call(
                        session,
                        "roots-mlops-capabilities_RegisterCapability",
                        {
                            "name": cap_name,
                            "endpoint_name": endpoints[kind],
                            "model_name": deployments[kind]["model_name"],
                            "description": (
                                "Classify weather from temperature and humidity."
                            ),
                            "instructions": (
                                "## Data sources\nSeparable test data.\n\n"
                                "## Preprocessing\nNone.\n\n"
                                "## Invocation\nPass temperature and humidity.\n\n"
                                "## Caveats\nTest capability."
                            ),
                            "input_schema": INPUT_SCHEMA,
                            "output_schema": OUTPUT_SCHEMA,
                            "kind": kind,
                            "sample_input": {"temperature": 0.0, "humidity": 0.0},
                            "candidate": True,
                            # Passed through as roots-mlops-training reported them.
                            "provenance": {
                                "artifacts": deployments[kind].get("artifacts"),
                                "training": {
                                    "run_id": status.get("run_id"),
                                    "model_uri": status.get("model_uri"),
                                    "training_image": status.get("training_image"),
                                    "environment": status.get("environment"),
                                    "dataset": submission.get("dataset"),
                                },
                            },
                        },
                    )
                )
                assert candidate["status"] == "candidate", candidate
                assert candidate["provenance_missing"] == [], candidate
                cap_name = candidate["name"]
                request = {
                    "name": cap_name,
                    "version": candidate["version"],
                    "holdout_location": holdout_location,
                    "primary_metric": "accuracy",
                    "target": "weather",
                }
                evaluation = json.loads(
                    await _call(
                        session,
                        "roots-mlops-capabilities_EvaluateCapabilityVersion",
                        request,
                    )
                )["evaluation"]
                candidates[kind] = EvaluatedCandidate(
                    kind=kind,
                    version=candidate["version"],
                    version_id=candidate["version_id"],
                    endpoint_name=endpoints[kind],
                    request=request,
                    evaluation=evaluation,
                )

        yield Evaluated(
            workspace_id=workspace_id,
            capability_name=cap_name,
            holdout_location=holdout_location,
            candidates=candidates,
        )
    finally:
        # Each delete is guarded on its own, so one failure cannot skip an
        # endpoint delete, which is a running pod.
        cleanup_errors: list[str] = []
        try:
            async with create_mcp_session(
                mcp_url, await _headers(auth_provider, workspace_id)
            ) as session:
                deletes = [
                    ("roots-mlops-capabilities_DeleteCapability", {"name": cap_name})
                ]
                if job_id:
                    deletes.append((
                        "roots-mlops-training_CancelTrainingJob",
                        {"job_id": job_id},
                    ))
                deletes.extend(
                    ("roots-mlops-capabilities_DeleteEndpoint", {"endpoint_name": name})
                    for name in endpoints.values()
                )
                for tool, arguments in deletes:
                    try:
                        note = cleanup_error(
                            await session.call_tool(tool, arguments), tool
                        )
                    except Exception as e:
                        note = f"{tool}: {type(e).__name__}: {e}"
                    if note:
                        cleanup_errors.append(note)
        except Exception as e:
            cleanup_errors.append(f"cleanup session: {type(e).__name__}: {e}")
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                gone = await client.delete(
                    f"{xylem_url_mod}/datasets/{dataset_id}",
                    headers=await _headers(auth_provider, workspace_id),
                )
            if gone.status_code not in (200, 202, 204, 404):
                cleanup_errors.append(f"dataset {dataset_id}: {gone.status_code}")
        except Exception as e:
            cleanup_errors.append(f"dataset {dataset_id}: {type(e).__name__}: {e}")
        if cleanup_errors:
            pytest.fail("Resource cleanup failed: " + "; ".join(cleanup_errors))


async def _versions(evaluated: Evaluated, auth_provider, xylem_url_mod: str) -> list:
    async with create_mcp_session(
        xylem_gateway_mcp_url(xylem_url_mod),
        await _headers(auth_provider, evaluated.workspace_id),
    ) as session:
        return json.loads(
            await _call(
                session,
                "roots-mlops-capabilities_ListCapabilityVersions",
                {"name": evaluated.capability_name},
            )
        )


class TestCandidateEvaluation:
    @pytest.mark.parametrize("kind", KINDS)
    async def test_the_server_scores_the_candidate_on_every_holdout_row(
        self, evaluated: Evaluated, kind: str
    ) -> None:
        candidate = evaluated.candidates[kind]
        evaluation = candidate.evaluation
        assert evaluation["rows"] == HOLDOUT_ROWS
        assert evaluation["endpoint_name"] == candidate.endpoint_name
        assert evaluation["holdout_location"] == evaluated.holdout_location
        assert (evaluation["primary_metric"], evaluation["target"]) == (
            "accuracy",
            "weather",
        )
        # Separable classes: a reordered batch would fall far below this.
        assert evaluation["metric_value"] >= 0.95, evaluation
        assert evaluation["metric_value"] > evaluation["baseline_value"], evaluation

    async def test_the_version_history_records_each_evaluation(
        self, evaluated: Evaluated, auth_provider, xylem_url_mod: str
    ) -> None:
        versions = await _versions(evaluated, auth_provider, xylem_url_mod)

        by_id = {v["id"]: v for v in versions}
        for candidate in evaluated.candidates.values():
            version = by_id[candidate.version_id]
            assert (version["state"], version["info"]["kind"]) == (
                "candidate",
                candidate.kind,
            )
            assert version["evaluation"] == candidate.evaluation
            assert version["evaluation"]["evaluated_at"]

    async def test_repeating_the_request_returns_the_recorded_evaluation(
        self, evaluated: Evaluated, auth_provider, xylem_url_mod: str
    ) -> None:
        candidate = evaluated.candidates["tabular"]
        async with create_mcp_session(
            xylem_gateway_mcp_url(xylem_url_mod),
            await _headers(auth_provider, evaluated.workspace_id),
        ) as session:
            again = json.loads(
                await _call(
                    session,
                    "roots-mlops-capabilities_EvaluateCapabilityVersion",
                    candidate.request,
                )
            )

        assert again["evaluation"] == candidate.evaluation

    @pytest.mark.failure_mode
    async def test_a_second_evaluation_with_another_metric_is_refused(
        self, evaluated: Evaluated, auth_provider, xylem_url_mod: str
    ) -> None:
        candidate = evaluated.candidates["tabular"]
        async with create_mcp_session(
            xylem_gateway_mcp_url(xylem_url_mod),
            await _headers(auth_provider, evaluated.workspace_id),
        ) as session:
            refused = await session.call_tool(
                "roots-mlops-capabilities_EvaluateCapabilityVersion",
                {**candidate.request, "primary_metric": "f1_macro"},
            )

        assert refused.isError
        assert "already has an immutable evaluation" in get_mcp_text(refused)
        versions = await _versions(evaluated, auth_provider, xylem_url_mod)
        (version,) = [v for v in versions if v["id"] == candidate.version_id]
        assert version["evaluation"] == candidate.evaluation


class TestPublication:
    """Publishing the tabular candidate. Defined last: it changes the state the
    tests above read, and pytest runs a module's tests in file order."""

    async def test_publishing_serves_one_candidate_and_refuses_the_stale_one(
        self, evaluated: Evaluated, auth_provider, xylem_url_mod: str
    ) -> None:
        tabular = evaluated.candidates["tabular"]
        compute = evaluated.candidates["compute"]
        qualified = f"roots-mlops-capabilities_{evaluated.capability_name}"
        async with create_mcp_session(
            xylem_gateway_mcp_url(xylem_url_mod),
            await _headers(auth_provider, evaluated.workspace_id),
        ) as session:
            assert qualified not in {t.name for t in (await session.list_tools()).tools}

            published = json.loads(
                await _call(
                    session,
                    "roots-mlops-capabilities_PublishCapabilityVersion",
                    {"name": evaluated.capability_name, "version": tabular.version},
                )
            )
            assert (published["status"], published["version"]) == (
                "published",
                tabular.version,
            )
            assert published["discoverable"] is True, published
            assert published["evaluation"] == tabular.evaluation
            assert published["published_by"], published
            assert qualified in {t.name for t in (await session.list_tools()).tools}
            prediction = await _call(
                session, qualified, {"temperature": 20.0, "humidity": 20.0}
            )
            assert "storm" in prediction, prediction

            # Both candidates were compared with no published version; one now
            # serves, so the other would replace it unseen.
            refused = await session.call_tool(
                "roots-mlops-capabilities_PublishCapabilityVersion",
                {"name": evaluated.capability_name, "version": compute.version},
            )
            assert refused.isError
            assert "Register a new candidate" in get_mcp_text(refused)

        states = {
            v["id"]: v["state"]
            for v in await _versions(evaluated, auth_provider, xylem_url_mod)
        }
        assert (states[tabular.version_id], states[compute.version_id]) == (
            "active",
            "candidate",
        )
