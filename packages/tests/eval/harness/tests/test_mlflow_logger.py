"""Tests for MLflow eval-run logging.

Focus: the run is logged with a *full* JSON artifact (the complete EvalRun
dump), not just the truncated per-scenario summary table. The k8s job writes
--save-baseline only to its ephemeral pod filesystem, so this S3-backed
artifact is the durable copy of a run's full detail.
"""

from __future__ import annotations

import json
import sys
import types
from unittest.mock import MagicMock

import pytest

from packages.tests.eval.harness.mlflow_logger import EvalMLflowLogger
from packages.tests.eval.harness.results.models import (
    EvalResult,
    EvalRun,
    JudgeScore,
    ToolFailure,
)


@pytest.fixture
def mlflow(monkeypatch):
    """A mocked ``mlflow`` module; yields it for asserting on logged calls."""
    module = MagicMock()
    run_ctx = MagicMock()
    run_ctx.info.run_id = "mlflow-abc"
    module.start_run.return_value.__enter__.return_value = run_ctx
    # _log_traces does `from mlflow.entities import SpanType`
    entities = types.ModuleType("mlflow.entities")
    entities.SpanType = MagicMock()
    monkeypatch.setitem(sys.modules, "mlflow", module)
    monkeypatch.setitem(sys.modules, "mlflow.entities", entities)
    # Native-trace logging pulls deeper mlflow internals; out of scope here.
    monkeypatch.setattr(
        EvalMLflowLogger, "_log_traces", staticmethod(lambda *a, **k: None)
    )
    yield module


def _log(run: EvalRun) -> str | None:
    logger = EvalMLflowLogger(tracking_uri="http://localhost:5000")
    logger._initialized = True  # skip real init
    return logger.log_run(run)


def _make_run() -> EvalRun:
    return EvalRun(
        run_id="run-1",
        timestamp="2026-07-07T03:00:00+00:00",
        model_id="us.anthropic.claude-sonnet-4-5",
        model_name="sonnet-4.6",
        dataset="golden",
        config={"mode": "chat", "live": True},
        results=[
            EvalResult(
                scenario_id="s1",
                model_id="m",
                answer="a" * 2000,
                tool_calls=[{"name": "RunSQLQuery", "status": "complete"}],
                tool_names=["RunSQLQuery"],
                input_tokens=59505,
                output_tokens=951,
                composite_score=4.0,
                passed=True,
                scores=[JudgeScore(judge_name="llm", overall=4.0, reasoning="x" * 500)],
                diagnostics=["INFRA: tool X failed (environmental)"],
            )
        ],
    )


def test_log_run_writes_full_json_artifact(mlflow):
    result_id = _log(_make_run())

    assert result_id == "mlflow-abc"

    # Find the full-run artifact call among log_text invocations.
    full_calls = [
        c
        for c in mlflow.log_text.call_args_list
        if c.kwargs.get("artifact_file") == "eval_results/run_full.json"
    ]
    assert len(full_calls) == 1, "expected one full-run JSON artifact"

    payload = full_calls[0].kwargs.get("text") or full_calls[0].args[0]
    loaded = EvalRun.model_validate_json(payload)
    # Full fidelity: untruncated answer, tool_calls, diagnostics all present.
    assert loaded.results[0].answer == "a" * 2000
    assert loaded.results[0].tool_calls == [
        {"name": "RunSQLQuery", "status": "complete"}
    ]
    assert loaded.results[0].diagnostics == ["INFRA: tool X failed (environmental)"]
    # And it round-trips as valid JSON.
    assert json.loads(payload)["dataset"] == "golden"


def test_log_run_logs_tool_failure_metrics(mlflow):
    run = _make_run()
    run.results[0].tool_failures = [
        ToolFailure(tool="roots-geospatial-location_Geocode", failure_class="INFRA"),
        ToolFailure(
            tool="roots-platform-analytics_RunSQLQuery",
            failure_class="TOOL",
            recovered=True,
        ),
    ]

    _log(run)

    # The run-level aggregates are the call that carries mean_score.
    (metrics,) = [
        c.args[0]
        for c in mlflow.log_metrics.call_args_list
        if c.args and "mean_score" in c.args[0]
    ]
    assert metrics["runs_with_tool_failures"] == 1.0
    assert metrics["tool_failure_count"] == 2.0
    assert metrics["gating_tool_failure_runs"] == 1.0
    assert metrics["recovered_tool_failure_count"] == 1.0
