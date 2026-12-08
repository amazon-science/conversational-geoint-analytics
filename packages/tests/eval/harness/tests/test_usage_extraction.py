"""Tests for token-usage extraction from execution events.

Regression coverage for the live-mode bug where token counts came back zero
(and cost showed $0.00): entmoot nests usage under ``event["metadata"]["usage"]``
with snake_case keys, but the harness looked for a top-level ``usage`` key with
camelCase names, so it never matched.

Entmoot reports usage CUMULATIVELY, once per execution, on two events that share
the same payload: the final ``metadata`` event and ``response_end``. Summing them
double-counted every tier (2.000x vs execution_records.token_usage on 110 of 116
single-turn sweep results), so extraction takes the final cumulative event.
Multi-turn scenarios still sum across executions, one total per execution.
"""

from packages.tests.eval.harness.runner import (
    _estimate_tool_output_tokens,
    _extract_stop_reason_from_events,
    _extract_usage_from_events,
)
from packages.tests.eval.harness.token_usage import (
    merge_rollups,
    rollup_from_usage,
    total_cache_read_input_tokens,
    total_input_tokens,
)


def _meta(input_t, output_t, cache_read=0, cache_write=0, event_type="metadata"):
    total = input_t + output_t + cache_read + cache_write
    return {
        "type": event_type,
        "metadata": {
            "usage": {
                "input_tokens": input_t,
                "output_tokens": output_t,
                "total_tokens": total,
                "cache_read_input_tokens": cache_read,
                "cache_write_input_tokens": cache_write,
            }
        },
    }


def _final_pair(input_t, output_t, cache_read=0, cache_write=0):
    """The real post-stream shape: metadata + response_end with one payload."""
    return [
        _meta(input_t, output_t, cache_read, cache_write),
        _meta(input_t, output_t, cache_read, cache_write, event_type="response_end"),
    ]


class TestExtractUsageFromEvents:
    def test_reads_nested_metadata_usage(self):
        events = [
            {"type": "content", "content": "hi"},
            _meta(18, 951, cache_read=17058, cache_write=41478),
        ]
        usage = _extract_usage_from_events(events)
        assert usage["input_tokens"] == 18
        assert usage["output_tokens"] == 951
        assert usage["cache_read_input_tokens"] == 17058
        assert usage["cache_write_input_tokens"] == 41478

    def test_duplicate_final_events_counted_once(self):
        # Observed sweep execution o6fjGuuumyJoalw_EXO1M; its DB token_usage is
        # exactly these numbers, the old sum reported twice each.
        events = [
            {"type": "content", "content": "hi"},
            {"type": "tool_call", "tool_name": "x"},
            *_final_pair(348, 834, cache_read=82206, cache_write=2044),
        ]
        usage = _extract_usage_from_events(events)
        assert usage["input_tokens"] == 348
        assert usage["output_tokens"] == 834
        assert usage["cache_read_input_tokens"] == 82206
        assert usage["cache_write_input_tokens"] == 2044

    def test_response_end_preferred_over_metadata(self):
        events = [
            _meta(10, 100, cache_read=1000),
            _meta(20, 200, cache_read=3000, event_type="response_end"),
        ]
        usage = _extract_usage_from_events(events)
        assert usage["input_tokens"] == 20
        assert usage["cache_read_input_tokens"] == 3000

    def test_last_metadata_event_when_no_response_end(self):
        events = [_meta(10, 100), _meta(20, 200)]
        usage = _extract_usage_from_events(events)
        assert usage["input_tokens"] == 20
        assert usage["output_tokens"] == 200

    def test_no_peak_turn_reported(self):
        # Events carry only cumulative usage, so no per-call peak is derivable.
        usage = _extract_usage_from_events(_final_pair(10, 50, cache_read=150_000))
        assert "peak_turn_input_tokens" not in usage

    def test_multi_execution_scenario_sums_across_executions(self):
        # A multi-turn scenario runs one execution per turn; each contributes
        # its own cumulative total exactly once.
        first = _extract_usage_from_events(_final_pair(127, 213, 15719, 15876))
        second = _extract_usage_from_events(_final_pair(348, 837, 81337, 2248))
        rollups = merge_rollups(
            rollup_from_usage(role="target_agent", usage=first),
            rollup_from_usage(role="target_agent", usage=second),
        )
        assert total_input_tokens(rollups) == 127 + 348
        assert total_cache_read_input_tokens(rollups) == 15719 + 81337

    def test_top_level_usage_fallback(self):
        events = [
            {"type": "metadata", "usage": {"input_tokens": 5, "output_tokens": 7}}
        ]
        usage = _extract_usage_from_events(events)
        assert usage["input_tokens"] == 5
        assert usage["output_tokens"] == 7

    def test_no_usage_returns_empty(self):
        events = [{"type": "content", "content": "hi"}, {"type": "tool_call"}]
        assert _extract_usage_from_events(events) == {}

    def test_dict_events_shape(self):
        usage = _extract_usage_from_events({"usage": {"input_tokens": 3}})
        assert usage["input_tokens"] == 3
        assert usage["output_tokens"] == 0


class TestExtractStopReasonFromEvents:
    """_extract_stop_reason_from_events is the only thing that populates
    result.stop_reason on the live path, which in turn drives the INCOMPLETE
    hard-fail. A regression here would silently make every live run look
    cleanly-stopped and disable the incomplete-stop diagnostic."""

    def test_reads_stop_reason_from_response_end(self):
        events = [
            {"type": "content", "content": "hi"},
            {"type": "response_end", "metadata": {"stop_reason": "max_tokens"}},
        ]
        assert _extract_stop_reason_from_events(events) == "max_tokens"

    def test_last_response_end_wins(self):
        events = [
            {"type": "response_end", "metadata": {"stop_reason": "tool_use"}},
            {"type": "response_end", "metadata": {"stop_reason": "end_turn"}},
        ]
        assert _extract_stop_reason_from_events(events) == "end_turn"

    def test_missing_response_end_returns_none(self):
        events = [{"type": "content", "content": "hi"}, {"type": "tool_call"}]
        assert _extract_stop_reason_from_events(events) is None

    def test_response_end_without_stop_reason_returns_none(self):
        events = [{"type": "response_end", "metadata": {}}]
        assert _extract_stop_reason_from_events(events) is None

    def test_non_list_input_returns_none(self):
        assert _extract_stop_reason_from_events({"type": "response_end"}) is None


class TestEstimateToolOutputTokens:
    def test_attributes_output_size_per_tool(self):
        calls = [
            {"name": "PreviewDataset", "output": "x" * 400},  # ~100 tokens
            {"name": "PreviewDataset", "result": "y" * 40},  # ~10 tokens
            {"name": "RunSQLQuery", "output": "z" * 80},  # ~20 tokens
        ]
        est = _estimate_tool_output_tokens(calls)
        assert est["PreviewDataset"] == 110
        assert est["RunSQLQuery"] == 20

    def test_ignores_calls_without_output(self):
        est = _estimate_tool_output_tokens([{"name": "Foo"}])
        assert est == {}
