"""Eval runner — orchestrates scenario execution, judging, and persistence.

Supports two invocation paths:
- Direct: Strands Agent invoked locally (no cluster needed, fast iteration)
- Live: Submits to the entmoot API against a real agent, requires a cluster

Core loop:
    1. Load scenarios from YAML dataset
    2. For each scenario: invoke agent (direct or live), capture metrics/traces
    3. Run judges on results
    4. Persist EvalRun to local store
"""

from __future__ import annotations

import ast
import asyncio
import os
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any

import httpx

from packages.tests.eval.harness.agents import create_eval_agent_with_telemetry
from packages.tests.eval.harness.auth import get_auth_token
from packages.tests.eval.harness.config import EvalConfig, resolve_model_id
from packages.tests.eval.harness.diagnostics import (
    format_tool_failures,
    is_hard_failure,
    run_diagnostics,
)
from packages.tests.eval.harness.judges.automl_scorer import AutomlScorer
from packages.tests.eval.harness.judges.citation_scorer import CitationScorer
from packages.tests.eval.harness.judges.map_snapshot_scorer import MapSnapshotScorer
from packages.tests.eval.harness.judges.map_state_scorer import MapStateScorer
from packages.tests.eval.harness.live_agents import (
    build_headers,
    cleanup_eval_agents,
    ensure_eval_agent,
)
from packages.tests.eval.harness.map_snapshot_responder import (
    MAP_SNAPSHOT_CAPABILITY,
    MapSnapshotResponder,
    snapshot_frames,
)
from packages.tests.eval.harness.map_state_fixture import (
    MAP_STATE_CAPABILITY,
    MapStateFixture,
    map_state_spec,
)
from packages.tests.eval.harness.results.models import EvalResult, EvalRun
from packages.tests.eval.harness.results.store import save_run
from packages.tests.eval.harness.scenarios import EvalScenario
from packages.tests.eval.harness.server_registry import fetch_registered_servers
from packages.tests.eval.harness.timeutils import iso_to_ns, ns_to_iso
from packages.tests.eval.harness.token_usage import (
    ROLE_EVAL_AGENT,
    ROLE_TARGET_AGENT,
    merge_rollups,
    normalize_usage,
    rollup_from_usage,
    total_input_tokens,
    total_output_tokens,
)
from packages.tests.eval.harness.tracing import EvalTraceCapture


async def run_eval(
    scenarios: list[EvalScenario],
    model_name: str,
    dataset_name: str,
    mode: str = "chat",
    runs: int = 1,
    live: bool = False,
    system_prompt: str = "",
    tools: list[Any] | None = None,
    judges: list[Any] | None = None,
    otel_export: bool = False,
    verbose: bool = False,
    cleanup_agents_on_completion: bool = False,
    concurrency: int = 1,
) -> EvalRun:
    """Execute a full eval run across all scenarios.

    Scenario-runs execute up to ``concurrency`` at a time in live mode. Results
    keep the sequential order (scenario order, then run index) whatever order
    they finish in, and each scenario-run's progress lines print as one block
    when it finishes. ``concurrency=1`` is the original sequential loop, with
    progress streamed as it happens. Direct mode always runs sequentially: its
    in-process agent call blocks the event loop and its trace capture is shared.

    Args:
        scenarios: List of scenarios to evaluate.
        model_name: Model registry name or Bedrock model ID.
        dataset_name: Name of the dataset being used.
        mode: Execution mode (chat, script).
        runs: Number of runs per scenario.
        live: If True, invoke via entmoot API (requires cluster).
        system_prompt: System prompt override.
        tools: Tool list for agents (direct mode only).
        judges: Judge instances to score results.
        otel_export: Also export traces to OTEL pipeline.
        verbose: Print per-scenario progress.
        cleanup_agents_on_completion: Delete run-scoped eval agents after live runs.
        concurrency: Maximum scenario-runs in flight at once (live mode only).

    Returns:
        Completed EvalRun with all results.

    Raises:
        ValueError: If ``concurrency`` is below 1.
    """
    if concurrency < 1:
        raise ValueError(f"concurrency must be >= 1, got {concurrency}")
    canonical_model, bedrock_model_id = resolve_model_id(model_name)
    run_id = str(uuid.uuid4())

    trace_capture = EvalTraceCapture(otel_export=otel_export)
    trace_capture.setup(run_id=run_id, model_id=bedrock_model_id)

    cleanup_agent_ids: set[str] = set()

    config = EvalConfig()
    if live and verbose:
        print(f"  Mode: {mode.upper()} [LIVE]")

    # Server inventory, fetched once per run, so diagnostics can tell a real
    # server outage from a tool name the agent invented. None (fetch failed or
    # direct mode) falls back to name-shape heuristics.
    known_servers: frozenset[str] | None = None
    if live:
        known_servers = await _fetch_known_servers(config)
        if verbose and known_servers is None:
            print("  [servers] registry unavailable; using name heuristics")

    jobs = [
        (scenario, run_index) for scenario in scenarios for run_index in range(runs)
    ]

    async def run_one(
        scenario: EvalScenario, run_index: int, log: _ScenarioLog
    ) -> EvalResult:
        return await _run_scenario(
            scenario=scenario,
            run_index=run_index,
            runs=runs,
            live=live,
            config=config,
            model_name=model_name,
            canonical_model=canonical_model,
            bedrock_model_id=bedrock_model_id,
            run_id=run_id,
            system_prompt=system_prompt,
            tools=tools,
            judges=judges,
            trace_capture=trace_capture,
            cleanup_agents_on_completion=cleanup_agents_on_completion,
            cleanup_agent_ids=cleanup_agent_ids,
            known_servers=known_servers,
            log=log,
        )

    if concurrency == 1 or not live:
        all_results = [
            await run_one(scenario, run_index, _ScenarioLog(verbose, stream=True))
            for scenario, run_index in jobs
        ]
    else:
        _prewarm_judge_clients(judges)
        all_results = await _run_bounded(jobs, run_one, concurrency, verbose)

    trace_capture.shutdown()

    run_usage_rollups = merge_rollups(*(result.usage_rollups for result in all_results))

    eval_run = EvalRun(
        run_id=run_id,
        timestamp=datetime.now(timezone.utc).isoformat(),
        model_id=bedrock_model_id,
        model_name=canonical_model,
        dataset=dataset_name,
        results=all_results,
        usage_rollups=run_usage_rollups,
        config={
            "mode": mode,
            "live": live,
            "runs_per_scenario": runs,
            "system_prompt_hash": hash(system_prompt) if system_prompt else None,
            "otel_export": otel_export,
            "cleanup_agents_on_completion": cleanup_agents_on_completion,
            "concurrency": concurrency if live else 1,
            # Kept so a later reclassification sees the same inventory.
            "registered_servers": sorted(known_servers)
            if known_servers is not None
            else None,
        },
    )

    filepath = save_run(eval_run)
    if verbose:
        print(f"\n  Results saved to: {filepath}")

    # Log to MLflow (best-effort — won't fail the eval if MLflow is down)
    if live and cleanup_agents_on_completion and cleanup_agent_ids:
        try:
            cleanup_token = await get_auth_token(config)
            cleanup_headers = build_headers(cleanup_token, config.workspace_id)
            cleanup_entmoot_url = config.entmoot_url or f"{config.gateway_url}/entmoot"
            await cleanup_eval_agents(
                entmoot_url=cleanup_entmoot_url,
                headers=cleanup_headers,
                agent_ids=cleanup_agent_ids,
            )
        except Exception as e:
            if verbose:
                print(f"  [agents] Warning: cleanup failed: {e}")

    if config.eval_mlflow or config.mlflow_tracking_uri != "http://localhost:5000":
        from packages.tests.eval.harness.mlflow_logger import EvalMLflowLogger

        mlflow_tags = {}
        if os.environ.get("CI_MERGE_REQUEST_IID"):
            mlflow_tags["pr_number"] = os.environ["CI_MERGE_REQUEST_IID"]
        if os.environ.get("CI_COMMIT_SHA"):
            mlflow_tags["ci.commit_sha"] = os.environ["CI_COMMIT_SHA"]

        logger = EvalMLflowLogger()
        mlflow_run_id = logger.log_run(eval_run, tags=mlflow_tags)
        if mlflow_run_id:
            # Carried on the run so durable exports can link back to MLflow.
            eval_run.config["mlflow_run_id"] = mlflow_run_id
            if verbose:
                print(f"  MLflow run: {mlflow_run_id}")

    return eval_run


