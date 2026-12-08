"""Tests for SessionExecutionLog — the per-session execution-id accumulator.

Backs session-scoped artifact lineage: every turn appends its execution id, and
a save reads back the full set so the artifact credits datasets consumed in any
turn. These pin append + dedupe + first-seen order, the size cap, and the
best-effort fallback (a Valkey failure degrades to per-turn, never raises).
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest

from fangorn.entmoot.infrastructure.sandbox.session_execution_log import (
    _MAX_EXECUTION_IDS,
    SessionExecutionLog,
)
from fangorn.entmoot.infrastructure.sandbox.session_key import SessionKey


class _FakeValkey:
    """In-memory stand-in for ValkeyClient (get/put over a dict)."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.store.get(key)

    async def put(self, key: str, value: str, ttl: int | None = None) -> None:
        self.store[key] = value


KEY = SessionKey(workspace_id="ws-1", user_id="user-1", session_id="sess-1")


class TestSessionExecutionLog:
    async def test_record_then_list_round_trip(self):
        log = SessionExecutionLog(_FakeValkey(), ttl_s=3600)
        await log.record(KEY, "exec-0")
        await log.record(KEY, "exec-1")
        assert await log.list(KEY) == ["exec-0", "exec-1"]

    async def test_dedupe_preserves_first_seen_order(self):
        log = SessionExecutionLog(_FakeValkey(), ttl_s=3600)
        await log.record(KEY, "exec-0")
        await log.record(KEY, "exec-1")
        await log.record(KEY, "exec-0")  # a retried turn — must not duplicate
        assert await log.list(KEY) == ["exec-0", "exec-1"]

    async def test_empty_execution_id_is_ignored(self):
        log = SessionExecutionLog(_FakeValkey(), ttl_s=3600)
        await log.record(KEY, "")
        assert await log.list(KEY) == []

    async def test_missing_key_lists_empty(self):
        log = SessionExecutionLog(_FakeValkey(), ttl_s=3600)
        assert (
            await log.list(
                SessionKey(
                    workspace_id="ws-1", user_id="user-1", session_id="never-seen"
                )
            )
            == []
        )

    async def test_size_cap_keeps_newest(self):
        log = SessionExecutionLog(_FakeValkey(), ttl_s=3600)
        for i in range(_MAX_EXECUTION_IDS + 5):
            await log.record(KEY, f"exec-{i}")
        ids = await log.list(KEY)
        assert len(ids) == _MAX_EXECUTION_IDS
        # The oldest were dropped; the newest are kept.
        assert ids[-1] == f"exec-{_MAX_EXECUTION_IDS + 4}"
        assert "exec-0" not in ids

    async def test_record_failure_is_swallowed(self):
        valkey = _FakeValkey()
        valkey.put = AsyncMock(side_effect=RuntimeError("valkey down"))
        log = SessionExecutionLog(valkey, ttl_s=3600)
        # Must not raise — provenance bookkeeping is best-effort.
        await log.record(KEY, "exec-0")

    async def test_get_failure_lists_empty(self):
        valkey = _FakeValkey()
        valkey.get = AsyncMock(side_effect=RuntimeError("valkey down"))
        log = SessionExecutionLog(valkey, ttl_s=3600)
        assert await log.list(KEY) == []

    async def test_corrupt_blob_lists_empty(self):
        valkey = _FakeValkey()
        valkey.store[SessionExecutionLog._redis_key(KEY)] = "{not json"
        log = SessionExecutionLog(valkey, ttl_s=3600)
        assert await log.list(KEY) == []

    async def test_non_string_entries_filtered(self):
        valkey = _FakeValkey()
        valkey.store[SessionExecutionLog._redis_key(KEY)] = json.dumps([
            "exec-0",
            42,
            None,
            "exec-1",
        ])
        log = SessionExecutionLog(valkey, ttl_s=3600)
        assert await log.list(KEY) == ["exec-0", "exec-1"]


if __name__ == "__main__":  # pragma: no cover
    pytest.main([__file__, "-v"])


class TestASessionsLogIsItsOwners:
    async def test_a_colleague_on_the_same_chat_id_reads_none_of_it(self):
        log = SessionExecutionLog(_FakeValkey(), ttl_s=3600)
        await log.record(
            SessionKey(workspace_id="ws-1", user_id="owner", session_id="chat-1"),
            "exec-0",
        )

        assert (
            await log.list(
                SessionKey(
                    workspace_id="ws-1", user_id="colleague", session_id="chat-1"
                )
            )
            == []
        )
