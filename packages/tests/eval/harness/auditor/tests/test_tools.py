"""Tests for auditor live probe tooling."""

import pytest
import yaml

from packages.tests.eval.harness.auditor import tools
from packages.tests.eval.harness.auditor.models import AuditConfig
from packages.tests.eval.harness.results.models import (
    EvalResult,
    EvalRun,
    JudgeScore,
    RunIndexEntry,
)


def _index_entry(run_id: str, model_name: str, dataset: str) -> RunIndexEntry:
    return RunIndexEntry(
        run_id=run_id,
        timestamp="2026-01-01T00:00:00+00:00",
        model_name=model_name,
        dataset=dataset,
    )


def _eval_run(
    run_id: str, model_name: str, dataset: str, results: list[EvalResult]
) -> EvalRun:
    return EvalRun(
        run_id=run_id,
        timestamp="2026-01-01T00:00:00+00:00",
        model_id="model-id",
        model_name=model_name,
        dataset=dataset,
        results=results,
    )


def _eval_result(
    scenario_id: str,
    score: float,
    *,
    passed: bool = False,
    tool_count: int = 1,
) -> EvalResult:
    return EvalResult(
        scenario_id=scenario_id,
        model_id="model-id",
        composite_score=score,
        passed=passed,
        tool_calls=[{"name": f"tool-{idx}"} for idx in range(tool_count)],
    )


def _patch_past_runs(monkeypatch, runs: dict[str, EvalRun]) -> None:
    from packages.tests.eval.harness.results import store as results_store

    entries = [
        _index_entry(run.run_id, run.model_name, run.dataset) for run in runs.values()
    ]
    monkeypatch.setattr(results_store, "list_runs", lambda: entries)
    monkeypatch.setattr(results_store, "get_run", runs.get)


@pytest.mark.asyncio
async def test_get_past_results_filters_by_model_and_dataset(monkeypatch):
    runs = {
        "keep": _eval_run(
            "keep", "sonnet-4.6", "golden", [_eval_result("s-keep", 2.0)]
        ),
        "wrong-model": _eval_run(
            "wrong-model", "opus-4.6", "golden", [_eval_result("s-model", 2.0)]
        ),
        "wrong-dataset": _eval_run(
            "wrong-dataset", "sonnet-4.6", "spatial", [_eval_result("s-data", 2.0)]
        ),
    }
    _patch_past_runs(monkeypatch, runs)

    results = await tools.get_past_results(
        model_filter="sonnet", dataset_filter="gold", score_below=3.0
    )

    assert [run["run_id"] for run in results] == ["keep"]
    assert results[0]["failures"] == [
        {"scenario_id": "s-keep", "score": 2.0, "tool_count": 1}
    ]


@pytest.mark.asyncio
async def test_get_past_results_keeps_failures_strictly_below_threshold(monkeypatch):
    runs = {
        "threshold": _eval_run(
            "threshold",
            "sonnet-4.6",
            "golden",
            [
                _eval_result("below", 2.99, tool_count=2),
                _eval_result("equal", 3.0),
                _eval_result("above", 3.01),
                _eval_result("passed-low", 1.0, passed=True),
            ],
        )
    }
    _patch_past_runs(monkeypatch, runs)

    results = await tools.get_past_results(score_below=3.0)

    assert len(results) == 1
    assert results[0]["failures"] == [
        {"scenario_id": "below", "score": 2.99, "tool_count": 2}
    ]


@pytest.mark.asyncio
async def test_get_past_results_score_none_includes_runs_without_failures(monkeypatch):
    runs = {
        "all-pass": _eval_run(
            "all-pass",
            "sonnet-4.6",
            "golden",
            [_eval_result("passed", 5.0, passed=True)],
        )
    }
    _patch_past_runs(monkeypatch, runs)

    results = await tools.get_past_results(score_below=None)

    assert [run["run_id"] for run in results] == ["all-pass"]
    assert results[0]["failures"] == []


@pytest.mark.asyncio
async def test_get_past_results_caps_failures_at_twenty(monkeypatch):
    runs = {
        "many-failures": _eval_run(
            "many-failures",
            "sonnet-4.6",
            "golden",
            [_eval_result(f"s-{idx}", 1.0) for idx in range(25)],
        )
    }
    _patch_past_runs(monkeypatch, runs)

    results = await tools.get_past_results(score_below=3.0)

    failures = results[0]["failures"]
    assert len(failures) == 20
    assert failures[0]["scenario_id"] == "s-0"
    assert failures[-1]["scenario_id"] == "s-19"


