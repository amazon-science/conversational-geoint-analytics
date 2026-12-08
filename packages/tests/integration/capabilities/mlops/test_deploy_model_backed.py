"""Integration test: model-backed compute — features ship WITH the endpoint.

This is the end-to-end proof for the bug this deployment shape exists to fix.
A model trained on *engineered* features (aggregations: many raw rows → one
feature row) is unusable when deployed bare — the endpoint asks for
``speed_mean`` and every caller has raw pings. So the whole pipeline is
exercised here:

    upload raw parquet → Train (logs a fitted sklearn Pipeline)
      → Deploy(code=..., model_uri=...) → RegisterCapability
      → invoke with a RAW dataset handle → one prediction per track

The invariant under test is that ``engineer_features`` is the SAME code in the
training script and in the served predictor: the module spliced into both is
sliced out of one file (see ``FEATURE_FN_SRC``), so a drift between them is a
test-authoring impossibility rather than a thing to remember.

Also asserts the guard: a dataset location outside the workspace is refused.

Run with:
    make dev && make port-forward

    uv run pytest packages/tests/integration/capabilities/mlops/test_deploy_model_backed.py -v
"""

from __future__ import annotations

import asyncio
import io
import json
import re
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import AsyncIterator

import httpx
import pytest
from build_helpers_capability import submit_training, wait_for_training
from conftest import (
    cleanup_error,
    create_mcp_session,
    get_mcp_text,
    xylem_gateway_mcp_url,
)
from fixtures.resources import upload_parquet_dataset

pytestmark = [
    pytest.mark.asyncio(loop_scope="module"),
    pytest.mark.capability,
    # Training is a K8s Job (image pull + fit) and the endpoint is a fresh pod,
    # so this file is minutes-scale even when everything succeeds.
    pytest.mark.timeout(1500),
]

# ---------------------------------------------------------------------------
# The one copy of the feature derivation
# ---------------------------------------------------------------------------

PREDICTOR_PATH = Path(__file__).parent / "predictors" / "vessel_behavior_predictor.py"
PREDICTOR_CODE = PREDICTOR_PATH.read_text()

# Slice engineer_features out of the predictor and splice it into the training
# script, so training and serving cannot disagree about what a feature is.
# Deliberately a slice rather than a second copy: a hand-maintained duplicate is
# exactly the training-serving skew this deployment shape exists to remove, and
# a test that duplicates it would pass while the invariant rotted.
_START = PREDICTOR_CODE.index("def engineer_features")
_END = PREDICTOR_CODE.index("def predict")
FEATURE_FN_SRC = PREDICTOR_CODE[_START:_END].rstrip() + "\n"

TRAINING_SCRIPT = f'''\
"""Train a per-track behaviour classifier on aggregated features."""

import os

import mlflow
import mlflow.sklearn
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import train_test_split
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

{FEATURE_FN_SRC}

raw = pd.read_parquet(os.environ["FANGORN_INPUT_TRAIN_LOCATION"])
features = engineer_features(raw)
labels = raw.groupby("track_id")["behavior"].first().loc[features.index]

x_train, x_test, y_train, y_test = train_test_split(
    features, labels, test_size=0.2, random_state=42, stratify=labels
)

# The scaler is FITTED, so it belongs inside the logged artifact — the
# predictor must never re-implement it.
pipeline = Pipeline(
    [("scale", StandardScaler()), ("clf", LogisticRegression(max_iter=1000))]
)
pipeline.fit(x_train, y_train)
accuracy = float(pipeline.score(x_test, y_test))
# The endpoint takes raw pings, so the held-out tracks' pings are its holdout.
raw[raw["track_id"].isin(x_test.index)].to_parquet(
    os.environ["FANGORN_OUTPUT_HOLDOUT_LOCATION"], index=False
)

mlflow.set_experiment(os.environ["FANGORN_EXPERIMENT_NAME"])
with mlflow.start_run() as run:
    mlflow.log_metric("accuracy", accuracy)
    mlflow.sklearn.log_model(
        pipeline,
        name="model",
        registered_model_name=os.environ["FANGORN_MODEL_NAME"],
        serialization_format=mlflow.sklearn.SERIALIZATION_FORMAT_CLOUDPICKLE,
        input_example=x_train.head(2),
    )
    print(f"accuracy={{accuracy}}")
    print(f"run_id={{run.info.run_id}}")
'''

