"""Tests for auditor Pydantic models."""

import json

from packages.tests.eval.harness.auditor.models import (
    AuditBudget,
    AuditConfig,
    AuditRun,
    CriticAnnotation,
    CriticVerdict,
    DimensionDefinition,
    FindingClaim,
    FindingDelta,
    ProbeRecord,
    ReauditComparison,
    SeedDefinition,
)
from packages.tests.eval.harness.token_usage import (
    ROLE_AUDITOR_AGENT,
    ROLE_JUDGE,
    ROLE_TARGET_AGENT,
    TokenUsageRollup,
)


class TestAuditBudget:
    def test_remaining_probes(self):
        b = AuditBudget(max_probes=10, probes_used=3)
        assert b.remaining_probes == 7

    def test_remaining_floors_at_zero(self):
        b = AuditBudget(max_probes=5, probes_used=8)
        assert b.remaining_probes == 0

    def test_exhausted_by_probes(self):
        b = AuditBudget(max_probes=5, probes_used=5)
        assert b.exhausted is True

    def test_exhausted_by_cost(self):
        b = AuditBudget(max_cost_usd=2.0, cost_used=2.5)
        assert b.exhausted is True

    def test_not_exhausted(self):
        b = AuditBudget(max_probes=10, probes_used=3, max_cost_usd=5.0, cost_used=1.0)
        assert b.exhausted is False


class TestSeedDefinition:
    def test_defaults(self):
        seed = SeedDefinition(
            id="seed",
            name="Seed",
            description="Scenario.",
            auditor_goal="Investigate.",
        )
        assert seed.starting_points == []
        assert seed.controls == []
        assert seed.dimensions == []


class TestDimensionDefinition:
    def test_defaults(self):
        dimension = DimensionDefinition(
            id="tool-selection",
            name="Tool Selection",
            description="Tool selection rubric.",
        )
        assert dimension.guidance == []
        assert dimension.metadata == {}


class TestProbeRecord:
    def test_minimal_construction(self):
        p = ProbeRecord(
            probe_id="abc",
            query="test?",
            mode="chat",
            execution_id="ex1",
        )
        assert p.answer == ""
        assert p.tool_calls == []
        assert p.tags == []
        assert p.seed_id == ""
        assert p.replay_of_probe_id == ""

    def test_roundtrip(self):
        p = ProbeRecord(
            probe_id="abc",
            query="test?",
            mode="chat",
            execution_id="ex1",
            answer="result",
            tool_names=["RunSQL"],
            duration_ms=5000,
            input_tokens=12,
            output_tokens=4,
            usage_rollups=[
                TokenUsageRollup(
                    role=ROLE_TARGET_AGENT,
                    model_name="sonnet-4.6",
                    input_tokens=8,
                    output_tokens=2,
                ),
                TokenUsageRollup(
                    role=ROLE_JUDGE,
                    model_name="sonnet-4.6",
                    input_tokens=4,
                    output_tokens=2,
                ),
            ],
            tags=["OK"],
            replay_of_probe_id="old-probe",
        )
        data = p.model_dump()
        restored = ProbeRecord.model_validate(data)
        assert restored.probe_id == "abc"
        assert restored.tool_names == ["RunSQL"]
        assert restored.tags == ["OK"]
        assert restored.replay_of_probe_id == "old-probe"
        assert restored.input_tokens == 12
        assert restored.output_tokens == 4
        assert {r.role for r in restored.usage_rollups} == {
            ROLE_TARGET_AGENT,
            ROLE_JUDGE,
        }


class TestFindingClaim:
    def test_defaults(self):
        f = FindingClaim(
            finding_id="f1",
            lens="tool-selection",
            verdict="CONFIRMED",
            claim="broken",
        )
        assert f.severity == "medium"
        assert f.mechanism == ""
        assert f.answerability_verified is False
        assert f.seed_id == ""
        assert f.dimensions == []
        assert f.subject == "target"

    def test_legacy_records_default_to_target_subject(self):
        f = FindingClaim.model_validate({
            "finding_id": "f1",
            "verdict": "CONFIRMED",
            "claim": "broken",
        })

        assert f.subject == "target"