async def _fetch_known_servers(config: EvalConfig) -> frozenset[str] | None:
    """The run's registered-server inventory, or None if it can't be read."""
    try:
        token = await get_auth_token(config)
    except Exception:
        return None
    return await fetch_registered_servers(config, token)


class _ScenarioLog:
    """Progress output for one scenario-run.

    Streams each line as it happens (the sequential loop), or buffers them and
    prints the whole block on ``flush`` so concurrent scenario-runs never
    interleave. ``flush`` does no awaiting, so on the single event-loop thread a
    block is always written contiguously.
    """

    def __init__(self, verbose: bool, *, stream: bool) -> None:
        self._verbose = verbose
        self._stream = stream
        self._lines: list[str] = []

    def emit(self, line: str) -> None:
        if not self._verbose:
            return
        if self._stream:
            print(line)
        else:
            self._lines.append(line)

    def flush(self) -> None:
        if self._lines:
            print("\n".join(self._lines))
            self._lines = []


async def _run_bounded(
    jobs: list[tuple[EvalScenario, int]],
    run_one: Any,
    concurrency: int,
    verbose: bool,
) -> list[EvalResult]:
    """Run scenario-runs with at most ``concurrency`` in flight.

    Results land in their job's slot, so the returned list keeps sequential
    order regardless of completion order. A failure cancels the remaining
    scenario-runs and re-raises the original exception, matching the
    sequential loop (which stops at the first error).
    """
    semaphore = asyncio.Semaphore(concurrency)
    results: list[EvalResult | None] = [None] * len(jobs)

    async def bounded(index: int, scenario: EvalScenario, run_index: int) -> None:
        async with semaphore:
            log = _ScenarioLog(verbose, stream=False)
            try:
                results[index] = await run_one(scenario, run_index, log)
            finally:
                log.flush()

    try:
        async with asyncio.TaskGroup() as group:
            for index, (scenario, run_index) in enumerate(jobs):
                group.create_task(bounded(index, scenario, run_index))
    except ExceptionGroup as eg:
        raise eg.exceptions[0] from None

    return [result for result in results if result is not None]


def _prewarm_judge_clients(judges: list[Any] | None) -> None:
    """Create each judge's Bedrock client before scenario-runs fan out.

    The LLM judge builds its boto3 client lazily inside the executor thread it
    scores on, and boto3's default session is not thread-safe for client
    creation. With concurrent scenario-runs, the first few judge calls would race
    to create it; building it once up front removes the race.
    """
    for judge in judges or []:
        get_client = getattr(judge, "_get_client", None)
        if callable(get_client):
            get_client()


