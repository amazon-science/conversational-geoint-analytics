"""Statistical comparison between eval runs or baselines.

Uses Welch's t-test for score differences with configurable thresholds.
"""

from __future__ import annotations

import math

from pydantic import BaseModel, Field

from packages.tests.eval.harness.results.models import Baseline, EvalRun


class ComparisonResult(BaseModel):
    """Result of comparing two eval runs."""

    baseline_name: str
    current_name: str
    pass_rate_delta: float
    mean_score_delta: float
    cost_delta: float
    latency_delta_ms: int
    t_statistic: float | None = None
    p_value: float | None = None
    significant: bool = False
    scenario_deltas: dict[str, float] | None = Field(default=None)

    @property
    def improved(self) -> bool:
        return self.mean_score_delta > 0

    @property
    def regressed(self) -> bool:
        return self.mean_score_delta < -0.5 and (
            self.significant or self.p_value is None
        )


def compare_runs(baseline: EvalRun, current: EvalRun) -> ComparisonResult:
    """Compare two eval runs and compute deltas."""
    pass_rate_delta = current.pass_rate - baseline.pass_rate
    mean_score_delta = current.mean_score - baseline.mean_score
    cost_delta = current.total_cost_usd - baseline.total_cost_usd
    latency_delta = current.total_duration_ms - baseline.total_duration_ms

    # Per-scenario comparison
    baseline_scores = {r.scenario_id: r.composite_score for r in baseline.results}
    current_scores = {r.scenario_id: r.composite_score for r in current.results}
    common_scenarios = set(baseline_scores.keys()) & set(current_scores.keys())

    scenario_deltas = {
        sid: current_scores[sid] - baseline_scores[sid] for sid in common_scenarios
    }

    # Welch's t-test if we have enough data points
    t_stat, p_val, sig = _welch_t_test(
        list(baseline_scores.values()), list(current_scores.values())
    )

    return ComparisonResult(
        baseline_name=baseline.model_name,
        current_name=current.model_name,
        pass_rate_delta=pass_rate_delta,
        mean_score_delta=mean_score_delta,
        cost_delta=cost_delta,
        latency_delta_ms=latency_delta,
        t_statistic=t_stat,
        p_value=p_val,
        significant=sig,
        scenario_deltas=scenario_deltas,
    )


def compare_baselines(baseline: Baseline, current: Baseline) -> ComparisonResult:
    """Compare two named baselines."""
    result = compare_runs(baseline.run, current.run)
    result.baseline_name = baseline.name
    result.current_name = current.name
    return result


def format_comparison(result: ComparisonResult) -> str:
    """Format comparison result as a readable report."""
    lines = [
        "",
        "=" * 60,
        f"Comparison: {result.baseline_name} vs {result.current_name}",
        "=" * 60,
        f"  Pass rate:   {result.pass_rate_delta:+.1%}",
        f"  Mean score:  {result.mean_score_delta:+.2f}",
        f"  Cost:        ${result.cost_delta:+.4f}",
        f"  Latency:     {result.latency_delta_ms:+d}ms",
    ]

    if result.t_statistic is not None:
        lines.append(f"  t-statistic: {result.t_statistic:.3f}")
        lines.append(f"  p-value:     {result.p_value:.4f}")
        lines.append(f"  Significant: {'YES' if result.significant else 'no'}")

    if result.regressed:
        lines.append("\n  !! REGRESSION DETECTED !!")
    elif result.improved:
        lines.append("\n  ++ IMPROVEMENT ++")

    if result.scenario_deltas:
        regressions = {k: v for k, v in result.scenario_deltas.items() if v < -0.5}
        if regressions:
            lines.append("\n  Regressions:")
            for sid, delta in sorted(regressions.items(), key=lambda x: x[1]):
                lines.append(f"    {sid}: {delta:+.2f}")

    lines.append("=" * 60)
    return "\n".join(lines)


def _welch_t_test(
    a: list[float], b: list[float], alpha: float = 0.05
) -> tuple[float | None, float | None, bool]:
    """Welch's t-test for unequal variances.

    Returns (t_statistic, p_value, is_significant).
    Returns (None, None, False) if sample too small.
    """
    n_a, n_b = len(a), len(b)
    if n_a < 3 or n_b < 3:
        return None, None, False

    mean_a = sum(a) / n_a
    mean_b = sum(b) / n_b
    var_a = sum((x - mean_a) ** 2 for x in a) / (n_a - 1)
    var_b = sum((x - mean_b) ** 2 for x in b) / (n_b - 1)

    if var_a == 0 and var_b == 0:
        return 0.0, 1.0, False

    se = math.sqrt(var_a / n_a + var_b / n_b)
    if se == 0:
        return 0.0, 1.0, False

    t_stat = (mean_a - mean_b) / se

    # Welch-Satterthwaite degrees of freedom
    num = (var_a / n_a + var_b / n_b) ** 2
    denom = (var_a / n_a) ** 2 / (n_a - 1) + (var_b / n_b) ** 2 / (n_b - 1)
    df = num / denom if denom > 0 else 1.0

    # Approximate p-value using t-distribution CDF (simplified)
    p_value = _approx_t_p_value(abs(t_stat), df)

    return t_stat, p_value, p_value < alpha


def _approx_t_p_value(t: float, df: float) -> float:
    """Approximate two-tailed p-value for t-distribution.

    Uses the approximation from Abramowitz & Stegun for large df.
    """
    if df <= 0:
        return 1.0
    # For large df, t approaches normal
    x = t * (1 - 1 / (4 * df)) / math.sqrt(1 + t**2 / (2 * df))
    # Normal CDF approximation
    p = 0.5 * math.erfc(x / math.sqrt(2))
    return 2 * p  # Two-tailed