class TestAuditConfig:
    def test_defaults(self):
        c = AuditConfig()
        assert "tool-selection" in c.lenses
        assert c.target_agent_id == "chat"
        assert c.target_mode == "chat"
        assert c.budget.max_probes == 20


class TestAuditRun:
    def test_full_roundtrip(self):
        run = AuditRun(
            audit_id="test123",
            timestamp="2026-01-01_00-00-00",
            config=AuditConfig(),
            audit_mode="seed",
            seed_id="seed-a",
            seed=SeedDefinition(
                id="seed-a",
                name="Seed A",
                description="Scenario.",
                auditor_goal="Investigate.",
                dimensions=["tool-selection"],
            ),
            findings=[
                FindingClaim(
                    finding_id="f1",
                    seed_id="seed-a",
                    dimensions=["tool-selection"],
                    verdict="CONFIRMED",
                    claim="s",
                )
            ],
            probes=[
                ProbeRecord(
                    probe_id="p1",
                    query="q",
                    mode="chat",
                    execution_id="e1",
                    seed_id="seed-a",
                    input_tokens=5,
                    output_tokens=2,
                )
            ],
            usage_rollups=[
                TokenUsageRollup(
                    role=ROLE_AUDITOR_AGENT,
                    model_name="opus-4.6",
                    input_tokens=20,
                    output_tokens=8,
                )
            ],
        )
        serialized = json.loads(json.dumps(run.model_dump(), default=str))
        restored = AuditRun.model_validate(serialized)
        assert restored.audit_id == "test123"
        assert restored.audit_mode == "seed"
        assert restored.seed_id == "seed-a"
        assert restored.seed is not None
        assert len(restored.findings) == 1
        assert len(restored.probes) == 1
        assert restored.findings[0].verdict == "CONFIRMED"
        assert restored.total_input_tokens == 20
        assert restored.total_output_tokens == 8

    def test_config_roundtrip_ignores_current_env(self, monkeypatch):
        monkeypatch.setenv("FANGORN_WORKSPACE_ID", "env-workspace")
        monkeypatch.setenv("FANGORN_GATEWAY_URL", "http://env:9000")
        run = AuditRun(
            audit_id="test123",
            timestamp="2026-01-01_00-00-00",
            config=AuditConfig(
                workspace_id="stored-workspace",
                gateway_url="http://stored:9000",
            ),
        )

        serialized = json.loads(json.dumps(run.model_dump(), default=str))
        restored = AuditRun.model_validate(serialized)

        assert restored.config.workspace_id == "stored-workspace"
        assert restored.config.gateway_url == "http://stored:9000"


def test_reaudit_comparison_extended_fields_roundtrip():
    comparison = ReauditComparison(
        baseline_audit_id="base",
        current_audit_id="current",
        comparator_model="sonnet-4.6",
        comparison_reasoning="Compared traces in aggregate.",
        raw_comparator_response="{}",
    )
    data = comparison.model_dump()
    restored = ReauditComparison.model_validate(data)

    assert restored.comparator_model == "sonnet-4.6"
    assert restored.comparison_reasoning == "Compared traces in aggregate."
    assert restored.raw_comparator_response == "{}"


def test_finding_delta_defaults_to_target_subject():
    delta = FindingDelta(status="FIXED")

    assert delta.subject == "target"


class TestCriticVerdict:
    def test_with_annotations(self):
        v = CriticVerdict(
            verdict="NEEDS_REVISION",
            summary="issues found",
            annotations=[
                CriticAnnotation(
                    claim_ref="f1", issue="unsupported", detail="no probe backs this"
                )
            ],
        )
        assert len(v.annotations) == 1
        assert v.annotations[0].severity == "warning"
