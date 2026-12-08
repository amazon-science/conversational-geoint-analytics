"""Tests for the scheduled-sweep freshness and regression check."""

import argparse
from datetime import datetime, timedelta, timezone

import pytest

from packages.tests.eval.harness.results.export import EvalRunSummary
from packages.tests.eval.harness.results.trend import (
    STATUS_FAIL,
    STATUS_INSUFFICIENT,
    STATUS_PASS,
    TrendThresholds,
    evaluate_trend,
    format_verdict,
)

NOW = datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def thresholds():
    yield TrendThresholds(
        max_age=timedelta(hours=96),
        window=4,
        max_score_drop=0.5,
        max_pass_rate_drop=0.15,
    )


def _summary(
    days_ago: float,
    mean_score: float = 4.0,
    pass_rate: float = 0.8,
    model_name: str = "sonnet-4.6",
    tool_failures_by_tool: dict[str, int] | None = None,
    recovered_by_tool: dict[str, int] | None = None,
    now: datetime = NOW,
) -> EvalRunSummary:
    """``tool_failures_by_tool`` are gating failures; ``recovered_by_tool`` not."""
    ts = now - timedelta(days=days_ago)
    by_tool = tool_failures_by_tool or {}
    recovered = recovered_by_tool or {}
    return EvalRunSummary(
        run_id=f"run-{days_ago}-{model_name}",
        timestamp=ts.isoformat(),
        dataset="golden",
        model_name=model_name,
        model_id="m-id",
        total_results=10,
        unique_scenarios=10,
        pass_rate=pass_rate,
        mean_score=mean_score,
        flaky_scenario_count=0,
        total_input_tokens=1000,
        total_output_tokens=10,
        total_cost_usd=0.0,
        total_duration_ms=1000,
        git_sha="abcdef0123456789",
        runs_with_tool_failures=sum(by_tool.values()) + sum(recovered.values()),
        tool_failure_count=sum(by_tool.values()) + sum(recovered.values()),
        tool_failures_by_tool={**recovered, **by_tool},
        gating_tool_failure_runs=sum(by_tool.values()),
        gating_tool_failures_by_tool=by_tool,
        recovered_tool_failure_count=sum(recovered.values()),
        recovered_tool_failures_by_tool=recovered,
    )


