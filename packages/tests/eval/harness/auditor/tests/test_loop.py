"""Tests for auditor loop tool behavior."""

import json

import pytest

from packages.tests.eval.harness.auditor import loop
from packages.tests.eval.harness.auditor.models import (
    AuditConfig,
    DimensionDefinition,
    ProbeRecord,
    SeedDefinition,
)


def _probe(probe_id: str, query: str = "query") -> ProbeRecord:
    return ProbeRecord(
        probe_id=probe_id,
        query=query,
        mode="chat",
        execution_id=f"exec-{probe_id}",
        tags=["OK"],
        tool_calls=[{"name": "Tool"}],
        duration_ms=1234,
        judge_score={"overall": 4},
    )


def _reset_state(monkeypatch, probes: list[ProbeRecord]) -> None:
    monkeypatch.setattr(loop, "_probes", probes)
    monkeypatch.setattr(loop, "_findings", [])
    monkeypatch.setattr(loop, "_current_lens", "tool-selection")
    monkeypatch.setattr(
        loop,
        "_active_context",
        loop.ActiveAuditContext(mode="lens", lens="tool-selection"),
    )


def _record(**overrides) -> dict:
    args = {
        "verdict": "CONFIRMED",
        "claim": "The agent repeated failing calls.",
        "evidence_summary": "Probe p1 showed repeated calls.",
        "focus_area": "retry loop",
        "evidence_probe_ids": "p1",
    }
    args.update(overrides)
    return json.loads(loop.record_finding(**args))


def test_record_finding_uses_explicit_evidence_ids(monkeypatch):
    _reset_state(monkeypatch, [_probe("p1"), _probe("p2")])

    result = _record(evidence_probe_ids="p2, p1")

    assert result["recorded"] is True
    assert result["evidence_ids"] == ["p2", "p1"]
    assert len(loop._findings) == 1
    assert result["subject"] == "target"
    assert loop._findings[0].claim == "The agent repeated failing calls."
    assert loop._findings[0].evidence_ids == ["p2", "p1"]
    assert loop._findings[0].subject == "target"


def test_record_finding_rejects_missing_evidence_ids(monkeypatch):
    _reset_state(monkeypatch, [_probe("p1")])

    result = _record(evidence_probe_ids="")

    assert result["recorded"] is False
    assert result["missing_evidence_probe_ids"] is True
    assert result["available_probes"][0]["probe_id"] == "p1"
    assert loop._findings == []


def test_record_finding_rejects_unknown_evidence_ids(monkeypatch):
    _reset_state(monkeypatch, [_probe("p1")])

    result = _record(evidence_probe_ids="p1, missing")

    assert result["recorded"] is False
    assert result["unknown_evidence_probe_ids"] == ["missing"]
    assert loop._findings == []


def test_record_finding_deduplicates_evidence_ids(monkeypatch):
    _reset_state(monkeypatch, [_probe("p1"), _probe("p2")])

    result = _record(evidence_probe_ids='["p1", "p2", "p1"]')

    assert result["recorded"] is True
    assert result["evidence_ids"] == ["p1", "p2"]
    assert loop._findings[0].evidence_ids == ["p1", "p2"]


def test_list_probe_history_returns_compact_probe_summaries(monkeypatch):
    _reset_state(monkeypatch, [_probe("p1", query="a" * 150)])

    result = json.loads(loop.list_probe_history())

    assert result == {
        "probes": [
            {
                "probe_id": "p1",
                "query_prefix": "a" * 120,
                "tags": ["OK"],
                "tool_count": 1,
                "duration_ms": 1234,
                "judge_overall": 4,
                "replay_of_probe_id": "",
            }
        ]
    }


def test_record_finding_seed_mode_requires_dimensions(monkeypatch):
    _reset_state(monkeypatch, [_probe("p1")])
    monkeypatch.setattr(
        loop,
        "_active_context",
        loop.ActiveAuditContext(
            mode="seed",
            seed_id="seed-a",
            dimensions=["tool-selection"],
        ),
    )

    result = _record(evidence_probe_ids="p1")

    assert result["recorded"] is False
    assert result["missing_dimensions"] is True
    assert result["allowed_dimensions"] == ["tool-selection"]
    assert loop._findings == []


def test_record_finding_rejects_unknown_subject(monkeypatch):
    _reset_state(monkeypatch, [_probe("p1")])

    result = _record(evidence_probe_ids="p1", subject="product")

    assert result["recorded"] is False
    assert result["allowed_subjects"] == [
        "target",
        "harness",
        "seed",
        "environment",
    ]
    assert loop._findings == []


