"""Freshness and regression check over exported run summaries.

A scheduled sweep that silently stops reporting looks exactly like a healthy
one, so the check fails on staleness as well as on score drops. Drops are
measured against the median of the preceding runs (same model) rather than a
single prior run, so one noisy sweep neither trips nor masks the gate.

Tool failures fail the check on their own, with or without history: a correct
answer reached by working around a broken tool still scores well, so a score
threshold alone would never notice the broken integration.

In report-only mode (what the scheduled job runs) only staleness fails: every
other finding is still evaluated and printed, but what counts as a meaningful
regression is still being settled, so it is reported rather than gated.
"""

from datetime import datetime, timedelta
from statistics import median

from pydantic import BaseModel, Field

from packages.tests.eval.harness.results.export import EvalRunSummary

STATUS_PASS = "pass"
STATUS_FAIL = "fail"
STATUS_INSUFFICIENT = "insufficient_history"

_MIN_HISTORY = 2


class TrendThresholds(BaseModel):
    """Limits a dataset's newest run must stay within."""

    max_age: timedelta = timedelta(hours=96)
    window: int = Field(default=4, ge=1)
    max_score_drop: float = 0.5
    max_pass_rate_drop: float = 0.15
    # Scenario runs in the newest sweep allowed to contain a gating tool failure
    # (INFRA/CODE, or a TOOL failure the agent never recovered from).
    max_tool_failure_runs: int = Field(default=0, ge=0)
    # How far the newest run's recovered TOOL failures (agent misuse it then
    # corrected) may exceed the window's median before it gates.
    recovered_tool_failure_slack: int = Field(default=3, ge=0)


class TrendVerdict(BaseModel):
    """Outcome of the trend check for one dataset."""

    dataset: str
    status: str
    reasons: list[str] = Field(default_factory=list)
    # The sweep did not report: no summary, or the newest is past max_age. The
    # one failure report-only mode still fails on.
    stale: bool = False
    latest: EvalRunSummary | None = None
    history: list[EvalRunSummary] = Field(default_factory=list)
    baseline_pass_rate: float | None = None
    baseline_mean_score: float | None = None

    @property
    def failed(self) -> bool:
        return self.status == STATUS_FAIL


