"""Capability build lifecycle — one real build, many assertions.

A ``scope="module"`` fixture drives a single classification build through chat
(~5-10 minutes). Every test class below asserts against the resulting
capability. If the whole file passes, we know:

    * the lead delegated the build to one model-builder and authored no model
      itself, and it reports the finished build when asked
    * the build trained on the workspace dataset and registered all the refs
      (endpoint / model / capability)
    * the build published its model as a candidate roots evaluated on the
      training holdout, with provenance and a publisher recorded
    * the capability surfaces through Xylem's gateway with the
      registered description + input schema
    * invocation over MCP reaches the predictor and returns predictions
    * the sandbox ``capabilities`` namespace lists and invokes it with no
      LLM, and a chat agent told to call it does
    * instructions follow the canonical section structure
    * MLflow and KServe know about the artifacts the capability points at
    * re-registration is in-place (same id, updated metadata)
    * a retrain asked for in chat publishes an evaluated candidate on a new
      endpoint and retires the old one, which keeps serving for the drain

The chat turn activates the ``automl`` skill and spawns a ``model-builder``
worker, which submits a build spec with ``automl.submit``. The platform then
trains (K8s Job), deploys (KServe InferenceService) and registers (Postgres +
dynamic MCP tool) the capability as its own execution, with no model call.

Workspace isolation and data volume live in sibling files — they need different
fixture shapes (two workspaces / a 10k-row seed).

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/mlops/test_capability_build_lifecycle.py -v
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
from typing import AsyncIterator

import httpx
import pytest
from build_helpers_capability import (
    BUILD_STATUS_TOOL,
    MODEL_AUTHORING_TOOL_PREFIXES,
    MODEL_BUILDER_ROLE,
    BuildResult,
    ask_about_build,
    call_log_from,
    call_payload,
    last_successful,
    lead_answer,
    lead_tool_calls,
    model_builder_tasks,
    retrain_capability,
    submit_capability_build,
    teardown_build_artifacts,
)
from conftest import (
    MCP_TIMEOUT_LLM,
    MCP_TIMEOUT_STANDARD,
    assert_prediction_values_are_labels,
    assert_predictions_are_labels,
    create_mcp_session,
    get_all_mcp_text,
    get_mcp_text,
    prediction_values_from_body,
    xylem_gateway_mcp_url,
)
from fixtures.scripts import (
    TERMINAL_STATUSES,
    delete_scripts,
    run_script_rest,
    save_script_rest,
)
from seed_data_capabilities import (
    FEATURE_COLUMNS,
    TARGET_COLUMN,
    sample_feature_payload,
    seed_dataset,
)

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.capability,
    pytest.mark.llm,
    # A build takes 5–10 minutes (the chat turn, then the K8s Job and KServe),
    # and the retrain test runs a second one. Override the default 120s
    # integration timeout for every test in this file.
    pytest.mark.timeout(2100),
    pytest.mark.skipif(
        os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
        reason="LLM tests disabled (SKIP_LLM_TESTS=true)",
    ),
]


# =============================================================================
# Module-scoped fixture: run one build and share it across every class.
# =============================================================================


# Module-scoped overrides for fixtures that the shared ``built_capability``
# below needs to consume. Pytest resolves fixtures by nearest scope, so
# these shadow the function-scoped versions in ``fixtures/`` whenever
# a test in this module asks for them. The sub-tests still get the same
# values; they're just cached once per module instead of once per test.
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
    inside, so no cross-test cedar-* sweep is needed). Unlike a shared/public
    workspace, there is no fallback path that silently re-shares state when
    creation fails — a failure here fails the fixture instead of degrading
    isolation quietly.
    """
    from fixtures.auth import create_isolated_workspace, delete_isolated_workspace

    async with httpx.AsyncClient(timeout=30.0) as client:
        ws_id = await create_isolated_workspace(
            client, auth_token, name=f"capability-lifecycle-{uuid.uuid4().hex[:8]}"
        )
        try:
            yield ws_id
        finally:
            # Archive regardless of status — a failing test body must not
            # leak the minted workspace into the shared environment.
            await delete_isolated_workspace(client, auth_token, ws_id)


@pytest.fixture(scope="module")
def lifecycle_dataset_id() -> str:
    """The seed dataset the build is asked to train on."""
    return f"capability-lifecycle-seed-{uuid.uuid4().hex[:8]}"


def _build_prompt(dataset_id: str, capability_name: str) -> str:
    """What a user asks for, plus the pins the assertions rely on."""
    return (
        f"Train a classifier on workspace dataset `{dataset_id}` and ship it as "
        f"a reusable capability named exactly {capability_name} (no prefix, "
        f"suffix, or algorithm tag). Target column: weather. Features: "
        f"temperature, humidity, wind_speed, pressure.\n\n"
        f"Callers will pass exactly these four raw readings and nothing else, so "
        f"the model must use them as they are: no derived or encoded features, "
        f"and an input schema with exactly these four properties."
    )


@pytest.fixture(scope="module")
async def built_capability(
    auth_token: str,
    workspace_id: str,
    entmoot_url: str,
    xylem_url: str,
    lifecycle_dataset_id: str,
) -> AsyncIterator[BuildResult]:
    """Run one classification build; yield the refs for assertions."""

    dataset_id = lifecycle_dataset_id
    # Pin a run-unique capability name so assertions match EXACTLY rather than
    # by LLM-chosen "family" (which collided in the shared analyst workspace: a
    # prior/concurrent run's shorter name could match this build's). The agent
    # is told to use this literal name, removing both the suffix-tolerance need
    # and the cross-run collision window.
    expected_capability = f"weather_classifier_{uuid.uuid4().hex[:8]}"

    async with httpx.AsyncClient(
        headers={"Authorization": f"Bearer {auth_token}"},
        timeout=30.0,
    ) as client:
        # Seed the training dataset.
        await seed_dataset(client, xylem_url, workspace_id, dataset_id)

        # Submit the build through chat and wait for it.
        result: BuildResult | None = None
        try:
            result = await submit_capability_build(
                client,
                entmoot_url,
                xylem_url,
                workspace_id,
                prompt=_build_prompt(dataset_id, expected_capability),
                auth_token=auth_token,
            )

            # Turn the run-unique-name isolation guarantee into a VERIFIED
            # invariant rather than trusting the LLM kept the pinned name. If
            # the model-builder chose a different (e.g. bare
            # ``weather_classifier``) name, two concurrent runs could collide —
            # registration upserts by name and the bare-name teardown
            # (TestCapabilityDeletion) could delete the other run's capability.
            # Skip loudly, matching the file's existing LLM-non-determinism
            # pattern (see ``_skip_if_schema_drift``).
            if result.capability_name != expected_capability:
                pytest.skip(
                    f"Agent ignored the pinned capability name: registered "
                    f"{result.capability_name!r}, expected "
                    f"{expected_capability!r}. Cannot guarantee shared-workspace "
                    f"isolation, so skipping rather than risk a cross-run collision."
                )

            # Wait for the KServe endpoint to actually serve traffic.
            # The build reports "completed" when the ISVC is created, but
            # the predictor pod may still be pulling its image / warming up.
            qualified = f"roots-mlops-capabilities_{result.capability_name}"
            mcp_url = xylem_gateway_mcp_url(xylem_url)
            headers = {
                "X-Fangorn-Workspace": workspace_id,
                "Authorization": f"Bearer {auth_token}",
            }
            payload = sample_feature_payload()
            for attempt in range(24):
                try:
                    async with create_mcp_session(
                        mcp_url, headers, MCP_TIMEOUT_STANDARD
                    ) as session:
                        probe = await session.call_tool(
                            name=qualified, arguments=payload
                        )
                    if not probe.isError:
                        break
                except Exception:
                    pass
                await asyncio.sleep(5)

            yield result
        finally:
            # Full teardown — tests must leave the cluster in the state
            # they found it. That means not just the registry row, but
            # every side-effect the build produced:
            #
            #   * capability row + MCP tool (roots-mlops-capabilities)
            #   * KServe InferenceService and its predictor pod
            #   * K8s training Job (if still around)
            #   * the seed dataset + agent-generated scratch datasets
            #
            # Without this, repeated test runs starve the cluster —
            # completed pods accumulate until new pods can't schedule.
            await _teardown_build_artifacts(
                client=client,
                xylem_url=xylem_url,
                entmoot_url=entmoot_url,
                workspace_id=workspace_id,
                auth_token=auth_token,
                result=result,
                dataset_id=dataset_id,
            )