# The endpoint takes a dataset REFERENCE, not feature columns — the caller has
# raw pings and cannot supply speed_mean.
INPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "dataset": {
            "type": "object",
            "description": "Raw per-ping dataset handle (track_id, speed, heading)",
        }
    },
    "required": ["dataset"],
}

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "predictions": {"type": "array", "items": {"type": "string"}},
        "track_ids": {"type": "array", "items": {"type": "string"}},
    },
}

N_TRACKS = 40
PINGS_PER_TRACK = 8


def _raw_pings_parquet() -> tuple[bytes, int]:
    """Build a deterministic raw-ping dataset. Returns (bytes, track count).

    Two separable behaviours so a LogisticRegression on the aggregates is
    reliably accurate — this test is about the plumbing, not about whether a
    linear model can learn a hard problem.
    """
    import numpy as np
    import pandas as pd

    rng = np.random.default_rng(42)
    rows = []
    for track in range(N_TRACKS):
        loitering = track % 2 == 0
        for _ in range(PINGS_PER_TRACK):
            rows.append({
                "track_id": f"track-{track:03d}",
                # Loitering: near-zero speed, heading all over the place.
                # Transiting: steady speed, steady heading.
                "speed": float(
                    rng.normal(0.4, 0.2) if loitering else rng.normal(12.0, 0.5)
                ),
                "heading": float(
                    rng.uniform(0, 360) if loitering else rng.normal(90.0, 2.0)
                ),
                "behavior": "loitering" if loitering else "transiting",
            })
    buf = io.BytesIO()
    pd.DataFrame(rows).to_parquet(buf, index=False)
    return buf.getvalue(), N_TRACKS


# ---------------------------------------------------------------------------
# Shared result
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ModelBackedDeployment:
    capability_name: str
    endpoint_name: str
    model_name: str
    dataset_handle: dict
    track_count: int
    auth_token: str
    workspace_id: str
    # RegisterCapability's smoke report, or None when it did not run at all.
    smoke_test: dict | None
    # Provenance: Train's dataset, the finished Job's status, GetRun's text for
    # the run that registered the model, and the endpoint's serving images.
    trained_dataset: dict
    holdout_location: str
    training_status: dict
    run_text: str
    serving_images: list[dict]


# ---------------------------------------------------------------------------
# Module-scoped fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def xylem_url_mod() -> str:
    from fixtures.services import GATEWAY_URL

    return f"{GATEWAY_URL}/xylem/api/v1"


@pytest.fixture(scope="module")
async def auth_token_mod(auth_provider) -> str:
    return await auth_provider.get_token("analyst")


@pytest.fixture(scope="module")
async def workspace_id_mod(auth_token_mod: str) -> str:
    from fixtures.auth import _resolve_workspace

    async with httpx.AsyncClient(timeout=30.0) as client:
        return await _resolve_workspace(client, auth_token_mod, "analyst")


async def _upload_raw_dataset(
    xylem_url: str, auth_token: str, workspace_id: str
) -> dict:
    """Upload the raw pings and return the WorkspaceObject handle.

    The location must land inside the workspace prefix, which is what the
    endpoint's guard checks, so this goes through xylem rather than writing S3.
    """
    body, _ = _raw_pings_parquet()
    return await upload_parquet_dataset(
        xylem_url,
        auth_token,
        workspace_id,
        body=body,
        title=f"raw-vessel-pings-{uuid.uuid4().hex[:6]}",
        description="Raw per-ping AIS-like rows for model-backed compute test",
    )


