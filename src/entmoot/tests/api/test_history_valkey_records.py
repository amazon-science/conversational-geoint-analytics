"""Regression tests for Valkey execution-record parsing in the history route.

A single malformed record (e.g. a legacy ``token_usage`` persisted as a JSON
string before the ExecutionRecord DTO made it a dict) must not blank the whole
executions listing. Valkey supplies the live nonterminal overlay while terminal
execution history remains authoritative in Postgres.
"""

from unittest.mock import AsyncMock

import pytest

from fangorn.entmoot.api.routes.history import (
    _list_from_valkey,
    _valkey_state_to_record,
)
from fangorn.entmoot.domain.models.agent import ExecutionStatus
from fangorn.heartwood import RequestContext

_CONTEXT = RequestContext(
    workspace_id="ws-1", principal_id="user-1", auth_token="token"
)


def _base_state(**overrides) -> dict:
    state = {
        "execution_id": "exec-1",
        "user_id": "user-1",
        "workspace_id": "ws-1",
        "status": "running",
        "tool_call_count": "2",
    }
    state.update(overrides)
    return state


class TestValkeyStateToRecord:
    def test_token_usage_as_dict(self):
        """A normal dict token_usage round-trips."""
        rec = _valkey_state_to_record(
            _base_state(
                status="completed",
                token_usage={"input_tokens": 10, "total_tokens": 12},
            )
        )
        assert rec.token_usage["total_tokens"] == 12
        assert rec.status == ExecutionStatus.COMPLETED

    def test_token_usage_as_json_string_is_coerced(self):
        """Legacy records store token_usage as a JSON string — coerce to dict
        instead of failing validation (which used to blank the whole list)."""
        rec = _valkey_state_to_record(
            _base_state(token_usage='{"input_tokens": 2584, "total_tokens": 2619}')
        )
        assert rec.token_usage == {"input_tokens": 2584, "total_tokens": 2619}

    def test_token_usage_garbage_string_falls_back_to_empty(self):
        """An unparseable token_usage string degrades to {}, never raises."""
        rec = _valkey_state_to_record(_base_state(token_usage="not-json"))
        assert rec.token_usage == {}

    def test_token_usage_missing_defaults_empty(self):
        rec = _valkey_state_to_record(_base_state())
        assert rec.token_usage == {}

    def test_session_id_projected(self):
        """session_id from the exec hash reaches the record — the client's
        resume path matches running executions to the open chat by it."""
        rec = _valkey_state_to_record(_base_state(session_id="chat-42"))
        assert rec.session_id == "chat-42"

    def test_session_id_missing_is_none(self):
        rec = _valkey_state_to_record(_base_state())
        assert rec.session_id is None

    def test_script_id_projected(self):
        """script_id from the exec hash reaches the record — the scripts
        viewport's run-history feed matches runs to a script by it."""
        rec = _valkey_state_to_record(_base_state(script_id="script-abc"))
        assert rec.script_id == "script-abc"

    def test_script_id_missing_is_none(self):
        rec = _valkey_state_to_record(_base_state())
        assert rec.script_id is None


def _valkey_with(entries: list[dict]) -> AsyncMock:
    """Mock ValkeyClient whose scan_hashes yields (key, state) pairs."""
    valkey = AsyncMock()
    valkey.scan_hashes = AsyncMock(
        return_value=[
            (f"exec:{s.get('execution_id', i)}", s) for i, s in enumerate(entries)
        ]
    )
    return valkey


class TestListFromValkeyResilience:
    """The list path must survive a single malformed record.

    One bad live record must not blank the entire executions listing or hide
    other scheduler-submitted executions from GET /executions.
    """

    @pytest.mark.asyncio
    async def test_one_bad_record_does_not_blank_the_list(self):
        good1 = _base_state(execution_id="good-1")
        # Invalid status → _valkey_state_to_record raises ValueError mid-scan.
        bad = _base_state(execution_id="bad", status="BOGUS_STATUS")
        good2 = _base_state(execution_id="good-2")

        records = await _list_from_valkey(
            _valkey_with([good1, bad, good2]),
            context=_CONTEXT,
            status=None,
            started_after=None,
            started_before=None,
        )

        # The two good records survive; the bad one is skipped, not fatal.
        ids = {r.id for r in records}
        assert ids == {"good-1", "good-2"}

    @pytest.mark.asyncio
    async def test_workspace_filter_applies(self):
        mine = _base_state(execution_id="mine", workspace_id="ws-1")
        other = _base_state(execution_id="other", workspace_id="ws-2")

        records = await _list_from_valkey(
            _valkey_with([mine, other]),
            context=_CONTEXT,
            status=None,
            started_after=None,
            started_before=None,
        )
        assert {r.id for r in records} == {"mine"}

    @pytest.mark.asyncio
    async def test_script_id_filter_applies(self):
        """The run-history feed filters the Valkey path to one script's runs."""
        mine = _base_state(execution_id="mine", script_id="script-1")
        other = _base_state(execution_id="other", script_id="script-2")
        chat = _base_state(execution_id="chat")  # no script_id

        records = await _list_from_valkey(
            _valkey_with([mine, other, chat]),
            context=_CONTEXT,
            status=None,
            started_after=None,
            started_before=None,
            script_id="script-1",
        )
        assert {r.id for r in records} == {"mine"}

    @pytest.mark.asyncio
    async def test_all_bad_records_yields_empty_not_raise(self):
        """Even if every record is malformed, the listing degrades to empty
        rather than raising (the endpoint stays up)."""
        records = await _list_from_valkey(
            _valkey_with([_base_state(execution_id="b1", status="X")]),
            context=_CONTEXT,
            status=None,
            started_after=None,
            started_before=None,
        )
        assert records == []


class TestAColleaguesTurnIsNotListed:
    """A turn is its starter's to read; a script run is the workspace's."""

    @pytest.mark.asyncio
    async def test_only_own_turns_and_every_script_run_are_listed(self):
        mine = _base_state(execution_id="mine")
        colleagues_turn = _base_state(execution_id="turn", user_id="user-2")
        colleagues_run = _base_state(
            execution_id="run", user_id="user-2", script_id="script-1"
        )

        records = await _list_from_valkey(
            _valkey_with([mine, colleagues_turn, colleagues_run]),
            context=_CONTEXT,
            status=None,
            started_after=None,
            started_before=None,
        )

        assert {r.id for r in records} == {"mine", "run"}
