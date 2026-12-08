"""Integration test: one capability through every change after its first version.

No LLM: every step calls the roots tools and Entmoot's REST API directly.

    seed a tabular dataset → Train once (writes its holdout)
      → Deploy that model four times as compute endpoints: v1, a compatible
        retrain (v2), a retrain whose input drops a field, and a draft that is
        only ever a candidate of another capability
      → register the draft as a candidate, then register, evaluate and publish v1

The tests then run in file order, because each changes the state the next one
reads and training costs minutes:

    discovery of v1 within 30 s, and the draft never discoverable
      → the compatible retrain publishes as v2 without a failed call
      → the breaking retrain is refused and v2 keeps serving
      → a non-owner's rollback is refused; the owner's restores v1's model
      → deleting the capability removes it from every listing

Everything runs in a workspace the module creates, with a second user added as
a plain member for the rollback refusal. The training holdout and the MLflow
model stay behind, as they do for ``test_candidate_evaluation.py``: no tool
deletes either.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/mlops/test_capability_lifecycle.py -v
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from conftest import (
    cleanup_error,
    create_mcp_session,
    extract_prediction_values,
    get_mcp_text,
    xylem_gateway_mcp_url,
)
from fixtures.scripts import (
    delete_scripts,
    run_script_rest,
    save_script_rest,
)
from pydantic import BaseModel, Field

pytestmark = [
    pytest.mark.asyncio(loop_scope="module"),
    pytest.mark.capability,
    # Its own CI leg; the mlops non-llm leg deselects `slow`.
    pytest.mark.slow,
    # The first test also pays for the module fixture: a training Job and four
    # predictor pods. The rollback deploys a fifth.
    pytest.mark.timeout(1800),
]

CLASSES = (("clear", 0.0), ("rain", 10.0), ("storm", 20.0))
LABELS = frozenset(label for label, _ in CLASSES)
ROWS_PER_CLASS = 200
# A quarter of 600 rows is held out.
HOLDOUT_ROWS = len(CLASSES) * ROWS_PER_CLASS // 4
STORM = {"temperature": 20.0, "humidity": 20.0}
DISCOVERY_BUDGET_S = 30.0
ROLLBACK_BUDGET_S = 600.0
# The role the member user gets in the module's workspace: anything but owner.
MEMBER_USER = "test-role-editor"
MEMBER_ROLE = "member"
TERMINAL = frozenset({"completed", "failed", "cancelled", "timed_out"})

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

# One predictor for every endpoint, so the breaking retrain differs from the
# others only in the interface it declares. The rows are generated with equal
# temperature and humidity, so filling a missing humidity with the temperature
# keeps the model's answer. The harness binds the trained model as ``model``.
PREDICTOR_CODE = """\
import pandas as pd


def predict(payload):
    row = {
        "temperature": payload["temperature"],
        "humidity": payload.get("humidity", payload["temperature"]),
    }
    return {"predictions": model.predict(pd.DataFrame([row])).tolist()}