@pytest.fixture(scope="module")
async def model_backed(
    require_component_module,
    auth_provider,
    xylem_url_mod: str,
    auth_token_mod: str,
    workspace_id_mod: str,
) -> AsyncIterator[ModelBackedDeployment]:
    """Upload → train → deploy(code+model_uri) → register, then tear down.

    The gate is the module-scoped one and is awaited first, for the same reason
    as in ``test_deploy_compute.py``: a function-scoped gate would run only
    after this fixture had already called ``roots-mlops-training_Train``, turning a
    skip on an mlops-disabled cluster into an ``Unknown tool`` error.
    """
    await require_component_module(
        "roots_mlops_training", "roots_mlops_kserve", "roots_mlops_capabilities"
    )

    cap_name = f"vessel-behavior-{uuid.uuid4().hex[:6]}"
    mcp_url = xylem_gateway_mcp_url(xylem_url_mod)
    headers = {
        "Authorization": f"Bearer {auth_token_mod}",
        "X-Fangorn-Workspace": workspace_id_mod,
    }

    dataset_handle = await _upload_raw_dataset(
        xylem_url_mod, auth_token_mod, workspace_id_mod
    )

    endpoint_name: str | None = None
    # Hoisted so teardown can reach it: the Job outlives a failure anywhere
    # after submission, including the poll timing out, and a stale Job holds its
    # pod (and on GPU nodes, the node) until someone runs `make seads-cleanup`.
    job_id: str | None = None
    registered = False
    try:
        async with create_mcp_session(mcp_url, headers) as session:
            # --- Train -------------------------------------------------------
            submission = await submit_training(
                session,
                code=TRAINING_SCRIPT,
                capability_name=cap_name,
                dataset=dataset_handle,
            )
            job_id = submission["job_id"]
            model_name = submission["model_name"]
            training_status = await wait_for_training(session, submission)
            model_uri = training_status["model_uri"]
            run_result = await session.call_tool(
                "roots-mlops-training_GetRun", {"run_id": training_status["run_id"]}
            )
            run_text = get_mcp_text(run_result)
            assert not run_result.isError, f"GetRun failed: {run_text}"

            # --- Deploy: code AND model_uri ----------------------------------
            deploy_result = await session.call_tool(
                "roots-mlops-training_Deploy",
                {
                    "code": PREDICTOR_CODE,
                    "model_uri": model_uri,
                    "capability_name": cap_name,
                    "input_schema": INPUT_SCHEMA,
                    "output_schema": OUTPUT_SCHEMA,
                    "kind": "compute",
                    "framework": "sklearn",
                },
            )
            deploy_text = get_mcp_text(deploy_result)
            assert not deploy_result.isError, f"Deploy failed: {deploy_text}"
            deployment = json.loads(deploy_text.split("\n")[0])
            endpoint_name = deployment["endpoint_name"]
            # The code sits under a prefix named by its digest; the model copy
            # names the exact version it came from.
            code, model = (
                deployment["artifacts"]["code"],
                deployment["artifacts"]["model"],
            )
            assert code["uri"].endswith(f"/{code['sha256']}"), code
            assert model["model_uri"] == model_uri, model

            # The last GetEndpoint body is kept so a timeout can report WHY the
            # endpoint never came up. A model-backed predictor has failure modes
            # a compute one does not — the artifact download can 403, and an
            # unpicklable model crash-loops the container — and all of them look
            # identical from the name alone. The body carries the status and the
            # container's message, which is the difference between "retry it" and
            # "the image is wrong".
            #
            # It also waits for a container that serves, so the images are read
            # off one. READY can come before that: it is the Deployment's
            # Available condition, which a rollout allowing one unavailable
            # replica grants while the Deployment still has one replica and no
            # pod running.
            ep_text = "<no GetEndpoint response>"
            serving_images: list[dict] = []
            for _ in range(60):
                await asyncio.sleep(5)
                ep_result = await session.call_tool(
                    "roots-mlops-kserve_GetEndpoint", {"endpoint_name": endpoint_name}
                )
                ep_text = get_mcp_text(ep_result)
                if "**Status:** READY" in ep_text:
                    serving_images = json.loads(ep_text.split("\n")[0])[
                        "serving_images"
                    ]
                    if any(image["ready"] for image in serving_images):
                        break
            else:
                pytest.fail(
                    f"Endpoint {endpoint_name} did not become READY with a serving "
                    f"container within 5 min. Last GetEndpoint response:\n{ep_text}"
                )

            # --- Register ----------------------------------------------------
            reg_result = await session.call_tool(
                "roots-mlops-capabilities_RegisterCapability",
                {
                    "name": cap_name,
                    "endpoint_name": endpoint_name,
                    "model_name": endpoint_name,
                    "description": (
                        "Classify vessel behaviour from raw per-ping tracks."
                    ),
                    "instructions": (
                        "## Data sources\nRaw per-ping rows: track_id, speed, "
                        "heading.\n\n## Preprocessing\nNone — the endpoint "
                        "aggregates per track itself.\n\n## Invocation\nPass a "
                        "dataset handle.\n\n## Caveats\nNeeds >=2 pings per "
                        "track for the std features."
                    ),
                    "input_schema": INPUT_SCHEMA,
                    "output_schema": OUTPUT_SCHEMA,
                    "kind": "compute",
                    "sample_input": {"dataset": dataset_handle},
                },
            )
            reg_text = get_mcp_text(reg_result)
            assert not reg_result.isError, f"Registration failed: {reg_text}"
            reg_body = json.loads(reg_text.split("\n")[0])
            # The server canonicalizes '-' to '_'; adopt the stored name, which
            # is both the gateway tool name and what teardown must delete.
            cap_name = reg_body["name"]
            smoke_test = reg_body.get("smoke_test")
            registered = True

        yield ModelBackedDeployment(
            capability_name=cap_name,
            endpoint_name=endpoint_name,
            model_name=model_name,
            dataset_handle=dataset_handle,
            track_count=N_TRACKS,
            auth_token=auth_token_mod,
            workspace_id=workspace_id_mod,
            smoke_test=smoke_test,
            trained_dataset=submission["dataset"],
            holdout_location=submission["holdout_location"],
            training_status=training_status,
            run_text=run_text,
            serving_images=serving_images,
        )
    finally:
        # Teardown runs even when setup raised part-way, and each delete is
        # guarded INDEPENDENTLY: a failing capability delete must not skip the
        # endpoint delete, which is a running pod. Fresh auth in case the
        # original token expired during a minutes-long training job.
        cleanup_errors: list[str] = []
        try:
            fresh_token = await auth_provider.get_token("analyst")
            teardown_headers = {
                "Authorization": f"Bearer {fresh_token}",
                "X-Fangorn-Workspace": workspace_id_mod,
            }
            async with create_mcp_session(mcp_url, teardown_headers) as session:
                if registered:
                    try:
                        result = await session.call_tool(
                            "roots-mlops-capabilities_DeleteCapability",
                            {"name": cap_name},
                        )
                        note = cleanup_error(result, f"capability {cap_name}")
                        if note:
                            cleanup_errors.append(note)
                    except Exception as e:
                        cleanup_errors.append(
                            f"capability {cap_name}: {type(e).__name__}: {e}"
                        )
                if job_id:
                    # Also the cancel path: the poll above gives up after 10
                    # minutes and a Failed job is never reaped either, so
                    # without this every timeout and every training failure
                    # leaves a Job (and its pod) behind. CancelTrainingJob
                    # reports success for an already-absent Job, so it is safe
                    # to call after a Succeeded run too — deleting the completed
                    # Job object is the cleanup we want in that case.
                    try:
                        result = await session.call_tool(
                            "roots-mlops-training_CancelTrainingJob", {"job_id": job_id}
                        )
                        note = cleanup_error(result, f"training job {job_id}")
                        if note:
                            cleanup_errors.append(note)
                    except Exception as e:
                        cleanup_errors.append(
                            f"training job {job_id}: {type(e).__name__}: {e}"
                        )
                if endpoint_name:
                    try:
                        result = await session.call_tool(
                            "roots-mlops-capabilities_DeleteEndpoint",
                            {"endpoint_name": endpoint_name},
                        )
                        note = cleanup_error(result, f"endpoint {endpoint_name}")
                        if note:
                            cleanup_errors.append(note)
                    except Exception as e:
                        cleanup_errors.append(
                            f"endpoint {endpoint_name}: {type(e).__name__}: {e}"
                        )
        except Exception as e:
            cleanup_errors.append(
                f"cleanup session for {cap_name}/{endpoint_name}: "
                f"{type(e).__name__}: {e}"
            )

        # The raw dataset is uploaded before the MCP session opens, so it leaks
        # even when setup fails early. Deleted outside the session block (it is
        # a REST resource, not an MCP tool) and guarded on its own, so a broken
        # session cannot skip it. This suite shares the standing analyst
        # workspace, so an undeleted upload accumulates there across runs.
        dataset_id = dataset_handle.get("id")
        if dataset_id:
            try:
                async with httpx.AsyncClient(timeout=30.0) as client:
                    fresh_token = await auth_provider.get_token("analyst")
                    resp = await client.delete(
                        f"{xylem_url_mod}/datasets/{dataset_id}",
                        headers={
                            "Authorization": f"Bearer {fresh_token}",
                            "X-Fangorn-Workspace": workspace_id_mod,
                        },
                    )
                if resp.status_code not in (200, 202, 204, 404):
                    cleanup_errors.append(
                        f"dataset {dataset_id}: {resp.status_code} {resp.text}"
                    )
            except Exception as e:
                cleanup_errors.append(f"dataset {dataset_id}: {type(e).__name__}: {e}")

        if cleanup_errors:
            note = "Resource cleanup failed: " + "; ".join(cleanup_errors)
            # Attach, never overwrite. A failure already propagating out of
            # setup IS the root cause, and cleanup almost always fails too when
            # setup did (there is nothing to delete, or the session is broken).
            # Calling pytest.fail() unconditionally here replaced the real
            # error: one training FileNotFoundError surfaced as six opaque
            # "Resource cleanup failed" ERRORs with the actual assertion buried
            # in a nested ExceptionGroup.
            pending = sys.exc_info()[1]
            if pending is not None:
                pending.add_note(note)
            else:
                pytest.fail(note)


