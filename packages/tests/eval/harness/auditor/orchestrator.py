"""Orchestrator — runs auditor lenses and persists results.

Phase 1: sequential single-lens.
Phase 3: parallel fan-out with throttling.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from packages.tests.eval.harness.auditor.config import load_audit_config
from packages.tests.eval.harness.auditor.loop import run_lens, run_seed
from packages.tests.eval.harness.auditor.models import (
    AuditBudget,
    AuditConfig,
    AuditRun,
    is_target_finding,
)
from packages.tests.eval.harness.auditor.store import load_audit_run, save_audit_run
from packages.tests.eval.harness.token_usage import format_usage_rollups, merge_rollups


def run_audit(
    lenses: list[str] | None = None,
    config: AuditConfig | None = None,
    interactive: bool = False,
    include_discovered: bool = False,
    budget_per_lens: int | None = None,
    **config_overrides,
) -> AuditRun:
    """Run an open-ended audit — the top-level entry point.

    Args:
        lenses: Which lenses to run (defaults to config.lenses).
        config: Full config (if None, built from env + overrides).
        interactive: Drop into human-in-the-loop session after each lens.
        include_discovered: Include previously-discovered areas in the auditor prompt.
        budget_per_lens: Max probes per lens. Overrides config if provided.
        **config_overrides: Passed to load_audit_config.
    """
    if config is None:
        config = load_audit_config(**config_overrides)

    probes_per_lens = budget_per_lens or config.budget.max_probes
    effective_lenses = lenses or config.lenses
    audit_id = uuid.uuid4().hex[:12]
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H-%M-%S")
    _prepare_eval_agent_cleanup(config, audit_id)

    from packages.tests.eval.harness.auditor.publish import get_git_branch, get_git_sha

    run = AuditRun(
        audit_id=audit_id,
        timestamp=timestamp,
        git_sha=get_git_sha(),
        git_branch=get_git_branch(),
        audit_mode="lens",
        config=config,
        lenses=list(effective_lenses),
    )

    total_probes_used = 0
    usage_rollups = []
    for lens in effective_lenses:
        config.budget = AuditBudget(max_probes=probes_per_lens)

        findings, probes, auditor_usage = run_lens(
            lens,
            config,
            interactive=interactive,
            audit_id=audit_id,
            include_discovered=include_discovered,
        )
        run.findings.extend(findings)
        run.probes.extend(probes)
        usage_rollups = merge_rollups(
            usage_rollups, auditor_usage, *(p.usage_rollups for p in probes)
        )
        total_probes_used += config.budget.probes_used

    config.budget = AuditBudget(
        max_probes=probes_per_lens * len(effective_lenses),
        probes_used=total_probes_used,
    )
    run.budget_consumed = config.budget
    run.usage_rollups = usage_rollups
    path = save_audit_run(run)

    # Append discovered focus areas from confirmed findings
    try:
        from packages.tests.eval.harness.auditor.lenses_loader import append_discovered
        from packages.tests.eval.harness.auditor.models import DiscoveredArea

        for lens in effective_lenses:
            confirmed = [
                f
                for f in run.findings
                if f.lens == lens
                and f.verdict == "CONFIRMED"
                and is_target_finding(f)
                and f.focus_area
            ]
            if confirmed:
                areas = [
                    DiscoveredArea(area=f.focus_area, audit=audit_id) for f in confirmed
                ]
                append_discovered(lens, areas)
    except Exception:
        pass

    # Log to MLflow (best-effort)
    try:
        from packages.tests.eval.harness.mlflow_logger import EvalMLflowLogger

        logger = EvalMLflowLogger()
        mlflow_id = logger.log_audit(run)
        if mlflow_id:
            print(f"  [mlflow] Logged audit to MLflow: run_id={mlflow_id}")
    except Exception as e:
        print(f"  [mlflow] Warning: {e}")

    print(f"\n{'=' * 60}")
    print(f"Audit complete: {audit_id}")
    print(f"  Lenses: {run.lenses}")
    print(f"  Findings: {len(run.findings)} ({_finding_count_summary(run)})")
    print(f"  Probes used: {config.budget.probes_used}/{config.budget.max_probes}")
    _print_token_summary(run)
    print(f"  Saved to: {path}")
    print(f"{'=' * 60}")

    _cleanup_run_agents(config)
    return run


def run_seed_audit(
    seed_id: str,
    config: AuditConfig | None = None,
    interactive: bool = False,
    budget_per_seed: int | None = None,
    **config_overrides,
) -> AuditRun:
    """Run an open-ended audit from one realistic seed scenario."""
    from packages.tests.eval.harness.auditor.publish import get_git_branch, get_git_sha
    from packages.tests.eval.harness.auditor.seeds_loader import load_seed

    if config is None:
        config = load_audit_config(**config_overrides)

    seed = load_seed(seed_id)
    probes_for_seed = budget_per_seed or config.budget.max_probes
    audit_id = uuid.uuid4().hex[:12]
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H-%M-%S")
    _prepare_eval_agent_cleanup(config, audit_id)

    run = AuditRun(
        audit_id=audit_id,
        timestamp=timestamp,
        git_sha=get_git_sha(),
        git_branch=get_git_branch(),
        audit_mode="seed",
        seed_id=seed.id,
        seed=seed,
        config=config,
    )

    config.budget = AuditBudget(max_probes=probes_for_seed)
    findings, probes, auditor_usage = run_seed(
        seed.id,
        config,
        interactive=interactive,
        audit_id=audit_id,
    )
    run.findings.extend(findings)
    run.probes.extend(probes)
    run.usage_rollups = merge_rollups(auditor_usage, *(p.usage_rollups for p in probes))
    run.budget_consumed = config.budget
    path = save_audit_run(run)

    try:
        from packages.tests.eval.harness.mlflow_logger import EvalMLflowLogger

        logger = EvalMLflowLogger()
        mlflow_id = logger.log_audit(run)
        if mlflow_id:
            print(f"  [mlflow] Logged seed audit to MLflow: run_id={mlflow_id}")
    except Exception as e:
        print(f"  [mlflow] Warning: {e}")

    print(f"\n{'=' * 60}")
    print(f"Seed audit complete: {audit_id}")
    print(f"  Seed: {seed.id} ({seed.name})")
    print(f"  Findings: {len(run.findings)} ({_finding_count_summary(run)})")
    print(f"  Probes used: {config.budget.probes_used}/{config.budget.max_probes}")
    _print_token_summary(run)
    print(f"  Saved to: {path}")
    print(f"{'=' * 60}")

    _cleanup_run_agents(config)
    return run


def run_reaudit(
    baseline_audit_id: str,
    config: AuditConfig | None = None,
    interactive: bool = False,
    budget: int | None = None,
    **config_overrides,
) -> AuditRun:
    """Run a seed re-audit against a previous seed audit."""
    baseline = load_audit_run(baseline_audit_id)
    if baseline is None:
        raise ValueError(f"Audit '{baseline_audit_id}' not found")
    if baseline.audit_mode != "seed":
        raise ValueError(
            "Re-audit is only supported for seed audit baselines. "
            "Lens re-audit has been removed; run a seed audit instead."
        )

    if config is None:
        config = load_audit_config(**config_overrides)

    from packages.tests.eval.harness.auditor.publish import get_git_branch, get_git_sha
    from packages.tests.eval.harness.auditor.reauditor import compare_audits
    from packages.tests.eval.harness.auditor.seeds_loader import load_seed

    if baseline.seed is not None:
        seed = baseline.seed
    elif baseline.seed_id:
        seed = load_seed(baseline.seed_id)
    else:
        raise ValueError("Seed re-audit requires a baseline seed_id or seed snapshot")

    probes_for_seed = (
        budget
        or baseline.budget_consumed.max_probes
        or baseline.config.budget.max_probes
        or config.budget.max_probes
    )
    audit_id = uuid.uuid4().hex[:12]
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H-%M-%S")
    _prepare_eval_agent_cleanup(config, audit_id)

    run = AuditRun(
        audit_id=audit_id,
        timestamp=timestamp,
        git_sha=get_git_sha(),
        git_branch=get_git_branch(),
        reaudit_of=baseline.audit_id,
        audit_mode="seed",
        seed_id=seed.id,
        seed=seed,
        config=config,
    )

    config.budget = AuditBudget(max_probes=probes_for_seed)
    findings, probes, auditor_usage = run_seed(
        seed.id,
        config,
        interactive=interactive,
        audit_id=audit_id,
        seed=seed,
        baseline_run=baseline,
    )
    run.findings.extend(findings)
    run.probes.extend(probes)
    run.usage_rollups = merge_rollups(auditor_usage, *(p.usage_rollups for p in probes))
    run.budget_consumed = config.budget
    run.reaudit_comparison = compare_audits(baseline, run, model_id=config.judge_model)
    if run.reaudit_comparison:
        run.usage_rollups = merge_rollups(
            run.usage_rollups,
            run.reaudit_comparison.usage_rollups,
        )
    path = save_audit_run(run)

    try:
        from packages.tests.eval.harness.mlflow_logger import EvalMLflowLogger

        logger = EvalMLflowLogger()
        mlflow_id = logger.log_audit(run)
        if mlflow_id:
            print(f"  [mlflow] Logged seed re-audit to MLflow: run_id={mlflow_id}")
    except Exception as e:
        print(f"  [mlflow] Warning: {e}")

    comparison = run.reaudit_comparison
    print(f"\n{'=' * 60}")
    print(f"Seed re-audit complete: {audit_id}")
    print(f"  Baseline: {baseline.audit_id}")
    print(f"  Seed: {seed.id} ({seed.name})")
    print(f"  Probes used: {config.budget.probes_used}/{config.budget.max_probes}")
    if comparison:
        print(f"  Verdict: {comparison.verdict}")
        print(
            "  Deltas: "
            f"fixed={comparison.fixed_count}, "
            f"still_broken={comparison.still_broken_count}, "
            f"regressed={comparison.regressed_count}, "
            f"new_issues={comparison.new_issue_count}, "
            f"not_retested={comparison.not_retested_count}"
        )
    _print_token_summary(run)
    print(f"  Saved to: {path}")
    print(f"{'=' * 60}")

    _cleanup_run_agents(config)
    return run


def _prepare_eval_agent_cleanup(config: AuditConfig, audit_id: str) -> None:
    if not config.cleanup_agents_on_completion:
        return
    config.eval_agent_run_id = audit_id
    config.eval_agent_ids_for_cleanup = []


def _cleanup_run_agents(config: AuditConfig) -> None:
    if not config.cleanup_agents_on_completion or not config.eval_agent_ids_for_cleanup:
        return
    agent_ids = set(config.eval_agent_ids_for_cleanup)
    try:
        from packages.tests.eval.harness.live_agents import cleanup_eval_agents_sync

        cleanup_eval_agents_sync(config, agent_ids)
        config.eval_agent_ids_for_cleanup = []
    except Exception as e:
        print(f"  [agents] Warning: cleanup failed: {e}")


def _finding_count_summary(run: AuditRun) -> str:
    target_confirmed = sum(
        1
        for finding in run.findings
        if finding.verdict == "CONFIRMED" and is_target_finding(finding)
    )
    non_target = sum(1 for finding in run.findings if not is_target_finding(finding))
    if non_target:
        return f"{target_confirmed} target confirmed, {non_target} non-target"
    return f"{target_confirmed} target confirmed"


def _print_token_summary(run: AuditRun) -> None:
    if not run.effective_usage_rollups():
        return
    for line in format_usage_rollups(run.effective_usage_rollups()).splitlines():
        print(f"  {line}")


def _lenses_from_audit(run: AuditRun) -> list[str]:
    """Return lenses present in an audit while preserving order."""
    lenses: list[str] = []
    for lens in run.lenses:
        if lens and lens not in lenses:
            lenses.append(lens)
    if lenses:
        return lenses
    for finding in run.findings:
        if finding.lens and finding.lens not in lenses:
            lenses.append(finding.lens)
    return lenses