"""

INPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "temperature": {"type": "number"},
        "humidity": {"type": "number"},
    },
    "required": ["temperature", "humidity"],
}
# The breaking retrain's interface: humidity is no longer an input.
TEMPERATURE_ONLY_SCHEMA = {
    "type": "object",
    "properties": {"temperature": {"type": "number"}},
    "required": ["temperature"],
}
OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "predictions": {
            "type": "array",
            "items": {"type": "string", "enum": sorted(LABELS)},
        }
    },
    "required": ["predictions"],
}
DESCRIPTION = "Classify weather from temperature and humidity."
INSTRUCTIONS = (
    "## Data sources\nSeparable test data.\n\n"
    "## Preprocessing\nNone.\n\n"
    "## Invocation\nPass temperature and humidity.\n\n"
    "## Caveats\nTest capability."
)
# Endpoint keys, in deploy order, and the input schema each declares.
DEPLOYMENTS = {
    "v1": INPUT_SCHEMA,
    "v2": INPUT_SCHEMA,
    "breaking": TEMPERATURE_ONLY_SCHEMA,
    "draft": INPUT_SCHEMA,
}


class Lifecycle(BaseModel):
    """What the module fixture built, shared by the ordered tests below."""

    workspace_id: str
    name: str
    draft_name: str
    holdout_location: str
    model_uri: str
    # Deploy's response per key of DEPLOYMENTS.
    deployments: dict[str, dict]
    # What GetTrainingJobStatus and Train reported, as provenance takes it.
    training: dict[str, Any]
    v1_version: int
    v1_published: dict
    # time.monotonic() when PublishCapabilityVersion for v1 returned.
    v1_published_at: float
    # Endpoints the tests learn about, such as the rollback's, for teardown.
    extra_endpoints: list[str] = Field(default_factory=list)
    script_ids: list[str] = Field(default_factory=list)

    def endpoint(self, key: str) -> str:
        return self.deployments[key]["endpoint_name"]


def _urls() -> tuple[str, str, str]:
    """Xylem, Entmoot and Warden API bases on the gateway."""
    from fixtures.services import GATEWAY_URL

    return (
        f"{GATEWAY_URL}/xylem/api/v1",
        f"{GATEWAY_URL}/entmoot/api/v1",
        f"{GATEWAY_URL}/warden/api/v1",
    )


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


async def _headers(auth_provider, workspace_id: str, user: str = "analyst") -> dict:
    token = await auth_provider.get_token(user)
    return {"Authorization": f"Bearer {token}", "X-Fangorn-Workspace": workspace_id}


def _session(headers: dict[str, str]):
    return create_mcp_session(xylem_gateway_mcp_url(_urls()[0]), headers)


async def _call(session, tool: str, arguments: dict) -> str:
    result = await session.call_tool(tool, arguments)
    text = get_mcp_text(result)
    assert not result.isError, f"{tool} failed: {text}"
    return text


async def _versions(session, name: str) -> list[dict]:
    return json.loads(
        await _call(
            session, "roots-mlops-capabilities_ListCapabilityVersions", {"name": name}
        )
    )


async def _tool_names(session) -> set[str]:
    return {tool.name for tool in (await session.list_tools()).tools}


async def _endpoint(session, endpoint_name: str) -> dict | None:
    """GetEndpoint's summary line, or None once the endpoint is gone."""
    result = await session.call_tool(
        "roots-mlops-kserve_GetEndpoint", {"endpoint_name": endpoint_name}
    )
    text = get_mcp_text(result)
    if result.isError:
        assert "not found" in text.lower(), f"GetEndpoint failed: {text}"
        return None
    return _first_json(text)


async def _wait_ready(session, endpoint_names: list[str]) -> None:
    """Wait up to 5 minutes for every endpoint to report ready."""
    pending = set(endpoint_names)
    last: dict[str, dict | None] = {}
    for _ in range(60):
        await asyncio.sleep(5)
        for name in sorted(pending):
            last[name] = await _endpoint(session, name)
            if last[name] and last[name]["ready"]:
                pending.discard(name)
        if not pending:
            return
    pytest.fail(
        "Endpoints did not become ready within 5 min: "
        + "; ".join(f"{name}: {last.get(name)}" for name in sorted(pending))
    )


async def _predict(session, name: str, payload: dict) -> list:
    result = await session.call_tool(f"roots-mlops-capabilities_{name}", payload)
    assert not result.isError, f"{name} failed: {get_mcp_text(result)}"
    return extract_prediction_values(result)


async def _register_candidate(
    session,
    lifecycle_name: str,
    deployment: dict,
    input_schema: dict,
    training: dict[str, Any],
) -> dict:
    """RegisterCapability(candidate=true) with the provenance roots-mlops-training gave."""
    sample = {key: 0.0 for key in input_schema["properties"]}
    return json.loads(
        await _call(
            session,
            "roots-mlops-capabilities_RegisterCapability",
            {
                "name": lifecycle_name,
                "endpoint_name": deployment["endpoint_name"],
                "model_name": deployment["model_name"],
                "description": DESCRIPTION,
                "instructions": INSTRUCTIONS,
                "input_schema": input_schema,
                "output_schema": OUTPUT_SCHEMA,
                "kind": "compute",
                "sample_input": sample,
                "candidate": True,
                "provenance": {
                    "artifacts": deployment.get("artifacts"),
                    "training": training,
                },
            },
        )
    )


async def _evaluate(session, name: str, version: int, holdout: str) -> dict:
    return json.loads(
        await _call(
            session,
            "roots-mlops-capabilities_EvaluateCapabilityVersion",
            {
                "name": name,
                "version": version,
                "holdout_location": holdout,
                "primary_metric": "accuracy",
                "target": "weather",
            },
        )
    )["evaluation"]


