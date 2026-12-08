"""Tests for seed-only re-audit and LLM comparison."""

from __future__ import annotations

import inspect
import json
from argparse import Namespace
from pathlib import Path

import pytest

from packages.tests.eval.harness.auditor import loop, reauditor
from packages.tests.eval.harness.auditor.models import (
    AuditBudget,
    AuditConfig,
    AuditRun,
    FindingClaim,
    ProbeRecord,
    ReauditComparison,
    SeedDefinition,
)
from packages.tests.eval.harness.auditor.reauditor import (
    LLMReauditComparator,
    build_comparison_bundle,
    compare_audits,
)


def _seed() -> SeedDefinition:
    return SeedDefinition(
        id="seed-a",
        name="Baseline Snapshot",
        description="Scenario from the baseline run.",
        auditor_goal="Investigate current behavior.",
        dimensions=["tool-selection", "synthesis-quality"],
    )


def _finding(
    finding_id: str,
    verdict: str = "CONFIRMED",
    *,
    seed_id: str = "seed-a",
    evidence_ids: list[str] | None = None,
    subject: str = "target",
) -> FindingClaim:
    return FindingClaim(
        finding_id=finding_id,
        seed_id=seed_id,
        dimensions=["tool-selection"],
        subject=subject,
        verdict=verdict,
        claim=f"claim for {finding_id}",
        focus_area=f"area {finding_id}",
        evidence_ids=evidence_ids or [],
        mechanism=f"evidence for {finding_id}",
    )


def _probe(
    probe_id: str,
    query: str = "show me the events",
    *,
    replay_of_probe_id: str = "",
) -> ProbeRecord:
    return ProbeRecord(
        probe_id=probe_id,
        query=query,
        mode="chat",
        execution_id=f"exec-{probe_id}",
        seed_id="seed-a",
        replay_of_probe_id=replay_of_probe_id,
        answer="answer text",
        tool_names=["RunSQL"],
        tool_calls=[{"name": "RunSQL", "status": "success"}],
        duration_ms=1234,
        judge_score={"overall": 2.0, "reasoning": "weak"},
        tags=["THRASH"],
        classifier_detail={"tool_count": 12},
        raw_events=[{"event": "tool", "name": "RunSQL"}],
    )


def _seed_run(
    audit_id: str,
    *,
    audit_mode: str = "seed",
    findings: list[FindingClaim] | None = None,
    probes: list[ProbeRecord] | None = None,
) -> AuditRun:
    return AuditRun(
        audit_id=audit_id,
        timestamp="2026-01-01_00-00-00",
        git_sha="abc123",
        git_branch="feature/test",
        audit_mode=audit_mode,
        seed_id="seed-a" if audit_mode == "seed" else "",
        seed=_seed() if audit_mode == "seed" else None,
        config=AuditConfig(),
        findings=findings or [],
        probes=probes or [],
        budget_consumed=AuditBudget(max_probes=7, probes_used=2),
    )


def _disable_mlflow(monkeypatch) -> None:
    class FakeMLflowLogger:
        def log_audit(self, _run):
            return ""

    monkeypatch.setattr(
        "packages.tests.eval.harness.mlflow_logger.EvalMLflowLogger",
        FakeMLflowLogger,
    )


def _response(payload: dict | str) -> dict:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return {
        "output": {"message": {"content": [{"text": text}]}},
        "usage": {"inputTokens": 10, "outputTokens": 5},
    }


