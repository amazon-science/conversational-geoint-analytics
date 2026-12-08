"""Static tests for the chat-turn event readers in ``chat_turn_events``.

Pure unit tests — no cluster. They pin the two ways the session-lineage test
used to mis-read a turn: joining streamed token chunks with newlines (which cut
``cedar-465e7117e64a`` down to ``cedar``), and depending on the agent printing
an id at all.
"""

from __future__ import annotations

import json

import pytest
from chat_turn_events import call_log, persisted_ids, turn_text

pytestmark = pytest.mark.static


def _end(entries: list[dict]) -> dict:
    return {"type": "response_end", "metadata": {"call_log": entries}}


class TestTurnText:
    def test_streamed_chunks_join_without_splitting_an_id(self) -> None:
        events = [
            {"type": "content", "content": "Done.\nDATASET=cedar"},
            {"type": "content", "content": "-465e7117e64a"},
        ]

        assert "DATASET=cedar-465e7117e64a" in turn_text(events)

    def test_tool_results_and_terminal_content_are_separate_blocks(self) -> None:
        events = [
            {"type": "content", "content": "Fetch"},
            {"type": "content", "content": "ing"},
            {"type": "tool_return", "result": "rows=12"},
            {"type": "content", "content": "All done"},
            {"type": "response_end", "metadata": {"final_content": "All done"}},
        ]

        assert turn_text(events) == "Fetching\nrows=12\nAll done\nAll done"


class TestCallLog:
    def test_collects_entries_from_the_terminal_event(self) -> None:
        entries = [{"tool_name": "a"}, {"tool_name": "b"}]
        events = [{"type": "content", "content": "x"}, _end(entries)]

        assert call_log(events) == entries

    def test_no_terminal_event_means_no_entries(self) -> None:
        assert call_log([{"type": "content", "content": "x"}]) == []


class TestPersistedIds:
    def test_takes_datastore_refs_in_call_order(self) -> None:
        entries = [
            {"tool_name": "fetch", "datastore_ref": "cedar-465e7117e64a"},
            {"tool_name": "info", "datastore_ref": None, "result": "text"},
            {"tool_name": "sql", "datastore_ref": "cedar-de605b9d1fe7"},
        ]

        assert persisted_ids(entries) == ["cedar-465e7117e64a", "cedar-de605b9d1fe7"]

    def test_skips_errored_calls(self) -> None:
        entries = [
            {"tool_name": "fetch", "is_error": True, "datastore_ref": "cedar-bad"},
            {"tool_name": "fetch", "datastore_ref": "cedar-good"},
        ]

        assert persisted_ids(entries) == ["cedar-good"]

    def test_falls_back_to_the_result_id(self) -> None:
        entries = [{"tool_name": "save", "result": json.dumps({"id": "art-1"})}]

        assert persisted_ids(entries) == ["art-1"]

    def test_filters_by_tool_name(self) -> None:
        entries = [
            {"tool_name": "fetch", "datastore_ref": "cedar-1"},
            {
                "tool_name": "roots-platform-artifacts_SaveArtifact",
                "datastore_ref": "art-1",
            },
        ]

        assert persisted_ids(entries, "roots-platform-artifacts_SaveArtifact") == [
            "art-1"
        ]
