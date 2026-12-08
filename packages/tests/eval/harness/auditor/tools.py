"""Auditor tools — the interface the auditor agent uses to probe the live system.

Every tool reuses harness internals per R1. run_probe is the centerpiece.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

import httpx

from packages.tests.eval.harness.auditor.classifier import classify
from packages.tests.eval.harness.auditor.models import AuditConfig, ProbeRecord
from packages.tests.eval.harness.auditor.store import save_probe_trace
from packages.tests.eval.harness.auth import get_auth_token
from packages.tests.eval.harness.config import resolve_model_id
from packages.tests.eval.harness.judges.llm_judge import LLMJudge
from packages.tests.eval.harness.results.models import EvalResult
from packages.tests.eval.harness.runner import (
    _evaluate_scenario_live,
)
from packages.tests.eval.harness.scenarios.loader import (
    load_all_datasets,
)
from packages.tests.eval.harness.scenarios.models import EvalScenario
from packages.tests.eval.harness.token_usage import (
    merge_rollups,
    total_input_tokens,
    total_output_tokens,
)


async def list_coverage() -> dict[str, Any]:
    """Existing eval scenarios grouped by category and expected tools.

    Lets the auditor see what's already tested so it probes gaps.
    """
    datasets = load_all_datasets()
    coverage: dict[str, list[dict]] = {}
    for ds in datasets:
        for sc in ds.scenarios:
            cat = sc.category or "general"
            coverage.setdefault(cat, []).append({
                "id": sc.id,
                "query_prefix": sc.query[:60],
                "expected_tools": sc.expected_tools,
                "difficulty": sc.difficulty,
            })
    return {
        "total_scenarios": sum(len(v) for v in coverage.values()),
        "categories": {k: len(v) for k, v in coverage.items()},
        "detail": coverage,
    }


async def get_capabilities(config: AuditConfig) -> dict[str, Any]:
    """The target agent's real tool groups and tool names.

    Grounds expected-tools in reality so the auditor can't invent fictional ones.
    """
    token = await get_auth_token()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if config.workspace_id:
        headers["X-Fangorn-Workspace"] = config.workspace_id

    base_url = config.gateway_url.rstrip("/")
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(
            f"{base_url}/entmoot/api/v1/agents/{config.target_agent_id}",
            headers=headers,
        )
        resp.raise_for_status()
        agent_def = resp.json()

    return {
        "agent_id": agent_def.get("id"),
        "name": agent_def.get("name"),
        "tool_groups": agent_def.get("tool_groups", []),
        "execution_mode": agent_def.get("execution_mode"),
        "model_id": agent_def.get("model_id"),
    }


async def get_past_results(
    model_filter: str | None = None,
    dataset_filter: str | None = None,
    score_below: float | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Prior EvalResults from the store — so the auditor starts from known failures.

    Returns summaries of past runs + their failed scenarios.
    """
    from packages.tests.eval.harness.results.store import get_run, list_runs

    runs = list_runs()
    results = []
    for entry in runs[:limit]:
        model_name = _run_index_value(entry, "model_name", "")
        dataset = _run_index_value(entry, "dataset", "")
        if model_filter and model_filter not in model_name:
            continue
        if dataset_filter and dataset_filter not in dataset:
            continue
        run_id = _run_index_value(entry, "run_id")
        if not run_id:
            continue
        run = get_run(run_id)
        if run is None:
            continue
        failures = [
            {
                "scenario_id": r.scenario_id,
                "score": r.composite_score,
                "tool_count": len(r.tool_calls),
            }
            for r in run.results
            if not r.passed and (score_below is None or r.composite_score < score_below)
        ]
        if failures or score_below is None:
            results.append({
                "run_id": run.run_id,
                "timestamp": run.timestamp,
                "model": run.model_name,
                "dataset": run.dataset,
                "pass_rate": run.pass_rate,
                "mean_score": run.mean_score,
                "failures": failures[:20],
            })
    return results


def _run_index_value(entry: Any, field: str, default: Any = None) -> Any:
    if isinstance(entry, dict):
        return entry.get(field, default)
    return getattr(entry, field, default)


