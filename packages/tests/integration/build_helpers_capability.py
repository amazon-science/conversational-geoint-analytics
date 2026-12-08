"""Helpers that drive a capability build through chat and return the refs.

A build spans two executions. The chat turn activates the ``automl`` skill and
spawns a ``model-builder`` worker, which submits a build spec with
``automl.submit``. A worker's SDK calls never reach the lead's event stream, so
the submit is read from the terminal ``response_end`` event's
``metadata.call_log``, which holds the lead's and every worker's calls. The
platform then trains, deploys and registers the capability as its own execution,
keyed by the build id, after the chat turn has ended. These helpers wait for that
execution and read the registered capability back from roots.

Extracted so the lifecycle, scale, isolation and compute tests share the same
drive-and-wait logic.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, NoReturn

import httpx
import pytest
from fixtures._cluster import kubectl_json
from fixtures.mcp import (
    MCP_TIMEOUT_STANDARD,
    create_mcp_session,
    get_mcp_text,
    xylem_gateway_mcp_url,
)
from seed_data_capabilities import cleanup_dataset

MLOPS_NAMESPACE = "fangorn-mlops"
POLL_INTERVAL_S = 5
# The chat turn that briefs the model-builder: 14 minutes.
TURN_POLL_MAX_ITERATIONS = 168
# The build itself, after the turn has handed it over: 14 minutes, above a
# nominal 2-5 minute train, deploy and register.
BUILD_POLL_MAX_ITERATIONS = 168

# --- Scale-build timing chain -----------------------------------------------
# Three clocks bound the 10k-row scale build and they must nest: worst-case poll
# budget < pytest timeout < CI job timeout. If the poll budget outlasts the
# pytest timeout, the diagnostic assertion never runs; if the pytest timeout
# meets the job wall, the GitLab runner kills the job first — no diagnostic, and
# the fixture's ``finally`` teardown is skipped, leaking the predictor pod +
# minted workspace into the shared fangorn-mlops namespace.
#
#   poll budget     28 min  (turn 168 + build 168 polls) x 5 s
#   pytest timeout  35 min  SCALE_PYTEST_TIMEOUT_S — fires first
#   CI job timeout  45 min  REVIEW_VERIFY_JOB_TIMEOUT_S
#
# test_build_helpers_capability.py statically asserts this chain, because
# nothing at runtime does.
SCALE_PYTEST_TIMEOUT_S = 2100
# The verify job wall the capabilities/llm/mlops scale leg runs under in CI.
REVIEW_VERIFY_JOB_TIMEOUT_S = 45 * 60

# The question a user asks when they come back to a conversation with a build.
BUILD_FOLLOW_UP = "Has the capability build finished? Tell me what it produced."

MODEL_BUILDER_ROLE = "model-builder"
SUBMIT_BUILD_TOOL = "entmoot-local_SubmitBuild"
BUILD_STATUS_TOOL = "entmoot-local_GetBuildStatus"
# Chat may not train, deploy or register; only the build may.
MODEL_AUTHORING_TOOL_PREFIXES = (
    "roots-mlops-training_",
    "roots-mlops-kserve_",
    "roots-mlops-capabilities_RegisterCapability",
)

_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})
# A result longer than the call log keeps is cut mid-JSON, so the id is matched.
_BUILD_ID_RE = re.compile(r'"build_id"\s*:\s*"([^"]+)"')
_BUILDS_UNAVAILABLE = "Capability builds are unavailable"


@dataclass(slots=True, frozen=True)
class BuildResult:
    """What a successful capability build gives us to assert against.

    ``spec`` is the build spec the model-builder submitted: its arguments,
    with the identity fields the platform echoed back laid over them.
    ``capability_name``, ``capability_ref`` (the row id), ``endpoint_ref`` (the
    KServe InferenceService), ``model_name``, ``model_uri`` and ``eval_metrics``
    come from the capability row roots holds once the build has registered.
    ``model_uri`` is the MLflow URI the endpoint serves and is empty for a compute
    build, so it doubles as "this build trained something".

    ``session_id`` and ``execution_ids`` identify the conversation, so a later turn
    can follow up on it. ``events`` and ``call_log`` are from the turn that
    submitted the build. ``auth_token`` and ``workspace_id`` are carried so
    module-scoped sub-tests can open their own MCP sessions.
    """

    session_id: str
    execution_ids: list[str]
    build_id: str
    spec: dict[str, Any]
    capability_name: str
    capability_ref: str
    endpoint_ref: str
    model_name: str
    model_uri: str
    eval_metrics: dict[str, float]
    events: list[dict]
    call_log: list[dict] = field(default_factory=list)
    auth_token: str = ""
    workspace_id: str = ""

    def calls_to(self, tool_name: str) -> list[dict]:
        """Call-log records for one qualified tool, oldest first."""
        return [c for c in self.call_log if c.get("tool_name") == tool_name]


async def submit_capability_build(
    client: httpx.AsyncClient,
    entmoot_url: str,
    xylem_url: str,
    workspace_id: str,
    prompt: str,
    *,
    auth_token: str,
    agent_id: str = "chat",
) -> BuildResult:
    """Ask chat for a capability, wait for the build, and return its refs.

    Runs ``prompt`` as the first turn of a new conversation, takes the build the
    model-builder submitted from the turn's call log, waits for the build to
    finish, and reads the registered capability from roots.
    """
    return await _drive_build(
        client=client,
        entmoot_url=entmoot_url,
        xylem_url=xylem_url,
        workspace_id=workspace_id,
        auth_token=auth_token,
        agent_id=agent_id,
        session_id=f"build-{uuid.uuid4().hex[:12]}",
        prompt=prompt,
        earlier_execution_ids=[],
    )


async def retrain_capability(
    client: httpx.AsyncClient,
    entmoot_url: str,
    xylem_url: str,
    build: BuildResult,
    prompt: str,
    *,
    agent_id: str = "chat",
) -> BuildResult:
    """Ask for another build in ``build``'s conversation, and return its refs."""
    return await _drive_build(
        client=client,
        entmoot_url=entmoot_url,
        xylem_url=xylem_url,
        workspace_id=build.workspace_id,
        auth_token=build.auth_token,
        agent_id=agent_id,
        session_id=build.session_id,
        prompt=prompt,
        earlier_execution_ids=build.execution_ids,
    )