def _trend_args(**overrides: object) -> argparse.Namespace:
    """``trend-check`` arguments at their CLI defaults, plus ``overrides``."""
    values: dict[str, object] = {
        "s3": "s3://bucket",
        "dataset": ["golden"],
        "max_age_hours": 96.0,
        "lookback_days": 30.0,
        "window": 4,
        "max_score_drop": 0.5,
        "max_pass_rate_drop": 0.15,
        "max_tool_failure_runs": 0,
        "recovered_tool_failure_slack": 3,
        "report_only": False,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def _history(*scores: float) -> list[EvalRunSummary]:
    """Prior runs, oldest first, 3.5 days apart, ending 3.5 days ago."""
    n = len(scores)
    return [_summary(3.5 * (n - i), mean_score=s) for i, s in enumerate(scores)]


class TestFreshness:
    def test_no_summaries_fails(self, thresholds):
        verdict = evaluate_trend("golden", [], thresholds, NOW)

        assert verdict.status == STATUS_FAIL
        assert "did not report" in verdict.reasons[0]

    def test_stale_newest_run_fails(self, thresholds):
        summaries = [_summary(10), _summary(7), _summary(5)]

        verdict = evaluate_trend("golden", summaries, thresholds, NOW)

        assert verdict.status == STATUS_FAIL
        assert any("did not report" in r for r in verdict.reasons)

    def test_stale_with_insufficient_history_still_fails(self, thresholds):
        verdict = evaluate_trend("golden", [_summary(6)], thresholds, NOW)

        assert verdict.status == STATUS_FAIL
        assert verdict.stale

    def test_missing_and_stale_runs_are_marked_stale(self, thresholds):
        missing = evaluate_trend("golden", [], thresholds, NOW)
        old = evaluate_trend("golden", [_summary(10), _summary(7)], thresholds, NOW)

        assert missing.stale
        assert old.stale

    def test_fresh_regression_is_not_stale(self, thresholds):
        summaries = [*_history(4.0, 4.0, 4.0), _summary(0.4, mean_score=3.0)]

        verdict = evaluate_trend("golden", summaries, thresholds, NOW)

        assert verdict.status == STATUS_FAIL
        assert not verdict.stale


class TestRegression:
    def test_within_threshold_passes(self, thresholds):
        summaries = [*_history(4.0, 4.1, 3.9, 4.0), _summary(0.4, mean_score=3.7)]

        verdict = evaluate_trend("golden", summaries, thresholds, NOW)

        assert verdict.status == STATUS_PASS
        assert verdict.baseline_mean_score == pytest.approx(4.0)
        assert len(verdict.history) == 4

    def test_score_drop_beyond_threshold_fails(self, thresholds):
        summaries = [*_history(4.0, 4.1, 3.9, 4.0), _summary(0.4, mean_score=3.2)]

        verdict = evaluate_trend("golden", summaries, thresholds, NOW)

        assert verdict.status == STATUS_FAIL
        assert any("mean score dropped" in r for r in verdict.reasons)

    def test_pass_rate_drop_beyond_threshold_fails(self, thresholds):
        summaries = [*_history(4.0, 4.0, 4.0), _summary(0.4, pass_rate=0.5)]

        verdict = evaluate_trend("golden", summaries, thresholds, NOW)

        assert verdict.status == STATUS_FAIL
        assert any("pass rate dropped" in r for r in verdict.reasons)

    def test_median_resists_one_outlier(self, thresholds):
        summaries = [*_history(4.0, 1.0, 4.0, 4.0), _summary(0.4, mean_score=3.6)]

        verdict = evaluate_trend("golden", summaries, thresholds, NOW)

        assert verdict.status == STATUS_PASS

    def test_only_last_window_runs_form_baseline(self, thresholds):
        summaries = [
            *_history(1.0, 1.0, 4.0, 4.0, 4.0, 4.0),
            _summary(0.4, mean_score=3.2),
        ]

        verdict = evaluate_trend("golden", summaries, thresholds, NOW)

        assert len(verdict.history) == 4
        assert verdict.status == STATUS_FAIL

    def test_improvement_passes(self, thresholds):
        summaries = [*_history(3.0, 3.0, 3.0), _summary(0.4, mean_score=4.5)]

        verdict = evaluate_trend("golden", summaries, thresholds, NOW)

        assert verdict.status == STATUS_PASS


class TestHistory:
    def test_insufficient_history_passes(self, thresholds):
        summaries = [_summary(3.5), _summary(0.4, mean_score=1.0)]

        verdict = evaluate_trend("golden", summaries, thresholds, NOW)

        assert verdict.status == STATUS_INSUFFICIENT
        assert not verdict.failed
        assert "insufficient history" in verdict.reasons[0]

    def test_other_models_excluded_from_baseline(self, thresholds):
        summaries = [
            _summary(10, mean_score=1.0, model_name="opus-4.6"),
            _summary(7, mean_score=1.0, model_name="opus-4.6"),
            _summary(3.5, mean_score=1.0, model_name="opus-4.6"),
            _summary(0.4, mean_score=4.0),
        ]

        verdict = evaluate_trend("golden", summaries, thresholds, NOW)

        assert verdict.status == STATUS_INSUFFICIENT
        assert verdict.history == []

    def test_input_order_does_not_matter(self, thresholds):
        summaries = [_summary(0.4, mean_score=3.2), *_history(4.0, 4.0, 4.0)]

        verdict = evaluate_trend("golden", summaries, thresholds, NOW)

        assert verdict.latest.mean_score == 3.2
        assert verdict.status == STATUS_FAIL


class TestFormat:
    def test_table_includes_rows_and_reasons(self, thresholds):
        summaries = [*_history(4.0, 4.0, 4.0), _summary(0.4, mean_score=3.2)]

        text = format_verdict(evaluate_trend("golden", summaries, thresholds, NOW))

        assert text.startswith("── golden: FAIL")
        assert "abcdef01" in text
        assert "baseline (median of 3)" in text
        assert "mean score dropped" in text

    def test_missing_dataset_renders(self, thresholds):
        text = format_verdict(evaluate_trend("golden", [], thresholds, NOW))

        assert "did not report" in text

    def test_report_only_labels_fresh_failure_as_findings(self, thresholds):
        summaries = [*_history(4.0, 4.0, 4.0), _summary(0.4, mean_score=3.2)]
        verdict = evaluate_trend("golden", summaries, thresholds, NOW)

        text = format_verdict(verdict, report_only=True)

        assert text.startswith("── golden: FINDINGS")
        assert "mean score dropped" in text

    def test_report_only_keeps_stale_as_fail(self, thresholds):
        verdict = evaluate_trend("golden", [], thresholds, NOW)

        assert format_verdict(verdict, report_only=True).startswith("── golden: FAIL")


class TestTrendCheckCommand:
    def test_lookback_is_independent_of_max_age(self, monkeypatch) -> None:
        """A 12h freshness limit must not shrink the history window to 72h."""
        from packages.tests.eval.harness import cli
        from packages.tests.eval.harness.results import export

        seen: list[datetime] = []

        def fake_load(uri: str, dataset: str, since: datetime, **_: object) -> list:
            seen.append(since)
            # The command reads the real clock, so the runs must be fresh by it.
            now = datetime.now(timezone.utc)
            return [_summary(d, now=now) for d in (0.1, 3.6, 7.1, 10.6)]

        monkeypatch.setattr(export, "load_summaries", fake_load)
        cli.cmd_trend_check(_trend_args(max_age_hours=12.0))

        lookback = datetime.now(timezone.utc) - seen[0]
        assert timedelta(days=29.9) < lookback < timedelta(days=30.1)


class TestReportOnly:
    @staticmethod
    def _load(monkeypatch, summaries: list[EvalRunSummary]) -> None:
        from packages.tests.eval.harness.results import export

        monkeypatch.setattr(
            export, "load_summaries", lambda *_args, **_kwargs: summaries
        )

    @staticmethod
    def _regressed() -> list[EvalRunSummary]:
        """A fresh sweep whose score dropped and hit a gating tool failure."""
        now = datetime.now(timezone.utc)
        return [
            *(_summary(d, now=now) for d in (10.6, 7.1, 3.6)),
            _summary(
                0.1,
                mean_score=3.0,
                tool_failures_by_tool={"<unknown tool>": 2},
                now=now,
            ),
        ]

    def test_regression_fails_without_report_only(self, monkeypatch):
        from packages.tests.eval.harness import cli

        self._load(monkeypatch, self._regressed())

        with pytest.raises(SystemExit) as exc:
            cli.cmd_trend_check(_trend_args())

        assert exc.value.code == 1

    def test_regression_is_reported_not_failed(self, monkeypatch, capsys):
        from packages.tests.eval.harness import cli

        self._load(monkeypatch, self._regressed())

        cli.cmd_trend_check(_trend_args(report_only=True))

        out = capsys.readouterr().out
        assert "golden: FINDINGS" in out
        assert "mean score dropped" in out
        assert "<unknown tool>" in out
        assert "REPORTED FINDINGS" in out

    @pytest.mark.parametrize("days_ago", [None, 10.0])
    def test_missing_or_stale_sweep_still_fails(self, monkeypatch, days_ago):
        from packages.tests.eval.harness import cli

        now = datetime.now(timezone.utc)
        summaries = [] if days_ago is None else [_summary(days_ago, now=now)]
        self._load(monkeypatch, summaries)

        with pytest.raises(SystemExit) as exc:
            cli.cmd_trend_check(_trend_args(report_only=True))

        assert exc.value.code == 1

    def test_clean_sweep_passes(self, monkeypatch, capsys):
        from packages.tests.eval.harness import cli

        now = datetime.now(timezone.utc)
        self._load(monkeypatch, [_summary(d, now=now) for d in (10.6, 7.1, 3.6, 0.1)])

        cli.cmd_trend_check(_trend_args(report_only=True))

        assert "TREND CHECK PASSED" in capsys.readouterr().out


class TestToolFailures:
    def test_failing_tool_fails_even_without_history(self, thresholds):
        latest = _summary(
            0.1, tool_failures_by_tool={"roots-geospatial-location_Geocode": 1}
        )

        verdict = evaluate_trend("golden", [latest], thresholds, NOW)

        assert verdict.status == STATUS_FAIL
        assert verdict.reasons == [
            "gating tool failures (INFRA/CODE or unrecovered) in newest run: "
            "roots-geospatial-location_Geocode\u00d71 (1 scenario run(s); limit 0)"
        ]

    def test_failing_tool_fails_despite_healthy_scores(self, thresholds):
        history = _history(4.0, 4.0, 4.0)
        latest = _summary(
            0.1,
            mean_score=4.5,
            tool_failures_by_tool={"roots-geospatial-location_Geocode": 2},
        )

        verdict = evaluate_trend("golden", [*history, latest], thresholds, NOW)

        assert verdict.failed
        assert any(
            "roots-geospatial-location_Geocode\u00d72" in r for r in verdict.reasons
        )

    def test_limit_tolerates_up_to_n_runs(self, thresholds):
        relaxed = thresholds.model_copy(update={"max_tool_failure_runs": 2})
        latest = _summary(0.1, tool_failures_by_tool={"esri_ActiveHurricanes": 2})

        verdict = evaluate_trend("golden", [latest], relaxed, NOW)

        assert verdict.status == STATUS_INSUFFICIENT

    def test_only_the_newest_run_is_gated(self, thresholds):
        older = _summary(
            3.5, tool_failures_by_tool={"roots-geospatial-location_Geocode": 1}
        )
        latest = _summary(0.1)

        verdict = evaluate_trend("golden", [older, latest], thresholds, NOW)

        assert not verdict.failed

    def test_table_has_tool_failure_column(self, thresholds):
        latest = _summary(
            0.1, tool_failures_by_tool={"roots-geospatial-location_Geocode": 3}
        )

        text = format_verdict(evaluate_trend("golden", [latest], thresholds, NOW))

        assert "gating" in text and "recovered" in text
        row = next(line for line in text.splitlines() if "abcdef01" in line)
        assert row.split()[-2:] == ["3", "0"]


class TestRecoveredToolFailures:
    def test_recovered_only_does_not_trip_the_gating_rule(self, thresholds):
        latest = _summary(
            0.1, recovered_by_tool={"roots-geospatial-location_Geocode": 2}
        )

        verdict = evaluate_trend("golden", [latest], thresholds, NOW)

        assert verdict.status == STATUS_INSUFFICIENT

    def test_rise_within_slack_passes(self, thresholds):
        history = [
            _summary(3.5 * (i + 1), recovered_by_tool={"geo_Geocode": 1})
            for i in range(3)
        ]
        latest = _summary(0.1, recovered_by_tool={"geo_Geocode": 4})

        verdict = evaluate_trend("golden", [*history, latest], thresholds, NOW)

        assert verdict.status == STATUS_PASS

    def test_rise_beyond_slack_fails_and_names_tools(self, thresholds):
        history = [
            _summary(3.5 * (i + 1), recovered_by_tool={"geo_Geocode": 1})
            for i in range(3)
        ]
        latest = _summary(0.1, recovered_by_tool={"geo_Geocode": 5})

        verdict = evaluate_trend("golden", [*history, latest], thresholds, NOW)

        assert verdict.failed
        assert verdict.reasons == [
            "recovered tool failures rose: 5 vs median 1 (slack 3): geo_Geocode×5"
        ]

    def test_slack_rule_needs_history(self, thresholds):
        latest = _summary(0.1, recovered_by_tool={"geo_Geocode": 50})

        verdict = evaluate_trend("golden", [latest], thresholds, NOW)

        assert not verdict.failed
