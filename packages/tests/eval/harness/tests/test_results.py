"""Tests for results models, store, and comparison."""

import uuid
from datetime import datetime, timezone

import pytest

from packages.tests.eval.harness.results.comparison import compare_runs
from packages.tests.eval.harness.results.models import (
    EvalResult,
    EvalRun,
)
from packages.tests.eval.harness.results.store import (
    list_runs,
    load_run,
    save_run,
)
from packages.tests.eval.harness.token_usage import (
    ROLE_EVAL_AGENT,
    ROLE_JUDGE,
    TokenUsageRollup,
)


def _make_run(model: str = "sonnet-4.6", scores: list[float] | None = None) -> EvalRun:
    """Helper to create a test run."""
    if scores is None:
        scores = [3.0, 4.0, 5.0]
    results = [
        EvalResult(
            scenario_id=f"s{i}",
            model_id="test",
            model_name=model,
            composite_score=score,
            passed=score >= 3.0,
            duration_ms=1000 + i * 100,
            input_tokens=500,
            output_tokens=200,
        )
        for i, score in enumerate(scores)
    ]
    return EvalRun(
        run_id=str(uuid.uuid4()),
        timestamp=datetime.now(timezone.utc).isoformat(),
        model_id="test-model-id",
        model_name=model,
        dataset="test_dataset",
        results=results,
    )


class TestEvalRunProperties:
    def test_pass_rate(self):
        run = _make_run(scores=[5.0, 4.0, 2.0, 1.0])
        assert run.pass_rate == 0.5

    def test_mean_score(self):
        run = _make_run(scores=[3.0, 4.0, 5.0])
        assert run.mean_score == 4.0

    def test_empty_run(self):
        run = EvalRun(
            run_id="x",
            timestamp="2026-01-01",
            model_id="x",
            model_name="x",
            dataset="x",
        )
        assert run.pass_rate == 0.0
        assert run.mean_score == 0.0


class TestResultSerialization:
    def test_roundtrip(self, tmp_path, monkeypatch):
        import packages.tests.eval.harness.results.store as store_mod

        # Override _resolve_paths to use tmp_path
        monkeypatch.setattr(
            store_mod,
            "_resolve_paths",
            lambda: (tmp_path / "runs", tmp_path / "index.json"),
        )
        (tmp_path / "runs").mkdir(parents=True, exist_ok=True)

        run = _make_run()
        filepath = save_run(run)
        assert filepath.exists()

        loaded = load_run(filepath)
        assert loaded.run_id == run.run_id
        assert loaded.model_name == run.model_name
        assert len(loaded.results) == len(run.results)

        entries = list_runs()
        assert len(entries) == 1
        assert entries[0].run_id == run.run_id
        assert entries[0].input_tokens == 1500
        assert entries[0].output_tokens == 600

    def test_structured_token_rollups_roundtrip(self, tmp_path, monkeypatch):
        import packages.tests.eval.harness.results.store as store_mod

        monkeypatch.setattr(
            store_mod,
            "_resolve_paths",
            lambda: (tmp_path / "runs", tmp_path / "index.json"),
        )
        (tmp_path / "runs").mkdir(parents=True, exist_ok=True)

        result = EvalResult(
            scenario_id="s1",
            model_id="us.anthropic.claude-sonnet-4-6",
            model_name="sonnet-4.6",
            input_tokens=140,
            output_tokens=45,
            usage_rollups=[
                TokenUsageRollup(
                    role=ROLE_EVAL_AGENT,
                    model_name="sonnet-4.6",
                    model_id="us.anthropic.claude-sonnet-4-6",
                    input_tokens=100,
                    output_tokens=30,
                ),
                TokenUsageRollup(
                    role=ROLE_JUDGE,
                    model_name="sonnet-4.6",
                    model_id="us.anthropic.claude-sonnet-4-6",
                    input_tokens=40,
                    output_tokens=15,
                ),
            ],
        )
        run = EvalRun(
            run_id="run-token",
            timestamp="2026-01-01T00:00:00+00:00",
            model_id="us.anthropic.claude-sonnet-4-6",
            model_name="sonnet-4.6",
            dataset="test_dataset",
            results=[result],
            usage_rollups=result.usage_rollups,
        )

        loaded = load_run(save_run(run))
        assert loaded.total_input_tokens == 140
        assert loaded.total_output_tokens == 45
        assert {r.role for r in loaded.usage_rollups} == {ROLE_EVAL_AGENT, ROLE_JUDGE}
        assert loaded.results[0].cost_usd == pytest.approx(0.00075)


class TestComparison:
    def test_improvement_detected(self):
        run_a = _make_run("model-a", scores=[2.0, 2.5, 3.0])
        run_b = _make_run("model-b", scores=[4.0, 4.5, 5.0])
        result = compare_runs(run_a, run_b)
        assert result.improved
        assert result.mean_score_delta > 0
        assert result.pass_rate_delta > 0

    def test_regression_detected(self):
        run_a = _make_run("model-a", scores=[4.0, 4.5, 5.0])
        run_b = _make_run("model-b", scores=[1.0, 1.5, 2.0])
        result = compare_runs(run_a, run_b)
        assert result.regressed
        assert result.mean_score_delta < 0

    def test_same_scores_no_significance(self):
        run_a = _make_run("model-a", scores=[3.0, 3.0, 3.0])
        run_b = _make_run("model-b", scores=[3.0, 3.0, 3.0])
        result = compare_runs(run_a, run_b)
        assert not result.improved
        assert not result.regressed