@pytest.mark.asyncio
async def test_run_probe_uses_target_model_for_live_target_and_judge_model_for_judge(
    monkeypatch,
):
    captured = {}

    async def fake_evaluate_scenario_live(**kwargs):
        captured["live_kwargs"] = kwargs
        return EvalResult(
            scenario_id=kwargs["scenario"].id,
            model_id=kwargs["model_id"],
            model_name=kwargs["canonical_model"],
            agent_id="eval-chat-sonnet",
            answer="The answer",
            duration_ms=1000,
            trace_id="trace-1",
        )

    class FakeLLMJudge:
        def __init__(self, model_id: str):
            captured["judge_model_id"] = model_id

        async def score(self, _scenario, eval_result):
            captured["judge_eval_model_id"] = eval_result.model_id
            return JudgeScore(judge_name="llm", overall=5.0, passed=True)

    async def fake_get_auth_token():
        return "token"

    monkeypatch.setattr(tools, "_evaluate_scenario_live", fake_evaluate_scenario_live)
    monkeypatch.setattr(tools, "LLMJudge", FakeLLMJudge)
    monkeypatch.setattr(tools, "get_auth_token", fake_get_auth_token)
    monkeypatch.setattr(
        tools,
        "save_probe_trace",
        lambda probe: captured.setdefault("saved_probe", probe),
    )

    config = AuditConfig(
        target_model="sonnet-4.6",
        judge_model="opus-4.6",
        target_agent_id="chat",
        cleanup_agents_on_completion=True,
        eval_agent_run_id="audit-123",
    )

    probe = await tools.run_probe("Find vessel detections", config)

    assert captured["live_kwargs"]["model_id"] == "us.anthropic.claude-sonnet-4-6"
    assert captured["live_kwargs"]["canonical_model"] == "sonnet-4.6"
    assert captured["live_kwargs"]["eval_agent_run_id"] == "audit-123"
    assert captured["live_kwargs"]["cleanup_agents_on_completion"] is True
    assert (
        captured["live_kwargs"]["cleanup_agent_ids"]
        is config.eval_agent_ids_for_cleanup
    )
    assert captured["judge_model_id"] == "opus-4.6"
    assert captured["judge_eval_model_id"] == "us.anthropic.claude-sonnet-4-6"
    assert probe.agent_id == "eval-chat-sonnet"
    assert probe.model_id == "us.anthropic.claude-sonnet-4-6"
    assert captured["saved_probe"] == probe


@pytest.mark.asyncio
async def test_propose_scenario_creates_candidate_file(tmp_path):
    candidate_file = tmp_path / "candidate_scenarios.yaml"

    scenario = await tools.propose_scenario(
        query="Find vessels near ports",
        expected_tools=["discover_tools", "RunSQL"],
        keywords=["vessels", "ports"],
        rationale="Covers a confirmed tool-selection issue.",
        evidence_run_id="probe-123",
        candidate_file=str(candidate_file),
    )

    assert scenario["id"].startswith("candidate_")
    assert scenario["query"] == "Find vessels near ports"
    assert scenario["expected_tools"] == ["discover_tools", "RunSQL"]
    assert scenario["expected_output_keywords"] == ["vessels", "ports"]
    assert (
        scenario["metadata"]["rationale"] == "Covers a confirmed tool-selection issue."
    )
    assert scenario["metadata"]["evidence_run_id"] == "probe-123"
    assert scenario["metadata"]["proposed_at"]

    data = yaml.safe_load(candidate_file.read_text())
    assert data["name"] == "candidates"
    assert data["description"] == "Auditor-proposed scenarios pending promotion"
    assert data["scenarios"] == [scenario]


