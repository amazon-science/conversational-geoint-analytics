"""Tests for the LLM-judge trajectory/answer formatting helpers.

These fix a real mis-scoring bug: a naive head-truncation of the tool calls
(``tool_calls[:20]``) and the answer (``answer[:2000]``) hid the decisive tail —
on a long multi-step run the deciding tools (SaveScript/ScheduleScript) and the
answer's conclusion land LAST, so the judge concluded "never completed" and
failed a run that actually succeeded. These pin the head/tail elision so that
regression can't come back silently.
"""

import json

import pytest

from packages.tests.eval.harness.judges.llm_judge import (
    LLMJudge,
    _extract_json_object,
    _format_answer_for_judge,
    _format_tool_calls_for_judge,
    _render_query_for_judge,
)
from packages.tests.eval.harness.scenarios.models import EvalScenario


def _calls(*names):
    return [{"name": n, "arguments": {"i": i}} for i, n in enumerate(names)]


class TestFormatToolCalls:
    def test_none_and_empty(self):
        assert _format_tool_calls_for_judge(None) == "none"
        assert _format_tool_calls_for_judge([]) == "none"

    def test_full_ordered_name_list_always_present(self):
        # 30 calls: the full ordered NAME list must appear even though detail is
        # elided — this is what completeness/tool-selection turn on.
        names = [f"tool_{i}" for i in range(30)]
        out = _format_tool_calls_for_judge(_calls(*names))
        assert f"All {len(names)} tool calls in order:" in out
        assert json.dumps(names) in out

    def test_decisive_last_call_name_never_hidden(self):
        # The bug: a decisive final tool must be visible on a long run.
        names = [f"probe_{i}" for i in range(40)] + ["entmoot-local_ScheduleScript"]
        out = _format_tool_calls_for_judge(_calls(*names))
        assert "entmoot-local_ScheduleScript" in out

    def test_short_list_gets_full_detail_no_elision(self):
        out = _format_tool_calls_for_judge(_calls("a", "b", "c"))
        assert "Full detail:" in out
        assert "First" not in out and "Last" not in out

    def test_long_list_shows_head_and_tail_detail(self):
        names = [f"t{i}" for i in range(20)]
        out = _format_tool_calls_for_judge(_calls(*names))
        assert "First 8 (detail):" in out
        assert "Last 8 (detail):" in out
        # First and last tools appear in the detailed sections.
        assert "t0" in out and "t19" in out

    def test_boundary_16_calls_is_full_detail(self):
        # detail_head + detail_tail == 16, so exactly 16 stays full-detail.
        out = _format_tool_calls_for_judge(_calls(*[f"t{i}" for i in range(16)]))
        assert "Full detail:" in out
        assert "First 8" not in out


class TestFormatAnswer:
    def test_none_answer(self):
        assert _format_answer_for_judge(None) == "(no answer)"
        assert _format_answer_for_judge("") == "(no answer)"

    def test_short_answer_passthrough(self):
        assert _format_answer_for_judge("all done") == "all done"

    def test_answer_at_budget_passthrough(self):
        ans = "x" * 6000
        assert _format_answer_for_judge(ans, budget=6000) == ans

    def test_long_answer_keeps_both_ends(self):
        head_marker = "OPENING-CONTEXT"
        tail_marker = "SCHEDULED-THE-SCRIPT"
        ans = head_marker + ("." * 10_000) + tail_marker
        out = _format_answer_for_judge(ans, budget=2000)
        assert head_marker in out  # head preserved
        assert tail_marker in out  # tail (the outcome) preserved
        assert "middle elided" in out
        # Elided output is far smaller than the original.
        assert len(out) < len(ans)

    def test_elision_split_respects_budget(self):
        ans = "H" * 5000 + "T" * 5000
        out = _format_answer_for_judge(ans, budget=1000)
        # head = 500, tail = 500 of the original chars kept.
        assert out.startswith("H" * 500)
        assert out.endswith("T" * 500)


