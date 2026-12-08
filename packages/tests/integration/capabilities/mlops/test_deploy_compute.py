"""Integration test: deploy stateless compute functions as capabilities.

The deterministic tests deploy and register a compute predictor through the
roots tools directly, following the capability lifecycle test pattern: a
module-scoped fixture deploys the capability once, all test classes assert
against the shared result, and teardown cleans up KServe endpoints + capability
registrations. The LLM test asks chat for the same kind of capability, which
reaches roots as a compute build from the model-builder.

Run with:
    make dev && make port-forward

    # Deterministic only (fast):
    uv run pytest packages/tests/integration/capabilities/mlops/test_deploy_compute.py -v -m "not llm"

    # Full including LLM (requires AWS creds):
    uv run pytest packages/tests/integration/capabilities/mlops/test_deploy_compute.py -v
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import AsyncIterator

import httpx
import pytest
from build_helpers_capability import (
    SCALE_PYTEST_TIMEOUT_S,
    BuildResult,
    deploy_compute_endpoint,
    submit_capability_build,
    teardown_build_artifacts,
)
from conftest import (
    cleanup_error,
    create_mcp_session,
    get_mcp_text,
    xylem_gateway_mcp_url,
)
from fixtures._cluster import kubectl_json

pytestmark = [
    pytest.mark.asyncio(loop_scope="module"),
    pytest.mark.capability,
    pytest.mark.timeout(300),
]

MLOPS_NAMESPACE = "fangorn-mlops"
# Every capability the deterministic fixture deploys is named with this prefix,
# so its stale-run sweep can never match another test's capability.
_FFT_CAP_PREFIX = "fft-compute-"

# ---------------------------------------------------------------------------
# Predictor source code
# ---------------------------------------------------------------------------

FFT_PREDICTOR_CODE = (
    Path(__file__).parent / "predictors" / "fft_predictor.py"
).read_text()

FFT_INPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "signal": {
            "type": "array",
            "items": {"type": "number"},
            "description": "Time series values (evenly spaced)",
        },
        "stride_hours": {
            "type": "number",
            "description": "Spacing between values in hours",
        },
    },
    "required": ["signal"],
}

FFT_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "dominant_period": {"type": "number"},
        "power": {"type": "number"},
    },
}


# ---------------------------------------------------------------------------
# Shared result dataclass
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DeployResult:
    capability_name: str
    endpoint_name: str
    auth_token: str
    workspace_id: str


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


@pytest.fixture(scope="module")
async def deployed_fft(
    require_component_module,
    auth_provider,
    xylem_url_mod: str,
    auth_token_mod: str,
    workspace_id_mod: str,
) -> AsyncIterator[DeployResult]:
    """Deploy FFT predictor, wait for READY, register, yield result, teardown.

    The gate is awaited first and is deliberately the module-scoped one: pytest
    instantiates higher-scoped fixtures before lower-scoped ones, so a
    function-scoped ``require_*`` gate on the tests would run only *after* this
    fixture had already called ``roots-mlops-training_Deploy`` — which is exactly how
    this file used to error with ``Unknown tool: roots-mlops-training_Deploy`` on an
    mlops-disabled cluster instead of skipping. Every one of the three servers
    is mlops-gated in the chart, so all three skip together when
    ``features.mlops`` is off and FAIL if it is on but a server is unreachable.
    """
    await require_component_module(
        "roots_mlops_training", "roots_mlops_kserve", "roots_mlops_capabilities"
    )

    cap_name = f"{_FFT_CAP_PREFIX}{uuid.uuid4().hex[:6]}"
    mcp_url = xylem_gateway_mcp_url(xylem_url_mod)
    headers = {
        "Authorization": f"Bearer {auth_token_mod}",
        "X-Fangorn-Workspace": workspace_id_mod,
    }

    endpoint_name: str | None = None
    registered = False
    try:
        async with create_mcp_session(mcp_url, headers) as session:
            # Pre-cleanup: delete THIS fixture's stale ISVCs and capabilities
            # from prior runs, matched by its own name prefix only. This runs
            # in the analyst's shared home workspace while the `llm mlops
            # deploy` CI leg runs concurrently against the same env; a broad
            # "fft"/"periodicity" match here used to delete that leg's live
            # fft_periodicity_* capability mid-test (jobs 24824611, 24867363).
            try:
                stale_eps = await session.call_tool(
                    "roots-mlops-kserve_ListEndpoints", {}
                )
                stale_text = get_mcp_text(stale_eps)
                stale_data = json.loads(stale_text)
                for ep in stale_data.get("endpoints", []):
                    name = ep.get("name", "")
                    if name.startswith(f"mlops-serve-{_FFT_CAP_PREFIX}"):
                        await session.call_tool(
                            "roots-mlops-capabilities_DeleteEndpoint",
                            {"endpoint_name": name},
                        )
            except Exception:
                pass
            # Use a local — must not clobber this run's cap_name below.
            try:
                tools_result = await session.list_tools()
                stale_tool_prefix = (
                    "roots-mlops-capabilities_" + _FFT_CAP_PREFIX.replace("-", "_")
                )
                for tool in tools_result.tools:
                    if tool.name.startswith(stale_tool_prefix):
                        stale_cap = tool.name.replace("roots-mlops-capabilities_", "")
                        await session.call_tool(
                            "roots-mlops-capabilities_DeleteCapability",
                            {"name": stale_cap},
                        )
            except Exception:
                pass

            # Deploy
            fft_sample = {
                "signal": [0.0, 1.0, 0.0, -1.0, 0.0, 1.0, 0.0, -1.0],
                "stride_hours": 1.0,
            }
            endpoint_name = await deploy_compute_endpoint(
                session,
                capability_name=cap_name,
                code=FFT_PREDICTOR_CODE,
                input_schema=FFT_INPUT_SCHEMA,
                output_schema=FFT_OUTPUT_SCHEMA,
                sample_input=fft_sample,
            )

            # Register as capability — sample_input must produce a valid
            # response so the smoke test passes.
            reg_result = await session.call_tool(
                "roots-mlops-capabilities_RegisterCapability",
                {
                    "name": cap_name,
                    "endpoint_name": endpoint_name,
                    "model_name": endpoint_name,
                    "description": "FFT periodicity detector for time series.",
                    "instructions": (
                        "## Data sources\nAccepts raw time series signal array.\n\n"
                        "## Preprocessing\nNone required.\n\n"
                        "## Invocation\nRealtime-first, single-row.\n\n"
                        "## Caveats\nRequires at least 4 data points."
                    ),
                    "input_schema": FFT_INPUT_SCHEMA,
                    "output_schema": FFT_OUTPUT_SCHEMA,
                    "kind": "compute",
                    "sample_input": fft_sample,
                },
            )
            reg_text = get_mcp_text(reg_result)
            assert not reg_result.isError, f"Registration failed: {reg_text}"
            # RegisterCapability canonicalizes the name (folds '-' to '_' so the
            # MCP tool name can't collide under Strands' separator-insensitivity).
            # Adopt the name the server actually stored — that's the gateway tool
            # name we'll discover and invoke, and the name teardown must delete.
            cap_name = json.loads(reg_text.split("\n")[0])["name"]
            registered = True

        yield DeployResult(
            capability_name=cap_name,
            endpoint_name=endpoint_name,
            auth_token=auth_token_mod,
            workspace_id=workspace_id_mod,
        )
    finally:
        # Teardown: delete capability + KServe endpoint. Runs even when setup
        # raised part-way through, so a half-built deployment still gets reaped.
        # Use fresh auth in case the original token expired during the test.
        #
        # Each delete is guarded INDEPENDENTLY. A single try/except around both
        # meant a failing first call skipped the second: when registration
        # failed after a successful deploy, teardown tried to delete a
        # capability that was never stored, threw, and left the KServe
        # InferenceService (a running pod) behind — the fft-compute-* leak.
        cleanup_errors: list[str] = []
        try:
            fresh_token = await auth_provider.get_token("analyst")
            teardown_headers = {
                "Authorization": f"Bearer {fresh_token}",
                "X-Fangorn-Workspace": workspace_id_mod,
            }
            async with create_mcp_session(mcp_url, teardown_headers) as session:
                # Only registered when RegisterCapability succeeded; otherwise
                # there is nothing to delete and the call would fail for free.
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
        if cleanup_errors:
            pytest.fail("Resource cleanup failed: " + "; ".join(cleanup_errors))


# ---------------------------------------------------------------------------
# Tests: assert against the shared deployed capability
# ---------------------------------------------------------------------------


class TestDeployContract:
    """Verify the deployment produced correct refs."""

    async def test_endpoint_has_mlops_prefix(self, deployed_fft: DeployResult):
        assert deployed_fft.endpoint_name.startswith("mlops-serve-")

    async def test_capability_name_matches(self, deployed_fft: DeployResult):
        # RegisterCapability canonicalizes '-' to '_', so the stored name is
        # fft_compute_<hex>, not the hyphenated form requested at deploy.
        assert deployed_fft.capability_name.startswith("fft_compute_")


class TestDeployAvailability:
    """A multi-replica endpoint survives a node drain only if its PDB covers it."""

    async def test_disruption_budget_covers_every_replica(
        self, deployed_fft: DeployResult
    ):
        name = deployed_fft.endpoint_name
        isvc = kubectl_json("get", "inferenceservice", name, "-n", MLOPS_NAMESPACE)
        replicas = isvc["spec"]["predictor"].get("minReplicas", 1)
        for _ in range(15):
            pdbs = kubectl_json(
                "get",
                "pdb",
                "-n",
                MLOPS_NAMESPACE,
                "--field-selector",
                f"metadata.name={name}",
            )["items"]
            expected = pdbs[0].get("status", {}).get("expectedPods") if pdbs else None
            if replicas == 1 or expected == replicas:
                break
            await asyncio.sleep(2)

        if replicas == 1:
            assert pdbs == [], "a single-replica endpoint gets no PDB"
            return
        (pdb,) = pdbs
        assert pdb["spec"]["maxUnavailable"] == 1
        assert expected == replicas, pdb.get("status")


class TestFFTCorrectness:
    """Invoke the deployed FFT capability and verify output."""

    async def test_detects_24h_period(
        self, deployed_fft: DeployResult, xylem_url_mod: str
    ):
        """sin(2π*t/24) sampled every 3h → dominant period = 24h."""
        mcp_url = xylem_gateway_mcp_url(xylem_url_mod)
        headers = {
            "Authorization": f"Bearer {deployed_fft.auth_token}",
            "X-Fangorn-Workspace": deployed_fft.workspace_id,
        }
        async with create_mcp_session(mcp_url, headers) as session:
            # Wait for capability tool to appear in gateway registry
            tool_name = f"roots-mlops-capabilities_{deployed_fft.capability_name}"
            for _ in range(12):
                tools_result = await session.list_tools()
                if any(t.name == tool_name for t in tools_result.tools):
                    break
                await asyncio.sleep(5)
            else:
                available = [t.name for t in tools_result.tools if "fft" in t.name]
                pytest.fail(
                    f"Tool {tool_name} not discovered after 60s. "
                    f"FFT-related tools: {available}"
                )

            n_points = 7 * 8  # 7 days at 3h stride
            signal = [math.sin(2 * math.pi * i / 8) for i in range(n_points)]
            result = await session.call_tool(
                tool_name,
                {"signal": signal, "stride_hours": 3.0},
            )
            text = get_mcp_text(result)
            assert not result.isError, f"Invocation failed: {text}"
            prediction = json.loads(text)
            preds = prediction.get("predictions", [prediction])
            dominant_period = preds[0].get("dominant_period")
            assert dominant_period is not None, f"No period returned: {preds}"
            assert abs(dominant_period - 24.0) < 1.0, (
                f"Expected ~24h, got {dominant_period}h"
            )


# ---------------------------------------------------------------------------
# LLM test: chat ships a deterministic computation without training
# ---------------------------------------------------------------------------


@pytest.mark.llm
# A chat turn, then the build: the timing chain build_helpers_capability pins.
@pytest.mark.timeout(SCALE_PYTEST_TIMEOUT_S)
@pytest.mark.skipif(
    os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
    reason="LLM tests disabled (SKIP_LLM_TESTS=true)",
)
class TestAgentDeploysCompute:
    """Asked for a fixed computation, chat ships a compute build: the
    model-builder submits code and no training, and the capability computes."""

    async def test_agent_deploys_fft_without_training(
        self,
        require_roots_mlops_training,
        require_roots_mlops_capabilities,
        auth_token,
        isolated_workspace_id,
    ):
        """Give the agent a clear compute task: it ships code, not a model.

        Runs in a freshly minted workspace, not the analyst's shared home one:
        the `capabilities mlops nonllm` CI leg runs concurrently against the
        same env and its fixtures sweep capabilities in the home workspace, which
        deleted this test's capability between the build registering it and the
        test reading it back ("roots lists no capability ... Listed: []").
        Capabilities and endpoints are workspace-scoped, so an own workspace
        is untouchable by other legs.
        """
        from fixtures.services import GATEWAY_URL

        workspace_id = isolated_workspace_id

        entmoot_url = f"{GATEWAY_URL}/entmoot/api/v1"
        xylem_url = f"{GATEWAY_URL}/xylem/api/v1"
        capability_name = f"fft_periodicity_{uuid.uuid4().hex[:6]}"
        prompt = (
            f"Ship me a reusable periodicity-detection capability named exactly "
            f"{capability_name}. It takes `signal`, an array of evenly spaced "
            f"time-series values, and `stride_hours`, the hours between samples, "
            f"and returns `dominant_period`, the dominant period in hours, found "
            f"with a numpy FFT. Pure deterministic computation: no model training "
            f"is needed."
        )
        result: BuildResult | None = None
        async with httpx.AsyncClient(
            headers={"Authorization": f"Bearer {auth_token}"},
            timeout=30.0,
        ) as client:
            try:
                result = await submit_capability_build(
                    client,
                    entmoot_url,
                    xylem_url,
                    workspace_id,
                    prompt,
                    auth_token=auth_token,
                )
                recipe = result.spec.get("recipe") or {}
                assert result.spec.get("task_type") == "compute", result.spec
                assert not recipe.get("training_code"), (
                    "A compute build ships code and trains nothing"
                )
                assert not result.model_uri, (
                    f"A compute capability serves no trained model, got "
                    f"{result.model_uri!r}"
                )
                period = await _dominant_period_of_a_daily_sine(
                    xylem_url, workspace_id, auth_token, result.capability_name
                )
                assert abs(period - 24.0) < 1.0, f"Expected ~24h, got {period}h"
            finally:
                # A failed build removes what it made; a finished one is torn
                # down here. One that registered under the pinned name before the
                # refs could be read is reaped by name.
                if result is not None:
                    await teardown_build_artifacts(
                        client=client,
                        xylem_url=xylem_url,
                        workspace_id=workspace_id,
                        auth_token=auth_token,
                        result=result,
                        dataset_id=None,
                    )
                else:
                    await _reap_capability(
                        xylem_url, workspace_id, auth_token, capability_name
                    )


async def _dominant_period_of_a_daily_sine(
    xylem_url: str, workspace_id: str, auth_token: str, capability_name: str
) -> float:
    """Invoke the capability on sin(2π*t/24) sampled hourly; return its period.

    The agent writes the FFT code, so the probe must not depend on how it reads
    ``stride_hours``. With a 3h stride (24h = 8 samples) a build that took the
    stride as a sample RATE (``np.fft.rfftfreq(n, d=1/stride_hours)``) answered
    8/3 = 2.67h (job 24867363). At a 1h stride the spacing and the rate are both
    1, and the period in samples equals the period in hours, so every sane FFT
    reading of the contract answers 24h: the assertion checks that the deployed
    code computes a dominant period, not which unit convention the LLM chose.
    """
    headers = {
        "Authorization": f"Bearer {auth_token}",
        "X-Fangorn-Workspace": workspace_id,
    }
    tool_name = f"roots-mlops-capabilities_{capability_name}"
    async with create_mcp_session(xylem_gateway_mcp_url(xylem_url), headers) as session:
        # The gateway can take a refresh cycle to list a new capability.
        for _ in range(12):
            tools_result = await session.list_tools()
            if any(t.name == tool_name for t in tools_result.tools):
                break
            await asyncio.sleep(5)
        else:
            pytest.fail(f"Tool {tool_name} not discovered after 60s")
        # Seven whole days, so the 24h bin is exact and leaks nothing.
        signal = [math.sin(2 * math.pi * i / 24) for i in range(7 * 24)]
        invoked = await session.call_tool(
            tool_name, {"signal": signal, "stride_hours": 1.0}
        )
    text = get_mcp_text(invoked)
    assert not invoked.isError, f"Invocation failed: {text}"
    body = json.loads(text)
    predictions = body.get("predictions", [body])
    period = predictions[0].get("dominant_period")
    assert isinstance(period, (int, float)), f"No period returned: {predictions}"
    return float(period)


async def _reap_capability(
    xylem_url: str, workspace_id: str, auth_token: str, name: str
) -> None:
    """Best-effort delete by name; deleting a capability removes its endpoint."""
    headers = {
        "Authorization": f"Bearer {auth_token}",
        "X-Fangorn-Workspace": workspace_id,
    }
    try:
        async with create_mcp_session(
            xylem_gateway_mcp_url(xylem_url), headers
        ) as session:
            await session.call_tool(
                "roots-mlops-capabilities_DeleteCapability", {"name": name}
            )
    except Exception as e:  # noqa: BLE001 - teardown is best-effort
        logging.getLogger(__name__).warning("reap capability %s failed: %s", name, e)