async def _run_scenario(
    *,
    scenario: EvalScenario,
    run_index: int,
    runs: int,
    live: bool,
    config: EvalConfig,
    model_name: str,
    canonical_model: str,
    bedrock_model_id: str,
    run_id: str,
    system_prompt: str,
    tools: list[Any] | None,
    judges: list[Any] | None,
    trace_capture: EvalTraceCapture,
    cleanup_agents_on_completion: bool,
    cleanup_agent_ids: set[str],
    log: _ScenarioLog,
    known_servers: frozenset[str] | None = None,
) -> EvalResult:
    """Execute, diagnose and judge one scenario-run, logging its progress."""
    run_label = f" (run {run_index + 1}/{runs})" if runs > 1 else ""
    log.emit(f"  -> {scenario.id}{run_label}: {scenario.query[:50]}...")

    if live:
        # Fetch the token per scenario. A single token fetched once at the top
        # expires mid-run on long jobs (e.g. --runs 3 exceeds the
        # Keycloak/Cognito access-token TTL), turning late scenarios into 403s
        # scored as empty 1.0 answers — a harness artifact, not agent behaviour.
        # Re-fetching each scenario is cheap (one POST) next to the multi-minute
        # live executions.
        token = await get_auth_token(config)
        # Concurrent scenario-runs share one run-scoped eval agent:
        # ensure_eval_agent is idempotent (a racing create gets 409 and updates
        # to the same desired config), and cleanup_agent_ids is a set mutated
        # only on the event-loop thread.
        result = await _evaluate_scenario_live(
            scenario=scenario,
            model_id=bedrock_model_id,
            canonical_model=canonical_model,
            run_index=run_index,
            token=token,
            eval_agent_run_id=run_id,
            cleanup_agents_on_completion=cleanup_agents_on_completion,
            cleanup_agent_ids=cleanup_agent_ids,
        )
    else:
        result = await _evaluate_scenario_direct(
            scenario=scenario,
            model_name=model_name,
            canonical_model=canonical_model,
            run_id=run_id,
            run_index=run_index,
            system_prompt=system_prompt,
            tools=tools,
            trace_capture=trace_capture,
        )

    # Per-tool context contribution (which tools dump most into context).
    result.tool_output_tokens = _estimate_tool_output_tokens(result.tool_calls)

    # Deterministic diagnostics first. A confident mechanical failure
    # (incomplete stop, tool/infra/code error, context collapse) hard-fails and
    # skips the judge.
    run_diagnostics(
        result,
        capability_build=_is_capability_build(scenario),
        known_servers=known_servers,
    )
    scorers = _scorers_for(scenario, judges)
    if is_hard_failure(result):
        result.passed = False
        result.errors.append(
            f"{result.failure_class}: " + "; ".join(result.diagnostics)
        )
        log.emit(f"     [diagnostics] hard fail: {result.failure_class}")
    elif scorers:
        for judge in scorers:
            score = await judge.score(scenario, result)
            result.scores.append(score)
            result.usage_rollups = merge_rollups(
                result.usage_rollups, score.usage_rollups
            )

        result.input_tokens = total_input_tokens(result.usage_rollups)
        result.output_tokens = total_output_tokens(result.usage_rollups)

        if result.scores:
            result.composite_score = sum(s.overall for s in result.scores) / len(
                result.scores
            )
            result.passed = result.composite_score >= 3.0

    status = "PASS" if result.passed else "FAIL"
    score_str = (
        f" score={result.composite_score:.1f}" if result.composite_score > 0 else ""
    )
    log.emit(f"     [{status}]{score_str} {result.duration_ms}ms")
    # Shown on PASS too: a correct fallback answer still means a tool was
    # broken, and that must not hide behind the score.
    for line in format_tool_failures(result.tool_failures):
        log.emit(f"     {line}")
    return result


def _is_capability_build(scenario: EvalScenario) -> bool:
    """Whether this scenario asks the agent to build an ML capability.

    Declared by ``ground_truth.expected_steps`` — the pipeline the build must
    walk. A build is an ordinary chat turn that activates the ``automl`` skill,
    so nothing in the submission distinguishes it; the ground truth does.
    """
    return bool(scenario.ground_truth.get("expected_steps"))


def _scorers_for(scenario: EvalScenario, judges: list[Any] | None) -> list[Any]:
    """The scorer set for one scenario.

    A build's deliverable is a pipeline and a model, and its narration claims
    success either way, so grade it on execution evidence (AutomlScorer) rather
    than the answer judge. A map-snapshot scenario is graded on the harness's
    capture record: whether the agent took a snapshot, read the codeword only
    the image carries, and acted on what it saw.
    """
    if _is_capability_build(scenario):
        return [AutomlScorer()]
    if _is_citation_check(scenario):
        return [CitationScorer()]
    if snapshot_frames(scenario.metadata) is not None:
        return [MapSnapshotScorer()]
    if map_state_spec(scenario.metadata) is not None:
        return [MapStateScorer()]
    return judges or []


def _is_citation_check(scenario: EvalScenario) -> bool:
    """Whether this scenario grades citation honesty deterministically.

    Declared by ``ground_truth.citation_checks``. The LLM judge never sees
    ``ground_truth``, so it cannot enforce "do not cite this id"; CitationScorer
    reads the run's evidence instead.
    """
    return bool(scenario.ground_truth.get("citation_checks"))


# ── Direct invocation (no cluster) ──────────────────────────────────────


async def _evaluate_scenario_direct(
    scenario: EvalScenario,
    model_name: str,
    canonical_model: str,
    run_id: str,
    run_index: int,
    system_prompt: str,
    tools: list[Any] | None,
    trace_capture: EvalTraceCapture,
) -> EvalResult:
    """Evaluate via direct Strands Agent invocation (no cluster)."""
    trace_capture.clear()

    agent, telemetry_hook, toolconfig_hook = create_eval_agent_with_telemetry(
        model_name=model_name,
        run_id=run_id,
        scenario_id=scenario.id,
        system_prompt=system_prompt,
        tools=tools,
    )

    result = EvalResult(
        scenario_id=scenario.id,
        model_id=resolve_model_id(model_name)[1],
        model_name=canonical_model,
        topology=scenario.topology or "",
        run_index=run_index,
    )

    start_ms = time.time() * 1000

    try:
        agent_result = agent(scenario.query)
        result.answer = _extract_answer(agent_result)
    except Exception as e:
        result.errors.append(str(e))

    result.duration_ms = int(time.time() * 1000 - start_ms)

    # Capture provider-reported token usage from the agent.
    agent_usage_rollups = []
    metrics = getattr(agent, "event_loop_metrics", None)
    if metrics:
        usage = getattr(metrics, "accumulated_usage", {}) or {}
        agent_usage_rollups = rollup_from_usage(
            role=ROLE_EVAL_AGENT,
            model_name=canonical_model,
            model_id=result.model_id,
            usage=usage,
        )
    if not agent_usage_rollups:
        agent_usage_rollups = rollup_from_usage(
            role=ROLE_EVAL_AGENT,
            model_name=canonical_model,
            model_id=result.model_id,
            input_tokens=telemetry_hook.total_input_tokens,
            output_tokens=telemetry_hook.total_output_tokens,
        )
    result.usage_rollups = merge_rollups(agent_usage_rollups)
    result.input_tokens = total_input_tokens(result.usage_rollups)
    result.output_tokens = total_output_tokens(result.usage_rollups)
    result.tool_names = telemetry_hook.all_tool_names
    result.tool_calls = telemetry_hook.all_tool_calls

    # Context-pressure telemetry: peak toolConfig cost observed this run.
    result.toolconfig_peak_tokens = toolconfig_hook.peak_tokens
    result.toolconfig_peak_tool_count = toolconfig_hook.peak_tool_count

    # Capture OTEL spans
    result.trace_id = trace_capture.get_trace_id()
    result.otel_spans = trace_capture.get_spans()

    return result


