"""MLflow integration for the eval harness.

Logs eval runs to MLflow for team-wide visibility, PR comparison,
and historical trend tracking. Works alongside local JSON storage.

Architecture:
- Experiment = dataset (e.g., "eval/geospatial_basic", "eval/maritime_patterns")
- Run = one eval execution (tagged with model, mode, PR, prompt version)
- Metrics = aggregate scores (mean_score, pass_rate, cost, latency)
- Table artifacts = per-scenario detailed results
- Tags = queryable metadata (pr_number, git_sha, model, mode)

Usage:
    logger = EvalMLflowLogger(tracking_uri="http://localhost:5000")
    logger.log_run(eval_run, tags={"pr_number": "123", "git_sha": "abc123"})

Compare PRs:
    runs_df = logger.compare(experiment="eval/geospatial_basic",
                             filter="tags.model == 'sonnet-4.6'",
                             order_by="metrics.mean_score DESC")
"""

from __future__ import annotations

import os
import subprocess
from typing import Any

from packages.tests.eval.harness.auditor.models import (
    AuditRun,
    is_target_finding,
    normalize_finding_subject,
)
from packages.tests.eval.harness.results.models import EvalRun
from packages.tests.eval.harness.timeutils import iso_to_ns
from packages.tests.eval.harness.token_usage import usage_rollups_to_rows


def _get_git_sha() -> str:
    """Get current git commit SHA."""
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except Exception:
        return "unknown"


def _get_git_branch() -> str:
    """Get current git branch name."""
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except Exception:
        return "unknown"


