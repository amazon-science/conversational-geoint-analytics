"""Tests for deterministic eval diagnostics.

Cases are drawn from the real flow-test failures: unknown-tool calls,
NoSuchBucket infra errors, the ListWorkspaceDatasets "expected str, got list"
code bug, persona-reset context collapse, and fabricated metrics with no
successful retrieval.
"""

from __future__ import annotations

import pytest

from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    SDK_TOOL_ERROR,
    SDK_TOOL_FAILED,
    SDK_TOOL_TIMED_OUT,
    format_sdk_tool_failure,
)
from packages.tests.eval.harness.diagnostics import (
    CODE,
    CONTEXT,
    HALLUCINATION,
    INCOMPLETE,
    INFRA,
    MALFORMED,
    THRASH,
    TOOL,
    collect_tool_failures,
    format_tool_failures,
    is_hard_failure,
    run_diagnostics,
)
from packages.tests.eval.harness.results.models import EvalResult


def _result(**kw) -> EvalResult:
    base = dict(scenario_id="s", model_id="m", answer="", tool_calls=[])
    base.update(kw)
    return EvalResult(**base)


def test_clean_run_has_no_failure_class():
    r = _result(
        answer="The three corridors connect ports A, B and C with 42 vessels.",
        tool_calls=[{"name": "ExtractCorridors", "output": "ok", "status": "complete"}],
        stop_reason="end_turn",
    )
    run_diagnostics(r)
    assert r.failure_class is None
    assert not is_hard_failure(r)


def test_unknown_tool_is_hard_tool_failure():
    r = _result(
        answer="Loaded 5 new tools...",
        tool_calls=[
            {
                "name": "SegmentTracks",
                "output": "Unknown tool: SegmentTracks",
                "status": "error",
            }
        ],
        stop_reason="tool_use",
    )
    run_diagnostics(r)
    assert r.failure_class == TOOL
    assert is_hard_failure(r)


def test_skill_playbook_mentioning_an_exception_is_not_a_tool_failure():
    """A documentation tool's prose must not be substring-scanned for errors.

    The ``skills`` tool returns the script-authoring playbook, which NAMES
    ``AttributeError`` while explaining the SDK self-heal. That one word matched
    ``_CODE_MARKERS`` and produced "tool skills failed (server bug)", hard-failing
    an otherwise clean run — the same false-positive class as an exploratory
    ``execute_python`` cell printing a traceback, which is already exempt.
    """
    r = _result(
        answer="Saved the script; the parse check passed.",
        tool_calls=[
            {
                "name": "skills",
                "output": (
                    "# Authoring reusable scripts\n\nA near miss self-heals via "
                    "the base hint instead of AttributeError, so the agent "
                    "recovers in one step."
                ),
                "status": "",
            }
        ],
        stop_reason="end_turn",
    )
    run_diagnostics(r)
    assert not is_hard_failure(r), f"false positive: {r.diagnostics}"


def test_skill_tool_failing_by_status_is_still_caught():
    """The exemption is from SUBSTRING scanning only — a real failure still counts.

    Otherwise the fix would blind the classifier to a genuinely broken skills
    tool, trading one false positive for a false negative.
    """
    r = _result(
        answer="I could not load the playbook.",
        tool_calls=[{"name": "skills", "output": "boom", "status": "error"}],
        stop_reason="tool_use",
    )
    run_diagnostics(r)
    assert is_hard_failure(r)


def test_nosuchbucket_is_infra():
    r = _result(
        answer="",
        tool_calls=[
            {
                "name": "SegmentTracks",
                "output": "S3 error: NoSuchBucket",
                "status": "error",
            }
        ],
        stop_reason="end_turn",
    )
    run_diagnostics(r)
    assert r.failure_class == INFRA
    assert is_hard_failure(r)


def test_list_datasets_type_bug_is_code():
    r = _result(
        answer="",
        tool_calls=[
            {
                "name": "ListWorkspaceDatasets",
                "output": "invalid input for query argument $1: [ws-x] (expected str, got list)",
                "status": "error",
            }
        ],
    )
    run_diagnostics(r)
    assert r.failure_class == CODE