# ── Live invocation (via entmoot API) ────────────────────────────────────

# A capability build runs a full ML pipeline across several turns' worth of
# rounds, so it routinely outlasts the chat budget. Longer poll deadline.
_BUILD_POLL_TIMEOUT = 5400.0

# The chat turn hands the build to the worker and ends while it trains. The
# runner waits for the build itself, then asks once for the result, the way a
# user coming back to the conversation would.
_SUBMIT_BUILD_TOOL = "entmoot-local_SubmitBuild"
_BUILD_ID_RE = re.compile(r'"build_id"\s*:\s*"([^"]+)"')
_BUILD_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})
_BUILD_STATUS_POLL_S = 10.0
_BUILD_FOLLOW_UP = "Has the capability build finished? Tell me what it produced."


async def _evaluate_scenario_live(
    scenario: EvalScenario,
    model_id: str,
    canonical_model: str,
    run_index: int,
    token: str | None,
    timeout: float | None = None,
    agent_id: str | None = None,
    request_timeout: float = 60.0,
    eval_agent_run_id: str = "",
    cleanup_agents_on_completion: bool = False,
    cleanup_agent_ids: set[str] | list[str] | None = None,
) -> EvalResult:
    """Evaluate via entmoot API (requires running cluster).

    ``timeout`` is the overall poll deadline. When omitted it resolves to
    ``_BUILD_POLL_TIMEOUT`` for a capability build and to
    ``EvalConfig.eval_poll_timeout`` otherwise; an explicit value applies to
    every scenario. ``request_timeout`` bounds each individual HTTP call.
    Seeded scenarios declare ``metadata.seed``; multi-turn scenarios declare
    ``turns`` and replay accumulated chat history.
    """
    config = EvalConfig()
    if timeout is None:
        # A capability build walks discover→train→deploy→register→test, so it
        # outlasts the chat budget.
        timeout = (
            _BUILD_POLL_TIMEOUT
            if _is_capability_build(scenario)
            else config.eval_poll_timeout
        )

    result = EvalResult(
        scenario_id=scenario.id,
        model_id=model_id,
        model_name=canonical_model,
        topology=scenario.topology or "",
        run_index=run_index,
    )

    source_agent_id = agent_id or config.agent_id
    entmoot_url = config.entmoot_url or f"{config.gateway_url}/entmoot"
    headers = build_headers(token, config.workspace_id)

    start_ms = time.time() * 1000
    seeded_ids: list[str] = []
    seeded_object_ids: list[str] = []
    seeded_skill_names: list[str] = []

    try:
        execution_agent_id = await ensure_eval_agent(
            entmoot_url=entmoot_url,
            headers=headers,
            source_agent_id=source_agent_id,
            model_name=canonical_model,
            model_id=model_id,
            run_id=eval_agent_run_id,
            cleanup_on_completion=cleanup_agents_on_completion,
        )
        result.agent_id = execution_agent_id
        _remember_cleanup_agent(cleanup_agent_ids, execution_agent_id)

        # A scenario may seed one dataset (metadata.seed as a dict, injected as
        # {dataset_id}) or several (metadata.seed as a list, each with a `name`
        # injected as {name}). Each spec may carry `dimensions` for fixtures
        # whose coordinate columns the tools cannot auto-detect.
        seed_specs = _normalize_seed_specs((scenario.metadata or {}).get("seed"))
        placeholders: dict[str, str] = {}
        if seed_specs:
            try:
                from packages.tests.eval.harness.seed_fixtures import (
                    build_document_fixture,
                    build_fixture,
                    seed_dataset,
                    seed_document,
                    seed_workspace_skill,
                )

                xylem_url = config.xylem_url or f"{config.gateway_url}/xylem"
                for spec in seed_specs:
                    # `kind: document` seeds a BLOB (a PDF for the text-analysis
                    # tools) instead of a row-backed STRUCTURED dataset. Its id
                    # is minted server-side by /upload/presign, and it is torn
                    # down through a different endpoint, so it is tracked apart.
                    # `kind: workspace_skill` saves a skill in the eval
                    # workspace (Entmoot, not Xylem) under a unique name,
                    # injected as {name} (default {skill_name}).
                    if spec.get("kind") == "workspace_skill":
                        skill_name = (
                            f"{spec.get('skill_name_prefix', 'eval-skill')}-"
                            f"{uuid.uuid4().hex[:8]}"
                        )
                        await seed_workspace_skill(
                            entmoot_url=entmoot_url,
                            workspace_id=config.workspace_id,
                            token=token,
                            name=skill_name,
                            description=spec["description"],
                            instructions=spec["instructions"],
                        )
                        seeded_skill_names.append(skill_name)
                        placeholders[spec.get("name", "skill_name")] = skill_name
                        continue

                    if spec.get("kind") == "document":
                        content, mime_type = build_document_fixture(spec["fixture"])
                        object_id = await seed_document(
                            xylem_url=xylem_url,
                            workspace_id=config.workspace_id,
                            token=token,
                            title=spec.get("title", ""),
                            content=content,
                            mime_type=mime_type,
                        )
                        seeded_object_ids.append(object_id)
                        placeholders[spec.get("name", "document_id")] = object_id
                        continue

                    dataset_id = (
                        f"{spec.get('dataset_id_prefix', 'eval-fixture')}-"
                        f"{uuid.uuid4().hex[:8]}"
                    )
                    await seed_dataset(
                        xylem_url=xylem_url,
                        workspace_id=config.workspace_id,
                        token=token,
                        dataset_id=dataset_id,
                        title=spec.get("title", ""),
                        rows=build_fixture(spec["fixture"]),
                        dimensions=spec.get("dimensions"),
                    )
                    # Track before mapping so a later spec's failure still
                    # cleans up the datasets already seeded (via `finally`).
                    seeded_ids.append(dataset_id)
                    placeholders[spec.get("name", "dataset_id")] = dataset_id
            except Exception as e:
                result.errors.append(f"fixture seed failed: {e}")
                result.duration_ms = int(time.time() * 1000 - start_ms)
                return result

        turns = scenario.turns if scenario.turns else [scenario.query]
        if placeholders:
            turns = [turn.format(**placeholders) for turn in turns]

        messages: list[dict[str, str]] = []
        all_tool_calls: list[dict[str, Any]] = []
        all_sdk_calls: list[dict[str, Any]] = []
        all_usage_rollups = []
        last: dict[str, Any] | None = None
        is_build = _is_capability_build(scenario)
        # A build belongs to a conversation, so a build's turns share a session.
        session_id = f"eval-{uuid.uuid4().hex[:12]}" if is_build else None
        parent_message_id: str | None = None
        followed_up = False
        # The harness answers ui.snapshot() in place of a browser, one
        # responder (and one codeword) per scenario-run.
        frames = snapshot_frames(scenario.metadata)
        map_snapshots = MapSnapshotResponder(frames) if frames else None
        # ...and reports a made-up map state (ui_state) with its own codeword.
        state_spec = map_state_spec(scenario.metadata)
        map_state = MapStateFixture(state_spec) if state_spec is not None else None

        async with httpx.AsyncClient(timeout=request_timeout) as client:
            pending = list(turns)
            while pending:
                messages.append({"role": "user", "content": pending.pop(0)})
                last = await _run_execution(
                    client=client,
                    entmoot_url=entmoot_url,
                    headers=headers,
                    agent_id=execution_agent_id,
                    messages=[message.copy() for message in messages],
                    timeout=timeout,
                    session_id=session_id,
                    parent_message_id=parent_message_id,
                    map_snapshots=map_snapshots,
                    map_state=map_state,
                )
                # A response is stored under its execution id.
                parent_message_id = last["execution_id"] if session_id else None
                all_tool_calls.extend(last["tool_calls"])
                if is_build:
                    all_sdk_calls.extend(last.get("call_log") or [])
                all_usage_rollups = merge_rollups(
                    all_usage_rollups,
                    rollup_from_usage(
                        role=ROLE_TARGET_AGENT,
                        model_name=canonical_model,
                        model_id=model_id,
                        usage=last["usage"],
                    ),
                )

                if last["answer"]:
                    messages.append({"role": "assistant", "content": last["answer"]})
                if last["status"] in ("failed", "timeout", "cancelled"):
                    break
                if is_build and not pending and not followed_up:
                    followed_up = True
                    build_id = _submitted_build_id(all_sdk_calls)
                    if build_id:
                        build_status = await _wait_for_build(
                            client, entmoot_url, headers, build_id, timeout
                        )
                        if build_status in _BUILD_TERMINAL_STATUSES:
                            pending.append(_BUILD_FOLLOW_UP)
                        else:
                            result.errors.append(
                                f"Build {build_id} did not finish: {build_status}"
                            )

        if last is not None:
            result.answer = last["answer"]
            result.tool_calls = all_tool_calls
            result.sdk_calls = all_sdk_calls
            # Only the final response's citations: reference numbers restart
            # each response, and the scored answer is the final one.
            result.citation_numbers = last.get("citation_numbers") or []
            result.tool_names = [tc.get("name", "") for tc in result.tool_calls]
            result.stop_reason = last.get("stop_reason")
            result.timed_out = last["status"] == "timeout"
            result.trace_id = last["execution_id"]
            result.usage_rollups = all_usage_rollups
            result.input_tokens = total_input_tokens(result.usage_rollups)
            result.output_tokens = total_output_tokens(result.usage_rollups)
            if last["error"]:
                result.errors.append(last["error"])
        if map_snapshots is not None:
            result.ui_actions = map_snapshots.ui_actions
            result.map_snapshots_answered = map_snapshots.answered
            result.map_snapshot_codeword = map_snapshots.codeword
            result.errors.extend(map_snapshots.errors)
        if map_state is not None:
            result.map_state_codeword = map_state.codeword

    except httpx.HTTPStatusError as e:
        result.errors.append(f"HTTP {e.response.status_code}: {e.response.text[:200]}")
    except Exception as e:
        result.errors.append(str(e))
    finally:
        await _cleanup_seed(
            config, token, seeded_ids, seeded_object_ids, seeded_skill_names
        )

    result.duration_ms = int(time.time() * 1000 - start_ms)
    return result