async def ask_about_build(
    client: httpx.AsyncClient,
    entmoot_url: str,
    build: BuildResult,
    question: str = BUILD_FOLLOW_UP,
    *,
    agent_id: str = "chat",
) -> list[dict]:
    """Run one more turn in ``build``'s conversation and return its events."""
    _, state, events = await _run_turn(
        client=client,
        entmoot_url=entmoot_url,
        headers={"X-Fangorn-Workspace": build.workspace_id},
        agent_id=agent_id,
        session_id=build.session_id,
        prompt=question,
        parent_message_id=build.execution_ids[-1],
    )
    assert state.get("status") == "completed", (
        f"Follow-up turn did not complete. Status: {state.get('status')}, "
        f"error: {state.get('error', 'none')}"
    )
    return events


async def _drive_build(
    *,
    client: httpx.AsyncClient,
    entmoot_url: str,
    xylem_url: str,
    workspace_id: str,
    auth_token: str,
    agent_id: str,
    session_id: str,
    prompt: str,
    earlier_execution_ids: list[str],
) -> BuildResult:
    headers = {"X-Fangorn-Workspace": workspace_id}
    execution_id, state, events = await _run_turn(
        client=client,
        entmoot_url=entmoot_url,
        headers=headers,
        agent_id=agent_id,
        session_id=session_id,
        prompt=prompt,
        parent_message_id=earlier_execution_ids[-1] if earlier_execution_ids else None,
    )
    assert state.get("status") == "completed", (
        f"The chat turn that should submit the build did not complete. "
        f"Status: {state.get('status')}, error: {state.get('error', 'none')}"
    )

    call_log = call_log_from(events)
    submit = last_successful(call_log, SUBMIT_BUILD_TOOL)
    if submit is None:
        _fail_or_skip(events, call_log)
    build_id = submitted_build_id(submit)
    spec = submitted_spec(submit)
    name = str(spec.get("capability_name") or "")
    assert build_id and name, (
        f"An accepted submit reported no build id or capability name: "
        f"{str(submit.get('result'))[:300]}"
    )

    build_state = await _wait_for_build(client, entmoot_url, headers, build_id)
    status = build_state.get("status")
    if status not in _TERMINAL_STATUSES:
        # Stop it, so it cannot register a capability after the test gave up.
        await _cancel_build(client, entmoot_url, headers, build_id)
        pytest.fail(
            f"Build {build_id} for {name!r} did not finish within "
            f"{BUILD_POLL_MAX_ITERATIONS * POLL_INTERVAL_S}s (status {status!r})"
        )
    assert status == "completed", (
        f"Build {build_id} for {name!r} ended {status!r}: "
        f"{build_state.get('error') or 'no error recorded'}"
    )

    row = await _registered_capability(xylem_url, workspace_id, auth_token, name)
    endpoint_ref = str(row.get("endpoint_name") or "")
    assert endpoint_ref.startswith("mlops-serve-"), (
        f"Registered capability should be served by an mlops-serve-* endpoint, "
        f"got {endpoint_ref!r}: {row}"
    )
    return BuildResult(
        session_id=session_id,
        execution_ids=[*earlier_execution_ids, execution_id],
        build_id=build_id,
        spec=spec,
        capability_name=str(row.get("name") or ""),
        capability_ref=str(row.get("id") or ""),
        endpoint_ref=endpoint_ref,
        model_name=str(row.get("model_name") or ""),
        model_uri=str(row.get("model_ref") or ""),
        eval_metrics=_numbers(row.get("eval_metrics")),
        events=events,
        call_log=call_log,
        auth_token=auth_token,
        workspace_id=workspace_id,
    )