def test_llm_comparator_populates_deltas_counts_and_current_status(monkeypatch):
    baseline = _seed_run(
        "base",
        findings=[_finding("base-fixed", evidence_ids=["bp1"])],
        probes=[_probe("bp1")],
    )
    current = _seed_run(
        "current",
        findings=[_finding("current-fixed", "REFUTED", evidence_ids=["cp1"])],
        probes=[_probe("cp1", replay_of_probe_id="bp1")],
    )

    monkeypatch.setattr(
        LLMReauditComparator,
        "_invoke_bedrock",
        lambda self, *_args, **_kwargs: _response({
            "verdict": "IMPROVED",
            "summary": "The old issue appears fixed.",
            "comparison_reasoning": "The replay now succeeds.",
            "deltas": [
                {
                    "status": "FIXED",
                    "focus_area": "tool path",
                    "baseline_finding_ids": ["base-fixed"],
                    "current_finding_ids": ["current-fixed"],
                    "baseline_probe_ids": ["bp1"],
                    "current_probe_ids": ["cp1"],
                    "confidence": 0.82,
                    "reason": "Current evidence refutes the prior weakness.",
                }
            ],
        }),
    )

    comparison = compare_audits(baseline, current, model_id="sonnet-4.6")

    assert comparison.verdict == "IMPROVED"
    assert comparison.fixed_count == 1
    assert comparison.still_broken_count == 0
    assert comparison.deltas[0].baseline_finding_ids == ["base-fixed"]
    assert comparison.deltas[0].current_finding_ids == ["current-fixed"]
    assert comparison.deltas[0].baseline_finding_id == "base-fixed"
    assert comparison.deltas[0].current_finding_id == "current-fixed"
    assert comparison.deltas[0].subject == "target"
    assert comparison.deltas[0].confidence == 0.82
    assert current.findings[0].reaudit_status == "FIXED"
    assert current.findings[0].baseline_finding_id == "base-fixed"


def test_llm_comparator_excludes_non_target_deltas_from_counts(monkeypatch):
    baseline = _seed_run(
        "base",
        findings=[_finding("base-harness", evidence_ids=["bp1"], subject="harness")],
        probes=[_probe("bp1")],
    )
    current = _seed_run(
        "current",
        findings=[
            _finding(
                "current-harness",
                evidence_ids=["cp1"],
                subject="harness",
            )
        ],
        probes=[_probe("cp1", replay_of_probe_id="bp1")],
    )

    monkeypatch.setattr(
        LLMReauditComparator,
        "_invoke_bedrock",
        lambda self, *_args, **_kwargs: _response({
            "verdict": "REGRESSED",
            "summary": "Harness issue remained.",
            "deltas": [
                {
                    "status": "REGRESSED",
                    "subject": "harness",
                    "baseline_finding_ids": ["base-harness"],
                    "current_finding_ids": ["current-harness"],
                }
            ],
        }),
    )

    comparison = compare_audits(baseline, current, model_id="sonnet-4.6")

    assert comparison.deltas[0].subject == "harness"
    assert comparison.regressed_count == 0
    assert current.findings[0].reaudit_status == "REGRESSED"


def test_llm_comparator_retries_malformed_json(monkeypatch):
    calls = []

    def fake_invoke(self, *_args, **_kwargs):
        calls.append(1)
        if len(calls) == 1:
            return _response("not json")
        return _response({"verdict": "UNCHANGED", "summary": "ok", "deltas": []})

    monkeypatch.setattr(LLMReauditComparator, "_invoke_bedrock", fake_invoke)

    comparison = compare_audits(_seed_run("base"), _seed_run("current"))

    assert len(calls) == 2
    assert comparison.verdict == "UNCHANGED"
    assert comparison.raw_comparator_response == json.dumps({
        "verdict": "UNCHANGED",
        "summary": "ok",
        "deltas": [],
    })


def test_llm_comparator_records_unknown_after_repeated_parse_failure(monkeypatch):
    monkeypatch.setattr(
        LLMReauditComparator,
        "_invoke_bedrock",
        lambda self, *_args, **_kwargs: _response("still not json"),
    )

    comparison = compare_audits(_seed_run("base"), _seed_run("current"))

    assert comparison.verdict == "UNKNOWN"
    assert "Comparator failed" in comparison.summary
    assert comparison.raw_comparator_response == "still not json"


class _RecordingConverseClient:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def converse(self, **kwargs) -> dict:
        self.calls.append(kwargs)
        return _response({"verdict": "UNCHANGED", "summary": "ok", "deltas": []})


def test_llm_comparator_omits_temperature_from_inference_config():
    # Sonnet 5.5 (the default comparator model) rejects ``temperature`` with
    # ValidationException "`temperature` is deprecated for this model".
    client = _RecordingConverseClient()
    comparator = LLMReauditComparator()
    comparator._client = client

    comparator.compare(_seed_run("base"), _seed_run("current"))

    assert client.calls
    for call in client.calls:
        assert "temperature" not in call["inferenceConfig"]