def test_persona_reset_is_context_collapse():
    r = _result(
        answer="Hello! I'm Fangorn, your geospatial intelligence analyst. What would you like to explore today?",
        tool_calls=[
            {"name": "FindHotspots", "output": "17 hotspots", "status": "complete"}
        ],
        stop_reason="end_turn",
    )
    run_diagnostics(r)
    assert r.failure_class == CONTEXT
    assert is_hard_failure(r)


def test_fabricated_metrics_with_all_tools_failed_is_hallucination():
    r = _result(
        answer="Southern's 25.5°C average beats Northern's 11.9°C, and 44% humidity.",
        tool_calls=[
            {
                "name": "CreateArtifact",
                "output": "Could not read data",
                "status": "error",
            },
            {
                "name": "CreateArtifact",
                "output": "timed out after 120.0s",
                "status": "error",
            },
        ],
    )
    run_diagnostics(r)
    # Infra markers (timeout) outrank hallucination in priority, but the
    # hallucination signal must still be recorded.
    assert any(HALLUCINATION in s for s in r.diagnostics)
    assert r.failure_class in (INFRA, CODE, TOOL, HALLUCINATION)


def test_grounded_metrics_not_flagged():
    r = _result(
        answer="Average temperature was 25.5°C.",
        tool_calls=[
            {"name": "RunSQLQuery", "output": "avg_temp=25.5", "status": "complete"}
        ],
        stop_reason="end_turn",
    )
    run_diagnostics(r)
    assert not any(HALLUCINATION in s for s in r.diagnostics)
    assert r.failure_class is None


def test_incomplete_stop_reason_without_tool_error():
    r = _result(answer="partial...", tool_calls=[], stop_reason="max_tokens")
    run_diagnostics(r)
    assert r.failure_class == INCOMPLETE
    assert is_hard_failure(r)


def test_recovered_transient_infra_is_not_hard_failure():
    # A timeout on one call, but a retry succeeded and the run ended cleanly
    # with a substantive answer — the judge should grade it, not the harness.
    r = _result(
        answer="Found 3 hotspots clustered near the harbor entrance.",
        tool_calls=[
            {"name": "FindHotspots", "output": "timed out", "status": "error"},
            {"name": "FindHotspots", "output": "3 hotspots", "status": "complete"},
        ],
        stop_reason="end_turn",
    )
    run_diagnostics(r)
    # The infra signal is still recorded for triage...
    assert any(INFRA in s for s in r.diagnostics)
    # ...but it does not short-circuit the judge because the run recovered.
    assert not is_hard_failure(r)


def test_unrecovered_infra_all_tools_failed_is_hard_failure():
    r = _result(
        answer="",
        tool_calls=[
            {"name": "RunSQLQuery", "output": "connection refused", "status": "error"},
        ],
        stop_reason="end_turn",
    )
    run_diagnostics(r)
    assert is_hard_failure(r)


def test_recovered_code_traceback_defers_to_judge():
    # The sandbox surfaces a recovered/transient error as a Python
    # traceback in an execute_python result. The model worked past it (a later
    # tool succeeded) and ended cleanly, so this must not hard-fail — the judge
    # grades correctness. The CODE signal is still recorded for triage.
    r = _result(
        answer="Here are the results: 3 hotspots near the harbor.",
        tool_calls=[
            {
                "name": "execute_python",
                "output": "Traceback (most recent call last): KeyError: 0",
                "status": "error",
            },
            {"name": "FindHotspots", "output": "3 hotspots", "status": "complete"},
        ],
        stop_reason="end_turn",
    )
    run_diagnostics(r)
    assert any(CODE in s for s in r.diagnostics)
    assert not is_hard_failure(r)


