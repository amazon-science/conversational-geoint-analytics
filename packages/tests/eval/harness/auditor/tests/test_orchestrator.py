"""Tests for auditor orchestration entry points."""

from pathlib import Path

from packages.tests.eval.harness.auditor.models import (
    AuditConfig,
    FindingClaim,
    ProbeRecord,
    SeedDefinition,
)
from packages.tests.eval.harness.auditor.orchestrator import run_audit, run_seed_audit


def _disable_mlflow(monkeypatch) -> None:
    class FakeMLflowLogger:
        def log_audit(self, _run):
            return ""

    monkeypatch.setattr(
        "packages.tests.eval.harness.mlflow_logger.EvalMLflowLogger",
        FakeMLflowLogger,
    )


def _finding(
    finding_id: str,
    *,
    lens: str = "",
    seed_id: str = "",
    subject: str = "target",
    focus_area: str = "target area",
) -> FindingClaim:
    return FindingClaim(
        finding_id=finding_id,
        lens=lens,
        seed_id=seed_id,
        subject=subject,
        verdict="CONFIRMED",
        claim=f"claim {finding_id}",
        focus_area=focus_area,
    )


def _probe(probe_id: str, *, seed_id: str = "") -> ProbeRecord:
    return ProbeRecord(
        probe_id=probe_id,
        query="probe query",
        mode="chat",
        execution_id=f"exec-{probe_id}",
        seed_id=seed_id,
    )


def test_run_audit_accumulates_lens_budgets_and_discovers_target_findings(
    monkeypatch,
):
    _disable_mlflow(monkeypatch)
    saved_runs = []
    discovered_calls = []

    def fake_run_lens(
        lens,
        config,
        interactive,
        audit_id,
        include_discovered,
    ):
        assert config.budget.max_probes == 3
        assert interactive is True
        assert include_discovered is True
        config.budget.probes_used = 1 if lens == "tool-selection" else 2
        return (
            [
                _finding(
                    f"{lens}-target",
                    lens=lens,
                    subject="target",
                    focus_area=f"{lens} target",
                ),
                _finding(
                    f"{lens}-harness",
                    lens=lens,
                    subject="harness",
                    focus_area=f"{lens} harness",
                ),
            ],
            [_probe(f"probe-{lens}")],
            [],
        )

    def fake_append_discovered(lens, areas):
        discovered_calls.append((lens, list(areas)))

    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.orchestrator.run_lens",
        fake_run_lens,
    )
    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.orchestrator.save_audit_run",
        lambda run: saved_runs.append(run) or Path("/tmp/audit.json"),
    )
    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.publish.get_git_sha",
        lambda: "sha",
    )
    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.publish.get_git_branch",
        lambda: "branch",
    )
    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.lenses_loader.append_discovered",
        fake_append_discovered,
    )

    run = run_audit(
        lenses=["tool-selection", "synthesis-quality"],
        config=AuditConfig(),
        interactive=True,
        include_discovered=True,
        budget_per_lens=3,
    )

    assert saved_runs == [run]
    assert run.audit_mode == "lens"
    assert run.lenses == ["tool-selection", "synthesis-quality"]
    assert run.budget_consumed.max_probes == 6
    assert run.budget_consumed.probes_used == 3
    assert len(run.findings) == 4
    assert len(run.probes) == 2
    assert [call[0] for call in discovered_calls] == [
        "tool-selection",
        "synthesis-quality",
    ]
    assert [[area.area for area in call[1]] for call in discovered_calls] == [
        ["tool-selection target"],
        ["synthesis-quality target"],
    ]
    assert all(
        area.audit == run.audit_id for _, areas in discovered_calls for area in areas
    )


def test_run_seed_audit_persists_seed_snapshot_and_budget(monkeypatch):
    _disable_mlflow(monkeypatch)
    saved_runs = []
    captured = {}
    seed = SeedDefinition(
        id="seed-a",
        name="Seed A",
        description="Scenario.",
        auditor_goal="Investigate.",
        dimensions=["tool-selection"],
    )

    def fake_run_seed(seed_id, config, interactive, audit_id):
        captured.update({
            "seed_id": seed_id,
            "budget": config.budget.max_probes,
            "interactive": interactive,
            "audit_id": audit_id,
        })
        config.budget.probes_used = 2
        return (
            [
                _finding(
                    "seed-target",
                    seed_id="seed-a",
                    subject="target",
                    focus_area="seed target",
                )
            ],
            [_probe("seed-probe", seed_id="seed-a")],
            [],
        )

    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.seeds_loader.load_seed",
        lambda _seed_id: seed,
    )
    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.orchestrator.run_seed",
        fake_run_seed,
    )
    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.orchestrator.save_audit_run",
        lambda run: saved_runs.append(run) or Path("/tmp/audit.json"),
    )
    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.publish.get_git_sha",
        lambda: "sha",
    )
    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.publish.get_git_branch",
        lambda: "branch",
    )

    run = run_seed_audit(
        "seed-a",
        config=AuditConfig(),
        interactive=True,
        budget_per_seed=5,
    )

    assert saved_runs == [run]
    assert captured == {
        "seed_id": "seed-a",
        "budget": 5,
        "interactive": True,
        "audit_id": run.audit_id,
    }
    assert run.audit_mode == "seed"
    assert run.seed_id == "seed-a"
    assert run.seed is seed
    assert run.budget_consumed.max_probes == 5
    assert run.budget_consumed.probes_used == 2
    assert run.findings[0].seed_id == "seed-a"
    assert run.probes[0].seed_id == "seed-a"