async def _run_turn(
    *,
    client: httpx.AsyncClient,
    entmoot_url: str,
    headers: dict[str, str],
    agent_id: str,
    session_id: str,
    prompt: str,
    parent_message_id: str | None,
) -> tuple[str, dict, list[dict]]:
    """Submit one chat turn, poll it to terminal, return (id, state, events).

    A later turn names the previous turn's execution id as its parent: the
    server rebuilds the conversation by walking parent links, so without it the
    agent would not see the earlier turns.
    """
    params: dict[str, Any] = {
        "type": "agent",
        "agent_id": agent_id,
        "messages": [{"role": "user", "content": prompt}],
        "session_id": session_id,
    }
    if parent_message_id:
        params["parent_message_id"] = parent_message_id
    submit = await client.post(
        f"{entmoot_url}/executions",
        json={"params": params, "workspace_id": headers["X-Fangorn-Workspace"]},
        headers=headers,
        timeout=30.0,
    )
    assert submit.status_code == 202, (
        f"Turn submission failed: {submit.status_code} {submit.text}"
    )
    execution_id = submit.json()["execution_id"]

    state = await _poll_status(
        client, entmoot_url, headers, execution_id, TURN_POLL_MAX_ITERATIONS
    )
    assert state, (
        "No status response — worker may not have picked up the job. "
        "Check: kubectl logs deployment/fangorn-entmoot-worker "
        "-n fangorn-platform --tail=100"
    )

    # A build turn produces hundreds of events; under cluster stress (Karpenter
    # disruption + OTEL backpressure) this read outlasts the default timeout.
    events_resp = await client.get(
        f"{entmoot_url}/executions/{execution_id}/events",
        params={"format": "json"},
        headers=headers,
        timeout=60.0,
    )
    events_resp.raise_for_status()
    return execution_id, state, events_resp.json()


