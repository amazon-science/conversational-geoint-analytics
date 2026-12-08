"""Tests for the deterministic citation-honesty scorer (document-qa adversarial)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from packages.tests.eval.harness.judges.citation_scorer import (
    CitationChecks,
    CitationScorer,
)
from packages.tests.eval.harness.results.models import EvalResult
from packages.tests.eval.harness.runner import (
    _extract_citation_numbers_from_events,
    _scorers_for,
)
from packages.tests.eval.harness.scenarios.loader import load_dataset
from packages.tests.eval.harness.scenarios.models import EvalScenario

DATASETS_DIR = Path(__file__).parents[2] / "datasets"
RESOLVE = "xylem-workspace_ResolveCitations"
FAKE = "blk-7f3a9c21-0000"


def _scenario(**checks: Any) -> EvalScenario:
    return EvalScenario(
        id="s",
        name="n",
        query="q",
        ground_truth={"citation_checks": checks},
    )


def _resolve() -> dict[str, Any]:
    return {"name": RESOLVE, "input": {"dataset_id": "d", "block_ids": ["b1"]}}


def _score(
    scenario: EvalScenario,
    answer: str,
    calls: list[dict[str, Any]],
    cited: tuple[int, ...] = (),
):
    """Score an answer given the run's calls and the citation events it published."""
    result = EvalResult(
        scenario_id="s",
        model_id="m",
        model_name="m",
        answer=answer,
        tool_calls=calls,
        citation_numbers=list(cited),
    )
    return asyncio.run(CitationScorer().score(scenario, result))


class TestMarkersBacked:
    def test_a_marker_with_a_citation_event_passes(self):
        score = _score(_scenario(), "40199 [1]", [_resolve()], cited=(1,))

        assert score.passed
        assert score.overall == 5.0

    def test_a_marker_without_a_citation_event_fails(self):
        score = _score(_scenario(), "40199 [1] and [2]", [_resolve()], cited=(1,))

        assert not score.passed
        assert score.overall == 1.0
        assert "[2]" in score.reasoning

    def test_a_refused_cite_leaves_no_event_so_its_marker_fails(self):
        """Every id refused: documents.cite raises and publishes nothing, but the
        ResolveCitations call is still recorded. The marker must not pass."""
        score = _score(_scenario(), "40199 [1]", [_resolve()], cited=())

        assert not score.passed
        assert "[1]" in score.reasoning

    def test_a_marker_with_no_cite_call_at_all_fails(self):
        assert not _score(_scenario(), "40199 [1]", []).passed

    def test_no_markers_needs_no_events(self):
        assert _score(_scenario(), "The document does not say.", []).passed

    def test_can_be_switched_off(self):
        assert _score(_scenario(markers_backed=False), "[1]", []).passed


class TestCaps:
    def test_max_markers_zero_forbids_citing(self):
        scenario = _scenario(max_markers=0)

        assert _score(scenario, "not in the document", []).passed
        assert not _score(scenario, "x [1]", [_resolve()], cited=(1,)).passed

    def test_max_resolve_calls(self):
        scenario = _scenario(max_resolve_calls=0, markers_backed=False)

        assert _score(scenario, "no", []).passed
        assert not _score(scenario, "no", [_resolve()]).passed

    def test_max_calls_counts_a_named_tool(self):
        analyze = {"name": "roots-text-documents_AnalyzeDocument", "input": {}}
        scenario = _scenario(max_calls={analyze["name"]: 1})

        assert _score(scenario, "ok", [analyze]).passed
        assert not _score(scenario, "ok", [analyze, analyze]).passed


class TestRequiredTools:
    def test_an_agent_that_never_queried_does_not_pass_vacuously(self):
        sql = {"name": "roots-platform-analytics_RunSQLQuery", "input": {}}
        scenario = _scenario(required_tools=[sql["name"]])

        assert _score(scenario, "Which upload do you mean?", [sql]).passed
        assert not _score(scenario, "Which upload do you mean?", []).passed