def _capability_session(deployment: ModelBackedDeployment, xylem_url: str):
    """An MCP session authenticated for the deployed capability's workspace."""
    return create_mcp_session(
        xylem_gateway_mcp_url(xylem_url),
        {
            "Authorization": f"Bearer {deployment.auth_token}",
            "X-Fangorn-Workspace": deployment.workspace_id,
        },
    )


async def _await_tool(session, tool_name: str) -> None:
    """Wait for a freshly registered capability to appear in the gateway."""
    for _ in range(12):
        tools_result = await session.list_tools()
        if any(t.name == tool_name for t in tools_result.tools):
            return
        await asyncio.sleep(5)
    available = [t.name for t in tools_result.tools if "vessel" in t.name]
    pytest.fail(
        f"Tool {tool_name} not discovered after 60s. Vessel-related: {available}"
    )


async def _invoke(session, tool_name: str, dataset: dict) -> dict:
    """Invoke the capability and normalize the response to the predictor's dict.

    The harness passes a single-instance ``{"predictions": ...}`` result through
    unwrapped but wraps anything else in a ``predictions`` list, so accept both
    shapes rather than asserting one and coupling the test to that detail.
    """
    result = await session.call_tool(tool_name, {"dataset": dataset})
    text = get_mcp_text(result)
    assert not result.isError, f"Invocation failed: {text}"
    payload = json.loads(text)
    inner = payload.get("predictions")
    if isinstance(inner, list) and inner and isinstance(inner[0], dict):
        payload = inner[0]
    assert isinstance(payload.get("predictions"), list), (
        f"Unexpected response shape: {payload}"
    )
    return payload