def test_comparison_bundle_includes_replay_lineage_and_trace_excerpt():
    baseline = _seed_run(
        "base", findings=[_finding("bf", evidence_ids=["bp"])], probes=[_probe("bp")]
    )
    current = _seed_run("current", probes=[_probe("cp", replay_of_probe_id="bp")])

    bundle = build_comparison_bundle(baseline, current)

    current_probe = bundle["current"]["probes"][0]
    baseline_finding = bundle["baseline"]["findings"][0]
    assert current_probe["replay_of_probe_id"] == "bp"
    assert current_probe["trace_excerpt"]
    assert baseline_finding["evidence_probes"][0]["probe_id"] == "bp"


def test_comparison_bundle_keeps_non_target_findings_out_of_regression_findings():
    baseline = _seed_run(
        "base",
        findings=[
            _finding("target", evidence_ids=["bp"]),
            _finding("harness", evidence_ids=["bp"], subject="harness"),
        ],
        probes=[_probe("bp")],
    )

    bundle = build_comparison_bundle(baseline, _seed_run("current"))

    assert [f["finding_id"] for f in bundle["baseline"]["findings"]] == ["target"]
    assert bundle["baseline"]["non_target_findings"][0]["finding_id"] == "harness"
    assert bundle["baseline"]["non_target_findings"][0]["subject"] == "harness"


def test_reauditor_has_no_deterministic_string_matching():
    source = inspect.getsource(reauditor)

    assert "_normalize" not in source
    assert "baseline_by_key" not in source
    assert "focus_area or finding.claim" not in source


def test_cmd_reaudit_dispatches_seed_budget_and_gates_regressions(monkeypatch):
    from packages.tests.eval.harness import cli

    comparison = ReauditComparison(
        baseline_audit_id="base",
        current_audit_id="current",
        verdict="REGRESSED",
        regressed_count=1,
    )
    run = _seed_run("current")
    run.reaudit_comparison = comparison
    captured = {}

    def fake_run_reaudit(**kwargs):
        captured.update(kwargs)
        return run

    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.orchestrator.run_reaudit",
        fake_run_reaudit,
    )

    args = Namespace(
        audit_id="base",
        budget=3,
        mode="chat",
        agent_id="chat",
        interactive=False,
        target_model="sonnet-4.6",
        auditor_model="opus-4.6",
        judge_model="nova-pro",
        fail_on_regression=False,
    )

    cli.cmd_reaudit(args)

    assert captured["baseline_audit_id"] == "base"
    assert captured["budget"] == 3
    assert captured["target_model"] == "sonnet-4.6"
    assert captured["auditor_model"] == "opus-4.6"
    assert captured["judge_model"] == "nova-pro"
    assert "lenses" not in captured
    assert "budget_per_lens" not in captured

    args.fail_on_regression = True
    with pytest.raises(SystemExit) as exc:
        cli.cmd_reaudit(args)
    assert exc.value.code == 2


def test_run_reaudit_rejects_lens_baselines(monkeypatch):
    from packages.tests.eval.harness.auditor.orchestrator import run_reaudit

    baseline = _seed_run("lens-base", audit_mode="lens")
    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.orchestrator.load_audit_run",
        lambda _audit_id: baseline,
    )

    with pytest.raises(ValueError, match="Lens re-audit has been removed"):
        run_reaudit("lens-base")


def test_run_reaudit_uses_seed_snapshot_and_baseline_budget(monkeypatch):
    from packages.tests.eval.harness.auditor.orchestrator import run_reaudit

    baseline = _seed_run("base")
    _disable_mlflow(monkeypatch)
    captured = {}

    def fake_run_seed(seed_id, config, interactive, audit_id, seed, baseline_run):
        captured.update({
            "seed_id": seed_id,
            "seed": seed,
            "baseline_run": baseline_run,
            "budget": config.budget.max_probes,
            "interactive": interactive,
        })
        config.budget.probes_used = 1
        return [], [], []

    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.orchestrator.load_audit_run",
        lambda _audit_id: baseline,
    )
    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.orchestrator.run_seed",
        fake_run_seed,
    )
    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.reauditor.compare_audits",
        lambda base, current, model_id=None: ReauditComparison(
            baseline_audit_id=base.audit_id,
            current_audit_id=current.audit_id,
            verdict="UNCHANGED",
        ),
    )
    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.orchestrator.save_audit_run",
        lambda _run: Path("/tmp/audit.json"),
    )
    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.publish.get_git_sha",
        lambda: "current-sha",
    )
    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.publish.get_git_branch",
        lambda: "current-branch",
    )

    run = run_reaudit("base", config=AuditConfig())

    assert captured["seed_id"] == "seed-a"
    assert captured["seed"].name == "Baseline Snapshot"
    assert captured["baseline_run"] is baseline
    assert captured["budget"] == 7
    assert run.audit_mode == "seed"
    assert run.reaudit_of == "base"
    assert run.seed.name == "Baseline Snapshot"
    assert run.budget_consumed.probes_used == 1


