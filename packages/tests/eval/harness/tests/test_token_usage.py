"""Tests for provider token usage rollups."""

from packages.tests.eval.harness.judges.llm_judge import LLMJudge
from packages.tests.eval.harness.runner import _extract_usage_from_events
from packages.tests.eval.harness.token_usage import (
    ROLE_EVAL_AGENT,
    ROLE_JUDGE,
    ROLE_TARGET_AGENT,
    format_usage_rollups,
    merge_rollups,
    normalize_usage,
    rollup_from_usage,
    total_cache_read_input_tokens,
    total_cache_write_input_tokens,
    total_input_tokens,
    total_output_tokens,
    usage_rollups_to_rows,
)


def test_normalize_usage_accepts_camel_and_snake_keys():
    assert normalize_usage({"inputTokens": 12, "outputTokens": 5}) == {
        "input_tokens": 12,
        "output_tokens": 5,
        "cache_read_input_tokens": 0,
        "cache_write_input_tokens": 0,
    }
    assert normalize_usage({"input_tokens": "9", "output_tokens": "4"}) == {
        "input_tokens": 9,
        "output_tokens": 4,
        "cache_read_input_tokens": 0,
        "cache_write_input_tokens": 0,
    }


class TestCacheTokens:
    def test_normalize_reads_every_cache_key_spelling(self):
        # Entmoot (snake_case), Bedrock Converse (camelCase), Anthropic's
        # cache_creation spelling for writes.
        assert normalize_usage({
            "input_tokens": 348,
            "output_tokens": 837,
            "cache_read_input_tokens": 81337,
            "cache_write_input_tokens": 2248,
        }) == {
            "input_tokens": 348,
            "output_tokens": 837,
            "cache_read_input_tokens": 81337,
            "cache_write_input_tokens": 2248,
        }
        camel = normalize_usage({
            "inputTokens": 1,
            "outputTokens": 2,
            "cacheReadInputTokens": 3,
            "cacheWriteInputTokens": 4,
        })
        assert camel["cache_read_input_tokens"] == 3
        assert camel["cache_write_input_tokens"] == 4
        creation = normalize_usage({
            "input_tokens": 1,
            "cache_creation_input_tokens": 7,
        })
        assert creation["cache_write_input_tokens"] == 7

    def test_rollup_carries_and_merges_cache_tiers(self):
        first = rollup_from_usage(
            role=ROLE_TARGET_AGENT,
            model_name="sonnet-4.6",
            usage={
                "input_tokens": 127,
                "output_tokens": 213,
                "cache_read_input_tokens": 15719,
                "cache_write_input_tokens": 15876,
            },
        )
        second = rollup_from_usage(
            role=ROLE_TARGET_AGENT,
            model_name="sonnet-4.6",
            usage={
                "input_tokens": 348,
                "output_tokens": 837,
                "cache_read_input_tokens": 81337,
                "cache_write_input_tokens": 2248,
            },
        )
        (merged,) = merge_rollups(first, second)

        assert merged.input_tokens == 475
        assert merged.cache_read_input_tokens == 97056
        assert merged.cache_write_input_tokens == 18124
        assert merged.total_tokens == 475 + 1050 + 97056 + 18124
        assert total_cache_read_input_tokens([merged]) == 97056
        assert total_cache_write_input_tokens([merged]) == 18124

    def test_cache_only_usage_is_not_dropped(self):
        rollups = rollup_from_usage(
            role=ROLE_TARGET_AGENT,
            model_name="sonnet-4.6",
            usage={"cache_read_input_tokens": 50},
        )
        assert rollups[0].cache_read_input_tokens == 50

    def test_format_shows_cache_tiers_only_when_used(self):
        cached = rollup_from_usage(
            role=ROLE_TARGET_AGENT,
            model_name="sonnet-4.6",
            usage={"input_tokens": 1, "cache_read_input_tokens": 9},
        )
        plain = rollup_from_usage(
            role=ROLE_JUDGE,
            model_name="sonnet-4.6",
            usage={"input_tokens": 5, "output_tokens": 1},
        )
        text = format_usage_rollups([*cached, *plain])

        assert "cache_read=9 cache_write=0" in text.splitlines()[0]
        assert "total=16" in text.splitlines()[0]
        judge_line = next(line for line in text.splitlines() if "judge/" in line)
        assert "cache_read" not in judge_line


def test_rollup_from_usage_resolves_known_model_id():
    rollups = rollup_from_usage(
        role=ROLE_EVAL_AGENT,
        model_id="us.anthropic.claude-sonnet-4-6",
        usage={"inputTokens": 100, "outputTokens": 25},
    )

    assert len(rollups) == 1
    assert rollups[0].model_name == "sonnet-4.6"
    assert rollups[0].input_tokens == 100
    assert rollups[0].output_tokens == 25


def test_merge_rollups_keeps_roles_separate():
    eval_rollup = rollup_from_usage(
        role=ROLE_TARGET_AGENT,
        model_name="sonnet-4.6",
        usage={"inputTokens": 100, "outputTokens": 20},
    )
    judge_rollup = rollup_from_usage(
        role=ROLE_JUDGE,
        model_name="sonnet-4.6",
        usage={"inputTokens": 30, "outputTokens": 10},
    )
    merged = merge_rollups(eval_rollup, judge_rollup)

    assert len(merged) == 2
    assert total_input_tokens(merged) == 130
    assert total_output_tokens(merged) == 30
    assert {r.role for r in merged} == {ROLE_TARGET_AGENT, ROLE_JUDGE}


def test_usage_rows_include_total_tokens():
    rollups = rollup_from_usage(
        role=ROLE_JUDGE,
        model_name="sonnet-4.6",
        input_tokens=7,
        output_tokens=3,
    )

    assert usage_rollups_to_rows(rollups)[0]["total_tokens"] == 10


def test_extract_usage_from_event_metadata_supports_snake_case():
    usage = _extract_usage_from_events([
        {
            "type": "content",
            "metadata": {"usage": {"input_tokens": 11, "output_tokens": 6}},
        }
    ])

    assert usage["inputTokens"] == 11
    assert usage["outputTokens"] == 6


def test_llm_judge_parse_attaches_usage_rollups():
    judge = LLMJudge(model_id="sonnet-4.6")
    score = judge._parse_response({
        "usage": {"inputTokens": 50, "outputTokens": 12},
        "output": {
            "message": {
                "content": [
                    {"text": '{"overall": 4, "completeness": 4, "reasoning": "ok"}'}
                ]
            }
        },
    })

    assert score.overall == 4
    assert len(score.usage_rollups) == 1
    assert score.usage_rollups[0].role == ROLE_JUDGE
    assert score.usage_rollups[0].input_tokens == 50
