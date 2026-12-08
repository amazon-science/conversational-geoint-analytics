"""Tests for tool-call timing extraction from execution events.

Regression coverage for the latency-reporting bug where tool calls were
extracted with the wrong argument key, double-counted (call + return), and
stripped of real per-call duration — which made every tool appear to start at
the same moment at the end of the trace.
"""

from packages.tests.eval.harness.runner import (
    _extract_tool_calls_from_events,
    _parse_tool_result,
)
from packages.tests.eval.harness.timeutils import iso_to_ns


class TestIsoToNs:
    def test_parses_iso_with_offset(self):
        ns = iso_to_ns("2026-06-11T10:00:00+00:00")
        assert ns is not None
        assert ns % 1_000_000_000 == 0

    def test_parses_zulu_suffix(self):
        assert iso_to_ns("2026-06-11T10:00:00Z") is not None

    def test_empty_returns_none(self):
        assert iso_to_ns("") is None

    def test_garbage_returns_none(self):
        assert iso_to_ns("not-a-timestamp") is None


class TestExtractToolCalls:
    def test_pairs_call_and_return_into_single_record(self):
        events = [
            {
                "type": "tool_call",
                "tool_name": "Geocode",
                "tool_args": {"q": "Pentagon"},
                "tool_id": "tc-1",
                "timestamp": "2026-06-11T10:00:00+00:00",
            },
            {
                "type": "tool_return",
                "tool_name": "Geocode",
                "tool_id": "tc-1",
                "timestamp": "2026-06-11T10:00:02+00:00",
            },
        ]

        calls = _extract_tool_calls_from_events(events)

        # One record per invocation — not one per call AND one per return.
        assert len(calls) == 1
        assert calls[0]["name"] == "Geocode"
        # Input comes from tool_args, not the wrong "arguments" key.
        assert calls[0]["input"] == {"q": "Pentagon"}
        # Start offset preserved from the call event.
        assert calls[0]["timestamp"] == "2026-06-11T10:00:00+00:00"
        # Real duration recovered from call -> return (2 seconds).
        assert calls[0]["duration_ms"] == 2000

    def test_distinct_calls_keep_distinct_timestamps(self):
        events = [
            {
                "type": "tool_call",
                "tool_name": "A",
                "tool_args": {},
                "tool_id": "1",
                "timestamp": "2026-06-11T10:00:00+00:00",
            },
            {
                "type": "tool_return",
                "tool_name": "A",
                "tool_id": "1",
                "timestamp": "2026-06-11T10:00:01+00:00",
            },
            {
                "type": "tool_call",
                "tool_name": "B",
                "tool_args": {},
                "tool_id": "2",
                "timestamp": "2026-06-11T10:00:05+00:00",
            },
            {
                "type": "tool_return",
                "tool_name": "B",
                "tool_id": "2",
                "timestamp": "2026-06-11T10:00:06+00:00",
            },
        ]

        calls = _extract_tool_calls_from_events(events)

        assert [c["name"] for c in calls] == ["A", "B"]
        # The two calls happened at different times — not bunched together.
        assert calls[0]["timestamp"] != calls[1]["timestamp"]
        assert iso_to_ns(calls[0]["timestamp"]) < iso_to_ns(calls[1]["timestamp"])

    def test_orphan_return_captured_for_sandbox_inner_tool(self):
        # Sandbox inner tools surface only as returns.
        events = [
            {
                "type": "tool_return",
                "tool_name": "InnerTool",
                "tool_id": "x",
                "timestamp": "2026-06-11T10:00:03+00:00",
            },
        ]

        calls = _extract_tool_calls_from_events(events)

        assert len(calls) == 1
        assert calls[0]["name"] == "InnerTool"
        assert calls[0]["duration_ms"] == 0

    def test_sandbox_inner_tool_uses_embedded_duration_and_result(self):
        # execute_python call + inner MCP tool return (separate sandbox id
        # scheme), with the real duration_ms embedded in the result payload.
        events = [
            {
                "type": "tool_call",
                "tool_name": "execute_python",
                "tool_args": {"code": "workspace.datasets()"},
                "tool_id": "tooluse_abc",
                "timestamp": "2026-06-11T10:00:00.000000Z",
            },
            {
                "type": "tool_return",
                "tool_name": "xylem-workspace_ListWorkspaceDatasets",
                "tool_id": "cedar-111",
                "timestamp": "2026-06-11T10:00:01.071000Z",
                "result": "{'status': 'complete', 'duration_ms': 1071, 'error': None}",
            },
        ]

        calls = _extract_tool_calls_from_events(events)

        assert [c["name"] for c in calls] == [
            "execute_python",
            "xylem-workspace_ListWorkspaceDatasets",
        ]

        execute, inner = calls
        # Inner tool keeps its real embedded duration and result/status.
        assert inner["duration_ms"] == 1071
        assert inner["status"] == "complete"
        assert "duration_ms" in inner["output"]
        # Its span is placed at [return - duration, return].
        assert inner["timestamp"] == "2026-06-11T10:00:00+00:00"

        # execute_python has no same-id return, so its duration is backfilled from
        # the gap to the next event (1071ms) — not the 1ms floor.
        assert execute.get("input") == {"code": "workspace.datasets()"}
        assert execute["duration_ms"] == 1071

    def test_failed_inner_tool_status(self):
        events = [
            {
                "type": "tool_return",
                "tool_name": "roots-geospatial-location_Geocode",
                "tool_id": "cedar-222",
                "timestamp": "2026-06-11T10:00:05.069000Z",
                "result": (
                    "{'status': 'failed', 'duration_ms': 69, "
                    "'error': {'error': 'Server not found'}}"
                ),
            },
        ]

        calls = _extract_tool_calls_from_events(events)

        assert len(calls) == 1
        assert calls[0]["status"] == "failed"
        assert calls[0]["duration_ms"] == 69

    def test_dict_events_passthrough(self):
        events = {"tool_calls": [{"name": "X", "input": {}}]}
        assert _extract_tool_calls_from_events(events) == [{"name": "X", "input": {}}]

    def test_missing_timestamps_yield_zero_duration(self):
        events = [
            {
                "type": "tool_call",
                "tool_name": "A",
                "tool_args": {},
                "tool_id": "1",
                "timestamp": "",
            },
            {
                "type": "tool_return",
                "tool_name": "A",
                "tool_id": "1",
                "timestamp": "",
            },
        ]

        calls = _extract_tool_calls_from_events(events)

        assert len(calls) == 1
        assert calls[0]["duration_ms"] == 0


class TestParseToolResult:
    def test_parses_dict_repr_string(self):
        dur, status = _parse_tool_result(
            "{'status': 'complete', 'duration_ms': 1071, 'error': None}"
        )
        assert dur == 1071
        assert status == "complete"

    def test_parses_actual_dict(self):
        dur, status = _parse_tool_result({"status": "failed", "duration_ms": 69})
        assert dur == 69
        assert status == "failed"

    def test_plain_text_result(self):
        assert _parse_tool_result("just some text") == (None, "")

    def test_none_result(self):
        assert _parse_tool_result(None) == (None, "")

    def test_dict_without_duration(self):
        dur, status = _parse_tool_result("{'status': 'complete'}")
        assert dur is None
        assert status == "complete"