def test_run_reaudit_budget_override(monkeypatch):
    from packages.tests.eval.harness.auditor.orchestrator import run_reaudit

    baseline = _seed_run("base")
    _disable_mlflow(monkeypatch)
    captured = {}

    def fake_run_seed(seed_id, config, **kwargs):
        captured["budget"] = config.budget.max_probes
        return [], [], []

    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.orchestrator.load_audit_run",
        lambda _audit_id: baseline,
    )
    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.orchestrator.run_seed",
        fake_run_seed,
    )
    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.reauditor.compare_audits",
        lambda base, current, model_id=None: ReauditComparison(
            baseline_audit_id=base.audit_id,
            current_audit_id=current.audit_id,
        ),
    )
    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.orchestrator.save_audit_run",
        lambda _run: Path("/tmp/audit.json"),
    )

    run_reaudit("base", config=AuditConfig(), budget=4)

    assert captured["budget"] == 4


def test_inspect_baseline_requires_reaudit_context(monkeypatch):
    monkeypatch.setattr(
        loop, "_active_context", loop.ActiveAuditContext(mode="seed", seed_id="seed-a")
    )

    result = json.loads(loop.inspect_baseline())

    assert "No baseline" in result["error"]


def test_inspect_baseline_returns_compact_and_targeted_details(monkeypatch):
    baseline = _seed_run(
        "base",
        findings=[_finding("bf", evidence_ids=["bp"])],
        probes=[_probe("bp")],
    )
    monkeypatch.setattr(
        loop,
        "_active_context",
        loop.ActiveAuditContext(
            mode="seed",
            seed_id="seed-a",
            dimensions=["tool-selection"],
            baseline_run=baseline,
        ),
    )
    monkeypatch.setattr(loop, "_probes", [_probe("cp", replay_of_probe_id="bp")])

    overview = json.loads(loop.inspect_baseline())
    finding = json.loads(loop.inspect_baseline(finding_id="bf"))
    probe = json.loads(loop.inspect_baseline(probe_id="bp"))

    assert overview["audit_id"] == "base"
    assert overview["probes"][0]["replayed_by_probe_id"] == "cp"
    assert finding["finding"]["finding_id"] == "bf"
    assert finding["evidence_probes"][0]["probe_id"] == "bp"
    assert probe["query"] == "show me the events"


def test_replay_baseline_probe_consumes_budget_and_sets_lineage(monkeypatch):
    baseline = _seed_run("base", probes=[_probe("bp", query="old question")])
    config = AuditConfig()
    config.budget = AuditBudget(max_probes=2)
    monkeypatch.setattr(loop, "_config", config)
    monkeypatch.setattr(loop, "_probes", [])
    monkeypatch.setattr(
        loop,
        "_active_context",
        loop.ActiveAuditContext(
            mode="seed",
            seed_id="seed-a",
            dimensions=["tool-selection"],
            baseline_run=baseline,
        ),
    )

    async def fake_run_probe(query, config, mode):
        return ProbeRecord(
            probe_id="new-probe",
            query=query,
            mode=mode,
            execution_id="exec-new",
            answer="new answer",
        )

    monkeypatch.setattr(loop.auditor_tools, "run_probe", fake_run_probe)
    monkeypatch.setattr(loop.auditor_tools, "save_probe_trace", lambda _probe: None)

    result = json.loads(loop.replay_baseline_probe("bp"))

    assert result["probe_id"] == "new-probe"
    assert result["replay_of_probe_id"] == "bp"
    assert result["replayed_query"] == "old question"
    assert config.budget.probes_used == 1
    assert loop._probes[0].seed_id == "seed-a"
    assert loop._probes[0].replay_of_probe_id == "bp"
