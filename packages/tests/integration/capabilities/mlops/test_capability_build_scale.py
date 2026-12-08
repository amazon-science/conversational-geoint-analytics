"""Capability build at data scale — 10k rows through the full build lifecycle.

Validates that the upload → S3 → K8s Job mount → train → deploy → register path
handles non-trivial data volumes when chat hands the build to a model-builder.
The build time should be comparable to the 20-row lifecycle test (~5-10 min)
since sklearn training on 10k × 4 numeric features takes seconds; the bottleneck
is LLM reasoning and pod scheduling.

This test runs as a separate CI matrix entry so it executes in parallel with the
main lifecycle suite.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/mlops/test_capability_build_scale.py -v
"""

from __future__ import annotations

import os
import random
import uuid
from typing import AsyncIterator

import httpx
import pytest
from build_helpers_capability import (
    SCALE_PYTEST_TIMEOUT_S,
    BuildResult,
    submit_capability_build,
    teardown_build_artifacts,
)
from conftest import (
    MCP_TIMEOUT_LLM,
    assert_predictions_are_labels,
    create_mcp_session,
    get_all_mcp_text,
    get_mcp_text,
    xylem_gateway_mcp_url,
)
from seed_data_capabilities import FEATURE_COLUMNS

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.capability,
    pytest.mark.llm,
    pytest.mark.timeout(SCALE_PYTEST_TIMEOUT_S),
    pytest.mark.skipif(
        os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
        reason="LLM tests disabled (SKIP_LLM_TESTS=true)",
    ),
]

NUM_ROWS = 10_000


def _generate_rows(n: int, seed: int = 42) -> list[dict]:
    """Generate n rows of classifiable weather data.

    Uses deterministic random so the dataset is reproducible across
    runs. The decision boundary is simple enough that any reasonable
    classifier should achieve >70% accuracy, making the holdout smoke
    test likely to pass.
    """
    rng = random.Random(seed)
    rows = []
    for _ in range(n):
        temp = rng.uniform(5.0, 35.0)
        humidity = rng.uniform(20, 100)
        wind = rng.uniform(0, 50)
        pressure = rng.uniform(985, 1025)

        # Simple decision boundary for reproducibility.
        if humidity > 80 and wind > 30:
            weather = "storm"
        elif humidity > 65 and pressure < 1005:
            weather = "rain"
        else:
            weather = "clear"

        rows.append({
            "temperature": round(temp, 1),
            "humidity": round(humidity, 0),
            "wind_speed": round(wind, 1),
            "pressure": round(pressure, 0),
            "weather": weather,
        })
    return rows


# =============================================================================
# Module-scoped fixtures
# =============================================================================


@pytest.fixture(scope="module")
def entmoot_url() -> str:
    from fixtures.services import GATEWAY_URL

    return f"{GATEWAY_URL}/entmoot/api/v1"


@pytest.fixture(scope="module")
def xylem_url() -> str:
    from fixtures.services import GATEWAY_URL

    return f"{GATEWAY_URL}/xylem/api/v1"


@pytest.fixture(scope="module")
async def auth_token(auth_provider) -> str:
    return await auth_provider.get_token("analyst")


@pytest.fixture(scope="module")
async def workspace_id(auth_token: str) -> AsyncIterator[str]:
    """Mint a fresh workspace for this module's build (per-run isolation).

    Previously resolved the analyst's fixed home workspace, which every run
    and every parallel xdist worker shared — so one run's teardown could
    delete another's datasets. Minting a per-module workspace makes the
    boundary unique; teardown soft-deletes it (and GCs everything created
    inside, so no cross-test cedar-* sweep is needed).
    """
    from fixtures.auth import create_isolated_workspace, delete_isolated_workspace

    async with httpx.AsyncClient(timeout=30.0) as client:
        ws_id = await create_isolated_workspace(
            client, auth_token, name=f"capability-scale-{uuid.uuid4().hex[:8]}"
        )
        try:
            yield ws_id
        finally:
            # Archive regardless of status — a failing test body must not
            # leak the minted workspace into the shared environment.
            await delete_isolated_workspace(client, auth_token, ws_id)


@pytest.fixture(scope="module")
def scale_dataset_id() -> str:
    """The 10k-row dataset the build is asked to train on."""
    return f"capability-scale-{uuid.uuid4().hex[:8]}"


