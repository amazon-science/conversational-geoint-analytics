"""Persistence for audit runs, findings, and raw traces (R3)."""

from __future__ import annotations

import json
from pathlib import Path

from packages.tests.eval.harness.auditor.models import (
    AuditRun,
    ProbeRecord,
    is_target_finding,
    normalize_finding_subject,
)


def _audit_dir() -> Path:
    """Root dir for audit persistence."""
    d = Path.home() / ".fangorn-eval" / "audits"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _trace_dir() -> Path:
    d = _audit_dir() / "traces"
    d.mkdir(parents=True, exist_ok=True)
    return d


def save_audit_run(run: AuditRun) -> Path:
    """Persist a complete audit run."""
    fname = f"{run.timestamp}_{run.audit_id}.json"
    path = _audit_dir() / fname
    path.write_text(json.dumps(run.model_dump(), indent=2, default=str))
    _update_index(run, fname)
    return path


def save_probe_trace(probe: ProbeRecord) -> Path:
    """Persist raw events for a probe (R3 — independently re-inspectable)."""
    path = _trace_dir() / f"{probe.execution_id}.json"
    path.write_text(
        json.dumps(
            {
                "probe_id": probe.probe_id,
                "execution_id": probe.execution_id,
                "seed_id": probe.seed_id,
                "replay_of_probe_id": probe.replay_of_probe_id,
                "query": probe.query,
                "raw_events": probe.raw_events,
                "otel_spans": probe.otel_spans,
                "tool_calls": probe.tool_calls,
                "answer": probe.answer,
                "tags": probe.tags,
                "input_tokens": probe.input_tokens,
                "output_tokens": probe.output_tokens,
                "usage_rollups": [
                    r.model_dump() for r in probe.effective_usage_rollups()
                ],
                "timestamp": probe.timestamp,
            },
            indent=2,
            default=str,
        )
    )
    return path


def load_audit_run(audit_id: str) -> AuditRun | None:
    """Load an audit run by ID."""
    for f in _audit_dir().glob("*.json"):
        if f.name == "index.json":
            continue
        if audit_id in f.stem:
            return AuditRun.model_validate_json(f.read_text())
    return None


def list_audit_runs() -> list[dict]:
    """List all audit runs (from index)."""
    idx = _audit_dir() / "index.json"
    if idx.exists():
        return json.loads(idx.read_text())
    return []


def load_probe_trace(execution_id: str) -> dict | None:
    """Load persisted raw trace for a probe."""
    path = _trace_dir() / f"{execution_id}.json"
    if path.exists():
        return json.loads(path.read_text())
    return None


def _session_dir() -> Path:
    d = _audit_dir() / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    return d


def save_session(audit_id: str, snapshot_data: dict) -> Path:
    """Persist an auditor agent session snapshot for later resume."""
    path = _session_dir() / f"{audit_id}.json"
    path.write_text(json.dumps(snapshot_data, indent=2, default=str))
    return path


def load_session(audit_id: str) -> dict | None:
    """Load a persisted auditor session snapshot."""
    path = _session_dir() / f"{audit_id}.json"
    if path.exists():
        return json.loads(path.read_text())
    return None


def _update_index(run: AuditRun, filename: str) -> None:
    idx_path = _audit_dir() / "index.json"
    entries = json.loads(idx_path.read_text()) if idx_path.exists() else []
    subject_counts = _finding_subject_counts(run)
    target_confirmed = sum(
        1
        for finding in run.findings
        if finding.verdict == "CONFIRMED" and is_target_finding(finding)
    )
    non_target = len(run.findings) - subject_counts["target"]
    entries.append({
        "audit_id": run.audit_id,
        "timestamp": run.timestamp,
        "audit_mode": run.audit_mode,
        "seed_id": run.seed_id,
        "seed_name": run.seed.name if run.seed else "",
        "lenses": run.lenses,
        "findings_count": target_confirmed,
        "findings_total": len(run.findings),
        "target_confirmed_count": target_confirmed,
        "non_target_findings_count": non_target,
        "finding_subject_counts": subject_counts,
        "critic_verdict": run.critic_verdict.verdict if run.critic_verdict else None,
        "reaudit_of": run.reaudit_of,
        "reaudit_verdict": (
            run.reaudit_comparison.verdict if run.reaudit_comparison else None
        ),
        "input_tokens": run.total_input_tokens,
        "output_tokens": run.total_output_tokens,
        "usage_rollups": [r.model_dump() for r in run.effective_usage_rollups()],
        "filename": filename,
    })
    idx_path.write_text(json.dumps(entries, indent=2))


def _finding_subject_counts(run: AuditRun) -> dict[str, int]:
    counts = {"target": 0, "harness": 0, "seed": 0, "environment": 0}
    for finding in run.findings:
        subject = normalize_finding_subject(finding.subject)
        counts[subject] = counts.get(subject, 0) + 1
    return counts