@pytest.fixture(scope="module")
async def follow_up_events(
    built_capability: BuildResult, entmoot_url: str
) -> list[dict]:
    """The events of one later turn asking the lead how the build went.

    One turn serves every test that reads the reported result. It must run
    before the retrain, which makes a newer build the conversation's latest.
    """
    async with httpx.AsyncClient(
        headers={"Authorization": f"Bearer {built_capability.auth_token}"},
        timeout=30.0,
    ) as client:
        return await ask_about_build(client, entmoot_url, built_capability)


def _reported_status(built: BuildResult, follow_up: list[dict]) -> dict:
    """The lead's latest build check, which must have found the build completed.

    The lead may already have seen the build finish in the turn that submitted
    it, so its latest check can come from either turn.
    """
    status = last_successful(
        [*built.call_log, *call_log_from(follow_up)], BUILD_STATUS_TOOL
    )
    answer = lead_answer(follow_up)
    assert status, f"The lead never checked the build. It answered: {answer}"
    body = call_payload(status)
    assert body, f"Unreadable build status: {str(status.get('result'))[:500]}"
    assert body.get("build_id") == built.build_id, body
    assert body.get("status") == "completed", (
        f"The lead's latest check found the build {body.get('status')!r}, so "
        f"it answered without the result: {answer}"
    )
    return body


def _mcp_headers_for(build: BuildResult) -> dict[str, str]:
    """Build auth + workspace headers straight from the shared build."""
    return {
        "X-Fangorn-Workspace": build.workspace_id,
        "Authorization": f"Bearer {build.auth_token}",
    }


# Thin local alias for the shared helper — kept so call sites in this
# file stay short.  See fixtures/mcp.py for the full contract.
_xylem_gateway_mcp_url = xylem_gateway_mcp_url


def _skip_if_schema_drift(result, *, where: str) -> None:
    """Skip when the predictor 500s because its trained input_schema
    diverged from the seed feature set.

    The prompt forbids feature engineering, but the LLM occasionally adds
    derived columns anyway and registers a capability whose ``input_schema``
    carries them. The test only knows ``FEATURE_COLUMNS``, so invocation
    surfaces sklearn's ``feature names should match those that were passed
    during fit`` error. That's LLM non-determinism, not a platform regression —
    skip so the failure mode is visible without claiming a CI bug.
    """
    body = (
        " ".join(get_all_mcp_text(result))
        if hasattr(result, "isError")
        else str(result)
    )
    if "feature names should match those that were passed during fit" in body:
        pytest.skip(
            f"Agent ignored the no-feature-engineering constraint at "
            f"{where}: trained model expects features the seed payload "
            f"doesn't carry. Predictor error: {body[:300]}"
        )


async def _poll_for_tool(
    mcp_url: str, headers: dict, tool_name: str, max_attempts: int = 6
):
    """Poll list_tools until ``tool_name`` appears.

    Xylem runs multiple replicas, each with its own passthrough tool
    table that refreshes every 10s. After registration, the tool may
    not appear on the replica the test connects to for up to one
    refresh cycle. Polling accounts for this.
    """
    import asyncio

    for _ in range(max_attempts):
        async with create_mcp_session(
            mcp_url, headers, MCP_TIMEOUT_STANDARD
        ) as session:
            tools = await session.list_tools()
        names = {t.name for t in tools.tools}
        if tool_name in names:
            return tools
        await asyncio.sleep(2)
    return tools