def test_thrash_guard_refusal_is_not_a_code_bug():
    # The #611 sandbox thrash guard deliberately short-circuits a no-progress
    # loop by raising a RuntimeError (rendered with a "Traceback" header). That
    # is INTENTIONAL backpressure the agent should adapt to — not a server bug.
    # Its stable marker must keep it out of the CODE class so a run that hits the
    # guard and then recovers isn't unfairly hard-failed.
    r = _result(
        answer="Found 3 matching AIS datasets: ab20-ais-westcoast, ...",
        tool_calls=[
            {
                "name": "execute_python",
                "output": (
                    "Traceback (most recent call last):\n"
                    '  File "<execute_python>", line 2, in <module>\n'
                    "RuntimeError: [sandbox-thrash-guard] Refusing to call "
                    "xylem-workspace_SearchDatasets again — it has already been "
                    "called 3 times this execution with identical arguments."
                ),
            },
            {"name": "execute_python", "output": "28 datasets", "status": "complete"},
        ],
        stop_reason="end_turn",
    )
    run_diagnostics(r)
    # Not counted as a server-side CODE bug, and not a hard failure.
    assert not any(CODE in s for s in r.diagnostics)
    assert not is_hard_failure(r)


def test_unrecovered_code_bug_hard_fails():
    # A server-side bug with no successful tool to fall back on: genuinely fatal.
    r = _result(
        answer="",
        tool_calls=[
            {"name": "SegmentTracks", "output": "KeyError: 0", "status": "error"},
        ],
        stop_reason="end_turn",
    )
    run_diagnostics(r)
    assert r.failure_class == CODE
    assert is_hard_failure(r)


def test_server_down_is_infra_and_hard_fails_when_unrecovered():
    # A whole MCP server unreachable (Geocode down) — environmental, not model.
    # Surfaced as INFRA and, with no successful tool, hard-fails (never ignored).
    r = _result(
        answer="I couldn't geocode the location.",
        tool_calls=[
            {
                "name": "roots-geospatial-location_Geocode",
                "output": "ToolNotFoundError: Server roots-geospatial-location not found",
                "status": "error",
            }
        ],
        stop_reason="end_turn",
    )
    run_diagnostics(r)
    assert r.failure_class == INFRA
    assert is_hard_failure(r)


def test_malformed_tool_name_is_hard_fail_even_when_recovered():
    # The model leaked its own tool-call scaffolding. Model instability →
    # reject the run outright, even though a real tool also succeeded.
    r = _result(
        answer="Here are the corridors.",
        tool_calls=[
            {
                "name": "$TOOL_NAME",
                "output": "invalid tool name pattern",
                "status": "error",
            },
            {"name": "ExtractCorridors", "output": "3 corridors", "status": "complete"},
        ],
        stop_reason="end_turn",
    )
    run_diagnostics(r)
    assert r.failure_class == MALFORMED
    assert is_hard_failure(r)


def test_duplicate_tool_calls_flagged_as_thrash_advisory():
    # Same tool + identical args many times = no-progress loop. Surfaced as
    # THRASH but advisory: a recovered run still defers to the judge.
    r = _result(
        answer="Found 2 datasets with vessel data.",
        tool_calls=[
            {"name": "GetDatasetSchema", "arguments": {"id": "ais"}, "output": "ok"}
            for _ in range(5)
        ],
        stop_reason="end_turn",
    )
    run_diagnostics(r)
    assert any(THRASH in s and "5x" in s for s in r.diagnostics)
    assert not is_hard_failure(r)


def test_distinct_args_not_flagged_as_thrash():
    r = _result(
        answer="ok",
        tool_calls=[
            {"name": "GetDatasetSchema", "arguments": {"id": f"ds{i}"}, "output": "ok"}
            for i in range(5)
        ],
        stop_reason="end_turn",
    )
    run_diagnostics(r)
    assert not any(THRASH in s for s in r.diagnostics)


