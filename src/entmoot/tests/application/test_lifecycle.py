"""Tests for ExecutionLifecycle."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from fangorn.entmoot.application.lifecycle import (
    _COMPLETED_TTL,
    _NON_COMPLETED_TTL,
    _VALID_TRANSITIONS,
    ExecutionLifecycle,
    IllegalTransitionError,
)
from fangorn.entmoot.domain.models.agent import ExecutionStatus

# "Which statuses are final" now lives on the enum (``ExecutionStatus
# .is_terminal``) instead of being restated per module. Derived here rather than
# hardcoded so these tests keep covering the real set if a status is added.
_TERMINAL = frozenset(s for s in ExecutionStatus if s.is_terminal)


@pytest.fixture
def valkey():
    mock = AsyncMock()
    mock.hset = AsyncMock()
    mock.hgetall = AsyncMock(return_value={})
    mock.expire = AsyncMock()
    mock.exists = AsyncMock(return_value=0)
    mock.put = AsyncMock()
    mock.delete = AsyncMock()
    return mock


def _make_lifecycle(
    valkey, status=ExecutionStatus.QUEUED, **kwargs
) -> ExecutionLifecycle:
    return ExecutionLifecycle(
        valkey,
        "exec-123",
        status,
        workspace_id=kwargs.get("workspace_id", "ws-1"),
        response_id=kwargs.get("response_id"),
    )


class TestTransitionTable:
    def test_every_status_has_entry(self):
        for status in ExecutionStatus:
            assert status in _VALID_TRANSITIONS

    def test_terminal_statuses_have_no_transitions(self):
        for status in _TERMINAL:
            assert _VALID_TRANSITIONS[status] == set()

    @pytest.mark.parametrize(
        "from_s,to_s",
        [
            (ExecutionStatus.QUEUED, ExecutionStatus.RUNNING),
            (ExecutionStatus.QUEUED, ExecutionStatus.CANCELLING),
            (ExecutionStatus.QUEUED, ExecutionStatus.FAILED),
            (ExecutionStatus.RUNNING, ExecutionStatus.COMPLETED),
            (ExecutionStatus.RUNNING, ExecutionStatus.FAILED),
            (ExecutionStatus.RUNNING, ExecutionStatus.CANCELLING),
            (ExecutionStatus.RUNNING, ExecutionStatus.CANCELLED),
            (ExecutionStatus.AWAITING_TRAINING, ExecutionStatus.FAILED),
            (ExecutionStatus.AWAITING_TRAINING, ExecutionStatus.CANCELLED),
            (ExecutionStatus.CANCELLING, ExecutionStatus.CANCELLED),
            (ExecutionStatus.CANCELLING, ExecutionStatus.FAILED),
            (ExecutionStatus.CANCELLING, ExecutionStatus.COMPLETED),
        ],
    )
    def test_valid_transitions(self, from_s, to_s):
        assert to_s in _VALID_TRANSITIONS[from_s]

    @pytest.mark.parametrize(
        "from_s,to_s",
        [
            (ExecutionStatus.COMPLETED, ExecutionStatus.RUNNING),
            (ExecutionStatus.COMPLETED, ExecutionStatus.FAILED),
            (ExecutionStatus.FAILED, ExecutionStatus.RUNNING),
            (ExecutionStatus.FAILED, ExecutionStatus.COMPLETED),
            (ExecutionStatus.CANCELLED, ExecutionStatus.RUNNING),
            (ExecutionStatus.QUEUED, ExecutionStatus.COMPLETED),
            (ExecutionStatus.QUEUED, ExecutionStatus.AWAITING_TRAINING),
            (ExecutionStatus.AWAITING_TRAINING, ExecutionStatus.COMPLETED),
            # Nothing suspends any more, so nothing enters this state.
            (ExecutionStatus.RUNNING, ExecutionStatus.AWAITING_TRAINING),
            (ExecutionStatus.AWAITING_TRAINING, ExecutionStatus.RUNNING),
        ],
    )
    def test_invalid_transitions(self, from_s, to_s):
        assert to_s not in _VALID_TRANSITIONS[from_s]


class TestCreate:
    @pytest.mark.asyncio
    async def test_writes_initial_hash(self, valkey):
        lc = await ExecutionLifecycle.create(
            valkey,
            "exec-abc",
            execution_type="agent",
            workspace_id="ws-1",
            user_id="user-1",
        )
        assert lc.status == ExecutionStatus.QUEUED
        assert lc.execution_id == "exec-abc"

        call_args = valkey.hset.call_args
        key = call_args[0][0]
        fields = call_args[0][1]
        assert key == "exec:exec-abc"
        # The id must be a hash FIELD, not only in the key — the history route
        # rebuilds records from hash contents alone, and a missing field
        # blanks every listed execution's id.
        assert fields["execution_id"] == "exec-abc"
        assert fields["status"] == "queued"
        assert fields["execution_type"] == "agent"
        assert fields["workspace_id"] == "ws-1"
        assert fields["user_id"] == "user-1"
        assert "created_at" in fields

    @pytest.mark.asyncio
    async def test_sets_safety_ttl(self, valkey):
        await ExecutionLifecycle.create(
            valkey,
            "exec-abc",
            execution_type="agent",
            workspace_id="ws-1",
            user_id="user-1",
        )
        valkey.expire.assert_awaited_once_with("exec:exec-abc", _NON_COMPLETED_TTL)

    @pytest.mark.asyncio
    async def test_includes_response_id_when_provided(self, valkey):
        lc = await ExecutionLifecycle.create(
            valkey,
            "exec-abc",
            execution_type="agent",
            workspace_id="ws-1",
            user_id="user-1",
            response_id="agent-exec-abc",
        )
        fields = valkey.hset.call_args[0][1]
        assert fields["response_id"] == "agent-exec-abc"
        assert lc.response_id == "agent-exec-abc"

    @pytest.mark.asyncio
    async def test_and_enqueue_writes_execution_id_field(self, valkey):
        """create_and_enqueue (scheduler/worker path) must also store the id as
        a field. Regression: scheduled executions listed with a blank id, so
        the scheduler capability test's before/after set-diff never saw the new
        execution and reported the scheduler dead."""
        valkey.xadd = AsyncMock()
        await ExecutionLifecycle.create_and_enqueue(
            valkey,
            "exec-sched-1",
            execution_type="script",
            workspace_id="ws-1",
            user_id="user-1",
            stream_key="jobs",
            job_fields={"job_type": "script", "execution_id": "exec-sched-1"},
        )
        fields = valkey.hset.call_args[0][1]
        assert fields["execution_id"] == "exec-sched-1"
        assert fields["status"] == "queued"
        valkey.xadd.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_and_enqueue_writes_script_id_when_given(self, valkey):
        """A script execution must record its script_id on the hash so it is
        traceable to the script. Regression (#515): scheduler-submitted
        executions stored no script identity, so their status reported
        script_id null and could not be matched to the script that produced
        them — masking whether the scheduler ran the RIGHT script."""
        valkey.xadd = AsyncMock()
        await ExecutionLifecycle.create_and_enqueue(
            valkey,
            "exec-sched-2",
            execution_type="script",
            workspace_id="ws-1",
            user_id="user-1",
            script_id="script-abc123",
            stream_key="jobs",
            job_fields={"job_type": "script", "execution_id": "exec-sched-2"},
        )
        fields = valkey.hset.call_args[0][1]
        assert fields["script_id"] == "script-abc123"

    @pytest.mark.asyncio
    async def test_and_enqueue_omits_script_id_when_none(self, valkey):
        """Non-script executions carry no script_id field (not a null string)."""
        valkey.xadd = AsyncMock()
        await ExecutionLifecycle.create_and_enqueue(
            valkey,
            "exec-agent-1",
            execution_type="agent",
            workspace_id="ws-1",
            user_id="user-1",
            stream_key="jobs",
            job_fields={"job_type": "agent", "execution_id": "exec-agent-1"},
        )
        fields = valkey.hset.call_args[0][1]
        assert "script_id" not in fields

    @pytest.mark.asyncio
    async def test_and_enqueue_writes_session_id_when_given(self, valkey):
        """A chat-submitted execution records its session_id on the hash so
        the client's resume path can match running executions to the open
        chat server-side (instead of trusting localStorage)."""
        valkey.xadd = AsyncMock()
        await ExecutionLifecycle.create_and_enqueue(
            valkey,
            "exec-chat-1",
            execution_type="agent",
            workspace_id="ws-1",
            user_id="user-1",
            session_id="chat-42",
            stream_key="jobs",
            job_fields={"job_type": "agent", "execution_id": "exec-chat-1"},
        )
        fields = valkey.hset.call_args[0][1]
        assert fields["session_id"] == "chat-42"

    @pytest.mark.asyncio
    async def test_and_enqueue_omits_session_id_when_none(self, valkey):
        """Non-chat executions carry no session_id field."""
        valkey.xadd = AsyncMock()
        await ExecutionLifecycle.create_and_enqueue(
            valkey,
            "exec-plain-1",
            execution_type="script",
            workspace_id="ws-1",
            user_id="user-1",
            stream_key="jobs",
            job_fields={"job_type": "script", "execution_id": "exec-plain-1"},
        )
        fields = valkey.hset.call_args[0][1]
        assert "session_id" not in fields

    @pytest.mark.asyncio
    async def test_omits_response_id_when_none(self, valkey):
        await ExecutionLifecycle.create(
            valkey,
            "exec-abc",
            execution_type="script",
            workspace_id="ws-1",
            user_id="user-1",
        )
        fields = valkey.hset.call_args[0][1]
        assert "response_id" not in fields


class TestFromHash:
    @pytest.mark.asyncio
    async def test_hydrates_from_existing_hash(self, valkey):
        valkey.hgetall.return_value = {
            "status": "running",
            "workspace_id": "ws-2",
            "response_id": "agent-exec-xyz",
        }
        lc = await ExecutionLifecycle.from_hash(valkey, "exec-xyz")
        assert lc.status == ExecutionStatus.RUNNING
        assert lc.workspace_id == "ws-2"
        assert lc.response_id == "agent-exec-xyz"
        assert lc.execution_id == "exec-xyz"

    @pytest.mark.asyncio
    async def test_raises_keyerror_when_missing(self, valkey):
        valkey.hgetall.return_value = {}
        with pytest.raises(KeyError, match="exec:missing"):
            await ExecutionLifecycle.from_hash(valkey, "missing")

    @pytest.mark.asyncio
    async def test_defaults_workspace_and_response_id(self, valkey):
        valkey.hgetall.return_value = {"status": "queued"}
        lc = await ExecutionLifecycle.from_hash(valkey, "exec-1")
        assert lc.workspace_id == ""
        assert lc.response_id is None


class TestStart:
    @pytest.mark.asyncio
    async def test_transitions_queued_to_running(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.QUEUED)
        assert await lc.start() is True
        assert lc.status == ExecutionStatus.RUNNING

        fields = valkey.hset.call_args[0][1]
        assert fields["status"] == "running"
        assert "started_at" in fields

    @pytest.mark.asyncio
    async def test_idempotent_if_already_running(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        assert await lc.start() is True
        assert lc.status == ExecutionStatus.RUNNING
        valkey.hset.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_returns_false_if_cancelling(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.CANCELLING)
        assert await lc.start() is False
        assert lc.status == ExecutionStatus.CANCELLING
        valkey.hset.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_returns_false_if_terminal(self, valkey):
        for status in _TERMINAL:
            lc = _make_lifecycle(valkey, status)
            assert await lc.start() is False
            valkey.hset.assert_not_awaited()


class TestComplete:
    @pytest.mark.asyncio
    async def test_running_to_completed(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.complete(
            duration_ms=1500,
            tool_call_count=3,
            output_summary="done",
        )
        assert lc.status == ExecutionStatus.COMPLETED

        fields = valkey.hset.call_args[0][1]
        assert fields["status"] == "completed"
        assert fields["duration_ms"] == "1500"
        assert fields["tool_call_count"] == "3"
        assert fields["output_summary"] == "done"
        assert "completed_at" in fields

    @pytest.mark.asyncio
    async def test_cancelling_to_cancelled(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.CANCELLING)
        await lc.complete()
        assert lc.status == ExecutionStatus.CANCELLED

        fields = valkey.hset.call_args[0][1]
        assert fields["status"] == "cancelled"

    @pytest.mark.asyncio
    async def test_completed_ttl_is_24h(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.complete()
        valkey.expire.assert_awaited_once_with(lc.hash_key, _COMPLETED_TTL)

    @pytest.mark.asyncio
    async def test_cancelled_ttl_is_7d(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.CANCELLING)
        await lc.complete()
        valkey.expire.assert_awaited_once_with(lc.hash_key, _NON_COMPLETED_TTL)

    @pytest.mark.asyncio
    async def test_output_summary_keeps_the_last_print(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.complete(output_summary="noise\n" * 300 + "ANSWER=42")
        fields = valkey.hset.call_args[0][1]
        assert fields["output_summary"].endswith("ANSWER=42")

    @pytest.mark.asyncio
    async def test_truncates_output_summary(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.complete(output_summary="x" * 600)
        fields = valkey.hset.call_args[0][1]
        assert len(fields["output_summary"]) <= 500
        assert "[truncated:" in fields["output_summary"]

    @pytest.mark.asyncio
    async def test_output_refs_json_encoded_and_compacted(self, valkey):
        """output_refs land on the hash as JSON, slimmed to identity fields.

        Full row data (location/schema/sample) is dropped — only id + title/name
        survive — so the completed hash carries a compact output manifest, not
        the whole dataset.
        """
        import json

        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.complete(
            output_refs=[
                {"id": "ds-1", "title": "first", "location": "s3://b/1", "size": 99},
                {"id": "ds-2", "name": "second", "sample": [1, 2, 3]},
            ]
        )
        fields = valkey.hset.call_args[0][1]
        decoded = json.loads(fields["output_refs"])
        assert decoded == [
            {"id": "ds-1", "title": "first"},
            {"id": "ds-2", "name": "second"},
        ]

    @pytest.mark.asyncio
    async def test_output_refs_capped_and_id_required(self, valkey):
        """At most _MAX_OUTPUT_REFS are stored; refs without an id are dropped."""
        import json

        from fangorn.entmoot.application.lifecycle import _MAX_OUTPUT_REFS

        refs = [{"id": f"ds-{i}"} for i in range(_MAX_OUTPUT_REFS + 5)]
        refs.insert(0, {"title": "no id here"})  # dropped: no id
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.complete(output_refs=refs)
        decoded = json.loads(valkey.hset.call_args[0][1]["output_refs"])
        assert len(decoded) == _MAX_OUTPUT_REFS
        assert all("id" in r for r in decoded)

    @pytest.mark.asyncio
    async def test_no_output_refs_field_when_empty(self, valkey):
        """A run with no produced datasets writes no output_refs field."""
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.complete(output_refs=[])
        assert "output_refs" not in valkey.hset.call_args[0][1]

    @pytest.mark.asyncio
    async def test_rejects_from_failed(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.FAILED)
        with pytest.raises(IllegalTransitionError):
            await lc.complete()


class TestFail:
    @pytest.mark.asyncio
    async def test_running_to_failed(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.fail("boom", duration_ms=500)
        assert lc.status == ExecutionStatus.FAILED

        fields = valkey.hset.call_args[0][1]
        assert fields["status"] == "failed"
        assert fields["error"] == "boom"
        assert fields["duration_ms"] == "500"

    @pytest.mark.asyncio
    async def test_cancelling_to_failed(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.CANCELLING)
        await lc.fail("crashed")
        assert lc.status == ExecutionStatus.FAILED

    @pytest.mark.asyncio
    async def test_truncates_error_to_1000(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.fail("e" * 2000)
        fields = valkey.hset.call_args[0][1]
        assert len(fields["error"]) <= 1000
        assert "[truncated:" in fields["error"]

    @pytest.mark.asyncio
    async def test_error_keeps_the_final_exception_line(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        trace = "Traceback (most recent call last):\n" + "  frame\n" * 400
        await lc.fail(trace + "KeyError: 'missing'")
        error = valkey.hset.call_args[0][1]["error"]
        assert error.endswith("KeyError: 'missing'")

    @pytest.mark.asyncio
    async def test_sets_7d_ttl(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.fail("err")
        valkey.expire.assert_awaited_once_with(lc.hash_key, _NON_COMPLETED_TTL)

    @pytest.mark.asyncio
    async def test_rejects_from_completed(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.COMPLETED)
        with pytest.raises(IllegalTransitionError):
            await lc.fail("nope")


class TestRequestCancel:
    @pytest.mark.asyncio
    async def test_running_to_cancelling(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.request_cancel()
        assert lc.status == ExecutionStatus.CANCELLING

        fields = valkey.hset.call_args[0][1]
        assert fields["status"] == "cancelling"

    @pytest.mark.asyncio
    async def test_queued_to_cancelling(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.QUEUED)
        await lc.request_cancel()
        assert lc.status == ExecutionStatus.CANCELLING

    @pytest.mark.asyncio
    async def test_sets_cancellation_token(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.request_cancel()
        valkey.put.assert_awaited_once()
        valkey.expire.assert_awaited()

    @pytest.mark.asyncio
    async def test_rejects_from_completed(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.COMPLETED)
        with pytest.raises(IllegalTransitionError):
            await lc.request_cancel()


class TestResolveFinalAnnounces:
    @staticmethod
    def _recorder(valkey):
        calls: list[tuple[ExecutionStatus, int]] = []

        async def announce(status: ExecutionStatus) -> None:
            calls.append((status, valkey.hset.await_count))

        return calls, announce

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("status", "cancel_key", "error", "expected"),
        [
            (ExecutionStatus.RUNNING, 0, None, ExecutionStatus.COMPLETED),
            (ExecutionStatus.RUNNING, 0, "boom", ExecutionStatus.FAILED),
            (ExecutionStatus.RUNNING, 1, None, ExecutionStatus.CANCELLED),
            (ExecutionStatus.RUNNING, 1, "boom", ExecutionStatus.FAILED),
            (ExecutionStatus.CANCELLING, 0, None, ExecutionStatus.CANCELLED),
        ],
    )
    async def test_the_announced_status_is_written_after_it(
        self, valkey, status, cancel_key, error, expected
    ):
        valkey.exists.return_value = cancel_key
        lc = _make_lifecycle(valkey, status)
        calls, announce = self._recorder(valkey)

        await lc.resolve_final(error, announce=announce)

        written = [call.args[1].get("status") for call in valkey.hset.await_args_list]
        assert lc.status == expected
        assert [announced for announced, _ in calls] == [expected]
        assert written.index(expected.value) >= calls[0][1]

    @pytest.mark.asyncio
    async def test_nothing_is_announced_for_a_run_already_terminal(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.COMPLETED)
        calls, announce = self._recorder(valkey)

        await lc.resolve_final(None, announce=announce)

        assert calls == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("cancel_key", "error", "expected"),
        [
            (0, None, ExecutionStatus.COMPLETED),
            (0, "boom", ExecutionStatus.FAILED),
            (1, None, ExecutionStatus.CANCELLED),
        ],
    )
    async def test_the_status_is_written_when_announce_is_cancelled(
        self, valkey, cancel_key, error, expected
    ):
        valkey.exists.return_value = cancel_key
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)

        async def interrupted(_status: ExecutionStatus) -> None:
            raise asyncio.CancelledError

        with pytest.raises(asyncio.CancelledError):
            await lc.resolve_final(error, announce=interrupted)

        written = [call.args[1].get("status") for call in valkey.hset.await_args_list]
        assert written[-1] == expected.value


class TestResolveFinal:
    @pytest.mark.asyncio
    async def test_noop_if_already_terminal(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.COMPLETED)
        await lc.resolve_final(None)
        valkey.hset.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_completes_when_no_error_no_cancel(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.resolve_final(None)
        assert lc.status == ExecutionStatus.COMPLETED

    @pytest.mark.asyncio
    async def test_fails_when_error(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.resolve_final("something broke")
        assert lc.status == ExecutionStatus.FAILED

    @pytest.mark.asyncio
    async def test_cancels_when_token_set(self, valkey):
        valkey.exists.return_value = 1
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.resolve_final(None)
        assert lc.status == ExecutionStatus.CANCELLED

    @pytest.mark.asyncio
    async def test_executor_cooperative_break_records_cancelled(self, valkey):
        # The "Stop a second in" bug: the chat executor checks the cancel key
        # every event (~50ms) and BREAKS when it sees it — so the executor task
        # "wins" the race (was_cancelled=False) and, having broken BEFORE its
        # terminal, publishes no response_end (saw_response_end=False). With the
        # cancel key set, this MUST record CANCELLED — the executor stopped
        # *because* of the cancel. (Previously mis-recorded COMPLETED because
        # was_cancelled=False was wrongly read as "finished cleanly".)
        valkey.exists.return_value = 1
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.resolve_final(None, was_cancelled=False, saw_response_end=False)
        assert lc.status == ExecutionStatus.CANCELLED

    @pytest.mark.asyncio
    async def test_self_completed_no_cancel_key_completes(self, valkey):
        # The genuine clean finish: no cancel key set. A completed chat turn
        # always publishes its response_end, so saw_response_end=True here.
        valkey.exists.return_value = 0  # no cancel key
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.resolve_final(None, was_cancelled=False, saw_response_end=True)
        assert lc.status == ExecutionStatus.COMPLETED

    @pytest.mark.asyncio
    async def test_late_cancel_after_response_end_completes_even_if_race_won(
        self, valkey
    ):
        # The unwind-race window Rohan caught: the executor published its real
        # response_end (saw_response_end=True), but the 0.5s cancel poll won
        # _race_executor_with_cancellation while it was unwinding, so
        # was_cancelled=True AND the durable cancel key is set. The UI already
        # got response_end(status="completed"); the record MUST be COMPLETED,
        # not CANCELLED. was_cancelled alone is insufficient here — the
        # saw_response_end signal is what saves it.
        valkey.exists.return_value = 1
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.resolve_final(None, was_cancelled=True, saw_response_end=True)
        assert lc.status == ExecutionStatus.COMPLETED

    @pytest.mark.asyncio
    async def test_cancel_key_without_race_signal_still_cancels(self, valkey):
        # Non-racing paths (plan/capability) pass was_cancelled=None, so an
        # accepted cancel (durable key set) on a run that reached finalize is
        # still recorded CANCELLED — the template/plan contract.
        valkey.exists.return_value = 1
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.resolve_final(None, was_cancelled=None)
        assert lc.status == ExecutionStatus.CANCELLED

    @pytest.mark.asyncio
    async def test_non_racing_path_cancel_wins_even_with_response_end(self, valkey):
        # Template/plan contract: the non-racing path (was_cancelled=None) does
        # NOT let saw_response_end override an accepted cancel. A plan that
        # ignored the Stop and ran to completion (emitting response_end) with
        # the cancel key set is still recorded CANCELLED — a "200 accepted"
        # cancel must not silently no-op. This is the case that broke when the
        # guard keyed on saw_response_end alone.
        valkey.exists.return_value = 1
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.resolve_final(None, was_cancelled=None, saw_response_end=True)
        assert lc.status == ExecutionStatus.CANCELLED

    @pytest.mark.asyncio
    async def test_race_confirmed_cancel_cancels(self, valkey):
        # was_cancelled=True with NO real terminal (saw_response_end=False):
        # the race interrupted a still-running executor → cancelled.
        valkey.exists.return_value = 1
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.resolve_final(None, was_cancelled=True)
        assert lc.status == ExecutionStatus.CANCELLED

    @pytest.mark.asyncio
    async def test_fails_when_cancelled_with_real_error(self, valkey):
        valkey.exists.return_value = 1
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.resolve_final("connection reset")
        assert lc.status == ExecutionStatus.FAILED

    @pytest.mark.asyncio
    async def test_cancels_when_error_is_user_cancel_message(self, valkey):
        valkey.exists.return_value = 1
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.resolve_final("Execution cancelled by user")
        assert lc.status == ExecutionStatus.CANCELLED

    @pytest.mark.asyncio
    async def test_cancelling_to_cancelled(self, valkey):
        valkey.exists.return_value = 1
        lc = _make_lifecycle(valkey, ExecutionStatus.CANCELLING)
        await lc.resolve_final(None)
        assert lc.status == ExecutionStatus.CANCELLED

    @pytest.mark.asyncio
    async def test_forwards_completion_kwargs(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.resolve_final(
            None,
            duration_ms=1234,
            tool_call_count=5,
            output_summary="done",
            token_usage={"input": 100},
        )
        assert lc.status == ExecutionStatus.COMPLETED
        fields = valkey.hset.call_args[0][1]
        assert fields["duration_ms"] == "1234"
        assert fields["tool_call_count"] == "5"
        assert fields["output_summary"] == "done"

    @pytest.mark.asyncio
    async def test_forwards_duration_on_failure(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.resolve_final("boom", duration_ms=999)
        assert lc.status == ExecutionStatus.FAILED
        fields = valkey.hset.call_args[0][1]
        assert fields["duration_ms"] == "999"

    @pytest.mark.asyncio
    async def test_forwards_duration_on_cancel(self, valkey):
        valkey.exists.return_value = 1
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.resolve_final(None, duration_ms=500)
        assert lc.status == ExecutionStatus.CANCELLED
        fields = valkey.hset.call_args[0][1]
        assert fields["duration_ms"] == "500"


class TestIsCancelled:
    @pytest.mark.asyncio
    async def test_delegates_to_token(self, valkey):
        valkey.exists.return_value = 1
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        assert await lc.is_cancelled() is True

    @pytest.mark.asyncio
    async def test_returns_false_when_not_cancelled(self, valkey):
        valkey.exists.return_value = 0
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        assert await lc.is_cancelled() is False


class TestCleanup:
    @pytest.mark.asyncio
    async def test_delegates_to_token(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.RUNNING)
        await lc.cleanup()
        valkey.delete.assert_awaited_once()


class TestLegacyAwaitingTraining:
    """``AWAITING_TRAINING`` is unreachable now — nothing suspends. It survives
    only so a row written by an older version still deserializes and can be
    closed out rather than lingering forever."""

    @pytest.mark.asyncio
    async def test_nothing_transitions_into_it(self, valkey):
        assert (
            ExecutionStatus.AWAITING_TRAINING
            not in _VALID_TRANSITIONS[ExecutionStatus.RUNNING]
        )

    @pytest.mark.asyncio
    async def test_a_stranded_row_can_still_be_failed(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.AWAITING_TRAINING)
        await lc.fail("Training job failed: OOM")
        assert lc.status == ExecutionStatus.FAILED

    @pytest.mark.asyncio
    async def test_it_is_not_terminal(self, valkey):
        lc = _make_lifecycle(valkey, ExecutionStatus.AWAITING_TRAINING)
        assert lc.is_terminal is False