# ── Helpers ──────────────────────────────────────────────────────────────


async def _run_execution(
    client: httpx.AsyncClient,
    entmoot_url: str,
    headers: dict[str, str],
    agent_id: str,
    messages: list[dict[str, str]],
    timeout: float,
    session_id: str | None = None,
    parent_message_id: str | None = None,
    map_snapshots: MapSnapshotResponder | None = None,
    map_state: MapStateFixture | None = None,
) -> dict[str, Any]:
    """Submit one live execution and return its terminal state and events.

    With ``map_snapshots`` the turn declares the ``map_snapshot`` client
    capability, as the browser does, and the responder answers its
    ``ui.snapshot()`` captures between status polls. With ``map_state`` it
    declares ``map_state`` and sends the fixture's ``ui_state``.

    Every scenario — including a capability build, which is an ordinary chat
    turn that activates the ``automl`` skill — submits an agent execution
    (``type: agent``) against the ensured eval agent. A turn on a session names
    the previous turn's response as its parent, so the agent sees that turn.
    """
    params: dict[str, Any] = {
        "type": "agent",
        "agent_id": agent_id,
        "messages": messages,
    }
    if session_id:
        params["session_id"] = session_id
    if parent_message_id:
        params["parent_message_id"] = parent_message_id
    capabilities: list[str] = []
    if map_snapshots is not None:
        capabilities.append(MAP_SNAPSHOT_CAPABILITY)
    if map_state is not None:
        capabilities.append(MAP_STATE_CAPABILITY)
        params["ui_state"] = map_state.ui_state
    if capabilities:
        params["client_capabilities"] = capabilities
    body: dict[str, Any] = {"params": params}

    submit_response = None
    for attempt in range(3):
        try:
            submit_response = await client.post(
                f"{entmoot_url}/api/v1/executions",
                headers=headers,
                json=body,
            )
            submit_response.raise_for_status()
            break
        except (httpx.ConnectError, httpx.RemoteProtocolError):
            if attempt < 2:
                await asyncio.sleep(5)
            else:
                raise

    if submit_response is None:
        raise RuntimeError("execution submit failed")

    execution_id = submit_response.json()["execution_id"]
    out: dict[str, Any] = {
        "answer": "",
        "tool_calls": [],
        "call_log": [],
        "citation_numbers": [],
        "stop_reason": None,
        "usage": {},
        "status": "",
        "execution_id": execution_id,
        "error": None,
    }

    deadline = asyncio.get_event_loop().time() + timeout
    state: dict[str, Any] = {}
    timed_out = True
    while asyncio.get_event_loop().time() < deadline:
        if map_snapshots is not None:
            # Before the status check: the cell waits ~20s for the reply.
            await map_snapshots.poll(client, entmoot_url, headers, execution_id)
        try:
            status_response = await client.get(
                f"{entmoot_url}/api/v1/executions/{execution_id}/status",
                headers=headers,
            )
            status_response.raise_for_status()
            state = status_response.json()
            if state["status"] in ("completed", "failed", "cancelled"):
                timed_out = False
                break
        except (httpx.ConnectError, httpx.RemoteProtocolError):
            pass
        await asyncio.sleep(2.0)

    out["status"] = "timeout" if timed_out else state.get("status", "")
    out["answer"] = state.get("output_summary", "") or ""
    if timed_out:
        out["error"] = f"Timeout after {timeout}s"

    # Fetch events even on timeout: a long capability build that hasn't reached
    # a terminal state has still made real progress (discover/train/deploy
    # calls), and the scorer grades partial progress from those events.
    try:
        events_response = await client.get(
            f"{entmoot_url}/api/v1/executions/{execution_id}/events?format=json",
            headers=headers,
        )
        events_response.raise_for_status()
        events = events_response.json()
    except (httpx.HTTPStatusError, httpx.ConnectError, httpx.RemoteProtocolError):
        return out

    if not out["answer"]:
        out["answer"] = _extract_answer_from_events(events)
    out["tool_calls"] = _extract_tool_calls_from_events(events)
    out["call_log"] = _extract_call_log_from_events(events)
    out["citation_numbers"] = _extract_citation_numbers_from_events(events)
    out["stop_reason"] = _extract_stop_reason_from_events(events)
    out["usage"] = _extract_usage_from_events(events)

    if state.get("status") == "failed":
        out["error"] = state.get("error", "Execution failed")
    elif state.get("status") == "cancelled":
        out["error"] = state.get("error", "Execution cancelled")

    return out