async def inspect_data(
    config: AuditConfig,
    dataset_id: str | None = None,
) -> dict[str, Any]:
    """Available datasets + schemas + sample rows via xylem.

    Lets the auditor craft ANSWERABLE probes (R9).
    """
    token = await get_auth_token()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if config.workspace_id:
        headers["X-Fangorn-Workspace"] = config.workspace_id

    base_url = config.gateway_url.rstrip("/")
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(
            f"{base_url}/xylem/api/v1/catalogue/datasets",
            headers=headers,
        )
        if resp.status_code != 200:
            return {
                "error": f"Failed to list datasets: {resp.status_code}",
                "datasets": [],
            }
        datasets = resp.json()

    result = {
        "datasets": datasets
        if isinstance(datasets, list)
        else datasets.get("items", [])
    }

    if dataset_id:
        async with httpx.AsyncClient(timeout=15) as client:
            schema_resp = await client.get(
                f"{base_url}/xylem/api/v1/catalogue/datasets/{dataset_id}/schema",
                headers=headers,
            )
            if schema_resp.status_code == 200:
                result["schema"] = schema_resp.json()

    return result


async def run_probe(
    query: str,
    config: AuditConfig,
    mode: str | None = None,
    answerability: dict | None = None,
) -> ProbeRecord:
    """Execute a live probe against the agent, judge it, classify it, persist the trace.

    This is the auditor's primary tool. It wraps runner._evaluate_scenario_live (R1),
    runs LLMJudge, calls the classifier (R2), and persists raw events (R3).
    """
    effective_mode = mode or config.target_mode
    canonical, model_id = resolve_model_id(config.target_model)

    scenario = EvalScenario(
        id=f"audit-{uuid.uuid4().hex[:8]}",
        name=query[:60],
        query=query,
    )

    token = await get_auth_token()

    eval_result: EvalResult = await _evaluate_scenario_live(
        scenario=scenario,
        model_id=model_id,
        canonical_model=canonical,
        run_index=0,
        token=token,
        timeout=config.probe_timeout_s,
        agent_id=config.target_agent_id,
        eval_agent_run_id=config.eval_agent_run_id,
        cleanup_agents_on_completion=config.cleanup_agents_on_completion,
        cleanup_agent_ids=(
            config.eval_agent_ids_for_cleanup
            if config.cleanup_agents_on_completion
            else None
        ),
    )

    judge = LLMJudge(model_id=config.judge_model)
    judge_score = await judge.score(scenario, eval_result)
    eval_result.usage_rollups = merge_rollups(
        eval_result.usage_rollups, judge_score.usage_rollups
    )
    eval_result.input_tokens = total_input_tokens(eval_result.usage_rollups)
    eval_result.output_tokens = total_output_tokens(eval_result.usage_rollups)

    classification = classify(
        answer=eval_result.answer,
        tool_calls=eval_result.tool_calls,
        duration_ms=eval_result.duration_ms,
        error=eval_result.errors[0] if eval_result.errors else None,
        deadline_hit=eval_result.timed_out,
    )

    probe = ProbeRecord(
        probe_id=str(uuid.uuid4()),
        query=query,
        mode=effective_mode,
        execution_id=eval_result.trace_id or scenario.id,
        answer=eval_result.answer,
        tool_calls=eval_result.tool_calls,
        tool_names=eval_result.tool_names,
        duration_ms=eval_result.duration_ms,
        input_tokens=eval_result.input_tokens,
        output_tokens=eval_result.output_tokens,
        usage_rollups=eval_result.usage_rollups,
        judge_score=judge_score.model_dump(),
        tags=classification["tags"],
        classifier_detail=classification.get("detail", {}),
        raw_events=eval_result.otel_spans,
        answerability=answerability or {},
        agent_id=eval_result.agent_id or config.target_agent_id,
        model_id=model_id,
        timestamp=datetime.now(timezone.utc).isoformat(),
    )

    save_probe_trace(probe)
    return probe


async def propose_scenario(
    query: str,
    expected_tools: list[str],
    keywords: list[str],
    rationale: str,
    evidence_run_id: str,
    candidate_file: str = "packages/tests/eval/datasets/candidate_scenarios.yaml",
) -> dict[str, Any]:
    """Write a proposed scenario to the candidate file (R6 — never canonical datasets).

    Returns the proposed scenario dict.
    """
    from pathlib import Path

    import yaml

    scenario = {
        "id": f"candidate_{uuid.uuid4().hex[:8]}",
        "name": query[:60],
        "query": query,
        "category": "auditor-proposed",
        "expected_tools": expected_tools,
        "expected_output_keywords": keywords,
        "metadata": {
            "rationale": rationale,
            "evidence_run_id": evidence_run_id,
            "proposed_at": datetime.now(timezone.utc).isoformat(),
        },
    }

    path = Path(candidate_file)
    if path.exists():
        existing = yaml.safe_load(path.read_text()) or {}
    else:
        existing = {
            "name": "candidates",
            "description": "Auditor-proposed scenarios pending promotion",
            "scenarios": [],
        }

    existing.setdefault("scenarios", []).append(scenario)
    path.write_text(yaml.dump(existing, default_flow_style=False, sort_keys=False))

    return scenario
