"""Attaching a cron to a script — a single local compare-and-swap write.

A scheduled run's identity is DERIVED, not stored: the schedule records only its
declared owner (``principal_id``) and workspace, and at run time Warden mints a
token acting as that owner while the owner is still a member of the (active)
workspace. There is no per-schedule delegation grant to mint, rotate, revoke, or
reap, so attaching a cron is a single write against the store.

Concurrency is guarded by a compare-and-swap on the script row's ``updated_at``:
the scheduler reads the row, then applies the change only if ``updated_at`` is
unchanged. Every schedule write bumps ``updated_at``, so two concurrent edits
cannot clobber each other — the loser's swap matches no row and surfaces as a
conflict.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from fangorn.entmoot.application.script_scheduling import (
    ScheduleError,
    ScriptScheduler,
    due_window,
    validate_cron,
)
from fangorn.entmoot.domain.models.script import Script
from fangorn.heartwood import RequestContext
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models.delegation import (
    SCHEDULED_EXECUTION_SCOPES,
    SCHEDULER_DELEGATE_ID,
)

WS = "ws-1"
SCRIPT_ID = "scr-1"
# The row's observed optimistic-concurrency token. A real stored row always
# carries an updated_at (the column defaults to NOW()), and the scheduler CASes
# every schedule change against it.
OBSERVED_UPDATED_AT = datetime(2026, 1, 2, tzinfo=UTC)
# Everything a stored schedule_context holds: the declared owner, its workspace,
# the scopes to request, and the exact work item. Nothing in it is a credential.
STORED_CONTEXT_KEYS = {
    "principal_id",
    "principal_type",
    "workspace_id",
    "scopes",
    "delegate_id",
    "resource_type",
    "resource_id",
}
MINUTE = datetime(2026, 4, 27, 15, 30, tzinfo=UTC)


class _Store:
    """ScriptStore double whose ``update_schedule`` outcome is scripted.

    ``outcomes`` is consumed one entry per call, so a test can force the write to
    lose its compare-and-swap (``update_schedule`` returns ``False``) — the shape
    of a concurrent-reschedule conflict.
    """

    def __init__(self, script: Script | None, outcomes: list[bool] | None = None):
        self.script = script
        self.outcomes = list(outcomes or [])
        self.calls: list[dict[str, Any]] = []

    async def get(self, workspace_id: str, script_id: str) -> Script | None:
        if self.script is None:
            return None
        if (workspace_id, script_id) != (self.script.workspace_id, self.script.id):
            return None
        return self.script

    async def update_schedule(self, workspace_id: str, script_id: str, **kw: Any):
        self.calls.append({"workspace_id": workspace_id, "script_id": script_id, **kw})
        return self.outcomes.pop(0) if self.outcomes else True


def _context() -> RequestContext:
    return RequestContext(
        principal_id="user-1",
        principal_type="user",
        workspace_id=WS,
        auth_token="token",
    )


def _script(
    *, scheduled: bool = False, updated_at: datetime | None = OBSERVED_UPDATED_AT
) -> Script:
    """A stored script row, optionally already scheduled.

    ``updated_at`` seeds the row's optimistic-concurrency token (the value the
    scheduler CASes against). A scheduled row's ``schedule_context`` carries no
    credential — authority is derived, not persisted.
    """
    context = None
    if scheduled:
        context = {
            "principal_id": "user-1",
            "principal_type": "user",
            "workspace_id": WS,
            "scopes": sorted(SCHEDULED_EXECUTION_SCOPES),
            "delegate_id": SCHEDULER_DELEGATE_ID,
            "resource_type": "script",
            "resource_id": SCRIPT_ID,
        }
    return Script(
        id=SCRIPT_ID,
        workspace_id=WS,
        name="nightly",
        code="print(1)",
        cron_schedule="0 8 * * *" if context else None,
        schedule_enabled=bool(context),
        schedule_context=context,
        updated_at=updated_at,
    )


class TestCronValidation:
    @pytest.mark.parametrize("expr", ["0 8 * * *", "*/5 * * * *", "0 8 * * MON-FRI"])
    def test_accepts_five_field_crons(self, expr: str) -> None:
        assert validate_cron(expr) is True

    @pytest.mark.parametrize(
        "expr",
        [
            "0 8 * * * *",  # 6 fields: seconds-resolution, unschedulable per-minute
            "0 8 * *",  # 4 fields
            "99 8 * * *",  # out of range — semantic, not just structural
            "not a cron",
            "",
        ],
    )
    def test_rejects_anything_the_minute_scheduler_cannot_honour(
        self, expr: str
    ) -> None:
        assert validate_cron(expr) is False


class TestScheduleRejectsBeforeTouchingAnything:
    """A rejected schedule must leave no store write."""

    @pytest.mark.asyncio
    async def test_invalid_cron_writes_nothing(self) -> None:
        store = _Store(_script())
        scheduler = ScriptScheduler(store)

        with pytest.raises(ScheduleError, match="Invalid cron"):
            await scheduler.schedule(_context(), SCRIPT_ID, cron_schedule="99 8 * * *")

        assert store.calls == []

    @pytest.mark.asyncio
    async def test_missing_script_is_an_error(self) -> None:
        store = _Store(None)
        scheduler = ScriptScheduler(store)

        with pytest.raises(ScheduleError, match="not found"):
            await scheduler.schedule(_context(), SCRIPT_ID, cron_schedule="0 8 * * *")

        assert store.calls == []


class TestScheduleHappyPath:
    @pytest.mark.asyncio
    async def test_schedule_writes_a_derived_owner_context(self) -> None:
        """A single write records the declared owner; no grant is minted."""
        store = _Store(_script())
        scheduler = ScriptScheduler(store)

        await scheduler.schedule(
            _context(), SCRIPT_ID, cron_schedule="0 8 * * *", schedule_timezone="UTC"
        )

        assert len(store.calls) == 1
        written = store.calls[-1]
        assert written["cron_schedule"] == "0 8 * * *"
        assert written["schedule_timezone"] == "UTC"
        assert written["schedule_enabled"] is True

        ctx = written["schedule_context"]
        # The run's authority is derived from this declared owner's live
        # membership — the identity the worker re-checks and mints against.
        assert ctx["principal_id"] == "user-1"
        assert ctx["delegate_id"] == SCHEDULER_DELEGATE_ID
        assert set(ctx["scopes"]) == {"read", "execute"}
        assert ctx["resource_type"] == "script"
        assert ctx["resource_id"] == SCRIPT_ID
        # The declared owner and nothing else: no persisted credential under
        # derived authority.
        assert set(ctx) == STORED_CONTEXT_KEYS

    @pytest.mark.asyncio
    async def test_unattended_runs_never_get_a_write_scope(self) -> None:
        """A scheduled run reads and executes. Anything more is privilege creep."""
        store = _Store(_script())

        await ScriptScheduler(store).schedule(
            _context(), SCRIPT_ID, cron_schedule="0 8 * * *"
        )

        assert "write" not in store.calls[-1]["schedule_context"]["scopes"]

    @pytest.mark.asyncio
    async def test_schedule_cas_is_against_the_observed_updated_at(self) -> None:
        store = _Store(_script())

        await ScriptScheduler(store).schedule(
            _context(), SCRIPT_ID, cron_schedule="0 8 * * *"
        )

        assert store.calls[-1]["expected_updated_at"] == OBSERVED_UPDATED_AT

    @pytest.mark.asyncio
    async def test_reschedule_cas_is_against_the_observed_updated_at(self) -> None:
        """Rescheduling an already-scheduled row swaps against its updated_at."""
        store = _Store(_script(scheduled=True))

        await ScriptScheduler(store).schedule(
            _context(), SCRIPT_ID, cron_schedule="0 9 * * *"
        )

        assert store.calls[-1]["expected_updated_at"] == OBSERVED_UPDATED_AT
        # The replacement schedule is written under derived authority.
        assert set(store.calls[-1]["schedule_context"]) == STORED_CONTEXT_KEYS


class TestScheduleConflict:
    @pytest.mark.asyncio
    async def test_lost_cas_reports_a_conflict(self) -> None:
        # ``update_schedule`` losing its compare-and-swap is a concurrent change.
        store = _Store(_script(), outcomes=[False])
        scheduler = ScriptScheduler(store)

        with pytest.raises(ScheduleError) as excinfo:
            await scheduler.schedule(_context(), SCRIPT_ID, cron_schedule="0 8 * * *")

        assert excinfo.value.conflict is True
        assert "changed concurrently" in str(excinfo.value)


class TestUnschedule:
    @pytest.mark.asyncio
    async def test_clears_the_schedule(self) -> None:
        store = _Store(_script(scheduled=True))

        await ScriptScheduler(store).unschedule(_context(), SCRIPT_ID)

        assert len(store.calls) == 1
        assert store.calls[0]["cron_schedule"] is None
        assert store.calls[0]["schedule_enabled"] is False
        assert store.calls[0]["schedule_context"] is None
        # The disable is a CAS against the updated_at that was observed.
        assert store.calls[0]["expected_updated_at"] == OBSERVED_UPDATED_AT

    @pytest.mark.asyncio
    async def test_lost_cas_reports_a_conflict(self) -> None:
        store = _Store(_script(scheduled=True), outcomes=[False])

        with pytest.raises(ScheduleError) as excinfo:
            await ScriptScheduler(store).unschedule(_context(), SCRIPT_ID)

        assert excinfo.value.conflict is True

    @pytest.mark.asyncio
    async def test_missing_script_is_an_error_not_a_silent_noop(self) -> None:
        store = _Store(None)

        with pytest.raises(ScheduleError, match="not found"):
            await ScriptScheduler(store).unschedule(_context(), SCRIPT_ID)

        assert store.calls == []

    @pytest.mark.asyncio
    async def test_unschedule_cas_is_against_the_observed_updated_at(self) -> None:
        store = _Store(_script())

        await ScriptScheduler(store).unschedule(_context(), SCRIPT_ID)

        assert store.calls[0]["expected_updated_at"] == OBSERVED_UPDATED_AT


class TestScheduleCasToken:
    """The token a delete swaps against — the row's observed updated_at."""

    @pytest.mark.asyncio
    async def test_returns_the_observed_updated_at_for_a_scheduled_script(self) -> None:
        store = _Store(_script(scheduled=True))

        token = await ScriptScheduler(store).schedule_cas_token(_context(), SCRIPT_ID)

        assert token == OBSERVED_UPDATED_AT

    @pytest.mark.asyncio
    async def test_returns_the_observed_updated_at_for_an_unscheduled_script(
        self,
    ) -> None:
        # The CAS token is the row's updated_at regardless of schedule state.
        store = _Store(_script())

        token = await ScriptScheduler(store).schedule_cas_token(_context(), SCRIPT_ID)

        assert token == OBSERVED_UPDATED_AT

    @pytest.mark.asyncio
    async def test_none_for_a_missing_script_and_never_raises(self) -> None:
        store = _Store(None)

        token = await ScriptScheduler(store).schedule_cas_token(_context(), SCRIPT_ID)

        assert token is None