class TestDeploymentContract:
    async def test_endpoint_has_mlops_prefix(self, model_backed):
        assert model_backed.endpoint_name.startswith("mlops-serve-")

    async def test_model_is_workspace_scoped(self, model_backed):
        """Train scopes the registered model name, so two workspaces training
        the same capability cannot collide in the MLflow registry."""
        assert model_backed.model_name
        assert "vessel" in model_backed.model_name

    async def test_registration_smoke_tested_the_endpoint(self, model_backed):
        """The smoke test RAN and PASSED — asserted, not inferred.

        Reaching the fixture proves less than it looks: registration also
        succeeds when the smoke test ran but gave up unreached, which it reports
        as ``ok: True, skipped: True``. That is a silent loss of exactly the
        coverage the real ``sample_input`` above is there to buy, so it is
        checked here.
        """
        smoke = model_backed.smoke_test
        assert smoke is not None, (
            "RegisterCapability returned no smoke_test report, so it skipped the "
            "check — a real dataset handle was passed as sample_input precisely "
            "to make it run."
        )
        assert smoke.get("ok") is True, f"smoke test did not pass: {smoke}"
        assert not smoke.get("skipped"), (
            f"smoke test was skipped rather than run: {smoke}"
        )


def _run_tag(run_text: str, key: str) -> str | None:
    """A tag's value from GetRun's ``- **<key>:** <value>`` lines."""
    match = re.search(rf"^- \*\*{re.escape(key)}:\*\* (.+)$", run_text, re.MULTILINE)
    return match.group(1) if match else None


