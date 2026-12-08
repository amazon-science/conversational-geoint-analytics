"""Publish audit results — write the audit JSON into the repo."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from packages.tests.eval.harness.auditor.models import (
    AuditRun,
    is_target_finding,
    normalize_finding_subject,
)
from packages.tests.eval.harness.token_usage import format_usage_rollups


def get_git_sha() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except Exception:
        return "unknown"


def get_git_branch() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except Exception:
        return "unknown"


def _get_repo_root() -> Path | None:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            return Path(result.stdout.strip())
    except Exception:
        pass
    return None


def preview_publish(run: AuditRun) -> None:
    """Show what would be published without doing it."""
    rel_path = f"packages/tests/eval/audits/{run.timestamp}_{run.audit_id}.json"
    title = _format_title(run)
    body = _format_body(run, rel_path)

    print(f"\n{'─' * 60}")
    print("PUBLISH PREVIEW")
    print(f"{'─' * 60}")
    print(f"\n[file] Would write: {rel_path}")
    print(f"\n[report] Title:\n  {title}")
    print(f"\n[report] Body:\n{body}")
    print(f"\n{'─' * 60}\n")


def publish_audit(run: AuditRun) -> None:
    """Write audit JSON to the repo.

    Call this explicitly after reviewing results — not automatic.
    Does NOT commit or push. You decide when to do that.
    """
    print(f"\nPublishing audit {run.audit_id}...")

    # Write JSON to repo
    json_path = _write_to_repo(run)
    rel_path = ""
    if json_path:
        repo_root = _get_repo_root()
        rel_path = (
            str(json_path.relative_to(repo_root)) if repo_root else str(json_path)
        )
        print(f"  [file] Written: {rel_path}")

    print()


def _write_to_repo(run: AuditRun) -> Path | None:
    """Write slim audit JSON to in-repo directory."""
    repo_root = _get_repo_root()
    if not repo_root:
        print("  [file] Not in a git repo — skipping", file=sys.stderr)
        return None

    audit_dir = repo_root / "packages" / "tests" / "eval" / "audits"
    audit_dir.mkdir(parents=True, exist_ok=True)

    fname = f"{run.timestamp}_{run.audit_id}.json"
    json_path = audit_dir / fname

    data = run.model_dump()
    for probe in data.get("probes", []):
        probe.pop("raw_events", None)
        probe.pop("otel_spans", None)
    json_path.write_text(json.dumps(data, indent=2, default=str))
    return json_path


def _format_title(run: AuditRun) -> str:
    label = _audit_label(run)
    confirmed = sum(
        1
        for finding in run.findings
        if finding.verdict == "CONFIRMED" and is_target_finding(finding)
    )
    sha_short = run.git_sha[:8] if run.git_sha else "unknown"
    prefix = "reaudit" if run.reaudit_of else "audit"
    return f"[{prefix}] {label} — {confirmed} target confirmed | {sha_short}"


def _audit_label(run: AuditRun) -> str:
    if run.audit_mode == "seed" and run.seed_id:
        return run.seed_id
    return ", ".join(run.lenses)


def _finding_summary_line(
    run: AuditRun,
    confirmed: list,
    refuted: list,
    non_target: list,
) -> str:
    parts = [
        f"probes: {run.budget_consumed.probes_used}",
        f"target_confirmed: {len(confirmed)}",
        f"target_refuted: {len(refuted)}",
    ]
    if non_target:
        parts.append(f"non_target: {len(non_target)}")
    return " | ".join(parts)


def _format_body(run: AuditRun, json_rel_path: str = "") -> str:
    label = _audit_label(run)
    confirmed = [
        f for f in run.findings if f.verdict == "CONFIRMED" and is_target_finding(f)
    ]
    refuted = [
        f for f in run.findings if f.verdict == "REFUTED" and is_target_finding(f)
    ]
    non_target = [f for f in run.findings if not is_target_finding(f)]

    comparison = run.reaudit_comparison
    if run.reaudit_of:
        baseline_id = comparison.baseline_audit_id if comparison else run.reaudit_of
        baseline_sha = comparison.baseline_git_sha if comparison else "unknown"
        baseline_branch = comparison.baseline_git_branch if comparison else "unknown"
        current_id = comparison.current_audit_id if comparison else run.audit_id
        current_sha = comparison.current_git_sha if comparison else run.git_sha
        current_branch = comparison.current_git_branch if comparison else run.git_branch
        lines = [
            f"baseline: {baseline_id} @ {baseline_sha or 'unknown'} ({baseline_branch or 'unknown'})",
            f"current: {current_id or run.audit_id} @ {current_sha or 'unknown'} ({current_branch or 'unknown'})",
            f"mode: {run.audit_mode}",
            f"audit_target: {label}",
            _finding_summary_line(run, confirmed, refuted, non_target),
        ]
    else:
        lines = [
            f"commit: {run.git_sha} ({run.git_branch})",
            f"mode: {run.audit_mode}",
            f"audit_target: {label}",
            _finding_summary_line(run, confirmed, refuted, non_target),
        ]

    usage_lines = format_usage_rollups(run.effective_usage_rollups()).splitlines()
    if run.effective_usage_rollups():
        lines.append(usage_lines[0])
        if len(usage_lines) > 1:
            lines.append("token_breakdown:")
            lines.extend(f"- {line.strip()}" for line in usage_lines[1:])

    if comparison:
        lines.extend([
            f"reaudit_verdict: {comparison.verdict}",
            f"reaudit_delta: fixed={comparison.fixed_count} still_broken={comparison.still_broken_count} regressed={comparison.regressed_count} new_issues={comparison.new_issue_count} not_retested={comparison.not_retested_count}",
        ])
    lines.extend([
        "",
        "## confirmed",
        "",
    ])
    for f in confirmed:
        heading = f.focus_area or f.claim[:60]
        lines.append(f"- [ ] **{heading}**")
        if f.claim and f.claim != heading:
            lines.append(f"  {f.claim[:150]}")
        lines.append("")

    if refuted:
        lines.append("## refuted")
        lines.append("")
        for f in refuted:
            heading = f.focus_area or f.claim[:60]
            lines.append(f"- [x] **{heading}**")
            if f.claim and f.claim != heading:
                lines.append(f"  {f.claim[:150]}")
            lines.append("")

    if non_target:
        lines.append("## non-target findings")
        lines.append("")
        for f in non_target:
            subject = normalize_finding_subject(f.subject)
            heading = f.focus_area or f.claim[:60]
            lines.append(f"- [ ] **{subject}: {heading}** [{f.verdict}]")
            if f.claim and f.claim != heading:
                lines.append(f"  {f.claim[:150]}")
            lines.append("")

    resume_lines = [
        "---",
        "resume:",
        "```",
        f"git checkout {run.git_branch}",
        f"uv run python -m packages.tests.eval.harness audit {run.audit_id}",
    ]
    if run.audit_mode != "seed":
        resume_lines.append(
            f"uv run python -m packages.tests.eval.harness reaudit {run.reaudit_of or run.audit_id}"
        )
    resume_lines.append("```")
    lines.extend(resume_lines)
    if json_rel_path:
        lines.append(f"source: `{json_rel_path}`")

    return "\n".join(lines)