def test_record_finding_seed_mode_records_dimensions(monkeypatch):
    _reset_state(monkeypatch, [_probe("p1")])
    monkeypatch.setattr(
        loop,
        "_active_context",
        loop.ActiveAuditContext(
            mode="seed",
            seed_id="seed-a",
            dimensions=["tool-selection", "synthesis-quality"],
        ),
    )

    result = _record(evidence_probe_ids="p1", dimensions="tool-selection")

    assert result["recorded"] is True
    assert result["dimensions"] == ["tool-selection"]
    assert loop._findings[0].seed_id == "seed-a"
    assert loop._findings[0].lens == ""
    assert loop._findings[0].dimensions == ["tool-selection"]
    assert loop._findings[0].subject == "target"


def test_record_finding_seed_mode_allows_harness_subject_without_dimensions(
    monkeypatch,
):
    _reset_state(monkeypatch, [_probe("p1")])
    monkeypatch.setattr(
        loop,
        "_active_context",
        loop.ActiveAuditContext(
            mode="seed",
            seed_id="seed-a",
            dimensions=["tool-selection"],
        ),
    )

    result = _record(evidence_probe_ids="p1", subject="harness")

    assert result["recorded"] is True
    assert result["subject"] == "harness"
    assert result["dimensions"] == []
    assert loop._findings[0].subject == "harness"
    assert loop._findings[0].dimensions == []


def test_record_finding_seed_mode_rejects_unknown_non_target_dimensions(monkeypatch):
    _reset_state(monkeypatch, [_probe("p1")])
    monkeypatch.setattr(
        loop,
        "_active_context",
        loop.ActiveAuditContext(
            mode="seed",
            seed_id="seed-a",
            dimensions=["tool-selection"],
        ),
    )

    result = _record(
        evidence_probe_ids="p1",
        subject="harness",
        dimensions="missing-dimension",
    )

    assert result["recorded"] is False
    assert result["missing_dimensions"] is False
    assert result["unknown_dimensions"] == ["missing-dimension"]
    assert result["subject"] == "harness"


def test_build_seed_user_message_includes_seed_and_dimensions(monkeypatch):
    seed = SeedDefinition(
        id="seed-a",
        name="Seed A",
        description="A realistic workflow.",
        auditor_goal="Find workflow issues.",
        starting_points=["Start here"],
        controls=["Control here"],
        dimensions=["tool-selection"],
    )
    dimension = DimensionDefinition(
        id="tool-selection",
        name="Tool Selection",
        description="Selects the right tool.",
        guidance=["Do not use raw tool count alone."],
    )
    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.seeds_loader.load_seed",
        lambda _seed_id: seed,
    )
    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.dimensions_loader.get_dimension",
        lambda _dimension: dimension,
    )

    message = loop._build_seed_user_message("seed-a", AuditConfig())

    assert "## Your seed: Seed A" in message
    assert "Find workflow issues." in message
    assert "Start here" in message
    assert "Control here" in message
    assert "tool-selection: Selects the right tool." in message
    assert "Do not use raw tool count alone." in message
    assert "target-agent findings" in message
    assert "not separate runs" in message


def test_build_transcript_seed_message_includes_integrity_rubric():
    message = loop._build_seed_user_message(
        "multi-tool-transcript-integrity",
        AuditConfig(),
    )

    assert "## Your seed: Multi-Tool Transcript Integrity" in message
    assert (
        "- tool-transcript-integrity: The finding concerns whether multi-tool"
        in message
    )
    assert "successful sibling results remain available" in message
    assert "Do not claim that the boundary repair was" in message


def test_build_seed_user_message_fails_for_unknown_dimension(monkeypatch):
    seed = SeedDefinition(
        id="seed-a",
        name="Seed A",
        description="A realistic workflow.",
        auditor_goal="Find workflow issues.",
        dimensions=["missing-dimension"],
    )
    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.seeds_loader.load_seed",
        lambda _seed_id: seed,
    )
    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.dimensions_loader.get_dimension",
        lambda _dimension: None,
    )

    with pytest.raises(ValueError, match="unknown dimension 'missing-dimension'"):
        loop._build_seed_user_message("seed-a", AuditConfig())


def test_build_auditor_resolves_model_alias_before_bedrock(monkeypatch):
    captured = {}

    class FakeLLMModelFactory:
        def create_model(self, model_id):
            captured["model_id"] = model_id
            return "fake-model"

    class FakeAgent:
        def __init__(self, **kwargs):
            captured["agent_kwargs"] = kwargs

    monkeypatch.setattr(
        "fangorn.entmoot.infrastructure.llm.model_factory.LLMModelFactory",
        FakeLLMModelFactory,
    )
    monkeypatch.setattr(loop, "Agent", FakeAgent)

    agent, token_capture = loop._build_auditor(
        "tool-selection",
        AuditConfig(auditor_model="sonnet-4.6"),
    )

    assert captured["model_id"] == "us.anthropic.claude-sonnet-4-6"
    assert captured["agent_kwargs"]["model"] == "fake-model"
    assert captured["agent_kwargs"]["hooks"] == [token_capture]
    assert token_capture.model_name == "sonnet-4.6"
    assert token_capture.model_id == "us.anthropic.claude-sonnet-4-6"
    assert isinstance(agent, FakeAgent)