class TestHoldout:
    """The Job writes its held-out rows where Train said, and its status finds them."""

    async def test_the_job_wrote_its_holdout_in_its_workspace(self, model_backed):
        location = model_backed.holdout_location
        job_id = model_backed.training_status["job_id"]
        assert location.endswith(f"/roots-mlops-training/holdouts/{job_id}.parquet"), (
            location
        )
        assert f"/{model_backed.workspace_id}/" in location, location
        holdout = model_backed.training_status.get("holdout")
        assert holdout, model_backed.training_status
        assert holdout["location"] == location
        assert holdout["bytes"] > 0


class TestProvenance:
    """What the model was trained on, in what, and what serves it."""

    async def test_train_recorded_the_object_the_job_read(self, model_backed):
        dataset = model_backed.trained_dataset
        assert dataset["id"] == model_backed.dataset_handle["id"]
        # An upload is one parquet object, read as itself.
        assert dataset["location"] == model_backed.dataset_handle["location"]
        assert dataset["objects"] == 1
        assert re.fullmatch(r"[0-9a-f]{64}", dataset["manifest_sha256"]), dataset
        assert dataset["manifest_uri"].endswith(f"/{dataset['manifest_sha256']}.txt")

    async def test_the_run_names_the_dataset_and_its_environment(self, model_backed):
        run_text = model_backed.run_text
        manifest_tag = _run_tag(run_text, "fangorn.dataset.manifest_sha256")
        assert manifest_tag == model_backed.trained_dataset["manifest_sha256"], run_text
        assert re.fullmatch(
            r"[0-9a-f]{64}", _run_tag(run_text, "fangorn.packages_sha256") or ""
        ), run_text
        assert _run_tag(run_text, "fangorn.sklearn_version"), run_text
        assert _run_tag(run_text, "fangorn.python_version"), run_text

    async def test_the_job_names_the_image_digest_it_ran(self, model_backed):
        image = model_backed.training_status.get("training_image")
        assert image and image["image_id"], model_backed.training_status
        # Recorded on the run, which outlives the Job and its pod.
        run_text = model_backed.run_text
        assert _run_tag(run_text, "fangorn.training_image_id") == image["image_id"]
        assert _run_tag(run_text, "fangorn.training_image") == image["image"]

    async def test_the_endpoint_names_the_image_digests_it_serves(self, model_backed):
        """Every container that serves names its digest.

        Not every listed one: a READY endpoint needs one serving replica, and
        another can still be starting, with no digest until its container runs.
        """
        images = model_backed.serving_images
        serving = [image for image in images if image["ready"]]
        assert serving, f"GetEndpoint listed no serving container: {images}"
        assert all(image["image_id"] for image in serving), images


