"""Tests for the script scheduler service."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta, tzinfo
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import pytest

from fangorn.entmoot.domain.models.execution import STORABLE_ID_MAX_LENGTH
from fangorn.entmoot.domain.models.script import Script
from fangorn.entmoot.infrastructure.clients.valkey import ValkeyClient
from fangorn.entmoot.scheduler import (
    LAST_TICK_KEY,
    LEDGER_KEY,
    SchedulerConfig,
    SchedulerService,
)


@contextmanager
def _clock(*readings: datetime) -> Iterator[None]:
    """Make the scheduler's clock return ``readings`` in turn, then the last.

    Patches the ``datetime`` the scheduler module reads, so a test controls
    every ``datetime.now`` call it makes, including any a fix is meant to remove.
    """
    pending = list(readings)

    class _SteppingClock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            reading = pending.pop(0) if len(pending) > 1 else pending[0]
            return reading.astimezone(tz)

    with patch("fangorn.entmoot.scheduler.datetime", _SteppingClock):
        yield


def _claimed_windows(valkey: AsyncMock) -> set[str]:
    """The idempotency-ledger members the scheduler claimed."""
    return {
        member
        for call in valkey.zadd.await_args_list
        if call.args[0] == LEDGER_KEY
        for member in call.args[1]
    }


def _make_valkey() -> AsyncMock:
    """Create a mock ValkeyClient with required methods.

    AUTOSPEC'd against the real client on purpose. A bare ``AsyncMock`` — and
    even ``AsyncMock(spec=method)`` — accepts any keyword, so a call the real
    client cannot serve still "passes". That is exactly how
    ``zadd(..., nx=True)`` shipped against a ``zadd`` with no ``nx`` parameter:
    it raised TypeError on every scheduled submission (silently killing the
    scheduler and timing out four integration tests) while every unit test here
    stayed green. Only ``create_autospec(ValkeyClient)`` validates the call
    signature, so a bad kwarg fails at this layer instead of in CI.
    """
    valkey = create_autospec(ValkeyClient, instance=True)
    valkey.xadd.return_value = "1-0"
    valkey.zadd.return_value = 1
    valkey.zscore.return_value = None
    valkey.zrem.return_value = 1
    valkey.zremrangebyscore.return_value = 0
    # No runs in flight by default, so the overlap guard is a no-op unless a
    # test opts in.
    valkey.zrangebyscore.return_value = []
    valkey.hgetall.return_value = {}
    valkey.get.return_value = None
    valkey.raw_key.side_effect = lambda k: f"entmoot:{k}"

    # Pipeline mock for create_and_enqueue
    pipe = MagicMock()
    pipe.hset = MagicMock()
    pipe.expire = MagicMock()
    pipe.xadd = MagicMock()
    pipe.execute = AsyncMock(return_value=[True, True, "1-0"])
    valkey.pipeline = MagicMock(return_value=pipe)
    return valkey


def _remembering_valkey(last_tick: str | None = None) -> AsyncMock:
    """A Valkey double that keeps ``last_tick`` and the idempotency ledger.

    Lets a test run several ticks against the state the earlier ones left.
    """
    valkey = _make_valkey()
    values = {} if last_tick is None else {LAST_TICK_KEY: last_tick}
    ledger: dict[str, float] = {}

    async def _put(key: str, value: str, ttl: int | None = None) -> None:
        values[key] = value

    async def _zadd(
        key: str, mapping: dict[str, float], prefixed: bool = True, nx: bool = False
    ) -> int:
        if key != LEDGER_KEY:
            return len(mapping)
        added = {m: score for m, score in mapping.items() if m not in ledger}
        ledger.update(added if nx else mapping)
        return len(added)

    async def _zrem(key: str, *members: str, prefixed: bool = True) -> int:
        removed = [m for m in members if key == LEDGER_KEY and m in ledger]
        for member in removed:
            del ledger[member]
        return len(removed)

    valkey.get.side_effect = lambda key: values.get(key)
    valkey.put.side_effect = _put
    valkey.zadd.side_effect = _zadd
    valkey.zrem.side_effect = _zrem
    valkey.zscore.side_effect = lambda key, member, prefixed=True: (
        ledger.get(member) if key == LEDGER_KEY else None
    )
    return valkey


def _make_plan(
    plan_id: str = "script-abc",
    cron_schedule: str = "* * * * *",
    schedule_timezone: str = "UTC",
    schedule_enabled: bool = True,
    schedule_context: dict | None = None,
) -> dict:
    """Build a flat script dict matching the xylem /scripts API response shape.

    The default ``schedule_context`` records only the declared owner and the
    read+execute scopes — no credential, because a scheduled run's
    authority is derived from the owner's live membership at mint time, not from
    a persisted grant (the shape ``ScriptScheduler.schedule`` writes).
    """
    ctx = schedule_context or {
        "principal_id": "user-123",
        "principal_type": "user",
        "workspace_id": "ws-test",
        "scopes": ["read", "execute"],
        "delegate_id": "entmoot-scheduler",
        "resource_type": "script",
        "resource_id": plan_id,
    }
    return {
        "id": plan_id,
        "workspace_id": ctx["workspace_id"],
        "cron_schedule": cron_schedule,
        "schedule_timezone": schedule_timezone,
        "schedule_enabled": schedule_enabled,
        "schedule_context": ctx,
    }


def _make_store(response_data: list | dict | None = None) -> AsyncMock:
    """A ScriptStore double returning the given scheduled scripts.

    Discovery reads the store now, not xylem over HTTP (that endpoint is gone).
    Accepts a bare list, or a paginated ``{"items": [...]}`` — so each test's
    data setup is unchanged.

    ``list_scheduled`` honours limit/offset because the scheduler PAGES: returning
    everything on every call would loop forever against its short-page exit.
    """
    scripts = [] if response_data is None else response_data
    items = (
        scripts
        if isinstance(scripts, list)
        else scripts.get("items", scripts.get("scripts", []))
    )
    rows = [
        Script(
            id=item["id"],
            workspace_id=item.get("workspace_id", "ws-test"),
            name=item.get("name", "s"),
            code=item.get("code", "x = 1"),
            cron_schedule=item.get("cron_schedule"),
            schedule_timezone=item.get("schedule_timezone", "UTC"),
            schedule_enabled=item.get("schedule_enabled", True),
            schedule_context=item.get("schedule_context"),
        )
        for item in items
        if isinstance(item, dict)
    ]

    async def _list_scheduled(workspace_ids=None, *, limit=100, offset=0):
        return rows[offset : offset + limit]

    store = AsyncMock()
    store.list_scheduled = AsyncMock(side_effect=_list_scheduled)
    return store


def _make_scheduler(
    valkey: AsyncMock | None = None,
    store: AsyncMock | None = None,
    scripts: list | dict | None = None,
) -> SchedulerService:
    """Create a SchedulerService with mocked dependencies.

    ``scripts``/``store`` drive discovery, which reads entmoot's own store. A due
    script with a valid schedule_context is submitted with NO grant lookup and no
    Warden call: authority is derived at run time by the worker, so the scheduler
    needs neither an HTTP client nor a Warden client.
    """
    config = SchedulerConfig(
        valkey_url="redis://valkey:6379",
        valkey_prefix="entmoot:",
        max_concurrent_submissions=5,
    )
    return SchedulerService(
        config=config,
        valkey=valkey or _make_valkey(),
        script_store=store if store is not None else _make_store(scripts),
    )


class TestATickEvaluatesOneMinute:
    """Every script in a tick is checked against the minute the tick began in."""

    @pytest.mark.asyncio
    async def test_a_tick_crossing_a_minute_boundary_fires_its_own_minute(self):
        valkey = _make_valkey()
        scheduler = _make_scheduler(
            valkey=valkey,
            scripts=[
                _make_plan("at-30", cron_schedule="30 * * * *"),
                _make_plan("at-31", cron_schedule="31 * * * *"),
            ],
        )

        with _clock(
            datetime(2026, 4, 27, 15, 30, 59, 999_000, tzinfo=UTC),
            datetime(2026, 4, 27, 15, 31, 0, 1_000, tzinfo=UTC),
        ):
            result = await scheduler.tick()

        assert result.scripts_submitted == 1
        assert _claimed_windows(valkey) == {"ws-test:at-30:2026-04-27T15:30"}


class TestIdempotency:
    """Test the idempotency ledger prevents duplicate submissions."""

    @pytest.mark.asyncio
    async def test_already_submitted_plan_is_skipped(self):
        valkey = _make_valkey()
        valkey.zscore.return_value = time.time()
        store = _make_store([_make_plan()])

        scheduler = _make_scheduler(valkey=valkey, store=store)
        result = await scheduler.tick()

        assert result.scripts_queried == 1
        assert result.scripts_skipped == 1
        assert result.scripts_submitted == 0

    @pytest.mark.asyncio
    async def test_new_plan_is_submitted_and_recorded(self):
        valkey = _make_valkey()
        valkey.zscore.return_value = None
        store = _make_store([_make_plan()])

        scheduler = _make_scheduler(valkey=valkey, store=store)
        result = await scheduler.tick()

        assert result.scripts_submitted == 1
        valkey.xadd.assert_awaited_once()

        # Two zadds per submission, distinguished by key: the idempotency claim on
        # LEDGER_KEY, and the overlap guard's in-flight record keyed per script.
        ledger_calls = [
            c for c in valkey.zadd.await_args_list if c.args[0] == LEDGER_KEY
        ]
        assert len(ledger_calls) == 1, "exactly one idempotency claim per submission"

        inflight_calls = [
            c
            for c in valkey.zadd.await_args_list
            if c.args[0].startswith("scheduler:inflight:")
        ]
        assert len(inflight_calls) == 1, (
            "the submitted run must be recorded in flight, or the next tick's "
            "overlap guard cannot see it"
        )

    @pytest.mark.asyncio
    async def test_the_ledger_is_claimed_BEFORE_the_job_is_enqueued(self):
        """Claim-then-enqueue, and the claim must be atomic (nx).

        The tick is a CronJob with ``backoffLimit: 1``. Claiming AFTER the
        enqueue leaves a window where the job is already on the stream but
        unclaimed — so a pod killed mid-tick by ``activeDeadlineSeconds`` is
        retried, re-reads the same due scripts, finds no ledger entry, and
        enqueues every one of them a SECOND time. ``concurrencyPolicy: Forbid``
        prevents two ticks OVERLAPPING; it does nothing about the retry of one.
        """
        valkey = _make_valkey()
        valkey.zscore.return_value = None
        order: list[str] = []
        # Only the idempotency claim is "claim"; the in-flight record is a
        # separate key and is deliberately written AFTER the enqueue.
        valkey.zadd = AsyncMock(
            side_effect=lambda *a, **k: (
                order.append("claim" if a[0] == LEDGER_KEY else "inflight") or 1
            )
        )
        valkey.xadd = AsyncMock(side_effect=lambda *a, **k: order.append("enqueue"))
        store = _make_store([_make_plan()])

        scheduler = _make_scheduler(valkey=valkey, store=store)
        await scheduler.tick()

        assert order == ["claim", "enqueue", "inflight"], (
            f"expected the ledger claim first, got {order}"
        )
        # Atomic claim: only one caller may win a given script+window. Asserted on
        # the LEDGER_KEY call specifically — the in-flight record is not a claim
        # and must not be nx (a re-submitted execution id has to refresh its
        # timestamp).
        claim = next(c for c in valkey.zadd.await_args_list if c.args[0] == LEDGER_KEY)
        assert claim.kwargs.get("nx") is True

    @pytest.mark.asyncio
    async def test_a_lost_claim_race_does_not_enqueue(self):
        """zadd(nx=True) returning 0 means another tick already claimed it."""
        valkey = _make_valkey()
        valkey.zscore.return_value = None
        valkey.zadd = AsyncMock(return_value=0)  # someone else won
        store = _make_store([_make_plan()])

        scheduler = _make_scheduler(valkey=valkey, store=store)
        result = await scheduler.tick()

        valkey.xadd.assert_not_awaited()
        assert result.scripts_submitted == 0
        assert result.scripts_skipped == 1

    @pytest.mark.asyncio
    async def test_ledger_cleaned_after_tick(self):
        valkey = _make_valkey()
        store = _make_store([])

        scheduler = _make_scheduler(valkey=valkey, store=store)
        await scheduler.tick()

        valkey.zremrangebyscore.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_failed_enqueue_releases_the_window_claim(self):
        valkey = _make_valkey()
        valkey.xadd.side_effect = RuntimeError("stream unavailable")
        scheduler = _make_scheduler(valkey=valkey, scripts=[_make_plan()])

        result = await scheduler.tick()

        assert result.scripts_submitted == 0
        assert result.errors
        valkey.zrem.assert_awaited_once_with(
            LEDGER_KEY,
            "ws-test:script-abc:" + datetime.now(UTC).strftime("%Y-%m-%dT%H:%M"),
        )

    @pytest.mark.asyncio
    async def test_ambiguous_enqueue_retry_reuses_lifecycle_and_execution_id(self):
        """A lost XADD response cannot turn the retry into a second execution."""
        valkey = _make_valkey()
        valkey.xadd.side_effect = [TimeoutError("response lost"), "2-0"]
        valkey.hgetall.side_effect = [
            {},
            {
                "status": "queued",
                "execution_type": "script",
                "workspace_id": "ws-test",
                "user_id": "user-123",
                "script_id": "script-abc",
            },
        ]
        scheduler = _make_scheduler(valkey=valkey, scripts=[_make_plan()])

        first = await scheduler.tick()
        second = await scheduler.tick()

        assert first.errors
        assert second.scripts_submitted == 1
        assert valkey.hset.await_count == 1
        first_fields = valkey.xadd.call_args_list[0].args[1]
        second_fields = valkey.xadd.call_args_list[1].args[1]
        assert first_fields["execution_id"] == second_fields["execution_id"]

    @pytest.mark.asyncio
    async def test_retry_never_resets_or_reenqueues_a_terminal_lifecycle(self):
        valkey = _make_valkey()
        valkey.hgetall.return_value = {
            "status": "completed",
            "execution_type": "script",
            "workspace_id": "ws-test",
            "user_id": "user-123",
            "script_id": "script-abc",
        }
        scheduler = _make_scheduler(valkey=valkey, scripts=[_make_plan()])

        result = await scheduler.tick()

        assert result.scripts_submitted == 0
        assert result.scripts_skipped == 1
        valkey.hset.assert_not_awaited()
        valkey.xadd.assert_not_awaited()


class TestTickEndToEnd:
    """Test the full tick cycle."""

    @pytest.mark.asyncio
    async def test_mixed_due_and_not_due_plans(self):
        now = datetime.now(UTC)
        other_minute = (now.minute + 30) % 60

        plans = [
            _make_plan(plan_id="plan-due-1", cron_schedule="* * * * *"),
            _make_plan(
                plan_id="plan-not-due",
                cron_schedule=f"{other_minute} * * * *",
            ),
            _make_plan(plan_id="plan-due-2", cron_schedule="* * * * *"),
        ]

        valkey = _make_valkey()
        store = _make_store(plans)

        scheduler = _make_scheduler(valkey=valkey, store=store)
        result = await scheduler.tick()

        assert result.scripts_queried == 3
        assert result.scripts_due == 2
        assert result.scripts_submitted == 2

    @pytest.mark.asyncio
    async def test_missing_schedule_context_is_never_submitted(self):
        """A script with no delegation context cannot run unattended.

        It is filtered at DISCOVERY, so it never reaches the due list — the same
        thing xylem's ``/scripts/scheduled`` projection did (it emitted only rows
        with both a cron and a context).

        What matters is the last line: nothing is enqueued.
        """
        plan = _make_plan()
        plan["schedule_context"] = None

        valkey = _make_valkey()
        scheduler = _make_scheduler(valkey=valkey, scripts=[plan])
        result = await scheduler.tick()

        assert result.scripts_submitted == 0
        valkey.xadd.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_discovers_private_workspace_script_via_single_store_read(self):
        """A script in a private workspace is discovered by the single store read.

        Discovery reads entmoot's own schema across all workspaces in one paged
        query — no per-workspace token minting and no Warden hop. The script
        still executes only under its own derived authority, which the worker
        re-checks and mints against when it picks the job up.
        """
        private_ws = "ws-private-xyz"
        plan = _make_plan(
            plan_id="plan-private",
            schedule_context={
                "principal_id": "user-123",
                "principal_type": "user",
                "workspace_id": private_ws,
                "scopes": ["read", "execute"],
                "delegate_id": "entmoot-scheduler",
                "resource_type": "script",
                "resource_id": "plan-private",
            },
        )

        valkey = _make_valkey()
        store = _make_store([plan])
        scheduler = _make_scheduler(valkey=valkey, store=store)
        result = await scheduler.tick()

        assert result.scripts_queried == 1
        assert result.scripts_submitted == 1

    @pytest.mark.asyncio
    async def test_discovery_failure_returns_error_without_crash(self):
        """A store failure is reported, not raised — the next tick retries.

        This used to be an HTTP failure against xylem. Discovery reads entmoot's
        own store now, so the failure this must survive is a database one.
        """
        store = AsyncMock()
        store.list_scheduled = AsyncMock(side_effect=Exception("connection refused"))

        valkey = _make_valkey()
        scheduler = _make_scheduler(valkey=valkey, store=store)
        result = await scheduler.tick()

        assert result.scripts_queried == 0
        assert len(result.errors) == 1
        assert "script discovery failed" in result.errors[0]

    @pytest.mark.asyncio
    async def test_submitted_plan_creates_lifecycle_and_stream_entry(self):
        valkey = _make_valkey()
        store = _make_store([_make_plan()])

        scheduler = _make_scheduler(valkey=valkey, store=store)
        result = await scheduler.tick()

        assert result.scripts_submitted == 1

        # create_and_enqueue uses separate commands (no pipeline — CROSSSLOT)
        valkey.hset.assert_awaited()
        valkey.expire.assert_awaited()
        valkey.xadd.assert_awaited()

        # Verify xadd fields contain expected keys
        xadd_call = valkey.xadd.call_args
        stream_key = xadd_call.args[0]
        assert "jobs" in stream_key
        fields = xadd_call.args[1]
        assert fields["job_type"] == "script"
        assert "delegated_context" in fields
        assert "payload" in fields

    @pytest.mark.asyncio
    async def test_no_plans_returns_zero_counts(self):
        valkey = _make_valkey()
        store = _make_store([])

        scheduler = _make_scheduler(valkey=valkey, store=store)
        result = await scheduler.tick()

        assert result.scripts_queried == 0
        assert result.scripts_due == 0
        assert result.scripts_submitted == 0
        assert result.scripts_skipped == 0
        assert result.errors == []

    @pytest.mark.asyncio
    async def test_items_key_in_response_is_accepted(self):
        """The store data setup may use 'items' instead of a bare list."""
        valkey = _make_valkey()
        store = _make_store({"items": [_make_plan()]})

        scheduler = _make_scheduler(valkey=valkey, store=store)
        result = await scheduler.tick()

        assert result.scripts_queried == 1


class TestLedgerMember:
    """Test the idempotency ledger member key format."""

    def test_format_includes_workspace_script_id_and_window(self):
        plan = _make_plan(plan_id="plan-xyz")
        window = "2026-04-27T15:30"
        member = SchedulerService._ledger_member(plan, window)
        assert member == "ws-test:plan-xyz:2026-04-27T15:30"

    def test_same_script_id_in_two_workspaces_does_not_collide(self):
        window = "2026-04-27T15:30"
        first = _make_plan(plan_id="shared-id")
        second = _make_plan(
            plan_id="shared-id",
            schedule_context={
                **first["schedule_context"],
                "workspace_id": "ws-other",
            },
        )

        assert SchedulerService._ledger_member(
            first, window
        ) != SchedulerService._ledger_member(second, window)

    def test_scheduled_execution_id_is_stable_and_window_scoped(self):
        script = _make_plan(plan_id="script-1")

        first = SchedulerService._execution_id(script, "2026-04-27T15:30")
        retry = SchedulerService._execution_id(script, "2026-04-27T15:30")
        next_window = SchedulerService._execution_id(script, "2026-04-27T15:31")

        assert first == retry
        assert first.startswith("sched-")
        assert first != next_window

    def test_scheduled_execution_id_fits_the_message_store(self):
        """A scheduled run's id is its chat id and its response message id, so
        it must fit the message store's id columns or none of its messages
        persist.
        """
        script = _make_plan(plan_id="script-1")

        execution_id = SchedulerService._execution_id(script, "2026-04-27T15:30")

        assert len(execution_id) == len("sched-") + 32
        assert len(execution_id) <= STORABLE_ID_MAX_LENGTH


class TestOverlapGuard:
    """A script never runs twice concurrently on its own schedule.

    A 5-minute cron on a 20-minute script would otherwise stack four copies of
    itself, each holding a sandbox thread and re-reading the same sources, until
    ONE misconfigured schedule saturates the worker pool.
    """

    @pytest.mark.asyncio
    async def test_a_running_previous_run_blocks_the_next_window(self):
        valkey = _make_valkey()
        valkey.zscore.return_value = None
        valkey.zrangebyscore.return_value = ["sched-earlier"]
        valkey.hgetall.side_effect = lambda key: (
            {"status": "running"} if key == "exec:sched-earlier" else {}
        )
        store = _make_store([_make_plan()])

        scheduler = _make_scheduler(valkey=valkey, store=store)
        result = await scheduler.tick()

        valkey.xadd.assert_not_awaited()
        assert result.scripts_submitted == 0
        assert result.scripts_skipped == 1

    @pytest.mark.asyncio
    async def test_a_finished_previous_run_does_not_block(self):
        """A terminal execution is dropped from the ledger, not treated as live."""
        valkey = _make_valkey()
        valkey.zscore.return_value = None
        valkey.zrangebyscore.return_value = ["sched-earlier"]
        # Only the earlier execution has state; the new one must look absent, or
        # the submit path reads it as an id collision.
        valkey.hgetall.side_effect = lambda key: (
            {"status": "completed"} if key == "exec:sched-earlier" else {}
        )
        store = _make_store([_make_plan()])

        scheduler = _make_scheduler(valkey=valkey, store=store)
        result = await scheduler.tick()

        assert result.scripts_submitted == 1
        valkey.zrem.assert_any_await("scheduler:inflight:script-abc", "sched-earlier")

    @pytest.mark.asyncio
    async def test_a_vanished_execution_hash_does_not_block_forever(self):
        """No hash means nothing is running — the marker is stale, so drop it.

        The dangerous failure here is a sticky marker: "this script never runs
        again" is far worse than an occasional overlap.
        """
        valkey = _make_valkey()
        valkey.zscore.return_value = None
        valkey.zrangebyscore.return_value = ["sched-crashed"]
        valkey.hgetall.return_value = {}  # worker died before writing state
        store = _make_store([_make_plan()])

        scheduler = _make_scheduler(valkey=valkey, store=store)
        result = await scheduler.tick()

        assert result.scripts_submitted == 1

    @pytest.mark.asyncio
    async def test_an_unparseable_status_does_not_wedge_the_schedule(self):
        valkey = _make_valkey()
        valkey.zscore.return_value = None
        valkey.zrangebyscore.return_value = ["sched-weird"]
        valkey.hgetall.side_effect = lambda key: (
            {"status": "not-a-real-status"} if key == "exec:sched-weird" else {}
        )
        store = _make_store([_make_plan()])

        scheduler = _make_scheduler(valkey=valkey, store=store)
        result = await scheduler.tick()

        assert result.scripts_submitted == 1

    @pytest.mark.asyncio
    async def test_the_guard_fails_open_on_a_valkey_error(self):
        """A Valkey blip must not silently stop all scheduled work."""
        valkey = _make_valkey()
        valkey.zscore.return_value = None
        valkey.zrangebyscore.side_effect = RuntimeError("valkey down")
        store = _make_store([_make_plan()])

        scheduler = _make_scheduler(valkey=valkey, store=store)
        result = await scheduler.tick()

        assert result.scripts_submitted == 1

    @pytest.mark.asyncio
    async def test_abandoned_members_are_pruned_by_age(self):
        """Even a non-terminal hash cannot wedge the schedule permanently."""
        valkey = _make_valkey()
        valkey.zscore.return_value = None
        store = _make_store([_make_plan()])

        scheduler = _make_scheduler(valkey=valkey, store=store)
        await scheduler.tick()

        pruned = [
            c
            for c in valkey.zremrangebyscore.await_args_list
            if c.args[0] == "scheduler:inflight:script-abc"
        ]
        assert pruned, "the in-flight ledger must be age-pruned each check"


class TestNoStoreFailsLoudly:
    """NOTE: the process-level guard lives in scheduler_main (it refuses to start
    without a DSN) and is covered by test_scheduler_main. What tick() must do is
    surface the condition in ``result.errors`` so main() can exit non-zero — a
    swallowed error that still exits 0 was how a credential-less scheduler reported
    Completed every minute while firing nothing.
    """

    """A scheduler with no store must raise, not silently fire nothing.

    There is deliberately no HTTP fallback: xylem does not serve
    /scripts/scheduled any more, so a fallback could only ever return an empty
    due-list. A scheduler that quietly submits nothing every minute is the worst
    possible failure — every scheduled script stops and nothing reports it.
    """

    @pytest.mark.asyncio
    async def test_tick_reports_the_missing_store_as_an_error(self):
        scheduler = _make_scheduler(store=None)
        # _make_scheduler substitutes an empty store when store is None, so build
        # the no-store case explicitly.
        scheduler._script_store = None

        result = await scheduler.tick()

        assert result.scripts_submitted == 0
        assert result.errors, "a missing store must surface as a tick error"
        assert "POSTGRES_DSN" in result.errors[0], (
            f"the error must name the missing setting: {result.errors[0]}"
        )


class TestTheProcessFailsLoudlyWithoutADsn:
    """A credential-less scheduler must look broken, not idle.

    Both halves matter and neither existed: `scheduler_main` constructed the
    service with `script_store=None` when the DSN was empty, and `main()` exited 0
    regardless of `result.errors` — so every failure mode (no credential,
    unreachable store, bad query) rendered as a `Completed` CronJob firing nothing.
    That is the exact silent stop the ADR and the Helm comment claim is impossible.
    """

    @pytest.mark.asyncio
    async def test_run_scheduler_refuses_to_start_without_a_dsn(self):
        from fangorn.entmoot import scheduler_main

        with patch.object(scheduler_main, "SchedulerConfig") as cfg:
            cfg.return_value = MagicMock(
                postgres_dsn=MagicMock(get_secret_value=lambda: "")
            )
            with pytest.raises(RuntimeError, match="POSTGRES_DSN"):
                await scheduler_main.run_scheduler()

    def test_main_exits_non_zero_when_the_tick_had_errors(self):
        from fangorn.entmoot import scheduler_main

        with patch.object(scheduler_main, "run_scheduler") as run:
            run.return_value = None
            with patch.object(scheduler_main.asyncio, "run", return_value=["boom"]):
                with pytest.raises(SystemExit) as exc:
                    scheduler_main.main()
        assert exc.value.code == 1, "a failing tick must not report success"

    def test_main_exits_zero_on_a_clean_tick(self):
        from fangorn.entmoot import scheduler_main

        with patch.object(scheduler_main, "run_scheduler") as run:
            run.return_value = None
            with patch.object(scheduler_main.asyncio, "run", return_value=[]):
                with pytest.raises(SystemExit) as exc:
                    scheduler_main.main()
        assert exc.value.code == 0


class TestFairSlice:
    """Fairness: a backlog in one workspace must not starve another (#515)."""

    @staticmethod
    def _due(workspace_id: str, n: int) -> list[dict]:
        return [
            {"id": f"{workspace_id}-{i}", "workspace_id": workspace_id}
            for i in range(n)
        ]

    def test_returns_everything_when_under_budget(self):
        scheduler = _make_scheduler()
        scheduler._config.max_submissions_per_tick = 24
        due = self._due("ws-a", 5) + self._due("ws-b", 3)
        assert scheduler._select_fair_slice(due) == due

    def test_total_selection_never_exceeds_budget(self):
        scheduler = _make_scheduler()
        scheduler._config.max_submissions_per_tick = 10
        due = self._due("ws-a", 100) + self._due("ws-b", 100)
        selected = scheduler._select_fair_slice(due)
        assert len(selected) == 10

    def test_a_backlogged_workspace_does_not_starve_another(self):
        """The core fix: 1000 due in ws-a still leaves room for ws-b in one tick."""
        scheduler = _make_scheduler()
        scheduler._config.max_submissions_per_tick = 8
        due = self._due("ws-a", 1000) + self._due("ws-b", 1)
        selected = scheduler._select_fair_slice(due)
        workspaces = {s["workspace_id"] for s in selected}
        assert "ws-b" in workspaces, "the single ws-b script must not be starved"

    def test_round_robin_spreads_slots_across_workspaces(self):
        scheduler = _make_scheduler()
        scheduler._config.max_submissions_per_tick = 6
        due = self._due("ws-a", 10) + self._due("ws-b", 10) + self._due("ws-c", 10)
        selected = scheduler._select_fair_slice(due)
        counts = {ws: 0 for ws in ("ws-a", "ws-b", "ws-c")}
        for s in selected:
            counts[s["workspace_id"]] += 1
        # 6 slots, 3 workspaces, round-robin → 2 each; no workspace shut out.
        assert counts == {"ws-a": 2, "ws-b": 2, "ws-c": 2}


class TestMissedTicksAreCaughtUp:
    """A tick that did not run delays a schedule's run; it does not drop it."""

    NOW = datetime(2026, 4, 27, 15, 30, 10, tzinfo=UTC)
    NEXT = datetime(2026, 4, 27, 15, 31, 10, tzinfo=UTC)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("cron_schedule", "last_tick", "window"),
        [
            ("29 * * * *", "2026-04-27T15:28", "2026-04-27T15:29"),
            ("15 * * * *", "2026-04-27T15:14", "2026-04-27T15:15"),
        ],
    )
    async def test_a_skipped_minute_fires_late(
        self, cron_schedule: str, last_tick: str, window: str
    ):
        valkey = _remembering_valkey(last_tick)
        scheduler = _make_scheduler(
            valkey=valkey, scripts=[_make_plan(cron_schedule=cron_schedule)]
        )

        with _clock(self.NOW):
            result = await scheduler.tick()

        assert result.scripts_submitted == 1
        assert _claimed_windows(valkey) == {f"ws-test:script-abc:{window}"}

    @pytest.mark.asyncio
    async def test_a_run_older_than_the_catch_up_window_is_not_fired(self):
        valkey = _remembering_valkey("2026-04-27T11:00")
        scheduler = _make_scheduler(
            valkey=valkey,
            scripts=[
                _make_plan("at-19", cron_schedule="19 * * * *"),
                _make_plan("at-20", cron_schedule="20 * * * *"),
            ],
        )
        scheduler._config.catch_up_minutes = 10

        with _clock(self.NOW):
            await scheduler.tick()

        assert _claimed_windows(valkey) == {"ws-test:at-20:2026-04-27T15:20"}

    @pytest.mark.asyncio
    async def test_several_missed_minutes_fire_only_the_latest(self):
        valkey = _remembering_valkey("2026-04-27T15:26")
        scheduler = _make_scheduler(valkey=valkey, scripts=[_make_plan()])

        with _clock(self.NOW):
            result = await scheduler.tick()

        assert result.scripts_submitted == 1
        assert _claimed_windows(valkey) == {"ws-test:script-abc:2026-04-27T15:30"}

    @pytest.mark.asyncio
    async def test_without_a_recorded_tick_only_this_minute_fires(self):
        """Reaching back with no ``last_tick`` could refire a run the ledger lost."""
        valkey = _remembering_valkey(None)
        scheduler = _make_scheduler(
            valkey=valkey,
            scripts=[
                _make_plan("at-29", cron_schedule="29 * * * *"),
                _make_plan("at-30", cron_schedule="30 * * * *"),
            ],
        )

        with _clock(self.NOW):
            await scheduler.tick()

        assert _claimed_windows(valkey) == {"ws-test:at-30:2026-04-27T15:30"}

    @pytest.mark.asyncio
    async def test_an_unreadable_recorded_tick_fires_only_this_minute(self):
        valkey = _remembering_valkey("garbage")
        scheduler = _make_scheduler(
            valkey=valkey,
            scripts=[
                _make_plan("at-29", cron_schedule="29 * * * *"),
                _make_plan("at-30", cron_schedule="30 * * * *"),
            ],
        )

        with _clock(self.NOW):
            await scheduler.tick()

        assert _claimed_windows(valkey) == {"ws-test:at-30:2026-04-27T15:30"}
        assert await valkey.get(LAST_TICK_KEY) == "2026-04-27T15:30"

    @pytest.mark.asyncio
    async def test_a_recorded_tick_ahead_of_the_clock_still_fires_this_minute(self):
        """A pod whose clock runs behind another's still fires its own minute."""
        valkey = _remembering_valkey("2026-04-27T15:45")
        scheduler = _make_scheduler(valkey=valkey, scripts=[_make_plan()])

        with _clock(self.NOW):
            result = await scheduler.tick()

        assert result.scripts_submitted == 1
        assert _claimed_windows(valkey) == {"ws-test:script-abc:2026-04-27T15:30"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("first_tick_recorded", [True, False])
    async def test_a_second_tick_does_not_fire_it_again(
        self, first_tick_recorded: bool
    ):
        """Whether the next tick starts after the first or reaches back over it."""
        valkey = _remembering_valkey("2026-04-27T15:28")
        scheduler = _make_scheduler(
            valkey=valkey, scripts=[_make_plan(cron_schedule="29 * * * *")]
        )

        with _clock(self.NOW):
            first = await scheduler.tick()
        if not first_tick_recorded:
            await valkey.put(LAST_TICK_KEY, "2026-04-27T15:28")
        with _clock(self.NEXT):
            second = await scheduler.tick()

        assert (first.scripts_submitted, second.scripts_submitted) == (1, 0)

    @pytest.mark.asyncio
    async def test_a_clean_tick_records_its_minute(self):
        valkey = _remembering_valkey("2026-04-27T15:29")
        scheduler = _make_scheduler(valkey=valkey, scripts=[_make_plan()])

        with _clock(self.NOW):
            await scheduler.tick()

        assert await valkey.get(LAST_TICK_KEY) == "2026-04-27T15:30"

    @pytest.mark.asyncio
    async def test_a_failed_tick_does_not_advance_and_its_run_fires_next_tick(self):
        valkey = _remembering_valkey("2026-04-27T15:28")
        valkey.xadd.side_effect = [RuntimeError("stream unavailable"), "1-0"]
        scheduler = _make_scheduler(
            valkey=valkey, scripts=[_make_plan(cron_schedule="29 * * * *")]
        )

        with _clock(self.NOW):
            failed = await scheduler.tick()
        recorded = await valkey.get(LAST_TICK_KEY)
        with _clock(self.NEXT):
            retried = await scheduler.tick()

        assert failed.errors
        assert recorded == "2026-04-27T15:28"
        assert retried.scripts_submitted == 1
        assert _claimed_windows(valkey) == {"ws-test:script-abc:2026-04-27T15:29"}

    @pytest.mark.asyncio
    async def test_a_window_the_overlap_guard_skipped_does_not_fire_late(self):
        """A failed submission holds ``last_tick`` back over the skipped window.

        When the earlier run then finishes, the next tick reaches back over that
        window and must still skip it: the overlap guard dropped it for good.
        """
        valkey = _remembering_valkey("2026-04-27T15:29")
        earlier_run = {"status": "running"}
        valkey.zrangebyscore.side_effect = lambda key, *_: (
            ["sched-earlier"] if key == "scheduler:inflight:busy" else []
        )
        valkey.hgetall.side_effect = lambda key: (
            earlier_run if key == "exec:sched-earlier" else {}
        )
        valkey.xadd.side_effect = [RuntimeError("stream unavailable"), "1-0", "1-0"]
        scheduler = _make_scheduler(
            valkey=valkey,
            scripts=[
                _make_plan("busy", cron_schedule="30 * * * *"),
                _make_plan("flaky", cron_schedule="30 * * * *"),
            ],
        )

        with _clock(self.NOW):
            await scheduler.tick()
        earlier_run["status"] = "completed"
        with _clock(self.NEXT):
            await scheduler.tick()

        enqueued = [
            json.loads(call.args[1]["payload"])["script_id"]
            for call in valkey.xadd.await_args_list
        ]
        assert enqueued == ["flaky", "flaky"]

    @pytest.mark.asyncio
    async def test_a_failed_discovery_does_not_advance(self):
        valkey = _remembering_valkey("2026-04-27T15:28")
        store = AsyncMock()
        store.list_scheduled = AsyncMock(side_effect=Exception("connection refused"))
        scheduler = _make_scheduler(valkey=valkey, store=store)

        with _clock(self.NOW):
            result = await scheduler.tick()

        assert result.errors
        assert await valkey.get(LAST_TICK_KEY) == "2026-04-27T15:28"

    @pytest.mark.asyncio
    async def test_runs_the_budget_left_over_keep_the_tick_from_advancing(self):
        valkey = _remembering_valkey("2026-04-27T15:29")
        scheduler = _make_scheduler(
            valkey=valkey, scripts=[_make_plan(f"s-{i}") for i in range(3)]
        )
        scheduler._config.max_submissions_per_tick = 2

        with _clock(self.NOW):
            result = await scheduler.tick()

        assert result.scripts_submitted == 2
        assert await valkey.get(LAST_TICK_KEY) == "2026-04-27T15:29"

    @pytest.mark.asyncio
    async def test_the_ledger_keeps_a_claim_while_a_tick_can_reach_back_to_it(self):
        valkey = _make_valkey()
        scheduler = _make_scheduler(valkey=valkey)
        scheduler._config.catch_up_minutes = 30

        with patch("fangorn.entmoot.scheduler.time.time", return_value=10_000.0):
            await scheduler.tick()

        _, _, cutoff = valkey.zremrangebyscore.await_args.args
        assert 10_000.0 - cutoff > timedelta(minutes=31).total_seconds()