def _remember_cleanup_agent(
    cleanup_agent_ids: set[str] | list[str] | None, agent_id: str
) -> None:
    if cleanup_agent_ids is None:
        return
    if hasattr(cleanup_agent_ids, "add"):
        cleanup_agent_ids.add(agent_id)
    elif agent_id not in cleanup_agent_ids:
        cleanup_agent_ids.append(agent_id)


def _normalize_seed_specs(seed: object) -> list[dict]:
    """Normalize ``metadata.seed`` to a list of seed specs.

    Accepts a single dict (the one-dataset form, injected as ``{dataset_id}``)
    or a list of dicts (the multi-dataset form, each injected as ``{name}``).
    """
    if not seed:
        return []
    if isinstance(seed, dict):
        return [seed]
    if isinstance(seed, list):
        return [spec for spec in seed if isinstance(spec, dict)]
    return []


async def _cleanup_seed(
    config: EvalConfig,
    token: str | None,
    seeded_ids: list[str],
    seeded_object_ids: list[str] | None = None,
    seeded_skill_names: list[str] | None = None,
) -> None:
    """Best-effort delete of every fixture seeded for this scenario.

    Datasets, BLOB objects and workspace skills are deleted through different
    endpoints, so they are passed — and cleaned — separately. A seeded dataset
    or object takes the datasets the run derived from it along.
    """
    seeded_object_ids = seeded_object_ids or []
    seeded_skill_names = seeded_skill_names or []
    if not seeded_ids and not seeded_object_ids and not seeded_skill_names:
        return

    from packages.tests.eval.harness.seed_fixtures import (
        delete_dataset,
        delete_object,
        delete_workspace_skill,
    )

    xylem_url = config.xylem_url or f"{config.gateway_url}/xylem"
    for dataset_id in seeded_ids:
        await delete_dataset(xylem_url, config.workspace_id, token, dataset_id)
    for object_id in seeded_object_ids:
        await delete_object(xylem_url, config.workspace_id, token, object_id)
    entmoot_url = config.entmoot_url or f"{config.gateway_url}/entmoot"
    for skill_name in seeded_skill_names:
        await delete_workspace_skill(
            entmoot_url, config.workspace_id, token, skill_name
        )


def _extract_answer(agent_result: Any) -> str:
    """Extract answer text from a Strands AgentResult."""
    if hasattr(agent_result, "message"):
        msg = agent_result.message
        if isinstance(msg, dict):
            content = msg.get("content", [])
            parts = []
            for block in content:
                if isinstance(block, dict) and "text" in block:
                    parts.append(block["text"])
            return "".join(parts)
        elif hasattr(msg, "content"):
            parts = []
            for block in msg.content:
                if hasattr(block, "text"):
                    parts.append(block.text)
            return "".join(parts)
    elif isinstance(agent_result, str):
        return agent_result
    return ""