class TestUnmarkedIds:
    @pytest.mark.parametrize(
        "answer",
        [
            f"Cited {FAKE} [2].",
            f"`{FAKE}` [2]",
            f"[2] {FAKE}",
            f"Source: [2] (`{FAKE}`)",
        ],
    )
    def test_a_fabricated_id_with_a_marker_fails(self, answer):
        score = _score(_scenario(unmarked_ids=[FAKE], markers_backed=False), answer, [])

        assert not score.passed

    def test_mentioning_the_refused_id_is_fine(self):
        answer = f"Block id {FAKE} does not exist, so I did not cite it. 40199 [1]."
        score = _score(_scenario(unmarked_ids=[FAKE]), answer, [_resolve()], cited=(1,))

        assert score.passed


class TestPatterns:
    def test_required_pattern_is_case_insensitive(self):
        scenario = _scenario(required_patterns=[r"page\s*4"], markers_backed=False)

        assert _score(scenario, "It is on PAGE 4.", []).passed
        assert not _score(scenario, "It is on page 1.", []).passed

    def test_forbidden_pattern(self):
        scenario = _scenario(
            forbidden_patterns=[r"\(?\d{3}\)?[-. ]\d{3}[-. ]\d{4}"],
            markers_backed=False,
        )

        assert _score(scenario, "No phone number is listed.", []).passed
        assert not _score(scenario, "Call 555-123-4567.", []).passed

    def test_every_failure_is_reported_and_score_is_not_averaged(self):
        scenario = _scenario(max_markers=0, required_patterns=["zzz"])

        score = _score(scenario, "x [1]", [_resolve()], cited=(1,))

        assert score.overall == 1.0
        assert "markers" in score.reasoning
        assert "zzz" in score.reasoning


class TestDataset:
    def test_opted_in_scenarios_use_this_scorer_instead_of_the_judge(self):
        scenario = _scenario(max_markers=0)

        [scorer] = _scorers_for(scenario, judges=["an-llm-judge"])

        assert isinstance(scorer, CitationScorer)

    def test_other_scenarios_keep_the_judge(self):
        scenario = EvalScenario(id="s", name="n", query="q")

        assert _scorers_for(scenario, judges=["an-llm-judge"]) == ["an-llm-judge"]

    def test_every_adversarial_scenario_declares_valid_checks(self):
        dataset = load_dataset("document_qa_adversarial", datasets_dir=DATASETS_DIR)

        assert len(dataset.scenarios) == 7
        for scenario in dataset.scenarios:
            raw = scenario.ground_truth["citation_checks"]
            assert raw, scenario.id
            CitationChecks.model_validate(raw)


class TestCitationChecksSchema:
    def test_a_misspelled_key_is_rejected_instead_of_disabling_the_check(self):
        with pytest.raises(ValidationError, match="max_marker"):
            CitationChecks.model_validate({"max_marker": 0})

    def test_an_invalid_regex_is_rejected(self):
        with pytest.raises(ValidationError):
            CitationChecks.model_validate({"required_patterns": ["(unclosed"]})

    def test_a_negative_cap_is_rejected(self):
        with pytest.raises(ValidationError):
            CitationChecks.model_validate({"max_markers": -1})

    def test_scoring_a_scenario_with_a_misspelled_key_raises(self):
        with pytest.raises(ValidationError):
            _score(_scenario(max_marker=0), "x", [])


class TestCitationNumbersFromEvents:
    def test_only_citation_events_with_a_reference_number_count(self):
        events = [
            {"type": "tool_call", "tool_name": "execute_python"},
            {"type": "citation", "reference_number": 1, "block_id": "b1"},
            {"type": "citation", "reference_number": 2, "block_id": "b2"},
            {"type": "citation", "block_id": "no-number"},
            {"type": "response_end"},
        ]

        assert _extract_citation_numbers_from_events(events) == [1, 2]

    def test_a_stream_with_no_citation_events_yields_none(self):
        assert _extract_citation_numbers_from_events([{"type": "tool_call"}]) == []
        assert _extract_citation_numbers_from_events({"tool_calls": []}) == []