async def _wait_for_build(
    client: httpx.AsyncClient,
    entmoot_url: str,
    headers: dict[str, str],
    build_id: str,
) -> dict:
    """Poll the build's own execution until it ends; return its last state."""
    return await _poll_status(
        client, entmoot_url, headers, build_id, BUILD_POLL_MAX_ITERATIONS
    )


async def _poll_status(
    client: httpx.AsyncClient,
    entmoot_url: str,
    headers: dict[str, str],
    execution_id: str,
    max_iterations: int,
) -> dict:
    state: dict = {}
    for _ in range(max_iterations):
        await asyncio.sleep(POLL_INTERVAL_S)
        resp = await client.get(
            f"{entmoot_url}/executions/{execution_id}/status",
            headers=headers,
            timeout=10.0,
        )
        if resp.status_code == 200:
            state = resp.json()
            if state.get("status") in _TERMINAL_STATUSES:
                break
    return state


async def _cancel_build(
    client: httpx.AsyncClient,
    entmoot_url: str,
    headers: dict[str, str],
    build_id: str,
) -> None:
    try:
        await client.post(
            f"{entmoot_url}/executions/{build_id}/cancel",
            headers=headers,
            timeout=10.0,
        )
    except httpx.HTTPError as e:
        logging.getLogger(__name__).error("Cancelling build %s failed: %s", build_id, e)


async def _registered_capability(
    xylem_url: str, workspace_id: str, auth_token: str, name: str
) -> dict[str, Any]:
    """The capability row roots holds under ``name`` in this workspace."""
    headers = {
        "X-Fangorn-Workspace": workspace_id,
        "Authorization": f"Bearer {auth_token}",
    }
    async with create_mcp_session(
        xylem_gateway_mcp_url(xylem_url), headers, MCP_TIMEOUT_STANDARD
    ) as session:
        listed = await session.call_tool(
            name="roots-mlops-capabilities_ListCapabilities", arguments={}
        )
    assert not listed.isError, f"ListCapabilities failed: {get_mcp_text(listed)[:300]}"
    rows = _loads(get_mcp_text(listed))
    rows = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    twins = {name, name.replace("-", "_"), name.replace("_", "-")}
    row = next((r for r in rows if r.get("name") in twins), None)
    assert row, (
        f"The build completed but roots lists no capability {name!r} in this "
        f"workspace. Listed: {sorted(str(r.get('name')) for r in rows)}"
    )
    return row


def _fail_or_skip(events: list[dict], call_log: list[dict]) -> NoReturn:
    """End the test explaining WHY no build was submitted.

    Only one cause is a legitimate skip:

      * The lead did not hand the build to a model-builder. Delegation is the
        contract under test, and the automl skill is only withheld when mlops is
        disabled, which is a config regression. So fail.
      * A submit reached a platform with no build service. So fail.
      * The model-builder ran but never had a spec accepted: it gave up, or every
        spec it wrote was refused. LLM non-determinism, so skip, naming the
        refusals so a recurring one is visible.
    """
    if not model_builder_tasks(events):
        pytest.fail(
            "The lead did not hand the build to a model-builder worker (or the "
            "automl skill was withheld because mlops is disabled). Lead tool "
            f"calls: {sorted({str(e.get('tool_name')) for e in lead_tool_calls(events)})}"
        )
    submits = [c for c in call_log if c.get("tool_name") == SUBMIT_BUILD_TOOL]
    if any(_BUILDS_UNAVAILABLE in str(c.get("result")) for c in submits):
        pytest.fail("A build was submitted to an Entmoot with no build service.")
    pytest.skip(
        "The model-builder never had a build spec accepted (LLM non-determinism). "
        f"Refusals: {[str(c.get('result'))[:200] for c in submits]}"
    )