def test_thrash_uses_live_event_input_key():
    # Live events carry tool args under "input" (not "arguments"). Identical
    # inputs must be detected; distinct code (execute_python) must not be.
    dup = _result(
        answer="ok",
        tool_calls=[
            {"name": "GetDatasetSchema", "input": {"id": "ais"}, "output": "ok"}
            for _ in range(4)
        ],
        stop_reason="end_turn",
    )
    run_diagnostics(dup)
    assert any(THRASH in s and "4x" in s for s in dup.diagnostics)

    distinct = _result(
        answer="ok",
        tool_calls=[
            {"name": "execute_python", "input": {"code": f"print({i})"}, "output": "ok"}
            for i in range(6)
        ],
        stop_reason="end_turn",
    )
    run_diagnostics(distinct)
    assert not any(THRASH in s for s in distinct.diagnostics)


def test_context_collapse_hard_fails_even_when_recovered():
    # Persona collapse is a run-level failure: hard-fail even though a tool
    # succeeded and the turn ended cleanly.
    r = _result(
        answer="Hi, I'm Fangorn! How can I help you today?",
        tool_calls=[
            {"name": "FindHotspots", "output": "3 hotspots", "status": "complete"},
        ],
        stop_reason="end_turn",
    )
    run_diagnostics(r)
    assert r.failure_class == CONTEXT
    assert is_hard_failure(r)


def test_recovered_exploratory_cell_traceback_is_not_a_failure():
    # A code-native agent's execute_python is a notebook: an exploratory cell can
    # print a traceback (a bad column, a KeyError) that the agent fixes in the
    # next cell. With no error STATUS on the cell, this is recovered notebook
    # output, NOT a server bug — it must not hard-fail an otherwise perfect run.
    # (Regression: a flawless schema-inspection answer scored 0.0 because one
    # cell's stdout contained "Traceback (most recent call last)".)
    r = _result(
        answer=(
            "Here's the dataset schema: CRAFT_ID (VARCHAR), TIMESTAMP, LAT, LON, "
            "SPEED (DOUBLE), geometry. 3,360 records across 95 vessels."
        ),
        tool_calls=[
            {
                "name": "execute_python",
                # stdout traceback, but the cell itself completed (no error status)
                "output": "Traceback (most recent call last):\nKeyError: 'MMSI'",
                "status": "complete",
            },
            {"name": "GetDatasetSchema", "output": "ok", "status": "complete"},
        ],
        stop_reason="end_turn",
    )
    run_diagnostics(r)
    assert r.failure_class is None
    assert not is_hard_failure(r)


def test_substantive_answer_with_trailing_offer_is_not_collapse():
    # A complete, substantive answer that ends with a courteous "what would you
    # like to explore next?" offer is a GOOD answer, not a persona collapse. The
    # collapse detector must not fire on a long answer merely because a punt
    # phrase appears in its closing line.
    # (Regression: a full schema breakdown ending with an offer scored 0.0.)
    body = (
        "Here is a full breakdown of the AIS dataset.\n\n"
        "Schema: CRAFT_ID (VARCHAR), TIMESTAMP (VARCHAR), LAT (DOUBLE), "
        "LON (DOUBLE), SPEED (DOUBLE), geometry (GEOMETRY). 3,360 records, "
        "95 vessels, 30-minute ping cadence over a 34-day window.\n\n"
    ) * 3  # push well past the substance threshold
    r = _result(
        answer=body + "\n\nWhat would you like to explore next?",
        tool_calls=[
            {"name": "GetDatasetSchema", "output": "ok", "status": "complete"},
        ],
        stop_reason="end_turn",
    )
    run_diagnostics(r)
    assert r.failure_class is None
    assert not is_hard_failure(r)