class EvalMLflowLogger:
    """Logs eval runs to MLflow for team visibility and comparison.

    Each dataset gets its own MLflow experiment. Each eval execution
    is a run within that experiment, tagged for filtering.
    """

    def __init__(
        self,
        tracking_uri: str | None = None,
    ) -> None:
        self._tracking_uri = tracking_uri or os.environ.get(
            "MLFLOW_TRACKING_URI", "http://localhost:5000"
        )
        self._initialized = False

    def _init_mlflow(self) -> None:
        """Lazy-import and configure MLflow.

        If tracking through a gateway that requires auth (e.g., Cognito),
        acquires a token and sets MLFLOW_TRACKING_TOKEN.
        """
        if self._initialized:
            return
        import mlflow

        mlflow.set_tracking_uri(self._tracking_uri)

        # If Cognito env vars are set, get a token for MLflow API auth
        if not os.environ.get("MLFLOW_TRACKING_TOKEN"):
            token = self._get_auth_token()
            if token:
                os.environ["MLFLOW_TRACKING_TOKEN"] = token

        self._initialized = True

    @staticmethod
    def _get_auth_token() -> str | None:
        """Get auth token for MLflow tracking API (Cognito or skip)."""
        from packages.tests.eval.harness.config import EvalConfig

        config = EvalConfig()
        secret_value = config.cognito_client_secret.get_secret_value()

        if not (config.cognito_domain and config.cognito_client_id and secret_value):
            return None

        try:
            import httpx

            resp = httpx.post(
                f"{config.cognito_domain}/oauth2/token",
                data={
                    "grant_type": "client_credentials",
                    "client_id": config.cognito_client_id,
                    "client_secret": secret_value,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=10,
            )
            if resp.status_code == 200:
                return resp.json()["access_token"]
        except Exception:
            pass
        return None

    def log_run(
        self,
        run: EvalRun,
        tags: dict[str, str] | None = None,
    ) -> str | None:
        """Log an eval run to MLflow.

        Creates/reuses an experiment named "eval/{dataset}" and logs
        the run with all metrics, params, and per-scenario results.

        Args:
            run: Completed EvalRun to log.
            tags: Additional tags (pr_number, git_sha, etc.)

        Returns:
            MLflow run_id if successful, None on failure.
        """
        try:
            self._init_mlflow()
            import mlflow

            experiment_name = "eval"
            mlflow.set_experiment(experiment_name)

            # Unique run name: model / mode / dataset / timestamp
            mode = run.config.get("mode", "direct")
            ts_short = run.timestamp[5:16].replace("T", " ")
            run_name = f"{run.model_name} / {mode} / {run.dataset} [{ts_short}]"

            # Build tags
            run_tags = {
                "eval.model": run.model_name,
                "eval.model_id": run.model_id,
                "eval.dataset": run.dataset,
                "eval.mode": mode,
                "eval.harness_run_id": run.run_id,
                "git.sha": _get_git_sha(),
                "git.branch": _get_git_branch(),
            }
            if tags:
                run_tags.update(tags)

            with mlflow.start_run(run_name=run_name, tags=run_tags) as mlflow_run:
                # Log params
                mlflow.log_params({
                    "model": run.model_name,
                    "model_id": run.model_id,
                    "dataset": run.dataset,
                    "mode": mode,
                    "runs_per_scenario": str(run.config.get("runs_per_scenario", 1)),
                    "live": str(run.config.get("live", False)),
                })

                # Log aggregate metrics
                total_input = run.total_input_tokens
                total_output = run.total_output_tokens
                mlflow.log_metrics({
                    "mean_score": run.mean_score,
                    "pass_rate": run.pass_rate,
                    "total_cost_usd": run.total_cost_usd,
                    "total_duration_ms": float(run.total_duration_ms),
                    "total_scenarios": float(run.total_scenarios),
                    "total_input_tokens": float(total_input),
                    "total_output_tokens": float(total_output),
                    "peak_input_tokens": float(run.peak_input_tokens),
                    "flaky_scenarios": float(len(run.flaky_scenarios)),
                    "runs_with_tool_failures": float(run.runs_with_tool_failures),
                    "tool_failure_count": float(
                        sum(run.tool_failures_by_tool.values())
                    ),
                    "gating_tool_failure_runs": float(run.gating_tool_failure_runs),
                    "recovered_tool_failure_count": float(
                        run.recovered_tool_failure_count
                    ),
                })

                # Log dataset as an MLflow input for the Dataset column
                try:
                    mlflow_dataset = mlflow.data.from_dict(
                        {"scenarios": [r.scenario_id for r in run.results]},
                        name=run.dataset,
                    )
                    mlflow.log_input(mlflow_dataset, context="evaluation")
                except Exception:
                    pass

                # Log per-scenario results as a table
                scenario_rows = []
                for r in run.results:
                    row: dict[str, Any] = {
                        "scenario_id": r.scenario_id,
                        "query": "",
                        "answer": r.answer[:500] if r.answer else "",
                        "score": r.composite_score,
                        "passed": r.passed,
                        "duration_ms": r.duration_ms,
                        "input_tokens": r.input_tokens,
                        "output_tokens": r.output_tokens,
                        "peak_input_tokens": r.peak_input_tokens,
                        "failure_class": r.failure_class or "",
                        "total_tokens": r.input_tokens + r.output_tokens,
                        "tool_count": len(r.tool_names),
                        "tools_used": ", ".join(r.tool_names) if r.tool_names else "",
                        "errors": "; ".join(r.errors) if r.errors else "",
                    }
                    # Heaviest context contributor: the tool whose outputs added
                    # the most tokens to the conversation.
                    if r.tool_output_tokens:
                        top_tool = max(
                            r.tool_output_tokens.items(), key=lambda kv: kv[1]
                        )
                        row["top_output_tool"] = top_tool[0]
                        row["top_output_tool_tokens"] = top_tool[1]
                    if r.scores:
                        for dim, val in r.scores[0].dimensions.items():
                            row[f"judge_{dim}"] = val
                        row["judge_reasoning"] = r.scores[0].reasoning[:200]
                    scenario_rows.append(row)

                import pandas as pd

                mlflow.log_table(
                    data=pd.DataFrame(scenario_rows),
                    artifact_file="eval_results/scenarios.json",
                )

                # Log the complete EvalRun as an artifact. The table above is a
                # truncated summary (answers/reasoning clipped, no tool_calls or
                # diagnostics); this is the full, loadable dump so a run's every
                # answer, tool call, judge score, and diagnostic survives in S3
                # (the k8s job writes --save-baseline only to its ephemeral pod
                # filesystem, so S3 is the durable copy).
                mlflow.log_text(
                    run.model_dump_json(indent=2),
                    artifact_file="eval_results/run_full.json",
                )

                token_rows = usage_rollups_to_rows(run.effective_usage_rollups())
                if token_rows:
                    mlflow.log_table(
                        data=pd.DataFrame(token_rows),
                        artifact_file="eval_results/token_usage.json",
                    )

                # Log per-scenario metrics with step index for charting
                for i, r in enumerate(run.results):
                    mlflow.log_metrics(
                        {
                            "scenario_score": r.composite_score,
                            "scenario_duration_ms": float(r.duration_ms),
                            "scenario_tokens": float(r.input_tokens + r.output_tokens),
                        },
                        step=i,
                    )

                # Log full traces for each scenario
                self._log_traces(mlflow, run)

                return mlflow_run.info.run_id

        except Exception as e:
            # MLflow logging is best-effort — don't fail the eval
            import sys

            print(f"  [mlflow] Warning: failed to log run: {e}", file=sys.stderr)
            return None

    @staticmethod
    def _log_traces(mlflow: Any, run: EvalRun) -> None:
        """Log per-scenario traces using MLflow's native trace format.

        Each scenario becomes a proper MLflow trace with:
        - Root span (AGENT): the scenario execution with status
        - Child spans (TOOL): each tool call
        - Child span (EVALUATOR): judge score + reasoning
        """
        from mlflow.entities import SpanType
        from mlflow.entities.span_status import SpanStatusCode

        client = mlflow.MlflowClient()

        import time as time_mod

        for r in run.results:
            try:
                # Determine overall status
                has_errors = bool(r.errors)
                status = "ERROR" if has_errors else ("OK" if r.passed else "FAIL")

                tool_calls = r.tool_calls[:30]
                duration_ns = r.duration_ms * 1_000_000

                # Parse real per-call timestamps (live mode carries ISO-8601
                # timestamps from execution events).
                parsed_starts = [
                    iso_to_ns(tc.get("timestamp", "")) for tc in tool_calls
                ]
                real_starts = [ns for ns in parsed_starts if ns is not None]

                # Anchor the trace window to the SAME clock the tool calls use.
                # If we have real timestamps, derive the window from them so
                # each tool span lands at the moment it actually happened.
                # Otherwise fall back to a synthetic window ending now.
                if real_starts:
                    start_ns = min(real_starts)
                    end_ns = max(max(real_starts), start_ns + duration_ns)
                else:
                    end_ns = int(time_mod.time() * 1_000_000_000)
                    start_ns = end_ns - duration_ns

                # Start trace with root AGENT span
                root_span = client.start_trace(
                    name=r.scenario_id,
                    span_type=SpanType.AGENT,
                    inputs={"query": r.scenario_id, "model": r.model_name},
                    start_time_ns=start_ns,
                    tags={
                        "eval.scenario_id": r.scenario_id,
                        "eval.model": r.model_name,
                        "eval.passed": str(r.passed),
                        "eval.score": str(r.composite_score),
                        "eval.status": status,
                    },
                )
                trace_id = root_span.request_id

                # Log each tool call as a TOOL span at its real offset/duration.
                total_tools = len(tool_calls)
                for idx, tc in enumerate(tool_calls):
                    tool_name = tc.get("name", "unknown_tool")
                    tool_input = tc.get("input", {})

                    # Real start if known, otherwise distribute proportionally
                    # across the execution window.
                    tc_start_ns = parsed_starts[idx]
                    if tc_start_ns is None:
                        tc_start_ns = start_ns + int(
                            (end_ns - start_ns) * idx / max(total_tools, 1)
                        )

                    # Real duration if known, otherwise a 1ms marker.
                    tc_duration_ns = int(tc.get("duration_ms", 0) * 1_000_000)
                    if tc_duration_ns <= 0:
                        tc_duration_ns = 1_000_000

                    # Surface the actual tool result/status, not just the name.
                    tool_status = tc.get("status") or "called"
                    tool_outputs: dict[str, Any] = {
                        "tool": tool_name,
                        "status": tool_status,
                        "duration_ms": tc.get("duration_ms", 0),
                    }
                    tool_output = tc.get("output")
                    if tool_output is not None:
                        tool_outputs["result"] = str(tool_output)[:2000]

                    tool_span = client.start_span(
                        request_id=trace_id,
                        name=tool_name,
                        span_type=SpanType.TOOL,
                        parent_id=root_span.span_id,
                        inputs=tool_input if tool_input else {"call": tool_name},
                        start_time_ns=tc_start_ns,
                    )
                    client.end_span(
                        request_id=trace_id,
                        span_id=tool_span.span_id,
                        outputs=tool_outputs,
                        end_time_ns=tc_start_ns + tc_duration_ns,
                    )

                # Log judge evaluation as EVALUATOR span
                if r.scores:
                    score = r.scores[0]
                    judge_span = client.start_span(
                        request_id=trace_id,
                        name="llm_judge",
                        span_type=SpanType.EVALUATOR,
                        parent_id=root_span.span_id,
                        inputs={
                            "answer_preview": r.answer[:500] if r.answer else "(empty)",
                            "expected_tools": r.tool_names[:10],
                        },
                    )
                    client.end_span(
                        request_id=trace_id,
                        span_id=judge_span.span_id,
                        outputs={
                            "overall_score": score.overall,
                            "passed": score.passed,
                            **{f"dim_{k}": v for k, v in score.dimensions.items()},
                            "reasoning": score.reasoning,
                        },
                    )

                # End root span — set ERROR status if failed
                outputs = {
                    "answer": r.answer[:2000] if r.answer else "(no answer produced)",
                    "score": r.composite_score,
                    "passed": r.passed,
                    "status": status,
                    "tools_called": r.tool_names,
                    "tool_count": len(r.tool_calls),
                    "duration_ms": r.duration_ms,
                }
                if r.errors:
                    outputs["errors"] = r.errors

                client.end_trace(
                    request_id=trace_id,
                    outputs=outputs,
                    status=SpanStatusCode.ERROR if has_errors else SpanStatusCode.OK,
                    end_time_ns=end_ns,
                )

            except Exception:
                pass

    def compare(
        self,
        dataset: str,
        filter_string: str = "",
        order_by: str = "metrics.mean_score DESC",
        max_results: int = 20,
    ) -> Any:
        """Compare eval runs across PRs/models for a dataset.

        Returns a pandas DataFrame with run metrics and tags.

        Args:
            dataset: Dataset name (experiment = "eval/{dataset}")
            filter_string: MLflow filter (e.g., "tags.eval.model == 'sonnet-4.6'")
            order_by: Sort order for results
            max_results: Max runs to return
        """
        self._init_mlflow()
        import mlflow

        experiment = mlflow.get_experiment_by_name(f"eval/{dataset}")
        if not experiment:
            return None

        return mlflow.search_runs(
            experiment_ids=[experiment.experiment_id],
            filter_string=filter_string,
            order_by=[order_by],
            max_results=max_results,
        )

    def get_scenario_results(self, mlflow_run_id: str) -> Any:
        """Load per-scenario results table from a specific run."""
        self._init_mlflow()
        import mlflow

        return mlflow.load_table(
            artifact_file="eval_results/scenarios.json",
            run_ids=[mlflow_run_id],
            extra_columns=["run_id"],
        )

    def log_audit(
        self,
        audit: AuditRun,
        tags: dict[str, str] | None = None,
    ) -> str | None:
        """Log an open-ended audit run to MLflow.

        Experiment = "audit", run = one audit execution.
        Metrics = finding counts, probe budget, scores.
        Table = per-probe results with judge dimensions.
        Traces = root AGENT span (audit) -> TOOL spans (probes) -> EVALUATOR (judge).
        """
        try:
            self._init_mlflow()
            import mlflow

            mlflow.set_experiment("audit")

            lenses = ", ".join(audit.lenses)
            audit_label = audit.seed_id if audit.audit_mode == "seed" else lenses
            prefix = f"reaudit/{audit.reaudit_of}" if audit.reaudit_of else "audit"
            run_name = f"{prefix}/{audit_label} [{audit.timestamp}]"

            target_findings = [f for f in audit.findings if is_target_finding(f)]
            non_target_findings = [
                f for f in audit.findings if not is_target_finding(f)
            ]
            confirmed = sum(1 for f in target_findings if f.verdict == "CONFIRMED")
            refuted = sum(1 for f in target_findings if f.verdict == "REFUTED")
            inconclusive = sum(
                1 for f in target_findings if f.verdict == "INCONCLUSIVE"
            )
            confirmed_all = sum(1 for f in audit.findings if f.verdict == "CONFIRMED")
            refuted_all = sum(1 for f in audit.findings if f.verdict == "REFUTED")
            inconclusive_all = sum(
                1 for f in audit.findings if f.verdict == "INCONCLUSIVE"
            )

            run_tags = {
                "audit.id": audit.audit_id,
                "audit.mode": audit.audit_mode,
                "audit.seed_id": audit.seed_id,
                "audit.lenses": lenses,
                "audit.target_agent": audit.config.target_agent_id,
                "audit.target_mode": audit.config.target_mode,
                "audit.auditor_model": audit.config.auditor_model,
                "audit.target_model": audit.config.target_model,
                "audit.judge_model": audit.config.judge_model,
                "git.sha": _get_git_sha(),
                "git.branch": _get_git_branch(),
            }
            if audit.reaudit_of:
                run_tags["audit.reaudit_of"] = audit.reaudit_of
                if audit.reaudit_comparison:
                    run_tags["audit.reaudit_verdict"] = audit.reaudit_comparison.verdict
            if tags:
                run_tags.update(tags)

            with mlflow.start_run(run_name=run_name, tags=run_tags) as mlflow_run:
                mlflow.log_params({
                    "auditor_model": audit.config.auditor_model,
                    "target_model": audit.config.target_model,
                    "judge_model": audit.config.judge_model,
                    "target_agent": audit.config.target_agent_id,
                    "target_mode": audit.config.target_mode,
                    "audit_mode": audit.audit_mode,
                    "seed_id": audit.seed_id,
                    "max_probes": str(audit.budget_consumed.max_probes),
                    "lenses": lenses,
                })

                mlflow.log_metrics({
                    "findings_confirmed": float(confirmed),
                    "findings_refuted": float(refuted),
                    "findings_inconclusive": float(inconclusive),
                    "findings_confirmed_all": float(confirmed_all),
                    "findings_refuted_all": float(refuted_all),
                    "findings_inconclusive_all": float(inconclusive_all),
                    "findings_non_target": float(len(non_target_findings)),
                    "findings_total": float(len(audit.findings)),
                    "probes_used": float(audit.budget_consumed.probes_used),
                    "probes_max": float(audit.budget_consumed.max_probes),
                    "total_input_tokens": float(audit.total_input_tokens),
                    "total_output_tokens": float(audit.total_output_tokens),
                })

                if audit.reaudit_comparison:
                    c = audit.reaudit_comparison
                    mlflow.log_metrics({
                        "reaudit_fixed": float(c.fixed_count),
                        "reaudit_still_broken": float(c.still_broken_count),
                        "reaudit_regressed": float(c.regressed_count),
                        "reaudit_new_issues": float(c.new_issue_count),
                        "reaudit_not_retested": float(c.not_retested_count),
                    })

                # Per-probe metrics with step index
                for i, probe in enumerate(audit.probes):
                    score = (
                        probe.judge_score.get("overall", 0) if probe.judge_score else 0
                    )
                    mlflow.log_metrics(
                        {
                            "probe_score": float(score),
                            "probe_duration_ms": float(probe.duration_ms),
                            "probe_tool_count": float(len(probe.tool_calls)),
                            "probe_tokens": float(
                                probe.input_tokens + probe.output_tokens
                            ),
                        },
                        step=i,
                    )

                # Findings table
                if audit.findings:
                    import pandas as pd

                    findings_rows = [
                        {
                            "verdict": f.verdict,
                            "subject": normalize_finding_subject(f.subject),
                            "lens": f.lens,
                            "seed_id": f.seed_id,
                            "dimensions": ",".join(f.dimensions),
                            "severity": f.severity,
                            "reaudit_status": f.reaudit_status,
                            "baseline_finding_id": f.baseline_finding_id,
                            "claim": f.claim,
                            "mechanism": f.mechanism[:500],
                        }
                        for f in audit.findings
                    ]
                    mlflow.log_table(
                        data=pd.DataFrame(findings_rows),
                        artifact_file="audit_results/findings.json",
                    )

                # Probes table
                if audit.probes:
                    import pandas as pd

                    probe_rows = []
                    for p in audit.probes:
                        row: dict[str, Any] = {
                            "probe_id": p.probe_id,
                            "query": p.query,
                            "mode": p.mode,
                            "answer": p.answer[:500] if p.answer else "",
                            "tool_count": len(p.tool_calls),
                            "tools_used": ", ".join(p.tool_names)
                            if p.tool_names
                            else "",
                            "duration_ms": p.duration_ms,
                            "input_tokens": p.input_tokens,
                            "output_tokens": p.output_tokens,
                            "total_tokens": p.input_tokens + p.output_tokens,
                            "tags": ", ".join(p.tags),
                            "score": p.judge_score.get("overall", 0)
                            if p.judge_score
                            else 0,
                        }
                        if p.judge_score and p.judge_score.get("dimensions"):
                            for dim, val in p.judge_score["dimensions"].items():
                                row[f"judge_{dim}"] = val
                        probe_rows.append(row)
                    mlflow.log_table(
                        data=pd.DataFrame(probe_rows),
                        artifact_file="audit_results/probes.json",
                    )

                token_rows = usage_rollups_to_rows(audit.effective_usage_rollups())
                if token_rows:
                    import pandas as pd

                    mlflow.log_table(
                        data=pd.DataFrame(token_rows),
                        artifact_file="audit_results/token_usage.json",
                    )

                # Traces: root audit span -> probe spans -> judge spans
                self._log_audit_traces(mlflow, audit)

                return mlflow_run.info.run_id

        except Exception as e:
            import sys

            print(f"  [mlflow] Warning: failed to log audit: {e}", file=sys.stderr)
            return None

    @staticmethod
    def _log_audit_traces(mlflow: Any, audit: AuditRun) -> None:
        """Log audit probes as MLflow traces."""
        import time as time_mod

        from mlflow.entities import SpanType
        from mlflow.entities.span_status import SpanStatusCode

        client = mlflow.MlflowClient()

        for probe in audit.probes:
            try:
                score = probe.judge_score.get("overall", 0) if probe.judge_score else 0
                has_error = "EMPTY" in probe.tags or "INFRA" in probe.tags

                end_ns = int(time_mod.time() * 1_000_000_000)
                duration_ns = probe.duration_ms * 1_000_000
                start_ns = end_ns - duration_ns

                root_span = client.start_trace(
                    name=f"probe: {probe.query[:60]}",
                    span_type=SpanType.AGENT,
                    inputs={"query": probe.query, "mode": probe.mode},
                    start_time_ns=start_ns,
                    tags={
                        "audit.id": audit.audit_id,
                        "audit.probe_id": probe.probe_id,
                        "audit.score": str(score),
                        "audit.tags": ", ".join(probe.tags),
                        "audit.target": audit.config.target_agent_id,
                    },
                )
                trace_id = root_span.request_id

                # Tool call spans
                total_tools = len(probe.tool_calls)
                for idx, tc in enumerate(probe.tool_calls):
                    tool_name = tc.get("name") or tc.get("tool_name", "unknown")
                    tc_start_ns = start_ns + int(
                        duration_ns * idx / max(total_tools, 1)
                    )
                    tc_dur_ns = int(tc.get("duration_ms", 0) * 1_000_000) or 1_000_000

                    tool_span = client.start_span(
                        request_id=trace_id,
                        name=tool_name,
                        span_type=SpanType.TOOL,
                        parent_id=root_span.span_id,
                        inputs=tc.get("input", {}) or {"call": tool_name},
                        start_time_ns=tc_start_ns,
                    )
                    client.end_span(
                        request_id=trace_id,
                        span_id=tool_span.span_id,
                        outputs={
                            "tool": tool_name,
                            "duration_ms": tc.get("duration_ms", 0),
                            "result": str(tc.get("output", ""))[:1000],
                        },
                        end_time_ns=tc_start_ns + tc_dur_ns,
                    )

                # Judge span
                if probe.judge_score:
                    judge_span = client.start_span(
                        request_id=trace_id,
                        name="llm_judge",
                        span_type=SpanType.EVALUATOR,
                        parent_id=root_span.span_id,
                        inputs={
                            "answer_preview": probe.answer[:500] if probe.answer else ""
                        },
                    )
                    client.end_span(
                        request_id=trace_id,
                        span_id=judge_span.span_id,
                        outputs={
                            "overall_score": score,
                            "passed": probe.judge_score.get("passed", False),
                            **{
                                f"dim_{k}": v
                                for k, v in probe.judge_score.get(
                                    "dimensions", {}
                                ).items()
                            },
                            "reasoning": probe.judge_score.get("reasoning", ""),
                        },
                    )

                client.end_trace(
                    request_id=trace_id,
                    outputs={
                        "answer": probe.answer[:2000] if probe.answer else "",
                        "score": score,
                        "tags": probe.tags,
                        "tool_count": total_tools,
                    },
                    status=SpanStatusCode.ERROR if has_error else SpanStatusCode.OK,
                    end_time_ns=end_ns,
                )

            except Exception:
                pass