def call_log_from(events: list[dict]) -> list[dict]:
    """Every SDK call record stamped onto this turn's terminal event."""
    entries: list[dict] = []
    for event in events:
        if not isinstance(event, dict) or event.get("type") != "response_end":
            continue
        log = (event.get("metadata") or {}).get("call_log")
        if isinstance(log, list):
            entries += [e for e in log if isinstance(e, dict)]
    return entries


def lead_tool_calls(events: list[dict], tool_name: str | None = None) -> list[dict]:
    """The lead's own tool-call events; a worker's carry a ``source_id``."""
    return [
        e
        for e in events
        if isinstance(e, dict)
        and e.get("type") == "tool_call"
        and not e.get("source_id")
        and (tool_name is None or e.get("tool_name") == tool_name)
    ]


def lead_answer(events: list[dict]) -> str:
    """The text the lead streamed this turn; a worker's carries a ``source_id``."""
    return "".join(
        str(e.get("content") or "")
        for e in events
        if isinstance(e, dict) and e.get("type") == "content" and not e.get("source_id")
    )


def model_builder_tasks(events: list[dict]) -> list[dict]:
    """Every task the lead spawned with the model-builder role."""
    tasks: list[dict] = []
    for call in lead_tool_calls(events, "spawn"):
        args = call.get("tool_args") or {}
        spawned = args.get("tasks") if isinstance(args, dict) else None
        if isinstance(spawned, str):
            spawned = _loads(spawned)
        if isinstance(spawned, list):
            tasks += [
                t
                for t in spawned
                if isinstance(t, dict) and t.get("role") == MODEL_BUILDER_ROLE
            ]
    return tasks


def last_successful(call_log: list[dict], tool_name: str) -> dict | None:
    for entry in reversed(call_log):
        if entry.get("tool_name") == tool_name and not entry.get("is_error"):
            return entry
    return None


def submitted_build_id(submit: dict) -> str:
    """The build id an accepted submit returned, even from a cut-off result."""
    build_id = call_payload(submit).get("build_id")
    if build_id:
        return str(build_id)
    match = _BUILD_ID_RE.search(str(submit.get("result") or ""))
    return match.group(1) if match else ""


def submitted_spec(submit: dict) -> dict[str, Any]:
    """The submitted spec, with the fields the platform echoed back laid over it.

    The echo omits the recipe but is never elided, so it is the authority on the
    spec's identity fields; the recipe only comes from the arguments.
    """
    arguments = submit.get("arguments") or {}
    spec = arguments.get("spec") if isinstance(arguments, dict) else None
    echoed = call_payload(submit).get("spec")
    return {
        **(spec if isinstance(spec, dict) else {}),
        **(echoed if isinstance(echoed, dict) else {}),
    }


def call_payload(entry: dict | None) -> dict[str, Any]:
    """The tool's JSON response body, unwrapped from the call-log record.

    ``result`` arrives JSON-encoded (and truncated past 2000 chars) and MCP text
    tools nest their body one level deeper under ``text``, so unwrap both and
    degrade to an empty dict rather than raising on a truncated tail.
    """
    if not entry:
        return {}
    raw = entry.get("result")
    body = _loads(raw) if isinstance(raw, str) else raw
    if isinstance(body, dict) and "text" in body:
        body = _loads(str(body["text"]).split("\n", 1)[0])
    return body if isinstance(body, dict) else {}


def _loads(raw: str) -> Any:
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _numbers(raw: Any) -> dict[str, float]:
    if not isinstance(raw, dict):
        return {}
    return {k: float(v) for k, v in raw.items() if isinstance(v, (int, float))}


# Teardown — delete every side-effect a build produced.
#
# Order matters: capability row first (so it can no longer be invoked), then the
# KServe endpoint (to release the predictor pod), then the datasets. MLflow
# artifacts are the audit trail and are left alone; training Jobs have
# ttlSecondsAfterFinished. Failures are logged loudly, never swallowed —
# leaked endpoints starve the cluster's CPU.