@pytest.mark.asyncio
async def test_propose_scenario_appends_without_clobbering_existing_candidates(
    tmp_path,
):
    candidate_file = tmp_path / "candidate_scenarios.yaml"
    existing_scenario = {
        "id": "candidate_existing",
        "name": "Existing",
        "query": "Existing query",
        "category": "auditor-proposed",
        "expected_tools": ["ExistingTool"],
        "expected_output_keywords": ["existing"],
        "metadata": {
            "rationale": "Already proposed.",
            "evidence_run_id": "probe-existing",
            "proposed_at": "2026-01-01T00:00:00+00:00",
        },
    }
    candidate_file.write_text(
        yaml.dump(
            {
                "name": "candidates",
                "description": "Auditor-proposed scenarios pending promotion",
                "scenarios": [existing_scenario],
            },
            default_flow_style=False,
            sort_keys=False,
        )
    )

    scenario = await tools.propose_scenario(
        query="Count seeded AIS ports",
        expected_tools=["ListWorkspaceDatasets"],
        keywords=["AIS", "ports"],
        rationale="Covers a seeded fixture regression.",
        evidence_run_id="probe-456",
        candidate_file=str(candidate_file),
    )

    assert scenario["id"].startswith("candidate_")
    assert scenario["query"] == "Count seeded AIS ports"
    assert scenario["expected_tools"] == ["ListWorkspaceDatasets"]
    assert scenario["expected_output_keywords"] == ["AIS", "ports"]
    assert scenario["metadata"]["rationale"] == "Covers a seeded fixture regression."
    assert scenario["metadata"]["evidence_run_id"] == "probe-456"

    data = yaml.safe_load(candidate_file.read_text())
    assert data["name"] == "candidates"
    assert data["description"] == "Auditor-proposed scenarios pending promotion"
    assert data["scenarios"] == [existing_scenario, scenario]


def _patch_probe_dependencies(
    monkeypatch, captured: dict, duration_ms: int, *, timed_out: bool = False
) -> None:
    async def fake_evaluate_scenario_live(**kwargs):
        captured["timeout"] = kwargs["timeout"]
        return EvalResult(
            scenario_id=kwargs["scenario"].id,
            model_id=kwargs["model_id"],
            model_name=kwargs["canonical_model"],
            answer="partial",
            duration_ms=duration_ms,
            trace_id="trace-1",
            timed_out=timed_out,
            errors=[f"Timeout after {kwargs['timeout']}s"] if timed_out else [],
        )

    class FakeLLMJudge:
        def __init__(self, model_id: str):
            pass

        async def score(self, _scenario, _eval_result):
            return JudgeScore(judge_name="llm", overall=3.0, passed=True)

    async def fake_get_auth_token():
        return "token"

    monkeypatch.setattr(tools, "_evaluate_scenario_live", fake_evaluate_scenario_live)
    monkeypatch.setattr(tools, "LLMJudge", FakeLLMJudge)
    monkeypatch.setattr(tools, "get_auth_token", fake_get_auth_token)
    monkeypatch.setattr(tools, "save_probe_trace", lambda probe: None)


class TestRunProbeTimeout:
    @pytest.mark.asyncio
    async def test_probe_waits_for_the_configured_timeout(self, monkeypatch):
        captured: dict = {}
        _patch_probe_dependencies(monkeypatch, captured, duration_ms=1_000)

        await tools.run_probe("q", AuditConfig(probe_timeout_s=900.0))

        assert captured["timeout"] == 900.0

    @pytest.mark.asyncio
    async def test_run_past_the_old_200s_cap_is_slow_not_timeout(self, monkeypatch):
        _patch_probe_dependencies(monkeypatch, {}, duration_ms=340_000)

        probe = await tools.run_probe("q", AuditConfig(probe_timeout_s=1740.0))

        assert "SLOW" in probe.tags
        assert "TIMEOUT" not in probe.tags

    @pytest.mark.asyncio
    async def test_run_completing_just_under_the_deadline_is_slow(self, monkeypatch):
        _patch_probe_dependencies(monkeypatch, {}, duration_ms=299_000)

        probe = await tools.run_probe("q", AuditConfig(probe_timeout_s=300.0))

        assert "SLOW" in probe.tags
        assert "TIMEOUT" not in probe.tags

    @pytest.mark.asyncio
    async def test_run_the_runner_timed_out_is_timeout(self, monkeypatch):
        _patch_probe_dependencies(monkeypatch, {}, duration_ms=120_000, timed_out=True)

        probe = await tools.run_probe("q", AuditConfig(probe_timeout_s=1740.0))

        assert "TIMEOUT" in probe.tags
        assert "SLOW" not in probe.tags