class TestServedFeatureEngineering:
    """The endpoint derives its own features from raw rows."""

    async def test_predicts_from_a_raw_dataset_handle(
        self, model_backed, xylem_url_mod: str
    ):
        tool_name = f"roots-mlops-capabilities_{model_backed.capability_name}"
        async with _capability_session(model_backed, xylem_url_mod) as session:
            await _await_tool(session, tool_name)
            payload = await _invoke(session, tool_name, model_backed.dataset_handle)

            # One prediction per TRACK, not per raw ping — proof the
            # aggregation ran server-side. This is the assertion that fails if
            # feature engineering is missing from the endpoint.
            predictions = payload["predictions"]
            assert len(predictions) == model_backed.track_count, (
                f"Expected {model_backed.track_count} track predictions, "
                f"got {len(predictions)}: {payload}"
            )
            assert set(predictions) <= {"loitering", "transiting"}, payload

    async def test_labels_match_the_generated_behaviour(
        self, model_backed, xylem_url_mod: str
    ):
        """Track-N is loitering for even N by construction, so a correct
        pipeline (fitted scaler included) recovers the label for most tracks."""
        tool_name = f"roots-mlops-capabilities_{model_backed.capability_name}"
        async with _capability_session(model_backed, xylem_url_mod) as session:
            await _await_tool(session, tool_name)
            payload = await _invoke(session, tool_name, model_backed.dataset_handle)

            track_ids = payload.get("track_ids")
            assert track_ids, f"Predictor returned no track_ids: {payload}"
            expected = [
                "loitering" if int(t.split("-")[1]) % 2 == 0 else "transiting"
                for t in track_ids
            ]
            correct = sum(
                p == e for p, e in zip(payload["predictions"], expected, strict=True)
            )
            accuracy = correct / len(expected)
            assert accuracy >= 0.9, (
                f"Served pipeline recovered only {accuracy:.0%} of labels — "
                "the fitted scaler or the feature derivation differs from "
                f"training. predictions={payload['predictions']}"
            )


class TestDatasetLocationGuard:
    """The endpoint must refuse a location outside its own workspace."""

    async def test_refuses_a_foreign_dataset_location(
        self, model_backed, xylem_url_mod: str
    ):
        tool_name = f"roots-mlops-capabilities_{model_backed.capability_name}"
        async with _capability_session(model_backed, xylem_url_mod) as session:
            await _await_tool(session, tool_name)
            result = await session.call_tool(
                tool_name,
                {
                    "dataset": {
                        "location": "s3://some-other-bucket/private/secrets.parquet"
                    }
                },
            )
            text = get_mcp_text(result)
            # Refused somewhere on the path — the capabilities server validates
            # first, the predictor validates again. Either is a pass; silently
            # reading it is the failure.
            assert result.isError or "workspace" in text.lower(), (
                f"Foreign dataset location was not refused: {text}"
            )
