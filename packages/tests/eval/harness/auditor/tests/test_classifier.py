"""Tests for the telemetry classifier."""

from packages.tests.eval.harness.auditor.classifier import (
    META_TOOLS,
    SLOW_THRESHOLD_MS,
    THRASH_THRESHOLD,
    _analyze_sequence,
    _is_infra_error,
    _promised_but_absent,
    classify,
)


class TestClassifyOK:
    def test_clean_result(self):
        result = classify(
            answer="Here is data", tool_calls=[], duration_ms=5000, error=None
        )
        assert result["tags"] == ["OK"]

    def test_ok_with_meta_below_threshold(self):
        calls = [
            {"name": "RunSQLQuery", "status": "success"},
            *[
                {"name": "xylem-workspace_SearchTools", "status": "called"}
                for _ in range(THRASH_THRESHOLD - 1)
            ],
        ]
        result = classify(
            answer="Done", tool_calls=calls, duration_ms=10000, error=None
        )
        assert result["tags"] == ["OK"]


class TestClassifyInfra:
    def test_context_window_overflow(self):
        result = classify(
            answer="",
            tool_calls=[],
            duration_ms=100,
            error="ContextWindowOverflowException: too big",
        )
        assert result["tags"] == ["INFRA"]

    def test_expired_token(self):
        result = classify(
            answer="",
            tool_calls=[],
            duration_ms=100,
            error="ExpiredTokenException: token expired",
        )
        assert result["tags"] == ["INFRA"]

    def test_401(self):
        result = classify(
            answer="", tool_calls=[], duration_ms=100, error="HTTP 401 Unauthorized"
        )
        assert result["tags"] == ["INFRA"]

    def test_infra_short_circuits(self):
        result = classify(
            answer="",
            tool_calls=[],
            duration_ms=999999,
            error="ExpiredToken",
            deadline_hit=True,
        )
        assert "INFRA" in result["tags"]
        assert "SLOW" not in result["tags"]
        assert "EMPTY" not in result["tags"]
        assert "TIMEOUT" not in result["tags"]

    def test_non_infra_error_does_not_trigger(self):
        result = classify(
            answer="partial",
            tool_calls=[],
            duration_ms=1000,
            error="ValueError: bad input",
        )
        assert "INFRA" not in result["tags"]


class TestClassifyThrash:
    def test_thrash_after_domain_success(self):
        calls = [
            {"name": "RunSQLQuery", "status": "success"},
            *[
                {"name": "discover_tools", "status": "called"}
                for _ in range(THRASH_THRESHOLD)
            ],
        ]
        result = classify(
            answer="Something", tool_calls=calls, duration_ms=5000, error=None
        )
        assert "THRASH" in result["tags"]

    def test_no_thrash_when_domain_resets(self):
        calls = [
            {"name": "RunSQLQuery", "status": "success"},
            *[
                {"name": "xylem-workspace_SearchTools", "status": "called"}
                for _ in range(5)
            ],
            {"name": "SpatialBuffer", "status": "ok"},
            *[{"name": "discover_tools", "status": "called"} for _ in range(5)],
        ]
        result = classify(answer="Done", tool_calls=calls, duration_ms=5000, error=None)
        assert "THRASH" not in result["tags"]

    def test_no_thrash_below_threshold(self):
        calls = [
            {"name": "RunSQLQuery", "status": "success"},
            *[
                {"name": "discover_tools", "status": "called"}
                for _ in range(THRASH_THRESHOLD - 1)
            ],
        ]
        result = classify(answer="Done", tool_calls=calls, duration_ms=5000, error=None)
        assert "THRASH" not in result["tags"]

    def test_no_thrash_without_domain_success(self):
        calls = [{"name": "discover_tools", "status": "called"} for _ in range(20)]
        result = classify(
            answer="Nothing found", tool_calls=calls, duration_ms=5000, error=None
        )
        assert "THRASH" not in result["tags"]

    def test_discover_prefix_counts_as_meta(self):
        calls = [
            {"name": "RunSQLQuery", "status": "success"},
            *[
                {"name": "discover_geospatial_tools", "status": "called"}
                for _ in range(THRASH_THRESHOLD)
            ],
        ]
        result = classify(
            answer="Something", tool_calls=calls, duration_ms=5000, error=None
        )
        assert "THRASH" in result["tags"]


