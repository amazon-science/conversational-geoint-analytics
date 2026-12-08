"""CLI for the Fangorn evaluation harness.

Usage:
    uv run python -m packages.tests.eval.harness run --dataset geospatial_basic --model sonnet-5.5
    uv run python -m packages.tests.eval.harness run --all --model sonnet-5.5 opus-4.6 --runs 5 --judge llm
    uv run python -m packages.tests.eval.harness compare v1 v2
    uv run python -m packages.tests.eval.harness trend-check --s3 s3://bucket --dataset golden
    uv run python -m packages.tests.eval.harness history --model sonnet-5.5
    uv run python -m packages.tests.eval.harness datasets list
    uv run python -m packages.tests.eval.harness serve --port 8888
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from dotenv import dotenv_values


def _load_env(aws_profile: str | None = None) -> None:
    """Load .env file from workspace root."""
    env_path = Path(__file__).parents[4] / ".env"
    if not env_path.exists():
        return

    values = dotenv_values(env_path)
    for key, value in values.items():
        if value is None:
            continue
        if aws_profile and key.startswith("AWS_"):
            continue
        os.environ.setdefault(key, value)

    if aws_profile:
        os.environ["AWS_PROFILE"] = aws_profile


def _filter_by_tags(scenarios: list, tags: list[str]) -> list:
    """Return scenarios carrying at least one of ``tags`` (empty tags → all)."""
    if not tags:
        return scenarios
    wanted = set(tags)
    return [s for s in scenarios if wanted & set(s.tags)]


def _attempt_failures(
    runs: list, requires_tools: dict[str, bool]
) -> list[tuple[str, str, list[str]]]:
    """Scenario runs that were not genuinely attempted, judge-free.

    A run is "attempted" when the execution completed without error, returned a
    non-empty answer, and — when the scenario's ground_truth marks
    requires_tools — called at least one tool. Returns (model, scenario_id,
    reasons) for every run that fails that bar. This is the eval-smoke gate: it
    detects catastrophic breakage (agent errors, empty output, tool_count=0)
    without depending on a noisy single-run LLM-judge verdict.
    """
    failures: list[tuple[str, str, list[str]]] = []
    for run in runs:
        for r in run.results:
            reasons: list[str] = []
            if r.errors:
                reasons.append(f"errored: {r.errors[0][:160]}")
            if not r.answer.strip():
                reasons.append("produced no answer")
            if requires_tools.get(r.scenario_id) and not r.tool_calls:
                reasons.append("requires_tools but called no tool")
            if reasons:
                failures.append((
                    run.model_name or run.model_id,
                    r.scenario_id,
                    reasons,
                ))
    return failures


def _export_run(eval_run, uri: str, *, s3_client=None) -> str | None:
    """Export one run to S3, reporting rather than raising on failure.

    A failed export must not abort the remaining runs of a sweep, but it must
    not pass silently either: the caller collects the returned error and exits
    non-zero once every run has finished.

    Returns:
        None on success, else a one-line error description.
    """
    from packages.tests.eval.harness.results.export import export_run_to_s3

    try:
        written = export_run_to_s3(eval_run, uri, s3_client=s3_client)
    except Exception as e:  # noqa: BLE001 - any failure is reported, not fatal
        error = f"[{eval_run.model_name}] {eval_run.dataset}: {type(e).__name__}: {e}"
        print(f"  S3 export FAILED: {error}")
        return error
    for target in written:
        print(f"  Exported: {target}")
    return None


def _exit_on_export_failures(errors: list[str]) -> None:
    """Exit non-zero if any run failed to export."""
    if not errors:
        return
    print(f"\n{'=' * 60}")
    print(f"S3 EXPORT FAILED for {len(errors)} run(s):")
    for error in errors:
        print(f"  {error}")
    print("=" * 60)
    sys.exit(1)


def _resolve_concurrency(flag: int | None) -> int:
    """Scenario-run concurrency: the flag, else ``EvalConfig.eval_concurrency``.

    Raises:
        SystemExit: If the value is not an integer >= 1.
    """
    from pydantic import ValidationError

    from packages.tests.eval.harness.config import EvalConfig

    if flag is None:
        try:
            return EvalConfig().eval_concurrency
        except ValidationError as e:
            print(f"Error: invalid FANGORN_EVAL_CONCURRENCY: {e.errors()[0]['msg']}")
            sys.exit(2)
    if flag < 1:
        print(f"Error: concurrency must be an integer >= 1, got {flag!r}")
        sys.exit(2)
    return flag


def cmd_run(args: argparse.Namespace) -> None:
    """Execute eval scenarios."""
    from packages.tests.eval.harness.config import (
        MODEL_REGISTRY,
        EvalConfig,
        resolve_model_id,
    )
    from packages.tests.eval.harness.judges.llm_judge import LLMJudge
    from packages.tests.eval.harness.runner import run_eval
    from packages.tests.eval.harness.scenarios.loader import (
        get_all_scenarios,
        load_dataset,
    )
    from packages.tests.eval.harness.token_usage import format_usage_rollups

    # Load scenarios
    if args.dataset:
        dataset = load_dataset(args.dataset)
        scenarios = dataset.scenarios
        dataset_name = args.dataset
    elif args.all:
        scenarios = get_all_scenarios()
        dataset_name = "all"
    else:
        print("Error: specify --dataset NAME or --all")
        sys.exit(1)

    if getattr(args, "tag", None):
        scenarios = _filter_by_tags(scenarios, args.tag)
        dataset_name = f"{dataset_name}[{'+'.join(sorted(set(args.tag)))}]"

    if not scenarios:
        print("No scenarios found.")
        sys.exit(1)

    # Which scenarios must call a tool to count as "attempted" (for --require-attempt).
    requires_tools = {
        s.id: bool((s.ground_truth or {}).get("requires_tools")) for s in scenarios
    }
    completed_runs: list = []

    # Configure judges
    judges = []
    if args.judge:
        if "llm" in args.judge or "composite" in args.judge:
            judges.append(LLMJudge())

    # Enable MLflow logging if requested
    if getattr(args, "mlflow", False):
        os.environ.setdefault("FANGORN_EVAL_MLFLOW", "true")

    # Set workspace for live mode
    if getattr(args, "workspace", None):
        os.environ["FANGORN_WORKSPACE_ID"] = args.workspace

    # Override the live-mode agent if provided
    if getattr(args, "agent", None):
        os.environ["FANGORN_AGENT_ID"] = args.agent

    # Run for each model
    models = args.model if isinstance(args.model, list) else [args.model]

    modes = args.mode if isinstance(args.mode, list) else [args.mode]
    live = getattr(args, "live", False)
    cleanup_agents_on_completion = getattr(args, "cleanup_agents_on_completion", False)
    export_s3 = getattr(args, "export_s3", None) or EvalConfig().eval_export_s3
    export_errors: list[str] = []
    concurrency = _resolve_concurrency(getattr(args, "concurrency", None))

    # In live mode with no workspace supplied, resolve it from the token's
    # principal via Warden /authorize — the same way integration tests get
    # theirs — so a live run (e.g. the eval-smoke CI job) needs no explicit
    # FANGORN_WORKSPACE_ID.
    if live and not os.environ.get("FANGORN_WORKSPACE_ID"):
        from packages.tests.eval.harness.auth import (
            get_auth_token,
            resolve_workspace_id,
        )

        token = asyncio.run(get_auth_token())
        workspace = asyncio.run(resolve_workspace_id(token)) if token else None
        if workspace:
            os.environ["FANGORN_WORKSPACE_ID"] = workspace
            print(f"Resolved workspace from principal: {workspace}")
        else:
            print("WARNING: no FANGORN_WORKSPACE_ID and none resolvable from principal")

    for model_name in models:
        canonical, _ = resolve_model_id(model_name)
        for mode in modes:
            live_str = " [LIVE]" if live else " [DIRECT]"
            print(f"\n{'=' * 60}")
            print(
                f"Model: {canonical} ({MODEL_REGISTRY.get(canonical, {}).get('label', model_name)})"
            )
            print(f"Dataset: {dataset_name} ({len(scenarios)} scenarios)")
            print(f"Mode: {mode}{live_str}")
            if args.runs > 1:
                print(f"Runs per scenario: {args.runs}")
            if live:
                print(f"Concurrency: {concurrency}")
            elif concurrency > 1:
                print("Concurrency: 1 (direct mode always runs sequentially)")
            if judges:
                print(f"Judges: {', '.join(j.__class__.__name__ for j in judges)}")
            if cleanup_agents_on_completion:
                print("Cleanup eval agents: enabled")
            print("=" * 60)

            eval_run = asyncio.run(
                run_eval(
                    scenarios=scenarios,
                    model_name=model_name,
                    dataset_name=dataset_name,
                    mode=mode,
                    runs=args.runs,
                    live=live,
                    judges=judges,
                    otel_export=args.otel_export,
                    verbose=True,
                    cleanup_agents_on_completion=cleanup_agents_on_completion,
                    concurrency=concurrency,
                )
            )
            completed_runs.append(eval_run)
            if export_s3:
                error = _export_run(eval_run, export_s3)
                if error:
                    export_errors.append(error)

        # Print summary
        print(f"\n{'─' * 60}")
        print(f"Summary: {eval_run.model_name}")
        print(f"  Scenarios: {eval_run.total_scenarios}")
        print(f"  Pass rate: {eval_run.pass_rate:.0%}")
        print(f"  Mean score: {eval_run.mean_score:.2f}/5")
        print(f"  Total cost: ${eval_run.total_cost_usd:.4f}")
        for line in format_usage_rollups(
            eval_run.effective_usage_rollups()
        ).splitlines():
            print(f"  {line}")
        print(f"  Total time: {eval_run.total_duration_ms}ms")
        peak = eval_run.peak_input_tokens
        if peak:
            fits = "fits" if peak <= 200_000 else "EXCEEDS"
            print(f"  Peak single-turn input: {peak:,} tokens ({fits} 200K)")
        if eval_run.runs_with_tool_failures:
            by_tool = ", ".join(
                f"{tool}: {count}"
                for tool, count in eval_run.tool_failures_by_tool.items()
            )
            print(
                f"  Tool failures: {eval_run.runs_with_tool_failures} run(s) — {by_tool}"
            )
            print(
                f"    gating (INFRA/CODE/unrecovered): "
                f"{eval_run.gating_tool_failure_runs} run(s); "
                f"recovered TOOL: {eval_run.recovered_tool_failure_count}"
            )
            if eval_run.unknown_tool_names:
                print(
                    f"    unknown tools: {eval_run.unknown_tool_names} distinct "
                    "invented name(s), counted as <unknown tool>"
                )
        print(f"  Run ID: {eval_run.run_id}")

        # Pass-stability across repeated runs: distinguish a stable capability
        # from a lucky/unlucky draw. Only meaningful with --runs > 1.
        if args.runs > 1:
            flaky = eval_run.flaky_scenarios
            print(f"  Flaky scenarios (mixed pass/fail): {len(flaky)}")
            for sid, (passes, total) in sorted(
                eval_run.scenario_pass_stability().items()
            ):
                if passes != total:
                    print(f"    {sid}: {passes}/{total} passed")

        # Save baseline if requested
        if args.save_baseline:
            from packages.tests.eval.harness.results.store import save_baseline

            baseline_name = (
                f"{args.save_baseline}-{canonical}"
                if len(models) > 1
                else args.save_baseline
            )
            filepath = save_baseline(baseline_name, eval_run)
            print(f"  Baseline saved: {filepath}")

    # eval-smoke liveness gate: fail the pipeline if any scenario was not
    # genuinely attempted. Judge-free by design (see _attempt_failures), so it
    # never flakes on LLM-judge noise the way a score threshold would.
    if getattr(args, "require_attempt", False):
        failures = _attempt_failures(completed_runs, requires_tools)
        if failures:
            print(f"\n{'=' * 60}")
            print(
                f"EVAL-SMOKE ATTEMPT GATE FAILED — {len(failures)} run(s) were "
                "not genuinely attempted:"
            )
            for model, scenario_id, reasons in failures:
                print(f"  [{model}] {scenario_id}: {'; '.join(reasons)}")
            print("=" * 60)
            sys.exit(1)
        print("\nEVAL-SMOKE ATTEMPT GATE PASSED — every scenario was attempted.")

    _exit_on_export_failures(export_errors)


def cmd_compare(args: argparse.Namespace) -> None:
    """Compare two baselines."""
    from packages.tests.eval.harness.results.comparison import (
        compare_baselines,
        format_comparison,
    )
    from packages.tests.eval.harness.results.store import load_baseline

    baseline_a = load_baseline(args.baseline_a)
    baseline_b = load_baseline(args.baseline_b)

    if not baseline_a:
        print(f"Baseline not found: {args.baseline_a}")
        sys.exit(1)
    if not baseline_b:
        print(f"Baseline not found: {args.baseline_b}")
        sys.exit(1)

    result = compare_baselines(baseline_a, baseline_b)
    print(format_comparison(result))


def cmd_reclassify(args: argparse.Namespace) -> None:
    """Re-run diagnostics on exported runs and write them to a new location."""
    from packages.tests.eval.harness.results.reclassify import reclassify_export

    pairs = reclassify_export(args.s3, args.to, datasets=args.dataset)
    if not pairs:
        print(f"No run records found under {args.s3}")
        sys.exit(1)
    print(f"{'dataset':<20} {'run_id':<10} {'gating runs':>14} {'recovered':>12}")
    for before, after in pairs:
        print(
            f"{before.dataset:<20} {before.run_id[:8]:<10} "
            f"{before.gating_tool_failure_runs:>6} -> {after.gating_tool_failure_runs:<5}"
            f"{before.recovered_tool_failure_count:>5} -> "
            f"{after.recovered_tool_failure_count:<5}"
        )
    print(f"\nReclassified {len(pairs)} run(s) into {args.to}")


def cmd_trend_check(args: argparse.Namespace) -> None:
    """Fail if a scheduled sweep went stale or regressed against its history.

    With ``--report-only``, regressions are printed but only a stale or missing
    sweep fails.
    """
    from datetime import datetime, timedelta, timezone

    from packages.tests.eval.harness.results.export import load_summaries
    from packages.tests.eval.harness.results.trend import (
        TrendThresholds,
        evaluate_trend,
        format_verdict,
    )

    thresholds = TrendThresholds(
        max_age=timedelta(hours=args.max_age_hours),
        window=args.window,
        max_score_drop=args.max_score_drop,
        max_pass_rate_drop=args.max_pass_rate_drop,
        max_tool_failure_runs=args.max_tool_failure_runs,
        recovered_tool_failure_slack=args.recovered_tool_failure_slack,
    )
    now = datetime.now(timezone.utc)
    # Independent of --max-age-hours: freshness is "did the sweep just report",
    # lookback is "how far back does the comparison window reach". Tying them
    # together starves the window when the check runs right after the sweep.
    since = now - timedelta(days=args.lookback_days)

    failed = False
    has_findings = False
    for dataset in args.dataset:
        summaries = load_summaries(args.s3, dataset, since)
        verdict = evaluate_trend(dataset, summaries, thresholds, now)
        print(format_verdict(verdict, report_only=args.report_only))
        has_findings = has_findings or verdict.failed
        failed = failed or (verdict.stale if args.report_only else verdict.failed)

    if failed:
        print("\nTREND CHECK FAILED")
        sys.exit(1)
    if has_findings:
        print("\nTREND CHECK REPORTED FINDINGS (report-only, not failing)")
        return
    print("\nTREND CHECK PASSED")


def cmd_trend_report(args: argparse.Namespace) -> None:
    """Write a standalone HTML drill-down report over exported runs."""
    from datetime import datetime, timedelta, timezone
    from pathlib import Path

    from packages.tests.eval.harness.results.export import (
        load_run_records,
        load_run_records_from_dir,
    )
    from packages.tests.eval.harness.results.report import build_report
    from packages.tests.eval.harness.results.report_html import render_html

    now = datetime.now(timezone.utc)
    since = now - timedelta(days=args.lookback_days)
    records = (
        load_run_records(args.source, datasets=args.dataset, since=since)
        if args.source.startswith("s3://")
        else load_run_records_from_dir(args.source, datasets=args.dataset, since=since)
    )
    report = build_report(
        records,
        datasets=args.dataset,
        max_sweeps=args.sweeps,
        generated_at=now.strftime("%Y-%m-%d %H:%M UTC"),
    )
    Path(args.out).write_text(render_html(report))
    print(
        f"Wrote {args.out}: {len(report.datasets)} dataset(s) from "
        f"{len(records)} run record(s)"
    )


def cmd_history(args: argparse.Namespace) -> None:
    """Show run history."""
    from packages.tests.eval.harness.results.history import format_history

    print(
        format_history(
            model_name=args.model_filter,
            dataset=args.dataset_filter,
            limit=args.limit,
        )
    )


def cmd_datasets(args: argparse.Namespace) -> None:
    """List or validate datasets."""
    from packages.tests.eval.harness.scenarios.loader import (
        list_datasets,
        load_dataset,
    )

    if args.datasets_action == "list":
        names = list_datasets()
        if not names:
            print("No datasets found in packages/tests/eval/datasets/")
            return
        print("\nAvailable datasets:")
        for name in names:
            try:
                ds = load_dataset(name)
                print(
                    f"  {name:<25} ({len(ds.scenarios)} scenarios) - {ds.description}"
                )
            except Exception as e:
                print(f"  {name:<25} ERROR: {e}")

    elif args.datasets_action == "validate":
        names = list_datasets()
        errors = 0
        for name in names:
            try:
                ds = load_dataset(name)
                print(f"  OK  {name} ({len(ds.scenarios)} scenarios)")
            except Exception as e:
                print(f"  ERR {name}: {e}")
                errors += 1
        if errors:
            print(f"\n{errors} dataset(s) failed validation.")
            sys.exit(1)
        else:
            print(f"\nAll {len(names)} datasets valid.")

    elif args.datasets_action == "show":
        if not args.dataset_name:
            print("Error: specify dataset name")
            sys.exit(1)
        try:
            ds = load_dataset(args.dataset_name)
            print(f"\n{ds.name} (v{ds.version})")
            print(f"{ds.description}\n")
            for s in ds.scenarios:
                print(f"  [{s.difficulty}] {s.id}")
                print(f"    Query: {s.query[:60]}...")
                if s.expected_tools:
                    print(f"    Tools: {', '.join(s.expected_tools)}")
                print()
        except FileNotFoundError:
            print(f"Dataset not found: {args.dataset_name}")
            sys.exit(1)


def cmd_digest(args: argparse.Namespace) -> None:
    """Emit a compact LLM-friendly digest of a run/baseline JSON file."""
    import json as _json
    from pathlib import Path

    from packages.tests.eval.harness.results.digest import (
        build_json_digest,
        build_markdown_digest,
    )
    from packages.tests.eval.harness.results.models import Baseline, EvalRun

    raw = _json.loads(Path(args.run_file).read_text())
    # Accept either a raw EvalRun dump (run_full.json) or a Baseline wrapper.
    run = (
        Baseline.model_validate(raw).run
        if isinstance(raw, dict) and "run" in raw
        else EvalRun.model_validate(raw)
    )

    output = (
        _json.dumps(build_json_digest(run), indent=2)
        if args.format == "json"
        else build_markdown_digest(run)
    )
    if args.out:
        Path(args.out).write_text(output)
        print(f"Digest written to {args.out} ({len(output):,} chars)")
    else:
        print(output)


def cmd_serve(args: argparse.Namespace) -> None:
    """Start the localhost leaderboard viewer."""
    try:
        import uvicorn

        from packages.tests.eval.harness.viewer.app import create_app

        app = create_app()
        print(f"Starting eval viewer at http://localhost:{args.port}")
        uvicorn.run(app, host="0.0.0.0", port=args.port, log_level="warning")
    except ImportError as e:
        print(f"Missing dependency for viewer: {e}")
        print("Install with: uv sync --all-packages --all-groups")
        sys.exit(1)


def cmd_mlflow(args: argparse.Namespace) -> None:
    """Query and compare eval runs from MLflow."""
    from packages.tests.eval.harness.mlflow_logger import EvalMLflowLogger

    logger = EvalMLflowLogger()

    if args.mlflow_action == "runs":
        filter_parts = []
        if args.model:
            filter_parts.append(f"tags.`eval.model` = '{args.model}'")
        if args.pr:
            filter_parts.append(f"tags.`pr_number` = '{args.pr}'")
        filter_str = " AND ".join(filter_parts)

        df = logger.compare(
            dataset=args.dataset,
            filter_string=filter_str,
            max_results=args.limit,
        )
        if df is None or df.empty:
            print(f"No runs found for eval/{args.dataset}")
            return

        cols = [
            "run_id",
            "tags.eval.model",
            "tags.eval.mode",
            "metrics.mean_score",
            "metrics.pass_rate",
            "metrics.total_input_tokens",
            "metrics.total_output_tokens",
            "metrics.total_cost_usd",
            "tags.git.branch",
        ]
        available = [c for c in cols if c in df.columns]
        print(df[available].to_string(index=False))

    elif args.mlflow_action == "compare":
        df = logger.compare(
            dataset=args.dataset,
            order_by="metrics.mean_score DESC",
            max_results=args.limit,
        )
        if df is None or df.empty:
            print(f"No runs found for eval/{args.dataset}")
            return

        print(f"\neval/{args.dataset} — Top {len(df)} runs by score:")
        print("=" * 70)
        for _, row in df.iterrows():
            model = row.get("tags.eval.model", "?")
            mode = row.get("tags.eval.mode", "?")
            score = row.get("metrics.mean_score", 0)
            pass_rate = row.get("metrics.pass_rate", 0)
            cost = row.get("metrics.total_cost_usd", 0)
            branch = row.get("tags.git.branch", "?")
            print(
                f"  {model:<14} {mode:<8} "
                f"score={score:.2f} pass={pass_rate:.0%} "
                f"cost=${cost:.3f} branch={branch}"
            )

    elif args.mlflow_action == "details":
        if not args.run_id:
            print("Error: --run-id required for details")
            sys.exit(1)
        df = logger.get_scenario_results(args.run_id)
        if df is None or df.empty:
            print(f"No results found for run {args.run_id}")
            return
        print(df.to_string(index=False))


def cmd_audit_publish(args: argparse.Namespace) -> None:
    """Publish an audit — write its JSON into the repo."""
    from packages.tests.eval.harness.auditor.publish import (
        preview_publish,
        publish_audit,
    )
    from packages.tests.eval.harness.auditor.store import load_audit_run

    run = load_audit_run(args.audit_id)
    if not run:
        print(f"Audit '{args.audit_id}' not found.")
        sys.exit(1)

    if args.dry_run:
        preview_publish(run)
    else:
        publish_audit(run)


def cmd_audit(args: argparse.Namespace) -> None:
    """Audit the agent using an open-ended evaluation auditor."""
    if getattr(args, "list_lenses", False):
        from packages.tests.eval.harness.auditor.lenses_loader import load_all_lenses

        lenses = load_all_lenses()
        if not lenses:
            print("No lenses found.")
            return
        print("\nAvailable lenses:")
        for lens in lenses:
            print(f"  {lens.id:<25} {lens.name}")
            print(f"    {lens.description.strip()[:80]}")
            if lens.focus_areas:
                print(f"    Focus: {', '.join(lens.focus_areas)}")
            if lens.discovered:
                print(f"    Discovered: {len(lens.discovered)} areas")
        return

    if getattr(args, "list_seeds", False):
        from packages.tests.eval.harness.auditor.seeds_loader import load_all_seeds

        seeds = load_all_seeds()
        if not seeds:
            print("No seeds found.")
            return
        print("\nAvailable seeds:")
        for seed in seeds:
            print(f"  {seed.id:<32} {seed.name}")
            print(f"    {seed.description.strip()[:80]}")
            if seed.dimensions:
                print(f"    Dimensions: {', '.join(seed.dimensions)}")
        return

    if getattr(args, "resume_id", None):
        from packages.tests.eval.harness.auditor.loop import resume_session

        print(f"Resuming audit session: {args.resume_id}")
        resume_session(args.resume_id)
        return

    lens_mode = bool(getattr(args, "lens", None) or getattr(args, "all_lenses", False))
    seed_mode = bool(getattr(args, "seed", None) or getattr(args, "all_seeds", False))
    if lens_mode == seed_mode:
        print(
            "Choose exactly one audit mode: --seed/--all-seeds or --lens/--all-lenses."
        )
        sys.exit(1)

    config_overrides = _audit_config_overrides(args)
    cleanup_agents_on_completion = getattr(args, "cleanup_agents_on_completion", False)

    if seed_mode:
        from packages.tests.eval.harness.auditor.orchestrator import run_seed_audit
        from packages.tests.eval.harness.auditor.seeds_loader import list_seeds

        seed_ids = list_seeds() if getattr(args, "all_seeds", False) else [args.seed]
        if not seed_ids:
            print("No seeds found.")
            sys.exit(1)

        for seed_id in seed_ids:
            print("Starting seed audit...")
            print(f"  Seed: {seed_id}")
            print(f"  Budget: {args.budget} probes")
            print(f"  Mode: {args.mode}")
            print(f"  Agent: {args.agent_id}")
            _print_config_overrides(args)
            print(f"  Interactive: {args.interactive}")
            if cleanup_agents_on_completion:
                print("  Cleanup eval agents: enabled")
            print()

            result = run_seed_audit(
                seed_id=seed_id,
                budget_per_seed=args.budget,
                mode=args.mode,
                agent_id=args.agent_id,
                interactive=args.interactive,
                cleanup_agents_on_completion=cleanup_agents_on_completion,
                **config_overrides,
            )
            _print_audit_findings(result)
        return

    from packages.tests.eval.harness.auditor.orchestrator import run_audit

    if args.all_lenses:
        from packages.tests.eval.harness.auditor.lenses_loader import list_lenses

        args.lens = list_lenses()
        if not args.lens:
            print("No lenses found.")
            sys.exit(1)

    print("Starting lens audit...")
    print(f"  Lenses: {args.lens}")
    print(f"  Budget: {args.budget_per_lens} probes per lens")
    print(f"  Mode: {args.mode}")
    print(f"  Agent: {args.agent_id}")
    _print_config_overrides(args)
    print(f"  Interactive: {args.interactive}")
    print(f"  Include discovered: {args.include_discovered}")
    if cleanup_agents_on_completion:
        print("  Cleanup eval agents: enabled")
    print()

    result = run_audit(
        lenses=args.lens,
        budget_per_lens=args.budget_per_lens,
        mode=args.mode,
        agent_id=args.agent_id,
        interactive=args.interactive,
        include_discovered=args.include_discovered,
        cleanup_agents_on_completion=cleanup_agents_on_completion,
        **config_overrides,
    )
    _print_audit_findings(result)


def _print_config_overrides(args: argparse.Namespace) -> None:
    if target_model := getattr(args, "target_model", None):
        print(f"  Target model: {target_model}")
    if auditor_model := getattr(args, "auditor_model", None):
        print(f"  Auditor model: {auditor_model}")
    if judge_model := getattr(args, "judge_model", None):
        print(f"  Judge model: {judge_model}")
    if probe_timeout := getattr(args, "probe_timeout", None):
        print(f"  Probe timeout: {probe_timeout:g}s")


def _print_audit_findings(result) -> None:
    from packages.tests.eval.harness.auditor.models import normalize_finding_subject

    print("\nFindings:")
    for f in result.findings:
        icon = {"CONFIRMED": "●", "REFUTED": "○", "INCONCLUSIVE": "◐"}.get(
            f.verdict, "?"
        )
        subject = normalize_finding_subject(f.subject)
        print(f"  {icon} [{f.verdict}] [{subject}] {f.claim}")
        if f.mechanism:
            print(f"    Evidence: {f.mechanism[:120]}")


def cmd_reaudit(args: argparse.Namespace) -> None:
    """Run a seed re-audit against a previous seed audit."""
    from packages.tests.eval.harness.auditor.orchestrator import run_reaudit

    config_overrides = _audit_config_overrides(args)
    cleanup_agents_on_completion = getattr(args, "cleanup_agents_on_completion", False)

    try:
        result = run_reaudit(
            baseline_audit_id=args.audit_id,
            budget=args.budget,
            mode=args.mode,
            agent_id=args.agent_id,
            interactive=args.interactive,
            cleanup_agents_on_completion=cleanup_agents_on_completion,
            **config_overrides,
        )
    except ValueError as e:
        print(str(e))
        sys.exit(1)

    comparison = result.reaudit_comparison
    if comparison is None:
        return

    print("\nRe-audit comparison:")
    print(f"  Verdict: {comparison.verdict}")
    print(f"  Summary: {comparison.summary}")
    for delta in comparison.deltas:
        print(
            f"  - [{delta.status}] {delta.focus_area or delta.current_claim or delta.baseline_claim}"
        )

    if args.fail_on_regression and (
        comparison.regressed_count > 0 or comparison.new_issue_count > 0
    ):
        sys.exit(2)


def _audit_config_overrides(args: argparse.Namespace) -> dict[str, str | float]:
    """Return non-empty config overrides shared by audit and re-audit commands."""
    return {
        key: value
        for key, value in {
            "target_model": getattr(args, "target_model", None),
            "auditor_model": getattr(args, "auditor_model", None),
            "judge_model": getattr(args, "judge_model", None),
            "probe_timeout_s": getattr(args, "probe_timeout", None),
        }.items()
        if value
    }


def main() -> None:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description="Fangorn evaluation harness",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--aws-profile",
        help="AWS profile to use (skips AWS_* env vars from .env)",
    )

    subparsers = parser.add_subparsers(dest="command", help="Subcommand")

    # ── run ───────────────────────────────────────────────────────────
    run_parser = subparsers.add_parser("run", help="Run eval scenarios")
    run_parser.add_argument("--dataset", help="Dataset name to run")
    run_parser.add_argument("--all", action="store_true", help="Run all datasets")
    run_parser.add_argument(
        "--mode",
        nargs="+",
        # Mirrors config.EXECUTION_MODES / entmoot's ExecutionMode enum. Kept as
        # a literal because this module defers heavy imports to keep --help fast.
        choices=["chat", "script"],
        default=["chat"],
        help="Execution mode(s). Multiple = comparison (default: chat)",
    )
    run_parser.add_argument(
        "--agent",
        help="Agent ID to invoke in live mode (default: chat)",
    )
    run_parser.add_argument(
        "--model",
        "-m",
        nargs="+",
        default=["sonnet-5.5"],
        help="Model(s) to evaluate",
    )
    run_parser.add_argument(
        "--runs",
        type=int,
        default=1,
        help="Runs per scenario (default: 1)",
    )
    run_parser.add_argument(
        "--judge",
        nargs="+",
        choices=["llm", "strands", "composite"],
        help="Judge(s) to use for scoring",
    )
    run_parser.add_argument(
        "--live",
        action="store_true",
        help="Invoke via entmoot API (requires running cluster). Default: direct Bedrock.",
    )
    run_parser.add_argument(
        "--cleanup-agents-on-completion",
        action="store_true",
        help="Delete run-scoped eval-created agents when the live run completes.",
    )
    run_parser.add_argument(
        "--concurrency",
        type=int,
        metavar="N",
        help=(
            "Scenario-runs in flight at once in live mode "
            "(default: $FANGORN_EVAL_CONCURRENCY, else 1)"
        ),
    )
    run_parser.add_argument(
        "--workspace",
        help="Workspace ID for live mode (or set FANGORN_WORKSPACE_ID env)",
    )
    run_parser.add_argument(
        "--save-baseline",
        metavar="NAME",
        help="Save results as a named baseline",
    )
    run_parser.add_argument(
        "--otel-export",
        action="store_true",
        help="Also export traces to OTEL Collector pipeline",
    )
    run_parser.add_argument(
        "--mlflow",
        action="store_true",
        help="Log results to MLflow (requires MLFLOW_TRACKING_URI or cluster)",
    )
    run_parser.add_argument(
        "--tag",
        nargs="+",
        help="Only run scenarios carrying at least one of these tags (e.g. smoke)",
    )
    run_parser.add_argument(
        "--require-attempt",
        action="store_true",
        help=(
            "Exit non-zero if any scenario was not genuinely attempted — the "
            "execution errored, produced no answer, or (when "
            "ground_truth.requires_tools) called no tool. A judge-free liveness "
            "gate for eval-smoke: catches catastrophic breakage without gating "
            "on a noisy LLM-judge score."
        ),
    )

    run_parser.add_argument(
        "--export-s3",
        metavar="URI",
        help=(
            "Write each run's full record and summary to s3://bucket[/prefix] "
            "for durable trend tracking (default: $FANGORN_EVAL_EXPORT_S3; "
            "empty disables). A failed export exits non-zero after all runs."
        ),
    )

    # ── reclassify ────────────────────────────────────────────────────
    reclassify_parser = subparsers.add_parser(
        "reclassify",
        help="Re-run diagnostics on exported runs (no re-eval) into a new prefix",
    )
    reclassify_parser.add_argument(
        "--s3", required=True, metavar="URI", help="Source export root (read only)"
    )
    reclassify_parser.add_argument(
        "--to", required=True, metavar="URI", help="Destination export root"
    )
    reclassify_parser.add_argument(
        "--dataset",
        action="append",
        help="Only this dataset (repeatable; default: all)",
    )

    # ── trend-check ───────────────────────────────────────────────────
    trend_parser = subparsers.add_parser(
        "trend-check",
        help="Fail if exported sweeps went stale or regressed vs. recent history",
    )
    trend_parser.add_argument(
        "--s3", required=True, metavar="URI", help="Export root s3://bucket[/prefix]"
    )
    trend_parser.add_argument(
        "--dataset",
        action="append",
        required=True,
        help="Dataset to check (repeatable)",
    )
    trend_parser.add_argument(
        "--max-age-hours",
        type=float,
        default=96,
        help="Fail if the newest run is older than this (default: 96)",
    )
    trend_parser.add_argument(
        "--lookback-days",
        type=float,
        default=30,
        help="How far back to load summaries for the window (default: 30)",
    )
    trend_parser.add_argument(
        "--window",
        type=int,
        default=4,
        help="Prior runs whose median is the baseline (default: 4)",
    )
    trend_parser.add_argument(
        "--max-score-drop",
        type=float,
        default=0.5,
        help="Max allowed mean-score drop vs. baseline, 1-5 scale (default: 0.5)",
    )
    trend_parser.add_argument(
        "--max-pass-rate-drop",
        type=float,
        default=0.15,
        help="Max allowed pass-rate drop vs. baseline, 0-1 (default: 0.15)",
    )
    trend_parser.add_argument(
        "--max-tool-failure-runs",
        type=int,
        default=0,
        help=(
            "Fail if more scenario runs than this in the newest sweep hit a "
            "gating tool failure — INFRA/CODE, or a TOOL failure the agent never "
            "recovered from — whatever they scored (default: 0)"
        ),
    )
    trend_parser.add_argument(
        "--recovered-tool-failure-slack",
        type=int,
        default=3,
        help=(
            "Fail if the newest sweep's recovered TOOL failures (misuse the agent "
            "then corrected) exceed the window median by more than this; needs "
            "history (default: 3)"
        ),
    )
    trend_parser.add_argument(
        "--report-only",
        action="store_true",
        help=(
            "Print regressions and tool-failure findings without failing; only "
            "a missing or stale sweep fails"
        ),
    )

    # ── trend-report ──────────────────────────────────────────────────
    report_parser = subparsers.add_parser(
        "trend-report",
        help="Write a standalone HTML drill-down report over exported runs",
    )
    report_parser.add_argument(
        "--source",
        required=True,
        metavar="URI|DIR",
        help="Export root s3://bucket[/prefix], or a local copy of it",
    )
    report_parser.add_argument(
        "--dataset",
        action="append",
        help="Dataset to include, in display order (repeatable; default: all)",
    )
    report_parser.add_argument(
        "--sweeps",
        type=int,
        default=8,
        help="Newest sweeps per dataset to include (default: 8)",
    )
    report_parser.add_argument(
        "--lookback-days",
        type=float,
        default=30,
        help="Only load runs from the last N days (default: 30)",
    )
    report_parser.add_argument(
        "--out", default="eval-report.html", help="Output file (default: %(default)s)"
    )

    # ── compare ───────────────────────────────────────────────────────
    compare_parser = subparsers.add_parser("compare", help="Compare baselines")
    compare_parser.add_argument("baseline_a", help="First baseline name")
    compare_parser.add_argument("baseline_b", help="Second baseline name")

    # ── history ───────────────────────────────────────────────────────
    history_parser = subparsers.add_parser("history", help="Show run history")
    history_parser.add_argument("--model-filter", help="Filter by model")
    history_parser.add_argument("--dataset-filter", help="Filter by dataset")
    history_parser.add_argument("--limit", type=int, default=20, help="Max rows")

    # ── datasets ──────────────────────────────────────────────────────
    datasets_parser = subparsers.add_parser("datasets", help="Manage datasets")
    datasets_parser.add_argument(
        "datasets_action",
        choices=["list", "validate", "show"],
        help="Action to perform",
    )
    datasets_parser.add_argument(
        "dataset_name", nargs="?", help="Dataset name (for show)"
    )

    # ── digest ────────────────────────────────────────────────────────
    digest_parser = subparsers.add_parser(
        "digest",
        help="Compact LLM-friendly digest of a run JSON (run_full.json/baseline)",
    )
    digest_parser.add_argument("run_file", help="Path to a run/baseline JSON file")
    digest_parser.add_argument(
        "--format", choices=["md", "json"], default="md", help="Output format"
    )
    digest_parser.add_argument("--out", help="Write to file instead of stdout")

    # ── serve ─────────────────────────────────────────────────────────
    serve_parser = subparsers.add_parser("serve", help="Start leaderboard viewer")
    serve_parser.add_argument(
        "--port", type=int, default=8888, help="Port (default: 8888)"
    )

    # ── mlflow ────────────────────────────────────────────────────────
    mlflow_parser = subparsers.add_parser("mlflow", help="Query eval runs from MLflow")
    mlflow_parser.add_argument(
        "mlflow_action",
        choices=["compare", "runs", "details"],
        help="compare: side-by-side runs, runs: list, details: per-scenario",
    )
    mlflow_parser.add_argument("--dataset", default="geospatial_basic", help="Dataset")
    mlflow_parser.add_argument("--model", help="Filter by model")
    mlflow_parser.add_argument("--pr", help="Filter by PR number")
    mlflow_parser.add_argument("--run-id", help="MLflow run ID (for details)")
    mlflow_parser.add_argument("--limit", type=int, default=10)

    # ── audit ─────────────────────────────────────────────────────────
    audit_parser = subparsers.add_parser("audit", help="Red-team audit the agent")
    audit_parser.add_argument(
        "--lens",
        nargs="+",
        default=None,
        help="Weakness lens(es) to investigate",
    )
    audit_parser.add_argument(
        "--all-lenses",
        action="store_true",
        help="Run all available lenses",
    )
    audit_parser.add_argument(
        "--seed",
        default=None,
        help="Realistic seed scenario to investigate",
    )
    audit_parser.add_argument(
        "--all-seeds",
        action="store_true",
        help="Run all available seeds as separate audit runs",
    )
    audit_parser.add_argument(
        "--budget-per-lens",
        type=int,
        default=6,
        help="Max probes per lens (default: 6)",
    )
    audit_parser.add_argument(
        "--budget",
        type=int,
        default=8,
        help="Max probes per seed (default: 8)",
    )
    audit_parser.add_argument(
        "--mode",
        choices=["chat", "script"],
        default="chat",
        help="Execution mode for probes (default: chat)",
    )
    audit_parser.add_argument(
        "--agent-id",
        default="chat",
        help="Target agent ID (default: chat)",
    )
    audit_parser.add_argument(
        "--target-model",
        default=None,
        help="Target Fangorn agent model override for live probes",
    )
    audit_parser.add_argument(
        "--auditor-model",
        default=None,
        help="Red-team auditor model override",
    )
    audit_parser.add_argument(
        "--judge-model",
        default=None,
        help="LLM judge model override",
    )
    audit_parser.add_argument(
        "--probe-timeout",
        type=float,
        default=None,
        metavar="SECONDS",
        help=(
            "How long each probe waits for the target to finish (default: the "
            "target's execution limit, FANGORN_EVAL_POLL_TIMEOUT or 1740s). A probe "
            "past it is graded on its partial transcript and tagged TIMEOUT."
        ),
    )
    audit_parser.add_argument(
        "--interactive",
        "-i",
        action="store_true",
        help="Drop into interactive session after autonomous run",
    )
    audit_parser.add_argument(
        "--include-discovered",
        action="store_true",
        default=False,
        help="Include previously-discovered areas in the auditor's prompt",
    )
    audit_parser.add_argument(
        "--cleanup-agents-on-completion",
        action="store_true",
        help="Delete run-scoped eval-created agents when the audit completes.",
    )
    audit_parser.add_argument(
        "--list-lenses",
        action="store_true",
        help="List available lenses and exit",
    )
    audit_parser.add_argument(
        "--list-seeds",
        action="store_true",
        help="List available seeds and exit",
    )
    audit_parser.add_argument(
        "resume_id",
        nargs="?",
        default=None,
        help="Resume a previous audit session by ID (e.g., 'audit resume 65c58292454e')",
    )

    # ── reaudit ────────────────────────────────────────────────────────
    reaudit_parser = subparsers.add_parser(
        "reaudit", help="Re-audit current code against a previous audit"
    )
    reaudit_parser.add_argument(
        "audit_id", help="Baseline seed audit ID to compare against"
    )
    reaudit_parser.add_argument(
        "--budget",
        type=int,
        default=None,
        help="Max probes for the seed re-audit (default: baseline budget)",
    )
    reaudit_parser.add_argument(
        "--mode",
        choices=["chat", "script"],
        default="chat",
        help="Execution mode for probes (default: chat)",
    )
    reaudit_parser.add_argument(
        "--agent-id",
        default="chat",
        help="Target agent ID (default: chat)",
    )
    reaudit_parser.add_argument(
        "--target-model",
        default=None,
        help="Target Fangorn agent model override for live probes",
    )
    reaudit_parser.add_argument(
        "--auditor-model",
        default=None,
        help="Red-team auditor model override",
    )
    reaudit_parser.add_argument(
        "--judge-model",
        default=None,
        help="LLM judge model override",
    )
    reaudit_parser.add_argument(
        "--probe-timeout",
        type=float,
        default=None,
        metavar="SECONDS",
        help=(
            "How long each probe waits for the target to finish (default: the "
            "target's execution limit, FANGORN_EVAL_POLL_TIMEOUT or 1740s). A probe "
            "past it is graded on its partial transcript and tagged TIMEOUT."
        ),
    )
    reaudit_parser.add_argument(
        "--interactive",
        "-i",
        action="store_true",
        help="Drop into interactive session after autonomous run",
    )
    reaudit_parser.add_argument(
        "--cleanup-agents-on-completion",
        action="store_true",
        help="Delete run-scoped eval-created agents when the re-audit completes.",
    )
    reaudit_parser.add_argument(
        "--fail-on-regression",
        action="store_true",
        help="Exit 2 when the comparison has regressions or new issues",
    )

    # ── publish ────────────────────────────────────────────────────────
    publish_parser = subparsers.add_parser(
        "publish", help="Publish an audit — write its JSON into the repo"
    )
    publish_parser.add_argument(
        "audit_id", help="Audit ID to publish (e.g., b6c93daf83d7)"
    )
    publish_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview what would be published without doing it",
    )

    args = parser.parse_args()

    # Redirected stdout (a log file, a k8s Job's log) is block-buffered, so
    # per-scenario results would only appear at process exit. Flush per line.
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if callable(reconfigure):
        reconfigure(line_buffering=True)

    if not args.command:
        parser.print_help()
        sys.exit(0)

    # Load env
    _load_env(getattr(args, "aws_profile", None))

    # Dispatch
    commands = {
        "run": cmd_run,
        "compare": cmd_compare,
        "trend-check": cmd_trend_check,
        "trend-report": cmd_trend_report,
        "reclassify": cmd_reclassify,
        "history": cmd_history,
        "datasets": cmd_datasets,
        "digest": cmd_digest,
        "serve": cmd_serve,
        "mlflow": cmd_mlflow,
        "audit": cmd_audit,
        "reaudit": cmd_reaudit,
        "publish": cmd_audit_publish,
    }
    commands[args.command](args)