def evaluate_trend(
    dataset: str,
    summaries: list[EvalRunSummary],
    thresholds: TrendThresholds,
    now: datetime,
) -> TrendVerdict:
    """Judge the newest run of a dataset against freshness and its history.

    Args:
        dataset: Dataset name, for reporting.
        summaries: The dataset's summaries in any order.
        thresholds: Freshness and drop limits.
        now: Current time (aware), injected for testability.

    Returns:
        The verdict. ``fail`` when the newest run is missing or older than
        ``max_age``, or when its mean score or pass rate dropped beyond the
        limits versus the median of the previous ``window`` runs of the same
        model, or when more than ``max_tool_failure_runs`` of its scenario
        runs hit a gating tool failure (INFRA/CODE, or TOOL never recovered),
        or when its recovered TOOL failures exceed the window's median by more
        than ``recovered_tool_failure_slack``. ``insufficient_history`` (not a
        failure) when fewer than two such prior runs exist and nothing else
        failed; the recovered-failure rule needs that history and is skipped
        without it.
    """
    if not summaries:
        return TrendVerdict(
            dataset=dataset,
            status=STATUS_FAIL,
            reasons=["sweep did not report: no summaries found"],
            stale=True,
        )

    ordered = sorted(summaries, key=lambda s: s.run_at)
    latest = ordered[-1]
    reasons: list[str] = []

    age = now - latest.run_at
    stale = age > thresholds.max_age
    if stale:
        reasons.append(
            f"sweep did not report: newest run is {_hours(age)}h old "
            f"(limit {_hours(thresholds.max_age)}h)"
        )
    if latest.gating_tool_failure_runs > thresholds.max_tool_failure_runs:
        reasons.append(
            "gating tool failures (INFRA/CODE or unrecovered) in newest run: "
            f"{_tools(latest.gating_tool_failures_by_tool)} "
            f"({latest.gating_tool_failure_runs} scenario run(s); "
            f"limit {thresholds.max_tool_failure_runs})"
        )

    history = [s for s in ordered[:-1] if s.model_name == latest.model_name][
        -thresholds.window :
    ]
    if len(history) < _MIN_HISTORY:
        return TrendVerdict(
            dataset=dataset,
            status=STATUS_FAIL if reasons else STATUS_INSUFFICIENT,
            reasons=reasons
            or [f"insufficient history: {len(history)} prior run(s) of this model"],
            stale=stale,
            latest=latest,
            history=history,
        )

    baseline_recovered = median(s.recovered_tool_failure_count for s in history)
    recovered_rise = latest.recovered_tool_failure_count - baseline_recovered
    if recovered_rise > thresholds.recovered_tool_failure_slack:
        reasons.append(
            "recovered tool failures rose: "
            f"{latest.recovered_tool_failure_count} vs median "
            f"{baseline_recovered:g} (slack {thresholds.recovered_tool_failure_slack}"
            f"): {_tools(latest.recovered_tool_failures_by_tool)}"
        )

    baseline_score = median(s.mean_score for s in history)
    baseline_pass = median(s.pass_rate for s in history)
    score_drop = baseline_score - latest.mean_score
    pass_drop = baseline_pass - latest.pass_rate
    if score_drop > thresholds.max_score_drop:
        reasons.append(
            f"mean score dropped {score_drop:.2f} "
            f"({baseline_score:.2f} -> {latest.mean_score:.2f}; "
            f"limit {thresholds.max_score_drop:.2f})"
        )
    if pass_drop > thresholds.max_pass_rate_drop:
        reasons.append(
            f"pass rate dropped {pass_drop:.0%} "
            f"({baseline_pass:.0%} -> {latest.pass_rate:.0%}; "
            f"limit {thresholds.max_pass_rate_drop:.0%})"
        )

    return TrendVerdict(
        dataset=dataset,
        status=STATUS_FAIL if reasons else STATUS_PASS,
        reasons=reasons,
        stale=stale,
        latest=latest,
        history=history,
        baseline_pass_rate=baseline_pass,
        baseline_mean_score=baseline_score,
    )


def _tools(by_tool: dict[str, int]) -> str:
    """``tool×count, ...`` for a reason line."""
    return ", ".join(f"{tool}\u00d7{count}" for tool, count in by_tool.items()) or "-"


def format_verdict(verdict: TrendVerdict, *, report_only: bool = False) -> str:
    """Render a verdict as a compact table plus its reasons.

    Args:
        verdict: The verdict to render.
        report_only: Label a failed but fresh verdict ``FINDINGS``, not
            ``FAIL``, since it does not fail the check.

    Returns:
        The rendered text.
    """
    status = verdict.status.upper()
    if report_only and verdict.failed and not verdict.stale:
        status = "FINDINGS"
    lines = [f"── {verdict.dataset}: {status}"]
    rows = [*verdict.history, *([verdict.latest] if verdict.latest else [])]
    if rows:
        lines.append(
            f"  {'date':<17} {'sha':<8} {'model':<14} {'pass':>5} "
            f"{'score':>5} {'tokens':>11} {'gating':>6} {'recovered':>9}"
        )
        for s in rows:
            tokens = (
                s.total_input_tokens
                + s.total_output_tokens
                + s.total_cache_read_input_tokens
                + s.total_cache_write_input_tokens
            )
            lines.append(
                f"  {s.run_at:%Y-%m-%d %H:%M}  {s.git_sha[:8]:<8} "
                f"{s.model_name[:14]:<14} {s.pass_rate:>5.0%} "
                f"{s.mean_score:>5.2f} {tokens:>11,} "
                f"{s.gating_tool_failure_runs:>6} {s.recovered_tool_failure_count:>9}"
            )
    if verdict.baseline_mean_score is not None:
        lines.append(
            f"  baseline (median of {len(verdict.history)}): "
            f"pass {verdict.baseline_pass_rate:.0%}, "
            f"score {verdict.baseline_mean_score:.2f}"
        )
    lines.extend(f"  - {reason}" for reason in verdict.reasons)
    return "\n".join(lines)


def _hours(delta: timedelta) -> int:
    return int(delta.total_seconds() // 3600)