def _sandbox_check_code(present: list[str], absent: list[str]) -> str:
    """A script that fails unless dir(capabilities) lists exactly as expected.

    A name may be listed bare or with its server's prefix, so both count.
    """
    return (
        "names = dir(capabilities)\n"
        "def listed(name):\n"
        "    return any(n == name or n.endswith('_' + name) for n in names)\n"
        f"missing = [n for n in {present!r} if not listed(n)]\n"
        f"unexpected = [n for n in {absent!r} if listed(n)]\n"
        "if missing or unexpected:\n"
        "    raise RuntimeError(\n"
        "        f'missing={missing} unexpected={unexpected} listed={names}'\n"
        "    )\n"
        "len(names)\n"
    )


async def _run_sandbox_check(
    auth_provider,
    lifecycle: Lifecycle,
    *,
    present: list[str],
    absent: list[str],
) -> dict:
    """Save and run the check as a script, returning its terminal status."""
    _, entmoot_url, _ = _urls()
    token = await auth_provider.get_token("analyst")
    async with httpx.AsyncClient(timeout=30.0) as client:
        row = await save_script_rest(
            client,
            entmoot_url,
            lifecycle.workspace_id,
            token,
            name=f"capability-discovery-{uuid.uuid4().hex[:8]}",
            code=_sandbox_check_code(present, absent),
        )
        lifecycle.script_ids.append(row["id"])
        return await run_script_rest(
            client, entmoot_url, lifecycle.workspace_id, token, row["id"]
        )