class TestDueWindow:
    """A run is due for the latest cron match between ``earliest`` and the tick.

    With both bounds at the tick's minute, that is whether the minute matches.
    """

    @pytest.mark.parametrize(
        ("cron", "due"),
        [
            ("* * * * *", MINUTE),
            ("30 * * * *", MINUTE),
            ("0 * * * *", None),
            ("", None),
            ("not a cron", None),
        ],
    )
    def test_the_tick_minute_is_due_when_the_cron_matches_it(
        self, cron: str, due: datetime | None
    ) -> None:
        assert due_window(cron, "UTC", MINUTE, MINUTE, script_id="s-1") == due

    @pytest.mark.parametrize(
        ("schedule_timezone", "due"),
        [("America/New_York", MINUTE), ("UTC", None)],
    )
    def test_the_minute_is_read_in_the_schedules_timezone(
        self, schedule_timezone: str, due: datetime | None
    ) -> None:
        """15:30 UTC is 11:30 in New York (EDT); the run's minute is in UTC."""
        assert (
            due_window(
                "30 11 * * *", schedule_timezone, MINUTE, MINUTE, script_id="s-1"
            )
            == due
        )

    @pytest.mark.parametrize("schedule_timezone", ["Invalid/Zone", "{x}", "{}", None])
    def test_an_unknown_or_missing_timezone_reads_the_cron_in_utc(
        self, schedule_timezone: str | None
    ) -> None:
        assert (
            due_window(
                "30 15 * * *", schedule_timezone, MINUTE, MINUTE, script_id="s-1"
            )
            == MINUTE
        )

    def test_an_unknown_timezone_is_logged_with_its_script(self) -> None:
        records: list[dict] = []
        sink_id = logger.add(lambda m: records.append(m.record), level="WARNING")
        try:
            due_window("30 15 * * *", "Invalid/Zone", MINUTE, MINUTE, script_id="s-7")
        finally:
            logger.remove(sink_id)

        (warned,) = [r for r in records if "timezone" in r["message"]]
        assert warned["extra"]["script_id"] == "s-7"
        assert "s-7" in warned["message"]

    @pytest.mark.parametrize(
        ("earliest", "due"),
        [
            (MINUTE - timedelta(minutes=5), MINUTE - timedelta(minutes=2)),
            (MINUTE - timedelta(minutes=1), None),
        ],
    )
    def test_a_match_since_earliest_is_due_late(
        self, earliest: datetime, due: datetime | None
    ) -> None:
        """A missed match fires late, but never one from before ``earliest``."""
        assert due_window("28 * * * *", "UTC", earliest, MINUTE, script_id="s-1") == due