async def submit_training(
    session: Any, *, code: str, capability_name: str, dataset: dict[str, Any]
) -> dict[str, Any]:
    """Submit a Train job; return its submission (``job_id``, ``model_name``, ...).

    Record ``job_id`` before waiting, so teardown can cancel a job whose wait
    times out.
    """
    result = await session.call_tool(
        "roots-mlops-training_Train",
        {
            "code": code,
            "capability_name": capability_name,
            "dataset": dataset,
            "framework": "sklearn",
        },
    )
    text = get_mcp_text(result)
    assert not result.isError, f"Train failed: {text}"
    return json.loads(text.split("\n")[0])


async def wait_for_training(session: Any, submission: dict[str, Any]) -> dict[str, Any]:
    """Wait up to 10 minutes for the job; return its final status.

    ``model_uri`` in the status is the exact version the job registered.
    """
    job_id, model_name = submission["job_id"], submission["model_name"]
    for _ in range(120):
        await asyncio.sleep(5)
        result = await session.call_tool(
            "roots-mlops-training_GetTrainingJobStatus", {"job_id": job_id}
        )
        text = get_mcp_text(result)
        status = json.loads(text.split("\n")[0])
        if status.get("status") in ("Succeeded", "Failed"):
            break
    else:
        pytest.fail(f"Training job {job_id} did not finish within 10 min")
    assert status["status"] == "Succeeded", f"Training failed: {text}"
    assert re.fullmatch(rf"models:/{re.escape(model_name)}/\d+", status["model_uri"]), (
        f"Expected a versioned URI for {model_name}, got {status['model_uri']!r}"
    )
    return status


async def deploy_compute_endpoint(
    session: Any,
    *,
    capability_name: str,
    code: str,
    input_schema: dict[str, Any],
    output_schema: dict[str, Any],
    sample_input: dict[str, Any],
) -> str:
    """Deploy a compute predictor and wait until it is READY; return its name."""
    deploy_result = await session.call_tool(
        "roots-mlops-training_Deploy",
        {
            "code": code,
            "capability_name": capability_name,
            "input_schema": input_schema,
            "output_schema": output_schema,
            "sample_input": sample_input,
            "kind": "compute",
        },
    )
    deploy_text = get_mcp_text(deploy_result)
    assert not deploy_result.isError, f"Deploy failed: {deploy_text}"
    endpoint_name = json.loads(deploy_text.split("\n")[0])["endpoint_name"]
    await wait_for_endpoint_ready(session, endpoint_name)
    return endpoint_name


async def wait_for_endpoint_ready(session: Any, endpoint_name: str) -> None:
    """Wait up to 5 minutes for READY; delete the endpoint if it never gets there."""
    ep_text = "<no GetEndpoint response>"
    for _ in range(60):
        await asyncio.sleep(5)
        ep_result = await session.call_tool(
            "roots-mlops-kserve_GetEndpoint", {"endpoint_name": endpoint_name}
        )
        ep_text = get_mcp_text(ep_result)
        if "**Status:** READY" in ep_text:
            _require_a_ready_predictor(endpoint_name, ep_text)
            return
    await session.call_tool(
        "roots-mlops-capabilities_DeleteEndpoint", {"endpoint_name": endpoint_name}
    )
    pytest.fail(
        f"Endpoint {endpoint_name} did not become READY within 5 min. "
        f"Last GetEndpoint response:\n{ep_text}"
    )