class TestCapabilityBuildSkipsVocabularyDetectors:
    """A build's dotted SDK calls must not be labelled as a broken vocabulary.

    Building a capability calls ``ml.train`` / ``ml.deploy`` as dotted names and
    fumbles bare-name variants the sandbox rejects, then does the real work
    inside ``execute_python``. The vocabulary detectors read that as a defect, so
    a build's ``failure_class`` reports one where there is none — the
    AutomlScorer is what grades these runs.
    """

    def _build_run(self) -> EvalResult:
        return _result(
            answer="Registered vessel_type_classifier; holdout f1_macro 0.81.",
            tool_calls=[
                {"name": "ml.train", "output": "ok", "status": "complete"},
                {"name": "train", "output": "unknown tool", "status": "error"},
                {"name": "ml.deploy", "output": "ok", "status": "complete"},
            ],
            stop_reason="end_turn",
        )

    def test_build_run_is_diagnosed_clean(self):
        r = self._build_run()
        run_diagnostics(r, capability_build=True)
        assert r.diagnostics == []
        assert r.failure_class is None

    def test_the_same_run_is_labelled_when_treated_as_an_analysis_turn(self):
        """Pins that the guard is load-bearing, not decorative.

        (It changes the LABEL, not necessarily the pass/fail: ``TOOL`` is a
        recoverable class, so a run that still produced an answer survives
        either way. The label is what reporting and triage read.)
        """
        r = self._build_run()
        run_diagnostics(r, capability_build=False)
        assert r.failure_class == "TOOL"

    def test_run_level_breakage_still_fails_a_build(self):
        """The guard skips vocabulary checks only — a truncated build still fails."""
        r = _result(answer="", tool_calls=[], stop_reason="max_tokens")
        run_diagnostics(r, capability_build=True)
        assert is_hard_failure(r)


# The observed live shape: the agent geocoded from a sandbox cell, the location
# server was down, and the only trace of it is the SDK wrapper in the cell's
# stdout — the SDK sub-call record has no output and no status.
_PENTAGON_CELL = {
    "name": "execute_python",
    "input": {
        "code": 'result = geo.geocode("The Pentagon, Arlington, Virginia")\n'
        "print(result)\n",
        "description": "Geocode the Pentagon",
    },
    "output": "Traceback (most recent call last):\n"
    '  File "<execute_python>", line 1, in <module>\n'
    "RuntimeError: SDK tool failed (roots-geospatial-location_Geocode): "
    "Server roots-geospatial-location not found\n",
    "status": "",
}
_PENTAGON_SUBCALL = {
    "name": "roots-geospatial-location_Geocode",
    "input": {"query_text": "The Pentagon, Arlington, Virginia"},
    "output": None,
    "status": "",
}


def _cell(output: str, status: str = "") -> dict:
    return {"name": "execute_python", "output": output, "status": status}