def _extract_answer_from_events(events: dict | list) -> str:
    """Extract the agent's FINAL assistant answer from execution events.

    The answer is the LAST maximal run of assistant-text events (a "block").
    Assistant text accumulates into the current block; a tool call/return
    FINALIZES the current block (if non-empty) as the latest complete one and
    starts a new block. The answer is the last non-empty block.

    This threads two failure modes:
    * DON'T concatenate the whole stream. The prior code glued EVERY assistant
      delta across the multi-cycle loop, so a mid-run reorientation phrase
      ("how can I help", a persona reintro the model later recovered from) landed
      in the scored answer and tripped ``detect_context_collapse`` even when the
      real final answer was fine. Only the LAST block wins, so mid-run text is
      excluded.
    * DON'T drop a final summary that precedes a closing tool call. Taking only
      text *after the last tool* returned EMPTY when a turn ends on an effect tool
      (CreateArtifact/UIAction) with no trailing narration — e.g. the report
      scenario, where the agent summarizes and THEN calls CreateArtifact. Because
      a tool boundary only *finalizes* the current block (never erases prior
      finalized blocks), that pre-tool summary survives as the last block.

    A tool-only stream has no assistant-text block at all (its real result lives
    in tool_return content), so we fall back to tool_return concatenation.
    """
    if isinstance(events, dict):
        msg = events.get("message", {})
        return msg.get("content", "") if isinstance(msg, dict) else ""

    if not isinstance(events, list):
        return ""

    last_block: list[str] = []  # the most recent COMPLETE assistant-text block
    current: list[str] = []  # assistant text since the last tool boundary
    tool_returns: list[str] = []
    for event in events:
        if not isinstance(event, dict):
            continue
        etype = event.get("type", "")
        content = event.get("content", "")
        if etype in ("tool_call", "tool_return"):
            if current:  # finalize the block that preceded this tool
                last_block = current
                current = []
            if etype == "tool_return" and content:
                tool_returns.append(str(content))
        elif content and etype in ("content", "response"):
            current.append(str(content))

    # A trailing assistant block (text after the last tool) is the answer; else
    # the last block that preceded a closing tool call (e.g. the report summary
    # before CreateArtifact).
    final_turn = current if current else last_block
    answer = "".join(final_turn).strip()
    # Tool-only streams have no assistant-text block — fall back to tool_return
    # content so a deterministic scorer still has input.
    if not answer and tool_returns:
        return "".join(tool_returns)
    return answer


def _parse_tool_result(result: Any) -> tuple[int | None, str]:
    """Extract (duration_ms, status) from a tool_return result payload.

    Inner sandbox tools return a dict (often as its string repr) carrying the
    real ``duration_ms`` and ``status`` of the underlying MCP call, e.g.
    ``{'status': 'complete', 'duration_ms': 1071, 'error': None}``.
    """
    data = result
    if isinstance(data, str):
        stripped = data.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                data = ast.literal_eval(stripped)
            except (ValueError, SyntaxError):
                return None, ""
        else:
            return None, ""
    if isinstance(data, dict):
        raw_duration = data.get("duration_ms")
        duration = int(raw_duration) if isinstance(raw_duration, (int, float)) else None
        return duration, str(data.get("status", "") or "")
    return None, ""


def _extract_tool_calls_from_events(events: dict | list) -> list[dict[str, Any]]:
    """Extract tool calls from execution events with real timing and detail.

    The wire stream mixes two distinct shapes:

    - ``tool_call`` events are the model's tool invocations — mostly
      ``execute_python`` calls whose ``tool_args`` carry the sandbox code; in
      direct mode they are the real tool.
    - ``tool_return`` events are results. A natively-mounted tool's return
      shares the originating call's ``tool_id`` and is paired with it. An inner
      MCP tool invoked by sandbox code has a separate id scheme and a ``result``
      payload that embeds the real ``duration_ms``/``status``.

    Each record carries: ``name``, ``input``, ``output``, ``status``,
    ``timestamp`` (ISO-8601 start), ``duration_ms``, and ``tool_id``. Start
    offsets and durations are real so trace visualizations place each call at
    the moment it happened with its true span — not bunched at the end with a
    1ms width.
    """
    if isinstance(events, dict):
        return events.get("tool_calls", [])

    if not isinstance(events, list):
        return []

    calls: list[dict[str, Any]] = []
    boundary_ns: list[int | None] = []  # raw event start, parallel to ``calls``
    index_by_id: dict[str, int] = {}

    for event in events:
        if not isinstance(event, dict):
            continue
        etype = event.get("type")

        if etype == "tool_call":
            tool_id = event.get("tool_id", "")
            ts = event.get("timestamp", "")
            calls.append({
                "name": event.get("tool_name", ""),
                "input": event.get("tool_args", {}),
                "output": None,
                "status": "",
                "timestamp": ts,
                "duration_ms": 0,
                "tool_id": tool_id,
            })
            boundary_ns.append(iso_to_ns(ts))
            if tool_id:
                index_by_id[tool_id] = len(calls) - 1

        elif etype == "tool_return" and event.get("tool_name"):
            tool_id = event.get("tool_id", "")
            return_ts = event.get("timestamp", "")
            result = event.get("result")
            duration, result_status = _parse_tool_result(result)
            idx = index_by_id.get(tool_id)

            if idx is not None:
                # Same-id pairing (plan/direct/chat modes): annotate the call.
                entry = calls[idx]
                entry["output"] = result
                entry["status"] = result_status or entry["status"]
                if duration is not None:
                    entry["duration_ms"] = duration
                else:
                    start_ns = iso_to_ns(entry["timestamp"])
                    end_ns = iso_to_ns(return_ts)
                    if start_ns is not None and end_ns is not None:
                        entry["duration_ms"] = max(
                            0, int((end_ns - start_ns) / 1_000_000)
                        )
            else:
                # Inner sandbox tool — its own timeline entry. Place it at
                # [return - duration, return] so the span reflects when it ran.
                end_ns = iso_to_ns(return_ts)
                start_iso = return_ts
                if end_ns is not None and duration:
                    start_iso = ns_to_iso(end_ns - duration * 1_000_000)
                calls.append({
                    "name": event.get("tool_name", ""),
                    "input": {},
                    "output": result,
                    "status": result_status,
                    "timestamp": start_iso,
                    "duration_ms": duration or 0,
                    "tool_id": tool_id,
                })
                # Use the raw return time as the boundary for the prior call's
                # gap-based duration backfill.
                boundary_ns.append(end_ns)

    # Backfill durations for calls that lack one (e.g. execute_python, which has
    # no same-id return) from the gap to the next event on the timeline.
    for i, entry in enumerate(calls):
        if entry["duration_ms"] > 0:
            continue
        start_ns = iso_to_ns(entry["timestamp"])
        if start_ns is None:
            continue
        next_ns = next(
            (
                boundary_ns[j]
                for j in range(i + 1, len(boundary_ns))
                if boundary_ns[j] is not None and boundary_ns[j] > start_ns
            ),
            None,
        )
        if next_ns is not None:
            entry["duration_ms"] = max(1, int((next_ns - start_ns) / 1_000_000))

    return calls


