"""Tests for audit publish formatting."""

from packages.tests.eval.harness.auditor.models import (
    AuditBudget,
    AuditConfig,
    AuditRun,
    FindingClaim,
    ReauditComparison,
)
from packages.tests.eval.harness.auditor.publish import _format_body, _format_title


def _run(*, audit_id="audit123", reaudit_of="", comparison=None) -> AuditRun:
    return AuditRun(
        audit_id=audit_id,
        timestamp="2026-07-06_00-00-00",
        git_sha="current-sha",
        git_branch="branch-current",
        reaudit_of=reaudit_of,
        config=AuditConfig(),
        lenses=["tool-selection"],
        findings=[
            FindingClaim(
                finding_id="f1",
                lens="tool-selection",
                verdict="CONFIRMED",
                claim="confirmed claim",
                focus_area="confirmed area",
            ),
            FindingClaim(
                finding_id="f2",
                lens="tool-selection",
                verdict="REFUTED",
                claim="refuted claim",
                focus_area="refuted area",
            ),
        ],
        budget_consumed=AuditBudget(max_probes=6, probes_used=2),
        reaudit_comparison=comparison,
    )


def test_format_title_prefixes_normal_and_reaudit():
    assert _format_title(_run()).startswith("[audit]")
    assert _format_title(_run(reaudit_of="base123")).startswith("[reaudit]")


def test_format_body_normal_audit_does_not_include_reaudit_lineage():
    body = _format_body(_run())

    assert "commit: current-sha (branch-current)" in body
    assert "baseline:" not in body
    assert "current:" not in body
    assert "reaudit_verdict:" not in body
    assert "target_confirmed: 1" in body
    assert "uv run python -m packages.tests.eval.harness reaudit audit123" in body


def test_format_body_separates_non_target_findings():
    run = _run()
    run.findings.append(
        FindingClaim(
            finding_id="f3",
            lens="tool-selection",
            subject="harness",
            verdict="CONFIRMED",
            claim="probe runner starts new sessions",
            focus_area="probe sessions",
        )
    )

    body = _format_body(run)

    assert "target_confirmed: 1" in body
    assert "non_target: 1" in body
    assert "## non-target findings" in body
    assert "harness: probe sessions" in body


def test_format_body_reaudit_includes_branch_lineage_and_baseline_command():
    comparison = ReauditComparison(
        baseline_audit_id="base123",
        current_audit_id="current456",
        baseline_git_sha="abc-sha",
        baseline_git_branch="branch-abc",
        current_git_sha="bcd-sha",
        current_git_branch="branch-bcd",
        verdict="MIXED",
        fixed_count=1,
        still_broken_count=2,
        regressed_count=3,
        new_issue_count=4,
        not_retested_count=5,
    )
    body = _format_body(
        _run(audit_id="current456", reaudit_of="base123", comparison=comparison)
    )

    assert "baseline: base123 @ abc-sha (branch-abc)" in body
    assert "current: current456 @ bcd-sha (branch-bcd)" in body
    assert "reaudit_verdict: MIXED" in body
    assert (
        "reaudit_delta: fixed=1 still_broken=2 regressed=3 new_issues=4 not_retested=5"
    ) in body
    assert "uv run python -m packages.tests.eval.harness audit current456" in body
    assert "uv run python -m packages.tests.eval.harness reaudit base123" in body
    assert "uv run python -m packages.tests.eval.harness reaudit current456" not in body


def test_format_body_reaudit_lineage_falls_back_when_comparison_missing():
    body = _format_body(_run(audit_id="current456", reaudit_of="base123"))

    assert "baseline: base123 @ unknown (unknown)" in body
    assert "current: current456 @ current-sha (branch-current)" in body
    assert "uv run python -m packages.tests.eval.harness reaudit base123" in body