class TestExtractJsonObject:
    """The judge's verdict must survive whatever prose wraps it.

    Same class of bug as the truncation above, and worse in one way: a parse
    failure was caught and turned into ``overall=0.0``, so a scenario the agent
    handled CORRECTLY was recorded as a hard FAIL — indistinguishable in the
    results from a real regression. It mis-scored three scripts_adversarial
    scenarios whose database state proved the agent did the right thing (one
    script row each, weekday cron intact), dragging a 100% run down to 73%.
    """

    @pytest.mark.parametrize(
        "raw",
        [
            '{"overall": 4}',  # bare
            '```json\n{"overall": 4}\n```',  # fenced, tagged
            '```\n{"overall": 4}\n```',  # fenced, untagged
            'Here is my evaluation:\n```json\n{"overall": 4}\n```',  # preamble
            '{"overall": 4}\nHope this helps.',  # trailing prose
            'Sure!\n{"overall": 4}',  # preamble, no fence
            '\n\n{"overall": 4}',  # leading whitespace
        ],
    )
    def test_extracts_the_verdict_from_any_wrapping(self, raw):
        assert json.loads(_extract_json_object(raw))["overall"] == 4

    def test_nested_objects_are_not_truncated_at_the_first_brace(self):
        """The span must run to the LAST ``}``, not the first."""
        raw = 'Eval:\n```json\n{"overall": 4, "d": {"a": 1}}\n```'
        assert json.loads(_extract_json_object(raw))["d"] == {"a": 1}

    def test_genuinely_unparsable_output_still_raises(self):
        """A real judge failure must NOT be smoothed into a valid-looking score.

        The point of the extractor is to stop mis-scoring correct runs — not to
        invent a verdict when the judge truly did not give one. No JSON present
        means the caller's ``json.loads`` should still raise so the run is flagged
        rather than silently scored.
        """
        with pytest.raises(json.JSONDecodeError):
            json.loads(_extract_json_object("I refuse to answer."))


class TestRenderQueryForJudge:
    """The judge must score against the WHOLE request, incl. later turns.

    Regression: for a multi-turn scenario the judge was fed only
    ``scenario.query`` (turn 1), so it scored the final answer against a stale
    request — it penalized a run for "changing the cutoff to 4 PM without being
    asked" when turn 2 explicitly asked for that. A structural cap on every
    multi-turn scenario, not just one.
    """

    def _scn(self, **kw):
        base = dict(id="s", name="s", query="turn one text")
        base.update(kw)
        return EvalScenario(**base)

    def test_single_turn_uses_query(self):
        assert _render_query_for_judge(self._scn()) == "turn one text"

    def test_multi_turn_includes_every_turn(self):
        out = _render_query_for_judge(
            self._scn(turns=["make it 3 PM", "actually change it to 4 PM"])
        )
        # Both turns present, labeled and ordered — so the judge sees that the
        # 4 PM change WAS requested (turn 2), not an unprompted deviation.
        assert "make it 3 PM" in out
        assert "actually change it to 4 PM" in out
        assert out.index("[Turn 1]") < out.index("[Turn 2]")

    def test_empty_turns_falls_back_to_query(self):
        assert _render_query_for_judge(self._scn(turns=[])) == "turn one text"


class _RecordingConverseClient:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def converse(self, **kwargs) -> dict:
        self.calls.append(kwargs)
        return {"output": {"message": {"content": [{"text": "{}"}]}}}


class TestInvokeBedrock:
    def test_omits_temperature_from_inference_config(self):
        # Sonnet 5.5 (the auditor's judge model) rejects ``temperature`` with
        # ValidationException "`temperature` is deprecated for this model".
        client = _RecordingConverseClient()
        judge = LLMJudge(model_id="sonnet-5.5")
        judge._client = client

        judge._invoke_bedrock("score this")

        assert "temperature" not in client.calls[0]["inferenceConfig"]