@pytest.fixture(scope="module")
async def lifecycle(
    require_component_module, auth_provider
) -> AsyncIterator[Lifecycle]:
    """Seed → train → deploy four times → draft candidate → publish v1; tear down."""
    from fixtures.auth import (
        create_isolated_workspace,
        delete_isolated_workspace,
        resolve_user_id,
    )

    await require_component_module(
        "roots_mlops_training", "roots_mlops_kserve", "roots_mlops_capabilities"
    )
    xylem_url, entmoot_url, warden_url = _urls()
    suffix = uuid.uuid4().hex[:8]
    name = f"lifecycle_{suffix}"
    draft_name = f"lifecycle_draft_{suffix}"
    dataset_id = f"capability-lifecycle-{suffix}"
    async with httpx.AsyncClient(timeout=30.0) as client:
        workspace_id = await create_isolated_workspace(
            client,
            await auth_provider.get_token("analyst"),
            name=f"capability-lifecycle-{suffix}",
        )
    job_id: str | None = None
    endpoints: list[str] = []
    built: Lifecycle | None = None
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            member_id = await resolve_user_id(
                client, await auth_provider.get_token(MEMBER_USER)
            )
            added = await client.post(
                f"{warden_url}/workspaces/{workspace_id}/members",
                json={"user_id": member_id, "role": MEMBER_ROLE},
                headers=await _headers(auth_provider, workspace_id),
            )
            assert added.status_code in (201, 409), added.text
            seeded = await client.post(
                f"{xylem_url}/datasets",
                json={
                    "dataset_id": dataset_id,
                    "source": "capability-test",
                    "title": "Separable weather classes",
                    "description": (
                        "Numeric temperature and humidity with a weather label "
                        "(clear, rain or storm), for capability lifecycle tests."
                    ),
                    "data": _rows(),
                },
                headers=await _headers(auth_provider, workspace_id),
            )
            assert seeded.status_code == 201, seeded.text
            registered = await client.get(
                f"{xylem_url}/datasets/{dataset_id}",
                headers=await _headers(auth_provider, workspace_id),
            )
            assert registered.status_code == 200, registered.text
        dataset = {"id": dataset_id, "location": registered.json()["location"]}

        async with _session(await _headers(auth_provider, workspace_id)) as session:
            submission = _first_json(
                await _call(
                    session,
                    "roots-mlops-training_Train",
                    {
                        "code": TRAINING_SCRIPT,
                        "capability_name": name,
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
            training = {
                "run_id": status.get("run_id"),
                "model_uri": status.get("model_uri"),
                "training_image": status.get("training_image"),
                "environment": status.get("environment"),
                "dataset": submission.get("dataset"),
            }

            deployments: dict[str, dict] = {}
            for key, input_schema in DEPLOYMENTS.items():
                deployments[key] = _first_json(
                    await _call(
                        session,
                        "roots-mlops-training_Deploy",
                        {
                            "model_uri": status["model_uri"],
                            "capability_name": draft_name if key == "draft" else name,
                            "input_schema": input_schema,
                            "output_schema": OUTPUT_SCHEMA,
                            "kind": "compute",
                            "framework": "sklearn",
                            "code": PREDICTOR_CODE,
                        },
                    )
                )
                endpoints.append(deployments[key]["endpoint_name"])
            await _wait_ready(session, endpoints)

            # Registered before v1 is published, so the refresh that publish
            # sends to the gateway would carry the draft if candidates leaked.
            draft = await _register_candidate(
                session, draft_name, deployments["draft"], INPUT_SCHEMA, training
            )
            assert draft["status"] == "candidate", draft
            v1 = await _register_candidate(
                session, name, deployments["v1"], INPUT_SCHEMA, training
            )
            assert (v1["status"], v1["schema"]["change"]) == ("candidate", "new"), v1
            assert v1["provenance_missing"] == [], v1
            await _evaluate(session, name, v1["version"], status["holdout"]["location"])
            published = json.loads(
                await _call(
                    session,
                    "roots-mlops-capabilities_PublishCapabilityVersion",
                    {"name": name, "version": v1["version"]},
                )
            )
            published_at = time.monotonic()
            assert published["status"] == "published", published

        built = Lifecycle(
            workspace_id=workspace_id,
            name=name,
            draft_name=draft_name,
            holdout_location=status["holdout"]["location"],
            model_uri=status["model_uri"],
            deployments=deployments,
            training=training,
            v1_version=v1["version"],
            v1_published=published,
            v1_published_at=published_at,
        )
        yield built
    finally:
        try:
            await _teardown(
                auth_provider,
                workspace_id,
                names=[name, draft_name],
                job_id=job_id,
                endpoints=[*endpoints, *(built.extra_endpoints if built else [])],
                script_ids=built.script_ids if built else [],
                dataset_id=dataset_id,
            )
        finally:
            async with httpx.AsyncClient(timeout=30.0) as client:
                await delete_isolated_workspace(
                    client, await auth_provider.get_token("analyst"), workspace_id
                )


async def _teardown(
    auth_provider,
    workspace_id: str,
    *,
    names: list[str],
    job_id: str | None,
    endpoints: list[str],
    script_ids: list[str],
    dataset_id: str,
) -> None:
    """Delete capabilities, then every endpoint in the workspace, then the rest.

    Capabilities go first: an endpoint an active version serves refuses
    DeleteEndpoint. The workspace is this module's alone, so every endpoint it
    lists is one of ours, including any a rollback deployed after its test
    stopped watching. Each delete is guarded on its own, so one failure cannot
    skip an endpoint delete, which is a running pod.
    """
    xylem_url, entmoot_url, _ = _urls()
    errors: list[str] = []

    async def attempt(session, tool: str, arguments: dict) -> None:
        try:
            note = cleanup_error(await session.call_tool(tool, arguments), tool)
        except Exception as e:
            note = f"{tool}: {type(e).__name__}: {e}"
        if note:
            errors.append(note)

    try:
        async with _session(await _headers(auth_provider, workspace_id)) as session:
            for name in names:
                await attempt(
                    session, "roots-mlops-capabilities_DeleteCapability", {"name": name}
                )
            if job_id:
                await attempt(
                    session,
                    "roots-mlops-training_CancelTrainingJob",
                    {"job_id": job_id},
                )
            listed = await session.call_tool("roots-mlops-kserve_ListEndpoints", {})
            in_workspace = re.findall(
                r"\*\*(mlops-serve-[^*]+)\*\*", get_mcp_text(listed)
            )
            for endpoint_name in sorted({*endpoints, *in_workspace}):
                await attempt(
                    session,
                    "roots-mlops-capabilities_DeleteEndpoint",
                    {"endpoint_name": endpoint_name},
                )
    except Exception as e:
        errors.append(f"cleanup session: {type(e).__name__}: {e}")
    try:
        token = await auth_provider.get_token("analyst")
        async with httpx.AsyncClient(timeout=30.0) as client:
            await delete_scripts(client, entmoot_url, workspace_id, script_ids)
            gone = await client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={
                    "Authorization": f"Bearer {token}",
                    "X-Fangorn-Workspace": workspace_id,
                },
            )
        if gone.status_code not in (200, 202, 204, 404):
            errors.append(f"dataset {dataset_id}: {gone.status_code}")
    except Exception as e:
        errors.append(f"dataset {dataset_id}: {type(e).__name__}: {e}")
    if errors:
        pytest.fail("Resource cleanup failed: " + "; ".join(errors))


class TestDiscovery:
    """Defined first: the 30 s budget starts when the fixture publishes v1."""

    async def test_a_published_version_is_discoverable_within_30_seconds(
        self, lifecycle: Lifecycle, auth_provider
    ) -> None:
        assert lifecycle.v1_published["discoverable"] is True, lifecycle.v1_published
        async with _session(
            await _headers(auth_provider, lifecycle.workspace_id)
        ) as session:
            assert f"roots-mlops-capabilities_{lifecycle.name}" in await _tool_names(
                session
            )

        # A script runs in the same sandbox as a chat turn, without a model.
        while True:
            status = await _run_sandbox_check(
                auth_provider, lifecycle, present=[lifecycle.name], absent=[]
            )
            elapsed = time.monotonic() - lifecycle.v1_published_at
            if status.get("status") == "completed" or elapsed > DISCOVERY_BUDGET_S:
                break
        assert status.get("status") == "completed", (
            f"dir(capabilities) did not list {lifecycle.name} within "
            f"{DISCOVERY_BUDGET_S:.0f} s of its publish: {status}"
        )
        assert elapsed <= DISCOVERY_BUDGET_S, (
            f"dir(capabilities) listed {lifecycle.name} only {elapsed:.0f} s after "
            "its publish"
        )

    async def test_a_capability_with_only_a_candidate_is_never_discoverable(
        self, lifecycle: Lifecycle, auth_provider
    ) -> None:
        async with _session(
            await _headers(auth_provider, lifecycle.workspace_id)
        ) as session:
            names = await _tool_names(session)
            listed = json.loads(
                await _call(session, "roots-mlops-capabilities_ListCapabilities", {})
            )
            draft_states = {
                v["state"] for v in await _versions(session, lifecycle.draft_name)
            }
        assert draft_states == {"candidate"}, draft_states
        assert f"roots-mlops-capabilities_{lifecycle.draft_name}" not in names
        assert f"roots-mlops-capabilities_{lifecycle.name}" in names
        assert lifecycle.draft_name not in {c["name"] for c in listed}

        # The published name must be listed too, or an empty listing would pass.
        status = await _run_sandbox_check(
            auth_provider,
            lifecycle,
            present=[lifecycle.name],
            absent=[lifecycle.draft_name],
        )
        assert status.get("status") == "completed", status


class TestCompatibleRetrain:
    async def test_a_compatible_retrain_becomes_the_next_version_without_a_failed_call(
        self, lifecycle: Lifecycle, auth_provider
    ) -> None:
        headers = await _headers(auth_provider, lifecycle.workspace_id)
        async with _session(headers) as session:
            v2 = await _register_candidate(
                session,
                lifecycle.name,
                lifecycle.deployments["v2"],
                INPUT_SCHEMA,
                lifecycle.training,
            )
            assert v2["schema"]["change"] == "none", v2
            assert v2["provenance_missing"] == [], v2
            await _evaluate(
                session, lifecycle.name, v2["version"], lifecycle.holdout_location
            )

        # Calls keep arriving on their own session while the version swaps, and
        # three more after it.
        answers: list[list | str] = []
        swap: dict[str, int | None] = {"at": None}

        async def keep_calling() -> None:
            async with _session(headers) as caller:
                while swap["at"] is None or len(answers) < swap["at"] + 3:
                    result = await caller.call_tool(
                        f"roots-mlops-capabilities_{lifecycle.name}", STORM
                    )
                    answers.append(
                        get_mcp_text(result)
                        if result.isError
                        else extract_prediction_values(result)
                    )
                    await asyncio.sleep(0.25)

        calls = asyncio.create_task(keep_calling())
        try:
            for _ in range(120):
                if len(answers) >= 3 or calls.done():
                    break
                await asyncio.sleep(0.25)
            async with _session(headers) as session:
                published = json.loads(
                    await _call(
                        session,
                        "roots-mlops-capabilities_PublishCapabilityVersion",
                        {"name": lifecycle.name, "version": v2["version"]},
                    )
                )
                swap["at"] = len(answers)
                await asyncio.wait_for(calls, timeout=120)
                versions = {
                    v["version"]: v for v in await _versions(session, lifecycle.name)
                }
                old_endpoint = await _endpoint(session, lifecycle.endpoint("v1"))
        finally:
            if not calls.done():
                calls.cancel()

        assert (published["status"], published["version"]) == (
            "published",
            v2["version"],
        )
        assert published["replaced"]["version"] == lifecycle.v1_version, published
        assert published["replaced"]["endpoint_name"] == lifecycle.endpoint("v1")
        assert published["replaced_endpoint_drain_seconds"] > 0, published
        assert published["schema"]["change"] == "none", published
        assert versions[v2["version"]]["state"] == "active"
        assert versions[lifecycle.v1_version]["state"] == "retired"
        # Inside the drain the replaced endpoint keeps serving calls made to it.
        assert old_endpoint and old_endpoint["ready"], old_endpoint
        assert len(answers) >= 6, answers
        assert all(answer == ["storm"] for answer in answers), answers


class TestBreakingRetrain:
    """Runs while v2 is active: a candidate is compared with what serves when it
    is registered, so it must be published before anything else is."""

    @pytest.mark.failure_mode
    async def test_a_breaking_candidate_is_refused_and_the_active_version_serves(
        self, lifecycle: Lifecycle, auth_provider
    ) -> None:
        async with _session(
            await _headers(auth_provider, lifecycle.workspace_id)
        ) as session:
            before = await _versions(session, lifecycle.name)
            (active,) = [v for v in before if v["state"] == "active"]
            breaking = await _register_candidate(
                session,
                lifecycle.name,
                lifecycle.deployments["breaking"],
                TEMPERATURE_ONLY_SCHEMA,
                lifecycle.training,
            )
            assert breaking["schema"]["change"] == "breaking", breaking
            assert breaking["schema"]["reasons"] == ["input 'humidity' was removed"]
            # Evaluated, so the refusal below can only be the interface's.
            await _evaluate(
                session, lifecycle.name, breaking["version"], lifecycle.holdout_location
            )

            refused = await session.call_tool(
                "roots-mlops-capabilities_PublishCapabilityVersion",
                {"name": lifecycle.name, "version": breaking["version"]},
            )
            text = get_mcp_text(refused)
            assert refused.isError, text
            assert "changes its interface in a breaking way" in text, text
            assert "input 'humidity' was removed" in text, text

            after = {v["version"]: v for v in await _versions(session, lifecycle.name)}
            assert after[active["version"]]["state"] == "active"
            assert after[breaking["version"]]["state"] == "candidate"
            assert await _predict(session, lifecycle.name, STORM) == ["storm"]


class TestRollback:
    @pytest.mark.failure_mode
    async def test_a_member_who_is_not_the_owner_cannot_roll_back(
        self, lifecycle: Lifecycle, auth_provider
    ) -> None:
        """Refused before the body is read. The next test confirms that no job
        ran: the owner's rollback adds exactly one version."""
        _, entmoot_url, _ = _urls()
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                f"{entmoot_url}/capabilities/{lifecycle.name}/rollback",
                json={"to_version": lifecycle.v1_version, "reason": "not the owner"},
                headers=await _headers(
                    auth_provider, lifecycle.workspace_id, MEMBER_USER
                ),
            )

        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "Missing required scope: manage", (
            response.text
        )
        assert "execution_id" not in response.json()

    async def test_the_owner_restores_the_earlier_model_in_under_ten_minutes(
        self, lifecycle: Lifecycle, auth_provider
    ) -> None:
        _, entmoot_url, _ = _urls()
        headers = await _headers(auth_provider, lifecycle.workspace_id)
        async with _session(headers) as session:
            before = {v["version"]: v for v in await _versions(session, lifecycle.name)}
        (replaced,) = [v for v in before.values() if v["state"] == "active"]
        v1 = before[lifecycle.v1_version]
        reason = f"restore the first model ({uuid.uuid4().hex[:6]})"

        started = time.monotonic()
        async with httpx.AsyncClient(timeout=30.0) as client:
            accepted = await client.post(
                f"{entmoot_url}/capabilities/{lifecycle.name}/rollback",
                json={"to_version": lifecycle.v1_version, "reason": reason},
                headers=headers,
            )
            assert accepted.status_code == 202, accepted.text
            execution_id = accepted.json()["execution_id"]
            state: dict = {}
            while time.monotonic() - started < ROLLBACK_BUDGET_S:
                await asyncio.sleep(5)
                polled = await client.get(
                    f"{entmoot_url}/executions/{execution_id}/status",
                    headers=await _headers(auth_provider, lifecycle.workspace_id),
                )
                if polled.status_code == 200:
                    state = polled.json()
                    if state.get("status") in TERMINAL:
                        break
            elapsed = time.monotonic() - started
            if state.get("status") not in TERMINAL:
                # Stop it, so it cannot deploy after the test gave up.
                await client.post(
                    f"{entmoot_url}/executions/{execution_id}/cancel",
                    headers=await _headers(auth_provider, lifecycle.workspace_id),
                )

        assert state.get("status") == "completed", (
            f"Rollback {execution_id} ended {state.get('status')!r} after "
            f"{elapsed:.0f} s: {state.get('error')}"
        )
        assert elapsed < ROLLBACK_BUDGET_S, elapsed

        async with _session(
            await _headers(auth_provider, lifecycle.workspace_id)
        ) as session:
            after = {v["version"]: v for v in await _versions(session, lifecycle.name)}
            added = [v for number, v in after.items() if number not in before]
            assert len(added) == 1, added
            (restored,) = added
            lifecycle.extra_endpoints.append(restored["info"]["endpoint_name"])
            prediction = await _predict(session, lifecycle.name, STORM)

        assert restored["state"] == "active", restored
        assert restored["rolled_back_from_version"] == lifecycle.v1_version, restored
        assert restored["rollback_reason"] == reason, restored
        assert restored["published_by"] == replaced["published_by"], restored
        assert (
            restored["provenance"]["artifacts"]["model"]["model_uri"]
            == v1["provenance"]["artifacts"]["model"]["model_uri"]
            == lifecycle.model_uri
        ), restored["provenance"]
        assert (
            restored["provenance"]["training"]["run_id"]
            == (lifecycle.training["run_id"])
        )
        known = {v["info"]["endpoint_name"] for v in before.values()}
        assert restored["info"]["endpoint_name"] not in known, restored["info"]
        evaluation = restored["evaluation"]
        assert evaluation["endpoint_name"] == restored["info"]["endpoint_name"]
        assert evaluation["holdout_location"] == lifecycle.holdout_location
        assert evaluation["rows"] == HOLDOUT_ROWS, evaluation
        assert evaluation["metric_value"] >= 0.95, evaluation
        assert after[replaced["version"]]["state"] == "retired"
        assert prediction == ["storm"]


class TestDeletion:
    """Defined last: it removes the capability every test above used."""

    async def test_deleting_the_capability_removes_it_everywhere(
        self, lifecycle: Lifecycle, auth_provider
    ) -> None:
        qualified = f"roots-mlops-capabilities_{lifecycle.name}"
        async with _session(
            await _headers(auth_provider, lifecycle.workspace_id)
        ) as session:
            versions = await _versions(session, lifecycle.name)
            (active,) = [v for v in versions if v["state"] == "active"]
            deleted = json.loads(
                await _call(
                    session,
                    "roots-mlops-capabilities_DeleteCapability",
                    {"name": lifecycle.name},
                )
            )
            listed = json.loads(
                await _call(session, "roots-mlops-capabilities_ListCapabilities", {})
            )
            history = await session.call_tool(
                "roots-mlops-capabilities_ListCapabilityVersions",
                {"name": lifecycle.name},
            )
            for _ in range(5):
                names = await _tool_names(session)
                if qualified not in names:
                    break
                await asyncio.sleep(2)
            # Kubernetes finishes deleting an InferenceService after the request.
            for _ in range(12):
                served_from = await _endpoint(session, active["info"]["endpoint_name"])
                if served_from is None:
                    break
                await asyncio.sleep(5)

        assert deleted["status"] == "deleted", deleted
        assert deleted["dropped_from_gateway"] is True, deleted
        assert "endpoint_warning" not in deleted, deleted
        assert lifecycle.name not in {c["name"] for c in listed}
        assert history.isError, get_mcp_text(history)
        assert "not found" in get_mcp_text(history).lower()
        assert qualified not in names
        # DeleteCapability deletes the endpoint the active version served at
        # once. The versions go with the capability, so the endpoints of
        # retired and candidate versions are no longer protected by any of
        # them; the endpoint reaper removes those only by its age rule, which
        # is hours, so the module teardown deletes them.
        assert served_from is None, served_from