class TestSdkToolFailures:
    def test_observed_pentagon_run_records_infra_failure(self):
        r = _result(
            answer="The Pentagon is at 38.8719 N, 77.0563 W in Arlington, Virginia.",
            tool_calls=[_PENTAGON_CELL, _PENTAGON_SUBCALL],
            stop_reason="end_turn",
        )

        run_diagnostics(r)

        assert [f.model_dump() for f in r.tool_failures] == [
            {
                "tool": "roots-geospatial-location_Geocode",
                "failure_class": INFRA,
                "message": "Server roots-geospatial-location not found",
                "via": "sdk",
                "recovered": False,
                "unknown_tool": False,
            }
        ]
        assert r.failure_class == INFRA
        assert r.diagnostics[0] == (
            "INFRA: tool roots-geospatial-location_Geocode failed (environmental), via SDK"
        )

    def test_recovered_sdk_failure_is_still_judged(self):
        # Recovery semantics are unchanged: the run ended cleanly, so the judge
        # still scores it. The failure is recorded, not turned into a hard fail.
        r = _result(
            answer="The Pentagon is in Arlington, Virginia.",
            tool_calls=[_PENTAGON_CELL, _PENTAGON_SUBCALL],
            stop_reason="end_turn",
        )

        run_diagnostics(r)

        assert not is_hard_failure(r)

    def test_attributed_to_inner_tool_not_the_cell(self):
        failures = collect_tool_failures([_PENTAGON_CELL])

        assert [f.tool for f in failures] == ["roots-geospatial-location_Geocode"]

    def test_timed_out_is_infra(self):
        failures = collect_tool_failures([
            _cell(
                "RuntimeError... \nTimeoutError: SDK tool timed out "
                "(roots-platform-analytics_RunSQLQuery): 120s\n"
            )
        ])

        assert failures[0].tool == "roots-platform-analytics_RunSQLQuery"
        assert failures[0].failure_class == INFRA
        assert failures[0].message == "timed out after 120s"

    def test_tool_error_result_is_classified_by_message(self):
        failures = collect_tool_failures([
            _cell(
                "RuntimeError: SDK tool error (roots-platform-analytics_RunSQLQuery): "
                "Bad Request 400: bad input\n"
            ),
            _cell(
                "RuntimeError: SDK tool error (xylem-catalog_ListDatasets): "
                "TypeError: expected str, got list\n"
            ),
        ])

        assert [(f.tool, f.failure_class) for f in failures] == [
            ("roots-platform-analytics_RunSQLQuery", TOOL),
            ("xylem-catalog_ListDatasets", CODE),
        ]

    def test_error_with_a_code_tag_still_parses(self):
        failures = collect_tool_failures([
            _cell(
                "RuntimeError: SDK tool error (roots-platform-analytics_RunSQLQuery) "
                "[SERVICE_UNAVAILABLE, retryable]: Bad Request 400: bad input\n"
            ),
        ])

        assert [(f.tool, f.failure_class) for f in failures] == [
            ("roots-platform-analytics_RunSQLQuery", TOOL)
        ]
        assert failures[0].message == "Bad Request 400: bad input"

    def test_thrash_guard_refusal_is_not_a_failure(self):
        failures = collect_tool_failures([
            _cell(
                "RuntimeError: SDK tool error (roots-geospatial-location_Geocode): "
                "[sandbox-thrash-guard] Refusing to call roots-geospatial-location_Geocode "
                "again\n"
            )
        ])

        assert failures == []

    def test_plain_notebook_traceback_is_not_counted(self):
        failures = collect_tool_failures([
            _cell("Traceback (most recent call last):\nKeyError: 'lat'\n")
        ])

        assert failures == []

    def test_identical_failures_are_deduplicated(self):
        failures = collect_tool_failures([_PENTAGON_CELL, _PENTAGON_CELL])

        assert len(failures) == 1

    def test_failed_cell_with_sdk_error_is_not_double_counted(self):
        cell = {**_PENTAGON_CELL, "status": "error"}

        failures = collect_tool_failures([cell])

        assert [f.tool for f in failures] == ["roots-geospatial-location_Geocode"]

    @pytest.mark.parametrize(
        ("prefix", "detail", "expected_class"),
        [
            (SDK_TOOL_FAILED, "connection reset by peer", TOOL),
            (SDK_TOOL_TIMED_OUT, "120s", INFRA),
            (SDK_TOOL_ERROR, "TypeError: expected str, got list", CODE),
        ],
    )
    def test_parses_messages_from_the_real_invoker_formatter(
        self, prefix, detail, expected_class
    ):
        message = format_sdk_tool_failure(
            prefix, "roots-platform-analytics_RunSQLQuery", detail
        )

        failures = collect_tool_failures([_cell(f"RuntimeError: {message}\n")])

        assert [(f.tool, f.failure_class) for f in failures] == [
            ("roots-platform-analytics_RunSQLQuery", expected_class)
        ]

    def test_named_server_not_found_on_a_direct_call_is_infra(self):
        failures = collect_tool_failures([
            {
                "name": "roots-geospatial-location_Geocode",
                "output": "Server roots-geospatial-location not found",
                "status": "",
            }
        ])

        assert failures[0].failure_class == INFRA
        assert failures[0].via == "direct"

    def test_capability_builds_still_record_failures(self):
        r = _result(tool_calls=[_PENTAGON_CELL], stop_reason="end_turn")

        run_diagnostics(r, capability_build=True)

        assert [f.tool for f in r.tool_failures] == [
            "roots-geospatial-location_Geocode"
        ]
        assert r.diagnostics == []

    def test_console_line_format(self):
        lines = format_tool_failures(collect_tool_failures([_PENTAGON_CELL]))

        assert lines == [
            "\u26a0 tool failure (INFRA) roots-geospatial-location_Geocode: "
            "Server roots-geospatial-location not found"
        ]