@pytest.fixture(scope="module")
async def scale_build(
    auth_token: str,
    workspace_id: str,
    entmoot_url: str,
    xylem_url: str,
    scale_dataset_id: str,
) -> AsyncIterator[BuildResult]:
    """Build a capability from a 10k-row dataset."""
    dataset_id = scale_dataset_id
    rows = _generate_rows(NUM_ROWS)

    async with httpx.AsyncClient(
        headers={"Authorization": f"Bearer {auth_token}"},
        timeout=60.0,
    ) as client:
        # Seed the large dataset — increased timeout for upload.
        resp = await client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "capability-test",
                "title": f"Weather Scale Test ({NUM_ROWS} rows)",
                "description": (
                    f"Synthetic weather dataset with {NUM_ROWS} rows. "
                    "Numeric features (temperature, humidity, wind_speed, pressure) "
                    "and categorical target (weather: clear/rain/storm)."
                ),
                "data": rows,
            },
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=120.0,
        )
        assert resp.status_code in (201, 409), (
            f"Seeding {NUM_ROWS}-row dataset failed: {resp.status_code} "
            f"{resp.text[:500]}"
        )

        result: BuildResult | None = None
        try:
            result = await submit_capability_build(
                client,
                entmoot_url,
                xylem_url,
                workspace_id,
                prompt=(
                    f"Train a classifier on workspace dataset `{dataset_id}` and "
                    f"ship it as a reusable capability. Target column: weather. "
                    f"Features: temperature, humidity, wind_speed, pressure. "
                    f"Use these four numeric columns directly as model inputs, "
                    f"with no derived or encoded features: the capability's "
                    f"input schema must accept exactly these four columns."
                ),
                auth_token=auth_token,
            )
            yield result
        finally:
            # Full teardown via the shared helper (capability -> KServe
            # endpoint(s) -> datasets, logging failures loudly).
            # KEEP_BUILD_ENDPOINT keeps the InferenceService up for manual
            # inspection while still removing the capability + datasets.
            await teardown_build_artifacts(
                client=client,
                xylem_url=xylem_url,
                workspace_id=workspace_id,
                auth_token=auth_token,
                result=result,
                dataset_id=dataset_id,
                delete_endpoints=not os.environ.get("KEEP_BUILD_ENDPOINT"),
            )


# =============================================================================
# Tests
# =============================================================================


class TestScaleBuildContract:
    """The 10k-row build should produce the same contract as the
    20-row lifecycle test — validating that volume doesn't break
    the upload, training, or registration paths."""

    async def test_build_completes_with_all_refs(
        self, scale_build: BuildResult
    ) -> None:
        assert scale_build.endpoint_ref.startswith("mlops-serve-")
        assert scale_build.model_name
        assert scale_build.capability_ref
        assert scale_build.capability_name

    async def test_capability_invocable(
        self,
        scale_build: BuildResult,
        xylem_url: str,
    ) -> None:
        """The capability trained on 10k rows should respond to invocation."""
        qualified = f"roots-mlops-capabilities_{scale_build.capability_name}"
        payload = {col: _generate_rows(1, seed=99)[0][col] for col in FEATURE_COLUMNS}

        mcp_url = xylem_gateway_mcp_url(xylem_url)
        headers = {
            "X-Fangorn-Workspace": scale_build.workspace_id,
            "Authorization": f"Bearer {scale_build.auth_token}",
        }
        async with create_mcp_session(mcp_url, headers, MCP_TIMEOUT_LLM) as session:
            result = await session.call_tool(name=qualified, arguments=payload)

        if result.isError:
            body = " ".join(get_all_mcp_text(result))
            pytest.fail(f"Scale capability invocation failed: {body[:500]}")
        body = get_mcp_text(result)
        # This is the SCALE contract: prove the 10k-row-trained capability is
        # invocable and returns a prediction. Match the canonical invocation
        # contract in test_seads_build_lifecycle::TestCapabilityInvocation —
        # assert a prediction field is present, NOT that a single random row
        # decodes to a specific class (a single holdout row may legitimately
        # mispredict; model quality is proven by the better-than-chance test,
        # not here). We DO assert the predicted VALUE is one of the original
        # class labels: an encoded class index (e.g. {"predictions": [0]})
        # is a broken mapping, not a valid native shape — the served capability
        # must return the label strings its target column held. (The old
        # class-equality assertion predated that contract — this test was
        # disabled from May until the scale leg was re-enabled.)
        assert "prediction" in body.lower(), (
            f"Response missing prediction field: {body[:300]}"
        )
        assert_predictions_are_labels(
            result,
            allowed={"clear", "rain", "storm"},
            where="test_capability_invocable[scale]",
        )

    async def test_training_read_the_uploaded_dataset(
        self,
        scale_build: BuildResult,
        scale_dataset_id: str,
    ) -> None:
        """The build trained on the 10k-row upload and evaluated the model: the
        dataset reached the Job pod, which shares no filesystem with the
        notebook, and the training run logged the holdout metric."""
        assert scale_build.spec.get("dataset_id") == scale_dataset_id, (
            f"The build trained on {scale_build.spec.get('dataset_id')!r}, not "
            f"the uploaded {scale_dataset_id!r}"
        )
        metric = scale_build.spec.get("primary_metric")
        assert metric in scale_build.eval_metrics, (
            f"The capability does not carry the build's holdout {metric!r}: "
            f"{scale_build.eval_metrics}"
        )
