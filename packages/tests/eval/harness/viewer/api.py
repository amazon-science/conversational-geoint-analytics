"""REST API endpoints for the eval viewer."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import ValidationError

from packages.tests.eval.harness.auditor.models import AuditRun
from packages.tests.eval.harness.auditor.store import (
    list_audit_runs,
    load_audit_run,
    load_probe_trace,
)
from packages.tests.eval.harness.results.store import (
    get_run,
    list_baselines,
    list_runs,
    load_baseline,
)
from packages.tests.eval.harness.token_usage import ROLE_EVAL_AGENT, ROLE_TARGET_AGENT

router = APIRouter()

_AUDIT_SCHEMA_ERROR = (
    "This audit was written with an older auditor schema and cannot be viewed by "
    "the current viewer. Run a new audit to view details."
)


def _unsupported_audit_schema(audit_id: str) -> dict[str, str]:
    return {
        "error": _AUDIT_SCHEMA_ERROR,
        "audit_id": audit_id,
        "schema_status": "unsupported",
    }


def _load_viewable_audit_run(audit_id: str) -> tuple[AuditRun | None, dict | None]:
    try:
        return load_audit_run(audit_id), None
    except ValidationError:
        return None, _unsupported_audit_schema(audit_id)


@router.get("/runs")
def api_list_runs(
    model: str | None = None,
    dataset: str | None = None,
    limit: int = 50,
) -> list[dict]:
    """List eval runs with optional filters."""
    entries = list_runs(model_name=model, dataset=dataset, limit=limit)
    return [e.model_dump() for e in entries]


@router.get("/runs/{run_id}")
def api_get_run(run_id: str) -> dict:
    """Get full run details including computed properties."""
    run = get_run(run_id)
    if not run:
        return {"error": "Run not found"}
    data = run.model_dump()
    data["mean_score"] = run.mean_score
    data["pass_rate"] = run.pass_rate
    data["total_cost_usd"] = run.total_cost_usd
    data["total_duration_ms"] = run.total_duration_ms
    data["total_scenarios"] = run.total_scenarios
    data["input_tokens"] = run.total_input_tokens
    data["output_tokens"] = run.total_output_tokens
    data["usage_rollups"] = [r.model_dump() for r in run.effective_usage_rollups()]

    role = ROLE_TARGET_AGENT if run.config.get("live") else ROLE_EVAL_AGENT
    for result_data, result in zip(data.get("results", []), run.results, strict=False):
        result_data["usage_rollups"] = [
            r.model_dump() for r in result.effective_usage_rollups(role=role)
        ]
        result_data["input_tokens"] = result.total_input_tokens
        result_data["output_tokens"] = result.total_output_tokens
    return data


@router.get("/baselines")
def api_list_baselines() -> list[str]:
    """List available baselines."""
    return list_baselines()


@router.get("/baselines/{name}")
def api_get_baseline(name: str) -> dict:
    """Get baseline details."""
    baseline = load_baseline(name)
    if not baseline:
        return {"error": "Baseline not found"}
    return baseline.model_dump()


@router.get("/leaderboard")
def api_leaderboard(limit: int = 50) -> dict:
    """Get leaderboard data: best runs per model."""
    entries = list_runs(limit=limit)

    # Group by model, pick best mean_score per model
    by_model: dict[str, dict] = {}
    for entry in entries:
        existing = by_model.get(entry.model_name)
        if not existing or entry.mean_score > existing["mean_score"]:
            by_model[entry.model_name] = entry.model_dump()

    leaderboard = sorted(by_model.values(), key=lambda x: x["mean_score"], reverse=True)
    return {"models": leaderboard, "total_runs": len(entries)}


# ── Audit Endpoints ────────────────────────────────────────────────────────


@router.get("/audits")
def api_list_audits() -> list[dict]:
    """List all audit runs."""
    return list_audit_runs()


@router.get("/audits/{audit_id}")
def api_get_audit(audit_id: str) -> dict:
    """Get full audit run details."""
    run, error = _load_viewable_audit_run(audit_id)
    if error:
        return error
    if not run:
        return {"error": "Audit not found"}
    data = run.model_dump()
    data["input_tokens"] = run.total_input_tokens
    data["output_tokens"] = run.total_output_tokens
    data["usage_rollups"] = [r.model_dump() for r in run.effective_usage_rollups()]
    # Strip raw_events/otel_spans from probes in the list view for payload size
    for probe_data, probe in zip(data.get("probes", []), run.probes, strict=False):
        probe_data.pop("raw_events", None)
        probe_data.pop("otel_spans", None)
        probe_data["usage_rollups"] = [
            r.model_dump() for r in probe.effective_usage_rollups()
        ]
    return data


@router.get("/audits/{audit_id}/probes/{probe_id}")
def api_get_probe(audit_id: str, probe_id: str) -> dict:
    """Get a single probe with its full trace data."""
    run, error = _load_viewable_audit_run(audit_id)
    if error:
        return error
    if not run:
        return {"error": "Audit not found"}
    for probe in run.probes:
        if probe.probe_id == probe_id:
            data = probe.model_dump()
            data["usage_rollups"] = [
                r.model_dump() for r in probe.effective_usage_rollups()
            ]
            data["input_tokens"] = sum(
                r.input_tokens for r in probe.effective_usage_rollups()
            )
            data["output_tokens"] = sum(
                r.output_tokens for r in probe.effective_usage_rollups()
            )
            # Also load persisted trace if available
            trace = load_probe_trace(probe.execution_id)
            if trace:
                data["trace"] = trace
            return data
    return {"error": "Probe not found"}