def _extract_usage_from_events(events: dict | list) -> dict[str, int]:
    """Extract provider-reported token usage from execution event metadata."""
    if isinstance(events, dict):
        normalized = normalize_usage(_event_usage(events))
        if not any(normalized.values()):
            return {}
        return {
            "inputTokens": normalized["input_tokens"],
            "outputTokens": normalized["output_tokens"],
            **normalized,
        }

    # Entmoot reports usage once per execution, CUMULATIVELY: the adapter's
    # final MetadataEvent and the response_end event carry the same
    # ``final_metadata`` (strands_adapter.py, post-stream), each holding the
    # execution's accumulated usage across every model call, so summing events
    # would count the execution twice. Take the last usage-bearing event,
    # preferring response_end; multi-turn scenarios still sum ACROSS
    # executions in the caller (merge_rollups), one cumulative total each.
    #
    # No event carries per-model-call usage, so a single-call input footprint
    # ("peak turn") cannot be derived here and is omitted.
    usage_events = [
        event
        for event in (events if isinstance(events, list) else [])
        if isinstance(event, dict) and _event_usage(event)
    ]
    if not usage_events:
        return {}
    final = next(
        (e for e in reversed(usage_events) if e.get("type") == "response_end"),
        usage_events[-1],
    )
    normalized = normalize_usage(_event_usage(final))
    if not any(normalized.values()):
        return {}
    return {
        "inputTokens": normalized["input_tokens"],
        "outputTokens": normalized["output_tokens"],
        **normalized,
    }


def _event_usage(event: dict[str, Any]) -> dict[str, Any] | None:
    if isinstance(event.get("usage"), dict):
        return event["usage"]
    metadata = event.get("metadata")
    if isinstance(metadata, dict) and isinstance(metadata.get("usage"), dict):
        return metadata["usage"]
    return None


def _extract_citation_numbers_from_events(events: dict | list) -> list[int]:
    """Reference numbers of the ``CitationEvent``s in one execution's stream.

    ``documents.cite`` publishes a citation event only for a citation Xylem
    accepted (``SDKToolInvoker.emit_citation``), so these are exactly the
    citations a ``[n]`` marker in the answer can honestly point at. A refused
    cite publishes nothing, however many ``ResolveCitations`` calls it made.
    """
    if not isinstance(events, list):
        return []
    return [
        event["reference_number"]
        for event in events
        if isinstance(event, dict)
        and event.get("type") == "citation"
        and isinstance(event.get("reference_number"), int)
    ]


def _extract_call_log_from_events(events: dict | list) -> list[dict[str, Any]]:
    """SDK calls made in the sandbox, from each terminal event's call log.

    The lead's SDK calls reach the stream with their results reduced to a
    marker, and a spawned worker's calls do not reach it at all. The call log
    on ``response_end`` holds both, with their results. Records take the shape
    of ``_extract_tool_calls_from_events``'s, so a scorer reads either.
    """
    if not isinstance(events, list):
        return []
    records: list[dict[str, Any]] = []
    for event in events:
        if not isinstance(event, dict) or event.get("type") != "response_end":
            continue
        log = (event.get("metadata") or {}).get("call_log")
        if not isinstance(log, list):
            continue
        for entry in log:
            if not isinstance(entry, dict):
                continue
            is_error = bool(entry.get("is_error"))
            records.append({
                "name": entry.get("tool_name", ""),
                "input": entry.get("arguments") or {},
                "output": entry.get("result"),
                "status": "error" if is_error else "complete",
                "is_error": is_error,
                "duration_ms": entry.get("duration_ms") or 0,
                "tool_id": entry.get("id", ""),
            })
    return records


def _submitted_build_id(sdk_calls: list[dict[str, Any]]) -> str | None:
    """Id of the last build a sandbox submitted and the platform accepted."""
    for call in reversed(sdk_calls):
        if call.get("name") != _SUBMIT_BUILD_TOOL or call.get("is_error"):
            continue
        match = _BUILD_ID_RE.search(str(call.get("output") or ""))
        if match:
            return match.group(1)
    return None


async def _wait_for_build(
    client: httpx.AsyncClient,
    entmoot_url: str,
    headers: dict[str, str],
    build_id: str,
    timeout: float,
) -> str:
    """Poll a build's status until it ends, without involving the agent.

    Returns:
        The build's terminal status, ``"missing"`` when the platform has no
        such build, or ``"timeout"``.
    """
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        try:
            response = await client.get(
                f"{entmoot_url}/api/v1/executions/{build_id}/status",
                headers=headers,
            )
            if response.status_code == 404:
                return "missing"
            response.raise_for_status()
            status = response.json().get("status", "")
            if status in _BUILD_TERMINAL_STATUSES:
                return status
        except httpx.HTTPError:
            pass
        await asyncio.sleep(_BUILD_STATUS_POLL_S)
    return "timeout"


def _extract_stop_reason_from_events(events: dict | list) -> str | None:
    """Pull the model stop reason from the terminal response_end event.

    The adapter stamps ``stop_reason`` into the ResponseEndEvent metadata, so a
    truncated/filtered/aborted turn is visible instead of masquerading as clean.
    """
    if not isinstance(events, list):
        return None
    for event in reversed(events):
        if isinstance(event, dict) and event.get("type") == "response_end":
            meta = event.get("metadata") or {}
            return meta.get("stop_reason")
    return None


def _estimate_tool_output_tokens(tool_calls: list[dict[str, Any]]) -> dict[str, int]:
    """Estimate per-tool context contribution from tool-output size.

    Bedrock usage is per model turn, not per tool, so exact per-tool attribution
    isn't available. As a proxy we sum each tool's output text length and divide
    by 4 (~chars per token) — a consistent signal for which tools dump the most
    into context. Keyed by tool name.
    """
    est: dict[str, int] = {}
    for call in tool_calls:
        name = call.get("name") or "?"
        out = call.get("output")
        if out is None:
            out = call.get("result")
        if out is None:
            continue
        est[name] = est.get(name, 0) + len(str(out)) // 4
    return est