class TestClassifySlow:
    def test_slow_over_threshold(self):
        result = classify(
            answer="Done", tool_calls=[], duration_ms=SLOW_THRESHOLD_MS + 1, error=None
        )
        assert "SLOW" in result["tags"]
        assert "TIMEOUT" not in result["tags"]

    def test_timeout_with_deadline(self):
        result = classify(
            answer="Done",
            tool_calls=[],
            duration_ms=SLOW_THRESHOLD_MS + 1,
            error=None,
            deadline_hit=True,
        )
        assert "TIMEOUT" in result["tags"]
        assert "SLOW" not in result["tags"]

    def test_short_timeout_cut_off_is_timeout(self):
        result = classify(
            answer="partial",
            tool_calls=[],
            duration_ms=30_000,
            error="Timeout after 30.0s",
            deadline_hit=True,
        )
        assert "TIMEOUT" in result["tags"]
        assert "SLOW" not in result["tags"]

    def test_not_slow_at_threshold(self):
        result = classify(
            answer="Done", tool_calls=[], duration_ms=SLOW_THRESHOLD_MS, error=None
        )
        assert "SLOW" not in result["tags"]


class TestClassifyEmpty:
    def test_empty_answer(self):
        result = classify(answer="", tool_calls=[], duration_ms=1000, error=None)
        assert "EMPTY" in result["tags"]

    def test_whitespace_only(self):
        result = classify(
            answer="   \n\t  ", tool_calls=[], duration_ms=1000, error=None
        )
        assert "EMPTY" in result["tags"]


class TestClassifyPromisedButAbsent:
    def test_promise_with_no_followup(self):
        result = classify(
            answer="here are the exact numbers:",
            tool_calls=[],
            duration_ms=1000,
            error=None,
        )
        assert "PROMISED-BUT-ABSENT" in result["tags"]

    def test_promise_with_content(self):
        answer = "here are the exact numbers: 123, 456, 789, 1011, and additional context here"
        result = classify(answer=answer, tool_calls=[], duration_ms=1000, error=None)
        assert "PROMISED-BUT-ABSENT" not in result["tags"]


class TestClassifyMultipleTags:
    def test_slow_and_thrash(self):
        calls = [
            {"name": "RunSQLQuery", "status": "success"},
            *[
                {"name": "discover_tools", "status": "called"}
                for _ in range(THRASH_THRESHOLD)
            ],
        ]
        result = classify(
            answer="Something",
            tool_calls=calls,
            duration_ms=SLOW_THRESHOLD_MS + 1,
            error=None,
        )
        assert "THRASH" in result["tags"]
        assert "SLOW" in result["tags"]


class TestAnalyzeSequence:
    def test_empty_sequence(self):
        meta, domain, thrash = _analyze_sequence([])
        assert meta == 0
        assert domain == 0
        assert thrash is False

    def test_meta_tools_recognized(self):
        calls = [{"name": name, "status": "called"} for name in META_TOOLS]
        meta, domain, thrash = _analyze_sequence(calls)
        assert meta == len(META_TOOLS)
        assert domain == 0

    def test_empty_status_counts_as_domain_success(self):
        calls = [{"name": "SomeRealTool", "status": ""}]
        _, domain, _ = _analyze_sequence(calls)
        assert domain == 1


class TestIsInfraError:
    def test_all_markers(self):
        assert _is_infra_error("ContextWindowOverflow happened")
        assert _is_infra_error("AgentDefinition not found")
        assert _is_infra_error("HTTP 401 response")
        assert _is_infra_error("Unauthorized access")
        assert _is_infra_error("ExpiredToken in request")
        assert _is_infra_error("ExpiredTokenException: token expired")

    def test_non_infra(self):
        assert not _is_infra_error("ValueError: bad data")
        assert not _is_infra_error("timeout waiting for response")


class TestPromisedButAbsent:
    def test_triggers_on_markers(self):
        assert _promised_but_absent("here are the results:")
        assert _promised_but_absent("Here Is The Summary:")
        assert _promised_but_absent("## Results\n")

    def test_no_trigger_with_content(self):
        assert not _promised_but_absent(
            "here are the results: lots of data points with numbers and analysis here"
        )

    def test_no_trigger_without_marker(self):
        assert not _promised_but_absent("The agent found 5 fires near the coast.")