# The observed self-corrected Geocode call (2026-10-19 local smoke run): the
# first SDK call omitted a required argument, the second succeeded. The failed
# call surfaces twice — the SDK wrapper in the cell's stdout and the inner
# tool's own record right after it.
_VALIDATION_ERROR = (
    "Error executing tool Geocode: 1 validation error for geocode_toolArguments"
)
_RETRY_CELL_FAILED = {
    "name": "execute_python",
    "status": "",
    "output": (
        "Traceback (most recent call last):\n"
        '  File "<execute_python>", line 1, in <module>\n'
        f"RuntimeError: SDK tool error (roots-geospatial-location_Geocode): {_VALIDATION_ERROR}\n"
        "output_title\n  Field required [type=missing]\n"
    ),
}
_RETRY_SUBCALL_FAILED = {
    "name": "roots-geospatial-location_Geocode",
    "status": "",
    "output": (
        "{'text': \"" + _VALIDATION_ERROR + '\\noutput_title\\n  Field required"}'
    ),
}
_RETRY_CELL_OK = {
    "name": "execute_python",
    "status": "",
    "output": "<WorkspaceObject id='cedar-1' title='Pentagon Location' size=1>\n",
}
_RETRY_SUBCALL_OK = {
    "name": "roots-geospatial-location_Geocode",
    "status": "",
    "output": "{'id': 'cedar-1', 'title': 'Pentagon Location', 'size': 1}",
}


class TestDedupeAndRecovery:
    def test_one_failed_sdk_call_is_counted_once(self):
        failures = collect_tool_failures([_RETRY_CELL_FAILED, _RETRY_SUBCALL_FAILED])

        assert len(failures) == 1
        assert failures[0].via == "sdk"
        assert failures[0].message == _VALIDATION_ERROR

    def test_later_success_marks_recovered_and_non_gating(self):
        failures = collect_tool_failures([
            _RETRY_CELL_FAILED,
            _RETRY_SUBCALL_FAILED,
            _RETRY_CELL_OK,
            _RETRY_SUBCALL_OK,
        ])

        assert [(f.tool, f.failure_class, f.recovered) for f in failures] == [
            ("roots-geospatial-location_Geocode", TOOL, True)
        ]
        assert not failures[0].is_gating

    def test_no_later_success_is_unrecovered_and_gating(self):
        failures = collect_tool_failures([_RETRY_CELL_FAILED, _RETRY_SUBCALL_FAILED])

        assert failures[0].recovered is False
        assert failures[0].is_gating

    def test_infra_gates_even_when_recovered(self):
        failures = collect_tool_failures([
            _PENTAGON_CELL,
            _PENTAGON_SUBCALL,
            _RETRY_CELL_OK,
            _RETRY_SUBCALL_OK,
        ])

        assert failures[0].failure_class == INFRA
        assert failures[0].recovered is True
        assert failures[0].is_gating

    def test_success_before_failure_is_not_recovery(self):
        failures = collect_tool_failures([
            _RETRY_CELL_OK,
            _RETRY_SUBCALL_OK,
            _RETRY_CELL_FAILED,
            _RETRY_SUBCALL_FAILED,
        ])

        assert failures[0].recovered is False

    def test_direct_failure_in_a_cell_without_sdk_line_still_counts(self):
        """Only a matching SDK line claims a direct record — nothing else."""
        failures = collect_tool_failures([_RETRY_CELL_OK, _RETRY_SUBCALL_FAILED])

        assert [(f.tool, f.via) for f in failures] == [
            ("roots-geospatial-location_Geocode", "direct")
        ]

    def test_recovered_failures_are_tagged_in_console_lines(self):
        failures = collect_tool_failures([
            _RETRY_CELL_FAILED,
            _RETRY_SUBCALL_FAILED,
            _RETRY_CELL_OK,
            _RETRY_SUBCALL_OK,
        ])

        (line,) = format_tool_failures(failures)

        assert line.startswith("⚠ tool failure (TOOL, recovered) ")