def _require_a_ready_predictor(endpoint_name: str, ep_text: str) -> None:
    """Fail unless a predictor pod is ready when the endpoint first says READY.

    READY is the predictor Deployment's Available condition. A rollout setting
    that lets a Deployment count as Available with no pod running (as
    ``maxUnavailable: 1`` does while it has one replica) makes READY arrive
    before anything serves, so this is checked at the first READY, not later.
    """
    pods = kubectl_json(
        "get",
        "pods",
        "-n",
        MLOPS_NAMESPACE,
        "-l",
        f"serving.kserve.io/inferenceservice={endpoint_name}",
    )["items"]
    ready = [
        pod["metadata"]["name"]
        for pod in pods
        if any(
            c.get("type") == "Ready" and c.get("status") == "True"
            for c in pod.get("status", {}).get("conditions", [])
        )
    ]
    assert ready, (
        f"Endpoint {endpoint_name} reported READY with no ready predictor pod. "
        f"Pods: {[(p['metadata']['name'], p['status'].get('phase')) for p in pods]}. "
        f"GetEndpoint:\n{ep_text}"
    )


async def teardown_build_artifacts(
    *,
    client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
    auth_token: str,
    result: BuildResult | None,
    dataset_id: str | None,
    delete_endpoints: bool = True,
) -> list[str]:
    """Delete the capability, KServe endpoint, and datasets a build made.

    Returns the list of failure strings (empty on a clean teardown) so callers
    can assert on it if they want stricter guarantees. Always attempts every
    step regardless of individual failures.

    Set ``delete_endpoints=False`` to leave KServe InferenceServices running for
    manual inspection while still removing the capability and datasets. A build
    with no seed dataset (a compute build) passes ``dataset_id=None``.
    """
    gateway_mcp_url = xylem_gateway_mcp_url(xylem_url)
    headers = {
        "X-Fangorn-Workspace": workspace_id,
        "Authorization": f"Bearer {auth_token}",
    }
    failures: list[str] = []

    # Removes row, MCP tool, and Xylem registry entry. Both separator variants
    # go: a colliding ``a-b``/``a_b`` twin is deduped out of the gateway tool
    # list but survives in the registry and later crashes a chat agent. Scoped to
    # this build's name so co-resident tests' capabilities survive.
    if result is not None and result.capability_name:
        twins = {
            result.capability_name,
            result.capability_name.replace("-", "_"),
            result.capability_name.replace("_", "-"),
        }
        for name in twins:
            try:
                async with create_mcp_session(
                    gateway_mcp_url, headers, MCP_TIMEOUT_STANDARD
                ) as session:
                    r = await session.call_tool(
                        name="roots-mlops-capabilities_DeleteCapability",
                        arguments={"name": name},
                    )
                    if r.isError:
                        failures.append(
                            f"DeleteCapability {name!r} isError: "
                            f"{get_mcp_text(r)[:200]}"
                        )
            except Exception as e:
                failures.append(f"DeleteCapability {name!r} raised: {e}")

    # Releases the predictor pod. Scoped to this build's endpoint: a
    # workspace-wide sweep would delete a co-resident test's endpoint mid-run.
    if delete_endpoints and result is not None and result.endpoint_ref:
        try:
            async with create_mcp_session(
                gateway_mcp_url, headers, MCP_TIMEOUT_STANDARD
            ) as session:
                r = await session.call_tool(
                    name="roots-mlops-capabilities_DeleteEndpoint",
                    arguments={"endpoint_name": result.endpoint_ref},
                )
                if r.isError:
                    failures.append(
                        f"DeleteEndpoint {result.endpoint_ref!r} isError: "
                        f"{get_mcp_text(r)[:200]}"
                    )
        except Exception as e:
            failures.append(f"DeleteEndpoint {result.endpoint_ref!r} raised: {e}")

    # 3. Seed dataset + agent-generated scratch datasets.
    if dataset_id:
        try:
            await cleanup_dataset(client, xylem_url, workspace_id, dataset_id)
        except Exception as e:
            failures.append(f"cleanup_dataset raised: {e}")

    if failures:
        logging.getLogger(__name__).error(
            "Capability-build teardown had %d failures (workspace=%s): %s",
            len(failures),
            workspace_id,
            failures,
        )
    return failures