async def _poll_rest_search_for_tool(
    client: httpx.AsyncClient,
    xylem_url: str,
    server_id: str,
    tool_name: str,
    workspace_id: str,
    max_attempts: int = 6,
) -> set[str]:
    """Poll the REST tools/search endpoint until ``tool_name`` appears.

    Same replica-propagation lag as ``_poll_for_tool`` (Xylem's passthrough
    tool table refreshes every 10s per replica), just hitting the REST
    surface instead of MCP ``list_tools``. Scoped to ``workspace_id`` — the
    capability only exists in the build's isolated workspace, so a bare
    request (which resolves to the caller's default workspace) would never
    find it, no matter how long we poll.
    """
    import asyncio

    names: set[str] = set()
    for _ in range(max_attempts):
        response = await client.get(
            f"{xylem_url}/gateway/tools/search",
            params={"server_id": server_id, "limit": 100},
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 200
        names = {item["tool"]["name"] for item in response.json().get("items", [])}
        if tool_name in names:
            return names
        await asyncio.sleep(2)
    return names


async def _call_through_gateway(
    build: BuildResult, xylem_url: str, tool: str, arguments: dict
):
    """Call one qualified tool through the Xylem gateway as the build's user."""
    async with create_mcp_session(
        _xylem_gateway_mcp_url(xylem_url), _mcp_headers_for(build), MCP_TIMEOUT_STANDARD
    ) as session:
        return await session.call_tool(name=tool, arguments=arguments)


# =============================================================================
# 1. Contract — what the agent produced
# =============================================================================


class TestCapabilityContract:
    """The registered capability carries everything a downstream consumer needs
    to address it, without inference."""

    async def test_build_reports_all_refs(self, built_capability: BuildResult) -> None:
        assert built_capability.endpoint_ref.startswith("mlops-serve-")
        assert built_capability.model_name
        assert built_capability.capability_ref
        assert built_capability.capability_name

    async def test_capability_name_is_mcp_tool_safe(
        self, built_capability: BuildResult
    ) -> None:
        """No dots, no spaces — agent followed the MCP tool naming rules."""
        name = built_capability.capability_name
        assert "." not in name and " " not in name
        assert name.replace("_", "").replace("-", "").isalnum()

    async def test_the_build_trained_and_evaluated_a_model(
        self, built_capability: BuildResult
    ) -> None:
        """A trained capability serves an MLflow model and carries its metric.

        Without this the file would also pass on a compute build that never
        touched the training path: the build registers the holdout metric only
        after a training run logged it and beat random guessing.
        """
        spec = built_capability.spec
        assert spec.get("task_type") == "classification", spec
        assert re.fullmatch(r"models:/[^/]+/\d+", built_capability.model_uri), (
            "A trained capability must register the exact MLflow model version "
            "its endpoint serves, so provenance resolves back to the training "
            f"run. Got model_uri={built_capability.model_uri!r}"
        )
        metric = spec.get("primary_metric")
        assert metric in built_capability.eval_metrics, (
            f"The capability does not carry the build's holdout {metric!r}: "
            f"{built_capability.eval_metrics}"
        )

    async def test_build_trained_on_the_workspace_dataset(
        self, built_capability: BuildResult, lifecycle_dataset_id: str
    ) -> None:
        """The build trains on the seeded workspace dataset, by id.

        The training Job runs in its own pod with no shared filesystem, so only
        a workspace dataset reaches it.
        """
        assert built_capability.spec.get("dataset_id") == lifecycle_dataset_id, (
            f"The build trained on {built_capability.spec.get('dataset_id')!r}, "
            f"not the seeded {lifecycle_dataset_id!r}"
        )


# =============================================================================
# 1b. Delegation — the lead hands the build over and reports it
# =============================================================================


class TestDelegation:
    """The chat lead builds nothing itself. It activates the ``automl`` skill,
    hands the build to one model-builder worker, and reports the finished build
    when the user comes back."""

    async def test_the_lead_activates_the_automl_skill(
        self, built_capability: BuildResult
    ) -> None:
        activated = [
            call.get("tool_args")
            for call in lead_tool_calls(built_capability.events, "skills")
        ]
        assert any(
            isinstance(args, dict) and args.get("skill_name") == "automl"
            for args in activated
        ), f"The lead never activated the automl skill. Skills calls: {activated}"

    async def test_the_lead_hands_the_build_to_one_model_builder(
        self, built_capability: BuildResult
    ) -> None:
        tasks = model_builder_tasks(built_capability.events)
        assert len(tasks) == 1, (
            f"Expected exactly one model-builder task, got {len(tasks)}: {tasks}"
        )
        worker_events = [
            e
            for e in built_capability.events
            if str(e.get("source_id") or "").startswith(f"{MODEL_BUILDER_ROLE}#")
        ]
        assert worker_events, "The model-builder worker emitted no events"

    async def test_no_one_in_chat_trains_deploys_or_registers(
        self, built_capability: BuildResult
    ) -> None:
        """The lead's and the worker's sandboxes deny model authoring; only the
        platform's build trains, deploys and registers."""
        authored = [
            c.get("tool_name")
            for c in built_capability.call_log
            if not c.get("is_error")
            and str(c.get("tool_name") or "").startswith(MODEL_AUTHORING_TOOL_PREFIXES)
        ]
        assert not authored, f"Chat made model-authoring calls: {authored}"

    async def test_the_lead_reports_the_finished_build(
        self, built_capability: BuildResult, follow_up_events: list[dict]
    ) -> None:
        """Asked later, the lead reports the build's result, and it beat guessing."""
        body = _reported_status(built_capability, follow_up_events)
        answer = lead_answer(follow_up_events)
        assert built_capability.capability_name in answer, (
            f"The answer does not name the capability: {answer}"
        )
        outcome = body.get("result") or {}
        assert outcome.get("capability_name") == built_capability.capability_name
        metric, baseline = outcome.get("metric_value"), outcome.get("baseline_value")
        assert isinstance(metric, (int, float)), outcome
        assert isinstance(baseline, (int, float)), outcome
        assert metric > baseline, (
            f"The build completed without beating random guessing: {outcome}"
        )
        # A classification that wrote a holdout is always evaluated first.
        assert outcome.get("published_via") == "candidate", outcome
        assert isinstance(outcome.get("version"), int), outcome
        assert outcome.get("schema_change") == "new", outcome


class TestCandidatePublication:
    """A trained build with a holdout is registered as a candidate, scored by
    roots on that holdout and published, never registered directly."""

    async def test_the_build_published_an_evaluated_candidate(
        self,
        built_capability: BuildResult,
        follow_up_events: list[dict],
        xylem_url: str,
    ) -> None:
        outcome = _reported_status(built_capability, follow_up_events).get("result")
        assert isinstance(outcome, dict), outcome
        assert outcome.get("published_via") == "candidate", (
            f"The trained build was registered directly, not as an evaluated "
            f"candidate; did its training code write the holdout? {outcome}"
        )
        version = outcome.get("version")
        assert isinstance(version, int) and not isinstance(version, bool), outcome
        assert outcome.get("schema_change") == "new", outcome
        assert outcome.get("replaced_version") is None, outcome
        evaluation = outcome.get("evaluation") or {}
        assert evaluation.get("rows", 0) > 0, outcome
        assert evaluation.get("primary_metric") == built_capability.spec.get(
            "primary_metric"
        ), outcome
        assert evaluation.get("endpoint_name") == built_capability.endpoint_ref

        listed = await _call_through_gateway(
            built_capability,
            xylem_url,
            "roots-mlops-capabilities_ListCapabilityVersions",
            {"name": built_capability.capability_name},
        )
        assert not listed.isError, get_mcp_text(listed)[:300]
        versions = {v["version"]: v for v in json.loads(get_mcp_text(listed))}
        recorded = versions.get(version)
        assert recorded, f"No version {version} in {sorted(versions)}"
        assert recorded["state"] == "active", recorded
        assert recorded["evaluation"] == evaluation, recorded
        assert recorded["published_by"], recorded
        provenance = recorded.get("provenance") or {}
        model = (provenance.get("artifacts") or {}).get("model") or {}
        assert model.get("model_uri") == outcome.get("model_uri"), provenance
        assert (provenance.get("training") or {}).get("run_id"), provenance


# =============================================================================
# 2. Discoverability — the Xylem gateway view
# =============================================================================


class TestCapabilityDiscoverability:
    """After the build completes, the capability must be visible to the
    workspace's tool callers exactly as a plain roots tool is visible."""

    async def test_appears_in_gateway_list_tools(
        self,
        built_capability: BuildResult,
        xylem_url: str,
    ) -> None:
        qualified = f"roots-mlops-capabilities_{built_capability.capability_name}"
        tools = await _poll_for_tool(
            _xylem_gateway_mcp_url(xylem_url),
            _mcp_headers_for(built_capability),
            qualified,
        )
        names = {t.name for t in tools.tools}
        assert qualified in names, (
            f"Capability {qualified!r} missing from Xylem gateway list_tools. "
            f"Visible: {sorted(n for n in names if 'capabilit' in n.lower())}"
        )

    async def test_tool_description_has_how_to_use_section(
        self,
        built_capability: BuildResult,
        xylem_url: str,
    ) -> None:
        """roots-mlops-capabilities composes description + instructions with a
        ``How to use`` heading. A chat agent reading the tool menu sees
        both halves of the capability's contract."""
        qualified = f"roots-mlops-capabilities_{built_capability.capability_name}"
        tools = await _poll_for_tool(
            _xylem_gateway_mcp_url(xylem_url),
            _mcp_headers_for(built_capability),
            qualified,
        )
        tool = next((t for t in tools.tools if t.name == qualified), None)
        assert tool, f"Capability {qualified!r} not in list_tools after polling"
        assert tool.description, "Capability tool has no description"
        assert "How to use" in tool.description, (
            f"Capability description missing ``How to use`` section. "
            f"Got: {tool.description[:400]}"
        )

    async def test_input_schema_is_typed_object(
        self,
        built_capability: BuildResult,
        xylem_url: str,
    ) -> None:
        qualified = f"roots-mlops-capabilities_{built_capability.capability_name}"
        tools = await _poll_for_tool(
            _xylem_gateway_mcp_url(xylem_url),
            _mcp_headers_for(built_capability),
            qualified,
        )
        tool = next((t for t in tools.tools if t.name == qualified), None)
        assert tool, f"Capability {qualified!r} not in list_tools after polling"
        schema = tool.inputSchema or {}
        assert schema.get("type") == "object", (
            f"Capability input_schema must be an object. Got: {schema}"
        )
        assert schema.get("properties"), (
            "Capability input_schema should declare at least one feature."
        )
        # Every feature column the training data had should show up.
        # Relaxed: the agent may add engineered features or drop some;
        # require overlap rather than exact match.
        declared = set(schema.get("properties", {}).keys())
        overlap = declared & set(FEATURE_COLUMNS)
        assert overlap, (
            f"No overlap between input_schema fields and seed-data feature "
            f"columns. declared={sorted(declared)}, seed={FEATURE_COLUMNS}"
        )

    async def test_capability_resolvable_via_xylem_rest(
        self,
        built_capability: BuildResult,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
    ) -> None:
        """REST search should find the capability too — the MCP and REST
        surfaces both share the same filtered registry query."""
        # ``limit`` is capped at 100 by the REST endpoint. ``roots-mlops-capabilities``
        # only has three static tools plus one capability per workspace, so
        # 100 is ample for our single-server filter.
        #
        # Scope the query to THIS build's workspace. The build ran in an
        # isolated workspace (see the module ``workspace_id`` fixture), so the
        # capability only exists there — a bare request would resolve to the
        # caller's default workspace and miss it (and could see a concurrent
        # run's capability in the shared workspace instead). Every sibling test
        # scopes via ``_mcp_headers_for(built_capability)``; do the same here.
        names = await _poll_rest_search_for_tool(
            authenticated_client,
            xylem_url,
            "roots-mlops-capabilities",
            built_capability.capability_name,
            built_capability.workspace_id,
        )
        assert built_capability.capability_name in names, (
            f"Capability {built_capability.capability_name} not in REST "
            f"search results. Got: {sorted(names)[:20]}"
        )


# =============================================================================
# 3. Invocation — the capability actually works
# =============================================================================


class TestCapabilityInvocation:
    """The whole point of registering a capability is that callers can
    invoke it and get predictions. Prove it."""

    async def test_invocation_returns_predictions(
        self,
        built_capability: BuildResult,
        xylem_url: str,
    ) -> None:
        qualified = f"roots-mlops-capabilities_{built_capability.capability_name}"
        payload = sample_feature_payload()

        # Ensure tool is visible before invoking (multi-replica propagation).
        await _poll_for_tool(
            _xylem_gateway_mcp_url(xylem_url),
            _mcp_headers_for(built_capability),
            qualified,
        )
        async with create_mcp_session(
            _xylem_gateway_mcp_url(xylem_url),
            _mcp_headers_for(built_capability),
            MCP_TIMEOUT_LLM,
        ) as session:
            result = await session.call_tool(name=qualified, arguments=payload)

        if result.isError:
            _skip_if_schema_drift(result, where="test_invocation_returns_predictions")
            body = " ".join(get_all_mcp_text(result))
            pytest.fail(
                f"Capability invocation failed: {body[:500]}. Payload: {payload}"
            )
        body = " ".join(get_all_mcp_text(result))
        assert body, "Capability returned empty body"
        assert "prediction" in body.lower(), (
            f"Response missing 'prediction' field: {body[:300]}"
        )

    async def test_invocation_on_each_class_returns_valid_label(
        self,
        built_capability: BuildResult,
        xylem_url: str,
    ) -> None:
        """A capability that can't score its own training distribution
        is broken. Send representative rows for each label; expect the
        predictor to return something."""
        from seed_data_capabilities import SEED_DATASET_ROWS

        qualified = f"roots-mlops-capabilities_{built_capability.capability_name}"
        # One representative row per class.
        by_class: dict[str, dict] = {}
        for row in SEED_DATASET_ROWS:
            label = row[TARGET_COLUMN]
            if label not in by_class:
                by_class[label] = {c: row[c] for c in FEATURE_COLUMNS}
        assert len(by_class) >= 2, (
            "Seed data must cover at least two classes for this test"
        )

        async with create_mcp_session(
            _xylem_gateway_mcp_url(xylem_url),
            _mcp_headers_for(built_capability),
            MCP_TIMEOUT_LLM,
        ) as session:
            for label, payload in by_class.items():
                result = await session.call_tool(name=qualified, arguments=payload)
                if result.isError:
                    _skip_if_schema_drift(
                        result,
                        where=f"test_invocation_on_each_class_returns_valid_label[{label}]",
                    )
                assert not result.isError, (
                    f"Class {label!r} payload {payload} caused error: "
                    f"{get_mcp_text(result)[:300]}"
                )
                body = get_mcp_text(result)
                # Don't assert label equality — the model may mispredict
                # on a single holdout row. Do assert a non-empty prediction.
                assert "prediction" in body.lower(), (
                    f"Response missing prediction for class {label!r}: {body[:200]}"
                )
                # ...but DO assert the returned VALUE is one of the class
                # labels, not an encoded class index. Parsing the predictions
                # list (rather than substring-matching the body) is what tells
                # a served label ("rain") from the integer a LabelEncoded model
                # emits when the mapping never reached serving — the failure
                # this file's better-than-chance test could only report as a
                # low accuracy number.
                assert_predictions_are_labels(
                    result,
                    allowed=set(by_class),
                    where=f"test_invocation_on_each_class[{label}]",
                )

    async def test_model_is_better_than_chance_on_training_distribution(
        self,
        built_capability: BuildResult,
        xylem_url: str,
    ) -> None:
        """The model must actually LEARN, not just serve a shape.

        Every other invocation test checks a "prediction" field EXISTS — a
        model that returns a constant label, or random noise, or all-NaN
        passes those. This is the false-confidence gap: a garbage model with
        a healthy KServe pod looks identical to a good one.

        The seed data is deliberately separable (weather is a function of the
        four features). Send every labeled row through the predictor and
        measure how often the TRUE label appears in the response. A working
        classifier on separable data clears chance comfortably; a constant or
        broken model does not. We assert a conservative >=60% match rate
        (3 classes -> ~33% chance) so a few mispredictions don't flake the
        test, but a model that didn't learn fails.
        """
        from seed_data_capabilities import SEED_DATASET_ROWS

        qualified = f"roots-mlops-capabilities_{built_capability.capability_name}"
        labels = sorted({row[TARGET_COLUMN] for row in SEED_DATASET_ROWS})
        assert len(labels) >= 2, "Seed data must cover >=2 classes"

        hits = 0
        total = 0
        async with create_mcp_session(
            _xylem_gateway_mcp_url(xylem_url),
            _mcp_headers_for(built_capability),
            MCP_TIMEOUT_LLM,
        ) as session:
            for row in SEED_DATASET_ROWS:
                payload = {c: row[c] for c in FEATURE_COLUMNS}
                true_label = str(row[TARGET_COLUMN]).lower()
                result = await session.call_tool(name=qualified, arguments=payload)
                if result.isError:
                    _skip_if_schema_drift(
                        result,
                        where="test_model_is_better_than_chance",
                    )
                    pytest.fail(
                        f"Prediction errored for {payload}: "
                        f"{get_mcp_text(result)[:300]}"
                    )
                body = " ".join(get_all_mcp_text(result)).lower()
                total += 1
                # The predicted label is one of the known class strings; the
                # row is a "hit" when the response names the TRUE label and
                # not (only) a different one. Format-agnostic: works whether
                # the response is {"prediction": "rain"} or prose.
                other_labels = [
                    label_value
                    for label_value in labels
                    if label_value.lower() != true_label
                ]
                names_true = true_label in body
                names_only_other = (not names_true) and any(
                    label_value.lower() in body for label_value in other_labels
                )
                if names_true and not names_only_other:
                    hits += 1

        assert total > 0, "No rows scored"
        accuracy = hits / total
        assert accuracy >= 0.60, (
            f"Model accuracy {accuracy:.0%} ({hits}/{total}) is at/near chance "
            f"on its own separable training distribution — the model likely "
            f"did not learn (constant/garbage predictions). Classes: {labels}"
        )

    async def test_malformed_payload_returns_structured_error(
        self,
        built_capability: BuildResult,
        xylem_url: str,
    ) -> None:
        """Wrong-shape payloads should surface a structured tool error,
        not crash the capability handler or return a generic 500."""
        qualified = f"roots-mlops-capabilities_{built_capability.capability_name}"
        async with create_mcp_session(
            _xylem_gateway_mcp_url(xylem_url),
            _mcp_headers_for(built_capability),
            MCP_TIMEOUT_STANDARD,
        ) as session:
            # Payload with no real features — the predictor cannot score this
            # and must surface an error, not silently "succeed".
            result = await session.call_tool(
                name=qualified, arguments={"bogus_feature": "nope"}
            )
        # A malformed payload (none of the trained feature columns) must produce
        # an OBSERVABLE error. The PRIMARY signal is result.isError; the body
        # token list is only a secondary structured-error check. Tokens are
        # chosen to NOT match an echo of the input — the payload key is
        # "bogus_feature", so "feature"/"error"/"expected" would match a mere
        # echo-back and are deliberately excluded.
        body = " ".join(get_all_mcp_text(result) or [""])
        assert body, "Server dropped connection on malformed payload"
        error_signalled = result.isError or any(
            tok in body.lower()
            for tok in (
                "missing",
                "invalid",
                "not a number",
                "could not",
                "must provide",
                "unknown column",
            )
        )
        assert error_signalled, (
            f"Predictor accepted a payload with no valid features without "
            f"signalling any error — malformed input should be rejected: "
            f"{body[:300]}"
        )


# =============================================================================
# 3b. Chat Executor — agent discovers and invokes the capability
# =============================================================================


def _sdk_capability_code(slug: str, payload: dict) -> str:
    """A script that lists the capability and invokes it the way the agent does.

    Fails (RuntimeError) unless ``dir(capabilities)`` lists ``slug``, bare or
    with its server's prefix, then prints the handle's return value as one
    JSON line, so the run's ``output_summary`` carries the prediction.
    """
    return (
        "import json\n"
        "names = dir(capabilities)\n"
        f"if not any(n == {slug!r} or n.endswith('_' + {slug!r}) for n in names):\n"
        "    raise RuntimeError(f'not listed by dir(capabilities): {names}')\n"
        f"result = capabilities.{slug}(**{payload!r})\n"
        "print(json.dumps(result, default=str))\n"
    )


async def _run_chat_turn(
    client: httpx.AsyncClient, entmoot_url: str, agent_id: str, prompt: str
) -> tuple[list[dict], dict]:
    """Run one agent turn; return its events and its terminal execution status.

    The status is read after the run is terminal, so it carries the model the
    turn was routed to (``resolved_model_ref``).
    """
    submit = await client.post(
        f"{entmoot_url}/executions",
        json={
            "execution_type": "agent",
            "params": {
                "type": "agent",
                "agent_id": agent_id,
                "messages": [{"role": "user", "content": prompt}],
            },
        },
    )
    assert submit.status_code == 202, (
        f"Execution failed: {submit.status_code} {submit.text}"
    )
    execution_id = submit.json()["execution_id"]

    events: list[dict] = []
    async with client.stream(
        "GET", f"{entmoot_url}/executions/{execution_id}/events", timeout=300.0
    ) as response:
        assert response.status_code == 200
        async for line in response.aiter_lines():
            if line.startswith("data:"):
                try:
                    events.append(json.loads(line[5:].strip()))
                except json.JSONDecodeError:
                    continue

    # The stream ends on the terminal event; the worker records the route just
    # before it marks the run terminal, so wait for that.
    status: dict = {}
    for _ in range(30):
        response = await client.get(f"{entmoot_url}/executions/{execution_id}/status")
        assert response.status_code == 200, response.text
        status = response.json()
        if status.get("status") in TERMINAL_STATUSES:
            break
        await asyncio.sleep(1)
    assert status.get("status") in TERMINAL_STATUSES, (
        f"Execution {execution_id} not terminal 30 s after its event stream "
        f"ended: status={status.get('status')!r}"
    )
    return events, status


class TestChatExecutorInvocation:
    """A built capability is usable from a chat turn.

    Split in two so a failure names its cause. The first test drives the exact
    SDK path a code-native chat agent uses (``dir(capabilities)``, then
    ``capabilities.<name>(...)`` inside the sandbox) as a script, with no LLM:
    if it fails, the capability path is broken. The second asks a chat agent to
    make that call by name: if only it fails, the agent chose not to.
    """

    async def test_sandbox_sdk_lists_and_invokes_capability(
        self,
        built_capability: BuildResult,
        entmoot_url: str,
    ) -> None:
        """``capabilities`` lists the built capability and its handle predicts.

        The chat agent's ``capabilities`` namespace enumerates through Entmoot's
        Xylem client and invokes through the gateway's REST invoke route, not the
        gateway MCP session ``TestCapabilityDiscoverability`` and
        ``TestCapabilityInvocation`` use. A script runs that same namespace
        deterministically.
        """
        from seed_data_capabilities import SEED_DATASET_ROWS

        slug = built_capability.capability_name
        labels = {row[TARGET_COLUMN] for row in SEED_DATASET_ROWS}
        workspace = built_capability.workspace_id
        token = built_capability.auth_token
        async with httpx.AsyncClient(
            headers={"Authorization": f"Bearer {token}"}, timeout=30.0
        ) as client:
            row = await save_script_rest(
                client,
                entmoot_url,
                workspace,
                token,
                name=f"capability-sdk-path-{uuid.uuid4().hex[:8]}",
                code=_sdk_capability_code(slug, sample_feature_payload()),
            )
            try:
                state = await run_script_rest(
                    client, entmoot_url, workspace, token, row["id"]
                )
            finally:
                await delete_scripts(client, entmoot_url, workspace, [row["id"]])

        _skip_if_schema_drift(
            str(state.get("error") or ""),
            where="test_sandbox_sdk_lists_and_invokes_capability",
        )
        assert state.get("status") == "completed", (
            f"The sandbox SDK could not list or invoke capability {slug!r} "
            f"(no LLM involved): status={state.get('status')!r} "
            f"error={state.get('error')!r}"
        )
        summary = (state.get("output_summary") or "").strip()
        try:
            body = json.loads(summary.splitlines()[-1]) if summary else None
        except json.JSONDecodeError:
            body = None
        assert_prediction_values_are_labels(
            prediction_values_from_body(body),
            labels,
            where=f"capabilities.{slug}(...) in a script",
            body_preview=summary,
        )

    async def test_agent_discovers_and_invokes_capability(
        self,
        built_capability: BuildResult,
        auth_token: str,
        workspace_id: str,
        entmoot_url: str,
    ) -> None:
        """An agent told to call the capability does, and gets a prediction.

        The prompt names the handle, so the agent does not have to pick it. A
        failure reports the model the turn was routed to, since the routing
        policy is platform-wide and a concurrent job can change it.
        """
        from seed_data_capabilities import SEED_DATASET_ROWS

        labels = {row[TARGET_COLUMN] for row in SEED_DATASET_ROWS}
        agent_id = f"capability-chat-test-{uuid.uuid4().hex[:8]}"
        slug = built_capability.capability_name
        cap_tool = f"roots-mlops-capabilities_{slug}"
        prompt = (
            f"Call capabilities.{slug}(temperature=22.1, humidity=45, "
            f"wind_speed=12.5, pressure=1013) and tell me the prediction it "
            f"returns."
        )

        async with httpx.AsyncClient(
            headers={
                "Authorization": f"Bearer {auth_token}",
                "X-Fangorn-Workspace": workspace_id,
            },
            timeout=30.0,
        ) as client:
            agent_data = {
                "id": agent_id,
                "name": "Capability Chat Invocation Test",
                "description": "Tests that an agent can discover and use a capability",
                "system_prompt": (
                    "You are a weather analyst. When asked to predict weather, "
                    "call the ML capability the user names, through the "
                    "`capabilities` namespace, with the values the user gives."
                ),
                "tool_groups": [
                    {"name": "xylem-workspace", "description": "Workspace data tools"},
                    {
                        "name": "roots-mlops-capabilities",
                        "description": "ML capabilities",
                    },
                ],
                "max_iterations": 10,
            }
            create_resp = await client.post(f"{entmoot_url}/agents", json=agent_data)
            assert create_resp.status_code == 201, (
                f"Agent creation failed: {create_resp.status_code} {create_resp.text}"
            )

            try:
                events, status = await _run_chat_turn(
                    client, entmoot_url, agent_id, prompt
                )
            finally:
                await client.delete(f"{entmoot_url}/agents/{agent_id}")

        end_events = [e for e in events if e.get("type") == "response_end"]
        assert end_events, (
            f"No response_end event. Types: {[e.get('type') for e in events]}"
        )
        metadata = end_events[0].get("metadata", {})
        stop_reason = metadata.get("stop_reason") or end_events[0].get("status")
        assert stop_reason in ("end_turn", "completed"), (
            f"Agent did not complete naturally, got stop_reason={stop_reason}"
        )

        # The agent is code-native: it calls the capability INSIDE
        # execute_python, so the call shows up on the terminal event's
        # metadata.call_log (one CallLogEntry per SDK tool call), not as a
        # top-level tool_call event. ``cap_tool`` is this build's run-unique
        # name, so a concurrent run's capability cannot match.
        call_log = metadata.get("call_log") or []
        cap_calls = [
            c
            for c in call_log
            if isinstance(c, dict) and c.get("tool_name") == cap_tool
        ]
        answer = "".join(
            str(e.get("content") or "") for e in events if e.get("type") == "content"
        )
        bound = status.get("resolved_model_ref") or {}
        assert cap_calls, (
            f"The agent (on {bound.get('model_id')}) did not call "
            f"capabilities.{slug} although the prompt named it. That is the "
            f"agent's choice: test_sandbox_sdk_lists_and_invokes_capability covers "
            f"the capability path. call_log tool_names="
            f"{[c.get('tool_name') for c in call_log if isinstance(c, dict)]}, "
            f"answer={answer[:300]!r}"
        )

        successful = [c for c in cap_calls if not c.get("is_error")]
        assert successful, (
            f"Capability call errored: {[c.get('result') for c in cap_calls][:1]}"
        )
        result_text = str(successful[0].get("result", ""))
        _skip_if_schema_drift(
            result_text, where="test_agent_discovers_and_invokes_capability"
        )
        try:
            body = json.loads(result_text)
        except json.JSONDecodeError:
            body = None
        assert_prediction_values_are_labels(
            prediction_values_from_body(body),
            labels,
            where=f"agent call to capabilities.{slug}",
            body_preview=result_text,
        )


# =============================================================================
# 4. Instructions — the structured contract the agent wrote
# =============================================================================


class TestInstructionsStructure:
    """Instructions should follow the canonical H2-section convention so
    Fangorn-aware consumers (Aspen, chat) can parse transforms out of
    them. Assertions are loose: LLM output is non-deterministic, we
    want to catch platform regressions, not police LLM output quality."""

    async def test_instructions_are_not_empty(
        self,
        built_capability: BuildResult,
        xylem_url: str,
    ) -> None:
        qualified = f"roots-mlops-capabilities_{built_capability.capability_name}"
        tools = await _poll_for_tool(
            _xylem_gateway_mcp_url(xylem_url),
            _mcp_headers_for(built_capability),
            qualified,
        )
        tool = next((t for t in tools.tools if t.name == qualified), None)
        assert tool, f"Capability {qualified!r} not in list_tools after polling"
        description = tool.description or ""
        _, _, instructions = description.partition("How to use")
        assert len(instructions.strip()) > 50, (
            "Instructions body should be substantive, not a placeholder. "
            f"Got: {instructions[:200]!r}"
        )

    async def test_instructions_reference_at_least_one_canonical_section(
        self,
        built_capability: BuildResult,
        xylem_url: str,
    ) -> None:
        """Loose check: at least one of the four canonical H2 headings
        should appear. Catches a regression where the ``automl`` skill drifts so
        far that agents stop producing any structure."""
        qualified = f"roots-mlops-capabilities_{built_capability.capability_name}"
        tools = await _poll_for_tool(
            _xylem_gateway_mcp_url(xylem_url),
            _mcp_headers_for(built_capability),
            qualified,
        )
        tool = next((t for t in tools.tools if t.name == qualified), None)
        assert tool, f"Capability {qualified!r} not in list_tools after polling"
        description = tool.description or ""
        canonical = ("Data sources", "Preprocessing", "Invocation", "Caveats")
        matched = [s for s in canonical if s in description]
        assert matched, (
            "No canonical instruction sections found. Topology prompt may "
            f"have drifted. Description: {description[:600]}"
        )


# =============================================================================
# 5. Provenance — MLflow + KServe + Xylem all agree on the artifact
# =============================================================================


class TestProvenanceChain:
    """The refs the build registered should all resolve in their respective
    backing services. If MLflow doesn't know about the run or KServe doesn't know
    about the endpoint, something has drifted."""

    async def test_mlflow_has_the_registered_model(
        self,
        built_capability: BuildResult,
        authenticated_client: httpx.AsyncClient,
        roots_mlops_mcp_url: str,
    ) -> None:
        """The capability's model name should resolve via MLflow's
        registered-model lookup. Training prefixes it with the workspace id so
        the read tool enforces isolation on top."""
        model_name = built_capability.model_name
        # Only the workspace-scoped MLflow name (ws-id__model_name) is lookupable;
        # a code predictor reports the endpoint name instead.
        if "__" not in model_name:
            pytest.skip(
                f"model_name={model_name!r} is not a workspace-scoped MLflow "
                "registered model name — skipping lookup"
            )
        short = model_name.split("__", 1)[-1]
        async with create_mcp_session(
            roots_mlops_mcp_url,
            _mcp_headers_for(built_capability),
            MCP_TIMEOUT_STANDARD,
        ) as session:
            result = await session.call_tool(
                name="GetRegisteredModel", arguments={"model_name": short}
            )
        assert not result.isError, (
            f"MLflow did not find model_name={model_name!r}. "
            f"Error: {get_mcp_text(result)[:300]}"
        )

    async def test_kserve_endpoint_ready_or_becoming_ready(
        self,
        built_capability: BuildResult,
        roots_kserve_url: str,
    ) -> None:
        """``endpoint_ref`` should exist in KServe. READY is ideal but
        not strictly required — the build may have completed before
        the predictor finished warmup."""
        endpoint_mcp_url = f"{roots_kserve_url}/mcp"
        async with create_mcp_session(
            endpoint_mcp_url, _mcp_headers_for(built_capability), MCP_TIMEOUT_STANDARD
        ) as session:
            result = await session.call_tool(
                name="GetEndpoint",
                arguments={"endpoint_name": built_capability.endpoint_ref},
            )
        assert not result.isError, (
            f"KServe did not find endpoint_ref="
            f"{built_capability.endpoint_ref!r}. Error: "
            f"{get_mcp_text(result)[:300]}"
        )
        body = get_mcp_text(result)
        # Prefer READY but accept PENDING — a passing prediction test
        # already proves the endpoint is servicing requests.
        assert any(
            state in body for state in ("READY", "PENDING", "Pending", "Ready")
        ), f"Endpoint status absent or unexpected: {body[:300]}"


# =============================================================================
# 6. Lifecycle — re-registration + deletion
# =============================================================================


class TestCapabilityLifecycle:
    """Re-registration with the same name updates in place, and re-registering
    it against a new endpoint (a retrain) moves it there; the endpoint it left
    drains and the endpoint reaper removes it later. The tests run in this order: the first re-registers the
    original endpoint, which the second retires."""

    async def test_reregister_updates_in_place(
        self,
        built_capability: BuildResult,
        roots_capabilities_mcp_url: str,
    ) -> None:
        """Second RegisterCapability with the same name preserves the
        ``capability_id`` and updates the description.

        The re-register path does NOT re-pass ``input_schema`` /
        ``output_schema`` / ``kind`` — those are carried forward from
        the stored row, which is the authoritative source of wire
        shape. Agents updating a description don't need to know the
        schema; they just need to reach ``RegisterCapability``.
        """
        async with create_mcp_session(
            roots_capabilities_mcp_url,
            _mcp_headers_for(built_capability),
            MCP_TIMEOUT_STANDARD,
        ) as session:
            # Read the current description only so we can show it's being
            # replaced — the tool's inputSchema is intentionally NOT
            # round-tripped back into the re-register call.
            tools = await session.list_tools()
            cap_tool = next(
                t for t in tools.tools if t.name == built_capability.capability_name
            )
            updated_description = (
                "Updated: re-registered in lifecycle test. "
                "(Original: " + (cap_tool.description or "")[:120] + "...)"
            )
            result = await session.call_tool(
                name="RegisterCapability",
                arguments={
                    "name": built_capability.capability_name,
                    "endpoint_name": built_capability.endpoint_ref,
                    "model_name": built_capability.model_name,
                    "description": updated_description,
                    "instructions": (
                        "## Data sources\nseed dataset\n"
                        "## Preprocessing\nnone\n"
                        "## Invocation\nrealtime\n"
                        "## Caveats\nlifecycle test"
                    ),
                },
            )
            if result.isError:
                _skip_if_schema_drift(result, where="test_reregister_updates_in_place")
            assert not result.isError, (
                f"Re-register failed: {get_mcp_text(result)[:300]}"
            )
            payload = json.loads(get_mcp_text(result))
            assert payload["status"] == "registered"
            assert payload["capability_id"] == built_capability.capability_ref, (
                "Re-registration must preserve capability_id (upsert in place). "
                f"Original: {built_capability.capability_ref}, "
                f"now: {payload['capability_id']}"
            )

            # Visible tool description reflects the new text.
            refreshed = await session.list_tools()
            new_tool = next(
                t for t in refreshed.tools if t.name == built_capability.capability_name
            )
            assert "lifecycle test" in (new_tool.description or ""), (
                f"Re-register did not update description: {new_tool.description[:300]}"
            )

    async def test_retrain_moves_the_capability_to_a_new_endpoint(
        self,
        built_capability: BuildResult,
        entmoot_url: str,
        xylem_url: str,
        lifecycle_dataset_id: str,
    ) -> None:
        """A retrain asked for in the same conversation keeps the capability's
        id, publishes an evaluated candidate on a new endpoint, and retires the
        old one.

        The retrain trains on a holdout, so it is published as an evaluated
        candidate, which leaves the old endpoint answering calls already made
        for the publish drain; the endpoint reaper deletes it afterwards.

        The lead hands the retrain to a model-builder like any build; the build
        registers under the existing name, which retrains in place.
        """
        name = built_capability.capability_name
        listed = await _call_through_gateway(
            built_capability, xylem_url, "roots-mlops-capabilities_ListCapabilities", {}
        )
        assert not listed.isError, get_mcp_text(listed)[:300]
        current = next(
            (c for c in json.loads(get_mcp_text(listed)) if c["name"] == name), None
        )
        assert current, f"{name} is not in this workspace's capabilities"
        old_endpoint = current["endpoint_name"]

        async with httpx.AsyncClient(
            headers={"Authorization": f"Bearer {built_capability.auth_token}"},
            timeout=30.0,
        ) as client:
            retrained = await retrain_capability(
                client,
                entmoot_url,
                xylem_url,
                built_capability,
                prompt=(
                    f"Retrain the {name} capability on the same dataset "
                    f"`{lifecycle_dataset_id}`: same name, same target, and the "
                    f"same four features used as they are."
                ),
            )
            if retrained.capability_name != name:
                # A second capability, not a retrain; the module teardown only
                # knows the first, so remove this one here.
                await teardown_build_artifacts(
                    client=client,
                    xylem_url=xylem_url,
                    workspace_id=retrained.workspace_id,
                    auth_token=retrained.auth_token,
                    result=retrained,
                    dataset_id=None,
                )
                pytest.fail(
                    f"The retrain registered {retrained.capability_name!r} "
                    f"instead of retraining {name!r}"
                )

        assert retrained.build_id != built_capability.build_id
        assert retrained.capability_ref == built_capability.capability_ref, (
            f"A retrain must update {name} in place, not register a new "
            f"capability: {built_capability.capability_ref} became "
            f"{retrained.capability_ref}"
        )
        assert retrained.endpoint_ref != old_endpoint, (
            f"The retrain still serves from the old endpoint {old_endpoint}"
        )

        versions = await _call_through_gateway(
            built_capability,
            xylem_url,
            "roots-mlops-capabilities_ListCapabilityVersions",
            {"name": name},
        )
        assert not versions.isError, get_mcp_text(versions)[:300]
        listed_versions = json.loads(get_mcp_text(versions))
        old_states = {
            v["state"]
            for v in listed_versions
            if v["info"]["endpoint_name"] == old_endpoint
        }
        assert old_states == {"retired"}, (
            f"The version on {old_endpoint} is {old_states}, not retired"
        )
        # The retrain is a classification whose Job wrote a holdout, so it must
        # have been published as an evaluated candidate, never registered
        # directly.
        active = next(v for v in listed_versions if v["state"] == "active")
        assert active.get("evaluation") is not None, (
            f"The retrain was registered without an evaluation: {active}"
        )
        assert active["info"]["endpoint_name"] == retrained.endpoint_ref, active
        assert active["evaluation"]["endpoint_name"] == retrained.endpoint_ref
        assert active["published_by"], active
        async with httpx.AsyncClient(
            headers={"Authorization": f"Bearer {retrained.auth_token}"},
            timeout=30.0,
        ) as client:
            events = await ask_about_build(client, entmoot_url, retrained)
        checks = [
            call_payload(c)
            for c in [*retrained.call_log, *call_log_from(events)]
            if c.get("tool_name") == BUILD_STATUS_TOOL and not c.get("is_error")
        ]
        finished = next(
            (
                body
                for body in reversed(checks)
                if body
                and body.get("build_id") == retrained.build_id
                and body.get("status") == "completed"
            ),
            None,
        )
        assert finished, (
            f"The lead never saw retrain {retrained.build_id} complete. It "
            f"answered: {lead_answer(events)}"
        )
        outcome = finished.get("result") or {}
        assert outcome.get("published_via") == "candidate", outcome
        assert isinstance(outcome.get("version"), int), outcome
        assert outcome.get("version") == active["version"], outcome
        assert outcome.get("schema_change") in ("none", "compatible"), outcome

        # The old endpoint drains: it keeps answering calls already made, and
        # the endpoint reaper deletes it after the drain (900 s by default).
        old = await _call_through_gateway(
            built_capability,
            xylem_url,
            "roots-mlops-kserve_GetEndpoint",
            {"endpoint_name": old_endpoint},
        )
        assert not old.isError, (
            f"{old_endpoint} was deleted inside its drain: {get_mcp_text(old)}"
        )
        assert json.loads(get_mcp_text(old).split("\n")[0])["ready"] is True, (
            f"{old_endpoint} stopped serving inside the publish drain"
        )

        # The gateway can take a refresh cycle to pick up the re-registration.
        for _ in range(6):
            invoked = await _call_through_gateway(
                built_capability,
                xylem_url,
                f"roots-mlops-capabilities_{name}",
                sample_feature_payload(),
            )
            if not invoked.isError:
                break
            await asyncio.sleep(5)
        if invoked.isError:
            _skip_if_schema_drift(invoked, where="invocation after the retrain")
        assert not invoked.isError, (
            f"The retrained capability failed to predict: {get_mcp_text(invoked)[:300]}"
        )


class TestCapabilityDeletion:
    """``ml.delete_capability`` must remove the tool from discovery AND
    invocation surfaces — and it must leave the KServe endpoint alone
    (that's a separate lifecycle).

    This test runs last in the file because it removes the shared
    capability. Other tests have already asserted the capability works;
    this one asserts tearing it down is clean.
    """

    async def test_delete_removes_tool_from_xylem_gateway(
        self,
        built_capability: BuildResult,
        xylem_url: str,
        roots_capabilities_mcp_url: str,
    ) -> None:
        qualified = f"roots-mlops-capabilities_{built_capability.capability_name}"
        headers = _mcp_headers_for(built_capability)

        # Fire the delete at roots-mlops-capabilities (through Xylem's passthrough).
        async with create_mcp_session(
            roots_capabilities_mcp_url, headers, MCP_TIMEOUT_STANDARD
        ) as session:
            result = await session.call_tool(
                name="DeleteCapability",
                arguments={"name": built_capability.capability_name},
            )
        assert not result.isError, (
            f"DeleteCapability failed: {get_mcp_text(result)[:300]}"
        )
        payload = json.loads(get_mcp_text(result))
        assert payload["status"] == "deleted"
        assert payload["name"] == built_capability.capability_name

        # Xylem's gateway refreshes asynchronously after the delete.
        # Poll for up to 10s before asserting.
        import asyncio

        for _ in range(5):
            await asyncio.sleep(2)
            async with create_mcp_session(
                _xylem_gateway_mcp_url(xylem_url), headers, MCP_TIMEOUT_STANDARD
            ) as session:
                tools = await session.list_tools()
            names = {t.name for t in tools.tools}
            if qualified not in names:
                break
        assert qualified not in names, (
            f"Deleted capability {qualified!r} still visible in gateway "
            f"list_tools after 10s. Refresh may have failed."
        )

    async def test_deleted_capability_cannot_be_invoked(
        self,
        built_capability: BuildResult,
        xylem_url: str,
    ) -> None:
        """Invocation through the gateway must surface TOOL_NOT_FOUND —
        the registry row is gone, so Xylem's pre-connector guard fires."""
        qualified = f"roots-mlops-capabilities_{built_capability.capability_name}"
        headers = _mcp_headers_for(built_capability)

        async with create_mcp_session(
            _xylem_gateway_mcp_url(xylem_url), headers, MCP_TIMEOUT_STANDARD
        ) as session:
            result = await session.call_tool(
                name=qualified, arguments=sample_feature_payload()
            )
        # The registry row is gone, so the gateway's pre-connector guard must
        # reject the call. Require a genuine ERROR that signals the tool is gone
        # (not-found / unknown / unavailable). The old ``isError or not text``
        # also passed on an empty-but-successful response, which would hide a
        # deleted tool that still routed somewhere.
        body = get_mcp_text(result) or ""
        assert result.isError, (
            f"Invocation after delete should have errored, but succeeded with: "
            f"{body[:300]}"
        )
        assert any(
            tok in body.lower()
            for tok in ("not found", "not_found", "unknown", "unavailable", "no tool")
        ), (
            f"Post-delete error does not indicate the tool is gone "
            f"(expected not-found/unknown): {body[:300]}"
        )


# =============================================================================
# Teardown — delete everything the build created.
# =============================================================================


async def _teardown_build_artifacts(
    *,
    client: httpx.AsyncClient,
    xylem_url: str,
    entmoot_url: str,  # noqa: ARG001 — kept for call-site symmetry
    workspace_id: str,
    auth_token: str,
    result: BuildResult | None,
    dataset_id: str,
) -> None:
    """Delete every side-effect the build produced.

    Thin wrapper over the shared ``teardown_build_artifacts`` in
    ``build_helpers_capability`` so the lifecycle, scale, and isolation tests
    all tear down identically (capability -> KServe endpoint -> datasets,
    logging failures loudly).
    """
    await teardown_build_artifacts(
        client=client,
        xylem_url=xylem_url,
        workspace_id=workspace_id,
        auth_token=auth_token,
        result=result,
        dataset_id=dataset_id,
    )
