"""Tests for the eval-smoke selection + attempt-gate helpers in cli.py.

These guard the judge-free liveness gate the eval-smoke CI job runs
(``--tag smoke --require-attempt``): tag filtering picks the smoke set, and the
attempt gate flags any run that did not genuinely execute — without depending on
an LLM-judge score.
"""

from __future__ import annotations

from packages.tests.eval.harness.cli import _attempt_failures, _filter_by_tags
from packages.tests.eval.harness.results.models import EvalResult, EvalRun
from packages.tests.eval.harness.scenarios.models import EvalScenario


def _scenario(scenario_id: str, tags: list[str]) -> EvalScenario:
    return EvalScenario(id=scenario_id, name=scenario_id, query="q", tags=tags)


def _run(model: str, results: list[EvalResult]) -> EvalRun:
    return EvalRun(
        run_id="r",
        timestamp="2026-08-26T00:00:00Z",
        model_id=model,
        model_name=model,
        dataset="golden",
        results=results,
    )


def _result(scenario_id: str, **kw) -> EvalResult:
    kw.setdefault("model_id", "m")
    kw.setdefault("model_name", "m")
    kw.setdefault("answer", "an answer")
    return EvalResult(scenario_id=scenario_id, **kw)


class TestFilterByTags:
    def test_selects_scenarios_with_any_wanted_tag(self):
        scenarios = [
            _scenario("a", ["smoke", "golden"]),
            _scenario("b", ["golden"]),
            _scenario("c", ["smoke"]),
        ]
        selected = {s.id for s in _filter_by_tags(scenarios, ["smoke"])}
        assert selected == {"a", "c"}

    def test_empty_tags_returns_all(self):
        scenarios = [_scenario("a", ["x"]), _scenario("b", [])]
        assert _filter_by_tags(scenarios, []) == scenarios

    def test_no_match_returns_empty(self):
        assert _filter_by_tags([_scenario("a", ["x"])], ["smoke"]) == []


class TestAttemptFailures:
    def test_clean_run_has_no_failures(self):
        run = _run(
            "sonnet-4.6",
            [
                _result("tooled", tool_calls=[{"name": "T", "input": {}, "result": 1}]),
                _result("no_tools_ok", tool_calls=[]),  # requires_tools False → ok
            ],
        )
        requires_tools = {"tooled": True, "no_tools_ok": False}
        assert _attempt_failures([run], requires_tools) == []

    def test_flags_empty_answer_error_and_missing_tool(self):
        run = _run(
            "sonnet-4.6",
            [
                _result("empty", answer="   ", tool_calls=[{"name": "T"}]),
                _result("errored", errors=["boom: timeout"]),
                _result("no_tool", tool_calls=[]),  # requires_tools True → fail
            ],
        )
        requires_tools = {"empty": False, "errored": False, "no_tool": True}
        failures = _attempt_failures([run], requires_tools)

        by_id = {sid: reasons for _model, sid, reasons in failures}
        assert set(by_id) == {"empty", "errored", "no_tool"}
        assert by_id["empty"] == ["produced no answer"]
        assert by_id["errored"][0].startswith("errored: boom")
        assert by_id["no_tool"] == ["requires_tools but called no tool"]

    def test_reports_model_name(self):
        run = _run("opus-4.6", [_result("x", answer="")])
        [(model, sid, _reasons)] = _attempt_failures([run], {"x": False})
        assert model == "opus-4.6"
        assert sid == "x"
