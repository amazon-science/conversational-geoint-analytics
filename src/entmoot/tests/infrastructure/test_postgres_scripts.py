"""Tests for PostgresScriptStore — the SQL layer behind plans-as-code.

This module was integration-only, which meant its *invariants* were never
asserted anywhere: an integration test proves "a script round-trips", but it
cannot prove WHY (which columns the upsert touches, which order the list
returns, that a workspace filter is present on every statement). Those are
properties of the SQL text and the parameters, and they are fully testable
against a mocked pool — no database, no cluster.

Each invariant here corresponds to a real failure mode:

* **put() is content-only.** Schedule columns are deliberately absent from the
  ON CONFLICT set, so editing a script's code can never reset a live schedule or
  orphan the schedule it still carries.
* **Every statement is workspace-scoped.** A missing filter is a cross-tenant
  data leak, and it would still pass a single-workspace integration test.
* **list() ordering is server-owned** (most-recently-run first, NULLS LAST) so
  the frontend stays a pure renderer.
* **Affected-row parsing.** `update_schedule`/`mark_run`/`delete` translate
  asyncpg's "UPDATE 0"/"DELETE 1" command tags into a bool; getting that
  backwards makes a missing script look successfully modified.
* **JSON travels as Python values.** The pool's jsonb codec encodes and decodes,
  so the store binds dicts/lists and reads them back decoded; a pre-dumped
  string would be stored as a jsonb string scalar.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.entmoot.domain.models.script import Script
from fangorn.entmoot.infrastructure.persistence.postgres_scripts import (
    PostgresScriptStore,
)

# A stored row's optimistic-concurrency token — the value a caller observes and
# CASes against. The scripts table sets updated_at = NOW() on every write, so a
# real row always carries one.
OBSERVED_UPDATED_AT = datetime(2026, 1, 2, tzinfo=UTC)


def _row(**overrides) -> dict:
    """A complete scripts row as asyncpg would return it."""
    row = {
        "id": "script-1",
        "workspace_id": "ws-1",
        "name": "daily pull",
        "description": "pull x daily",
        "code": "data.fetch('x')",
        "params": {"limit": 5},
        "sdk_scopes": ["data"],
        # Content revision, persisted with the move to entmoot: the model carried
        # the field but no column existed, so it could never round-trip.
        "version": "0.0.1",
        "cron_schedule": None,
        "schedule_timezone": "UTC",
        "schedule_enabled": False,
        "schedule_context": None,
        "provenance": None,
        "last_execution_id": None,
        "last_run_at": None,
        "schedule_consecutive_failures": 0,
        "schedule_suspended_at": None,
        "schedule_suspend_reason": None,
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
        "updated_at": datetime(2026, 1, 2, tzinfo=UTC),
    }
    row.update(overrides)
    return row


def _store(
    *, fetchrow=None, fetch=None, execute="UPDATE 1"
) -> tuple[PostgresScriptStore, MagicMock]:
    """A store wired to a mocked asyncpg pool, plus the pool for assertions."""
    pool = MagicMock()
    pool.execute = AsyncMock(return_value=execute)
    pool.fetchrow = AsyncMock(return_value=fetchrow)
    pool.fetch = AsyncMock(return_value=fetch if fetch is not None else [])
    store = PostgresScriptStore(pool=pool)
    return store, pool


def _sql(mock_call) -> str:
    """The SQL text of a pool call, whitespace-normalized."""
    return " ".join(mock_call.args[0].split())


class TestSharedPool:
    def test_pool_property_is_the_injected_pool(self):
        store, pool = _store()
        assert store.pool is pool

    def test_store_cannot_close_the_shared_pool(self):
        store, _ = _store()
        assert not hasattr(store, "close")


class TestPutIsContentOnly:
    """The single most important invariant in this file.

    POST /scripts is content-only; ``update_schedule`` owns the schedule. If the
    upsert ever starts writing schedule columns, re-saving a script's code
    silently disables its schedule — a data-loss bug that a round-trip
    integration test would not notice.
    """

    @pytest.mark.asyncio
    async def test_conflict_set_never_touches_schedule_columns(self):
        store, pool = _store(execute="INSERT 0 1")
        await store.put(Script(id="script-1", workspace_id="ws-1", name="n", code="c"))

        sql = _sql(pool.execute.call_args)
        conflict = sql.split("DO UPDATE SET", 1)[1]
        for column in (
            "cron_schedule",
            "schedule_timezone",
            "schedule_enabled",
            "schedule_context",
        ):
            assert column not in conflict, (
                f"{column} must NOT be in the ON CONFLICT set — editing code would "
                "reset a live schedule"
            )

    @pytest.mark.asyncio
    async def test_conflict_set_updates_the_content_columns(self):
        store, pool = _store(execute="INSERT 0 1")
        await store.put(Script(id="script-1", workspace_id="ws-1", name="n", code="c"))

        conflict = _sql(pool.execute.call_args).split("DO UPDATE SET", 1)[1]
        for column in ("name", "description", "code", "params", "sdk_scopes"):
            assert column in conflict
        assert "updated_at = NOW()" in conflict

    @pytest.mark.asyncio
    async def test_upsert_keys_on_workspace_and_id(self):
        store, pool = _store(execute="INSERT 0 1")
        await store.put(Script(id="script-1", workspace_id="ws-1", name="n", code="c"))
        assert "ON CONFLICT (workspace_id, id)" in _sql(pool.execute.call_args)

    @pytest.mark.asyncio
    async def test_json_columns_are_bound_as_python_values(self):
        store, pool = _store(execute="INSERT 0 1")
        await store.put(
            Script(
                id="script-1",
                workspace_id="ws-1",
                name="n",
                code="c",
                params={"a": 1},
                sdk_scopes=["data"],
                provenance={"src": "chat"},
            )
        )
        # Matched by VALUE rather than by position: the bound-parameter order
        # shifted when `version` became a column, and an index-based assertion
        # silently checks the wrong argument after that kind of change.
        args = pool.execute.call_args.args
        assert {"a": 1} in args
        assert ["data"] in args
        assert {"src": "chat"} in args
        assert not any(isinstance(a, str) and a.startswith(("{", "[")) for a in args)

    @pytest.mark.asyncio
    async def test_absent_provenance_is_null_not_the_string_null(self):
        # A JSON null instead of a SQL NULL would make `provenance IS NULL`
        # checks fail.
        store, pool = _store(execute="INSERT 0 1")
        await store.put(Script(id="script-1", workspace_id="ws-1", name="n", code="c"))
        # Exactly one bound parameter is None (provenance); asserted by value so
        # this survives a column being added ahead of it.
        assert None in pool.execute.call_args.args
        assert "null" not in pool.execute.call_args.args


class TestWorkspaceScoping:
    """A statement missing its workspace filter is a cross-tenant leak."""

    @pytest.mark.asyncio
    async def test_get_filters_on_workspace_and_id(self):
        store, pool = _store(fetchrow=_row())
        await store.get("ws-1", "script-1")
        sql = _sql(pool.fetchrow.call_args)
        assert "workspace_id = $1" in sql and "id = $2" in sql
        assert pool.fetchrow.call_args.args[1:] == ("ws-1", "script-1")

    @pytest.mark.asyncio
    async def test_get_by_name_filters_on_workspace_and_name_most_recent_first(self):
        store, pool = _store(fetchrow=_row())
        await store.get_by_name("ws-1", "quakes")
        sql = _sql(pool.fetchrow.call_args)
        assert "workspace_id = $1" in sql and "name = $2" in sql
        # Most-recently-EDITED match wins (NULLS LAST), not most-recently-run: a
        # save-by-name must resolve to the version the user is authoring, so a
        # newer save can't be shadowed by an older namesake that happens to be
        # mid-run (which would carry the newer last_run_at). updated_at tracks the
        # save/edit; mark_run touches only last_run_at.
        assert "ORDER BY updated_at DESC NULLS LAST" in sql
        assert "LIMIT 1" in sql
        assert pool.fetchrow.call_args.args[1:] == ("ws-1", "quakes")

    @pytest.mark.asyncio
    async def test_get_by_name_returns_none_when_absent(self):
        store, _ = _store(fetchrow=None)
        assert await store.get_by_name("ws-1", "missing") is None

    @pytest.mark.asyncio
    async def test_list_filters_on_the_readable_set(self):
        store, pool = _store(fetch=[])
        await store.list(["ws-1"], limit=25, offset=50)
        assert "workspace_id = ANY($1::text[])" in _sql(pool.fetch.call_args)
        assert pool.fetch.call_args.args[2:] == (25, 50)

    @pytest.mark.asyncio
    async def test_update_schedule_and_delete_and_mark_run_are_scoped(self):
        store, pool = _store()
        await store.mark_run("ws-1", "script-1", "exec-1")
        sql = _sql(pool.execute.call_args)
        assert "workspace_id = $1" in sql and "id = $2" in sql

        store, pool = _store()
        await store.delete("ws-1", "script-1", expected_updated_at=None)
        sql = _sql(pool.execute.call_args)
        assert "workspace_id = $1" in sql and "id = $2" in sql

        store, pool = _store()
        await store.update_schedule(
            "ws-1",
            "script-1",
            cron_schedule="0 9 * * *",
            schedule_timezone="UTC",
            schedule_enabled=True,
            schedule_context=None,
            expected_updated_at=None,
        )
        sql = _sql(pool.execute.call_args)
        assert "workspace_id = $1" in sql and "id = $2" in sql


class TestEmptyWorkspaceListShortCircuits:
    """An empty readable set must return nothing WITHOUT querying.

    `ANY('{}')` matches no rows, so this is about not issuing a pointless query —
    but more importantly it documents that an empty set never degenerates into
    "all workspaces".
    """

    @pytest.mark.asyncio
    async def test_list_returns_empty_without_a_query(self):
        store, pool = _store()
        assert await store.list([]) == []
        pool.fetch.assert_not_called()

    @pytest.mark.asyncio
    async def test_list_scheduled_returns_empty_without_a_query(self):
        store, pool = _store()
        assert await store.list_scheduled([]) == []
        pool.fetch.assert_not_called()


class TestOrderingIsServerOwned:
    """Order is a DB decision so the frontend stays a pure renderer."""

    @pytest.mark.asyncio
    async def test_list_orders_by_last_run_desc_nulls_last_then_name(self):
        store, pool = _store(fetch=[])
        await store.list(["ws-1"])
        sql = _sql(pool.fetch.call_args)
        assert "ORDER BY last_run_at DESC NULLS LAST, name ASC, workspace_id, id" in sql

    @pytest.mark.asyncio
    async def test_list_scheduled_uses_the_partial_index_predicate(self):
        # `WHERE schedule_enabled` is what makes scheduler discovery an indexed
        # lookup rather than a full scan.
        store, pool = _store(fetch=[])
        await store.list_scheduled(None)
        assert "WHERE schedule_enabled" in _sql(pool.fetch.call_args)


class TestSystemScopedScheduleDiscovery:
    """`workspace_ids=None` is the scheduler's cross-workspace query."""

    @pytest.mark.asyncio
    async def test_none_queries_every_workspace(self):
        store, pool = _store(fetch=[_row(schedule_enabled=True)])
        result = await store.list_scheduled(None)
        sql = _sql(pool.fetch.call_args)
        assert "WHERE workspace_id" not in sql, (
            "the system-scoped query must not filter by workspace"
        )
        assert len(result) == 1

    @pytest.mark.asyncio
    async def test_a_list_still_scopes(self):
        store, pool = _store(fetch=[])
        await store.list_scheduled(["ws-1"])
        assert "workspace_id = ANY($1::text[])" in _sql(pool.fetch.call_args)


class TestAffectedRowParsing:
    """asyncpg command tags -> bool. Backwards here means a missing script
    reports as successfully updated/deleted (a silent 200 instead of a 404)."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("tag", "expected"),
        [("UPDATE 1", True), ("UPDATE 0", False), ("UPDATE 3", True)],
    )
    async def test_update_schedule_reports_whether_a_row_changed(self, tag, expected):
        store, _ = _store(execute=tag)
        assert (
            await store.update_schedule(
                "ws-1",
                "script-1",
                cron_schedule=None,
                schedule_timezone="UTC",
                schedule_enabled=False,
                schedule_context=None,
                expected_updated_at=None,
            )
            is expected
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("tag", "expected"), [("DELETE 1", True), ("DELETE 0", False)]
    )
    async def test_delete_reports_whether_a_row_was_removed(self, tag, expected):
        store, _ = _store(execute=tag)
        assert (
            await store.delete(
                "ws-1",
                "script-1",
                expected_updated_at=None,
            )
            is expected
        )


class TestDeleteParameters:
    @pytest.mark.asyncio
    async def test_compare_and_swap_matches_the_observed_updated_at(self):
        store, pool = _store(execute="DELETE 1")

        await store.delete(
            "ws-1",
            "script-1",
            expected_updated_at=OBSERVED_UPDATED_AT,
        )

        sql = _sql(pool.execute.call_args)
        # Null-safe CAS: `= $3` would never match a NULL-updated_at row (making it
        # permanently undeletable); IS NOT DISTINCT FROM matches None-to-None.
        assert "updated_at IS NOT DISTINCT FROM $3" in sql
        assert pool.execute.call_args.args[3] == OBSERVED_UPDATED_AT


class TestUpdateScheduleParameters:
    @pytest.mark.asyncio
    async def test_clearing_a_schedule_passes_sql_nulls(self):
        # Unscheduling sends cron_schedule=None and schedule_context=None; both
        # must land as SQL NULL, not the JSON string "null".
        store, pool = _store()
        await store.update_schedule(
            "ws-1",
            "script-1",
            cron_schedule=None,
            schedule_timezone="UTC",
            schedule_enabled=False,
            schedule_context=None,
            expected_updated_at=None,
        )
        args = pool.execute.call_args.args
        assert args[3] is None  # cron_schedule
        assert args[5] is False  # schedule_enabled
        assert args[6] is None  # schedule_context

    @pytest.mark.asyncio
    async def test_schedule_context_is_serialized_when_present(self):
        store, pool = _store()
        await store.update_schedule(
            "ws-1",
            "script-1",
            cron_schedule="0 9 * * *",
            schedule_timezone="Asia/Tokyo",
            schedule_enabled=True,
            schedule_context={"principal_id": "user-1"},
            expected_updated_at=None,
        )
        args = pool.execute.call_args.args
        assert args[4] == "Asia/Tokyo"
        assert args[6] == {"principal_id": "user-1"}

    @pytest.mark.asyncio
    async def test_touches_updated_at(self):
        store, pool = _store()
        await store.update_schedule(
            "ws-1",
            "script-1",
            cron_schedule=None,
            schedule_timezone="UTC",
            schedule_enabled=False,
            schedule_context=None,
            expected_updated_at=None,
        )
        assert "updated_at = NOW()" in _sql(pool.execute.call_args)

    @pytest.mark.asyncio
    async def test_reconfiguring_clears_the_auto_suspend_state(self):
        # Reconfiguring is the resume path: re-enabling (or editing the cron of) a
        # plan must clear the failure streak and the suspend markers, or the
        # backstop could trip again on a single stale count.
        store, pool = _store()
        await store.update_schedule(
            "ws-1",
            "script-1",
            cron_schedule="0 9 * * *",
            schedule_timezone="UTC",
            schedule_enabled=True,
            schedule_context={"principal_id": "user-1"},
            expected_updated_at=OBSERVED_UPDATED_AT,
        )
        sql = _sql(pool.execute.call_args)
        assert "schedule_consecutive_failures = 0" in sql
        assert "schedule_suspended_at = NULL" in sql
        assert "schedule_suspend_reason = NULL" in sql

    @pytest.mark.asyncio
    async def test_compare_and_swap_matches_the_observed_updated_at(self):
        store, pool = _store()
        await store.update_schedule(
            "ws-1",
            "script-1",
            cron_schedule="0 9 * * *",
            schedule_timezone="UTC",
            schedule_enabled=True,
            schedule_context={"principal_id": "user-1"},
            expected_updated_at=OBSERVED_UPDATED_AT,
        )

        sql = _sql(pool.execute.call_args)
        # Null-safe CAS on updated_at, not on anything inside the blob. The
        # statement itself bumps updated_at, so a second concurrent write matches
        # no row. IS NOT DISTINCT FROM (not `=`) so a NULL-updated_at row is not
        # wedged permanently unschedulable.
        assert "updated_at IS NOT DISTINCT FROM $7" in sql
        assert pool.execute.call_args.args[7] == OBSERVED_UPDATED_AT


class TestNullObservedTokenIsBoundAsSqlNull:
    """A row whose updated_at IS NULL hands the caller a None token.

    The column is nullable (a backfilled row may carry NULL), so the store must
    bind the observed None as-is — SQL NULL — beside the null-safe predicate.
    Substituting a sentinel or coercing it would make the swap miss and wedge
    the row. That ``IS NOT DISTINCT FROM NULL`` then matches is the database's
    semantics and is not asserted here.
    """

    @pytest.mark.asyncio
    async def test_update_schedule_binds_none_against_the_null_safe_predicate(
        self,
    ) -> None:
        store, pool = _store()
        await store.update_schedule(
            "ws-1",
            "script-1",
            cron_schedule="0 9 * * *",
            schedule_timezone="UTC",
            schedule_enabled=True,
            schedule_context={"principal_id": "user-1"},
            expected_updated_at=None,
        )
        assert "updated_at IS NOT DISTINCT FROM $7" in _sql(pool.execute.call_args)
        assert pool.execute.call_args.args[7] is None

    @pytest.mark.asyncio
    async def test_delete_binds_none_against_the_null_safe_predicate(self) -> None:
        store, pool = _store(execute="DELETE 1")
        assert await store.delete("ws-1", "script-1", expected_updated_at=None)
        assert "updated_at IS NOT DISTINCT FROM $3" in _sql(pool.execute.call_args)
        assert pool.execute.call_args.args[3] is None


class TestCompareAndSwapPredicate:
    """The CAS predicate is exactly the scope plus the observed token.

    Whether a stale token then matches zero rows is the database's job (it
    advances ``updated_at`` with ``NOW()``); what this code owns is that the
    WHERE clause is nothing but the workspace/id scope AND the null-safe token
    comparison. Pinning the whole clause means an extra ``OR`` disjunct (which
    would make the swap vacuous) or a dropped conjunct fails here.
    """

    @pytest.mark.asyncio
    async def test_update_schedule_where_clause_is_scope_and_token_only(
        self,
    ) -> None:
        store, pool = _store()
        await store.update_schedule(
            "ws-1",
            "script-1",
            cron_schedule="0 9 * * *",
            schedule_timezone="UTC",
            schedule_enabled=True,
            schedule_context=None,
            expected_updated_at=OBSERVED_UPDATED_AT,
        )

        sql = _sql(pool.execute.call_args)
        assert "updated_at = NOW() WHERE" in sql
        assert sql.endswith(
            "WHERE workspace_id = $1 AND id = $2 AND updated_at IS NOT DISTINCT FROM $7"
        )

    @pytest.mark.asyncio
    async def test_delete_where_clause_is_scope_and_token_only(self) -> None:
        store, pool = _store(execute="DELETE 1")
        await store.delete("ws-1", "script-1", expected_updated_at=OBSERVED_UPDATED_AT)

        assert _sql(pool.execute.call_args) == (
            "DELETE FROM scripts WHERE workspace_id = $1 AND id = $2 "
            "AND updated_at IS NOT DISTINCT FROM $3"
        )


class TestNullTokenReadToSwap:
    """A row read back with a NULL updated_at yields the None token the CAS
    then binds — the read side of the null-safe swap is our mapping."""

    @pytest.mark.asyncio
    async def test_a_null_updated_at_row_reads_as_a_none_token(self) -> None:
        store, _pool = _store(fetchrow=_row(updated_at=None))

        script = await store.get("ws-1", "script-1")

        assert script is not None
        assert script.updated_at is None

    @pytest.mark.asyncio
    async def test_the_observed_none_token_is_what_the_reschedule_binds(
        self,
    ) -> None:
        store, pool = _store(fetchrow=_row(updated_at=None))
        script = await store.get("ws-1", "script-1")
        assert script is not None

        await store.update_schedule(
            "ws-1",
            "script-1",
            cron_schedule="0 9 * * *",
            schedule_timezone="UTC",
            schedule_enabled=True,
            schedule_context=None,
            expected_updated_at=script.updated_at,
        )

        assert pool.execute.call_args.args[7] is None

    @pytest.mark.asyncio
    async def test_the_observed_none_token_is_what_the_delete_binds(self) -> None:
        store, pool = _store(fetchrow=_row(updated_at=None), execute="DELETE 1")
        script = await store.get("ws-1", "script-1")
        assert script is not None

        assert await store.delete(
            "ws-1", "script-1", expected_updated_at=script.updated_at
        )
        assert pool.execute.call_args.args[1:] == ("ws-1", "script-1", None)


class TestMarkRun:
    @pytest.mark.parametrize(
        ("tag", "expected"),
        [("UPDATE 1", True), ("UPDATE 0", False), ("UPDATE 3", True)],
    )
    @pytest.mark.asyncio
    async def test_reports_whether_a_row_changed(self, tag, expected):
        store, _ = _store(execute=tag)
        assert await store.mark_run("ws-1", "script-1", "exec-7") is expected

    @pytest.mark.asyncio
    async def test_stamps_execution_id_and_server_clock(self):
        store, pool = _store()
        await store.mark_run("ws-1", "script-1", "exec-7")
        sql = _sql(pool.execute.call_args)
        # NOW() (server clock), never a client-supplied timestamp — a skewed
        # client would otherwise corrupt the list ordering above.
        assert "last_run_at = NOW()" in sql
        assert "last_execution_id = $3" in sql
        assert pool.execute.call_args.args[3] == "exec-7"

    @pytest.mark.asyncio
    async def test_a_successful_run_resets_the_failure_streak(self):
        # reset-on-success: mark_run is called only on a successful run, so it is
        # the single reset point for the auto-suspend counter. Without this a plan
        # that fails intermittently would creep toward suspension across unrelated
        # runs instead of requiring K in a row.
        store, pool = _store()
        await store.mark_run("ws-1", "script-1", "exec-7")
        assert "schedule_consecutive_failures = 0" in _sql(pool.execute.call_args)


class TestRecordScheduledFailure:
    """suspend-after-K (and suspend-now on a permanent failure)."""

    @pytest.mark.asyncio
    async def test_increments_and_trips_the_backstop_atomically(self):
        # One statement: increment the counter and, guarded on the plan not being
        # already suspended, disable + stamp the suspension when it trips. The
        # trip fires on a permanent failure ($5) OR the incremented count reaching
        # the threshold. Splitting the read and the write would let two concurrent
        # finalizations race the counter.
        store, pool = _store(fetchrow={"just_suspended": True})
        await store.record_scheduled_failure(
            "ws-1", "script-1", threshold=3, reason="stale tool"
        )
        sql = _sql(pool.fetchrow.call_args)
        assert (
            "schedule_consecutive_failures = s.schedule_consecutive_failures + 1" in sql
        )
        # The trip condition: permanent ($5) OR count reaches threshold ($3),
        # guarded on the plan not already being suspended.
        assert "$5 OR s.schedule_consecutive_failures + 1 >= $3" in sql
        assert "prev.old_suspended_at IS NULL" in sql
        assert "schedule_enabled = CASE" in sql
        assert "schedule_suspended_at = CASE" in sql
        assert "schedule_suspend_reason = CASE" in sql
        # FOR UPDATE on the prior-state CTE serializes concurrent finalizations.
        assert "FOR UPDATE" in sql
        # Notify-once is a transition test, not a count equality.
        assert "AS just_suspended" in sql
        args = pool.fetchrow.call_args.args
        assert args[1:] == ("ws-1", "script-1", 3, "stale tool", False)

    @pytest.mark.asyncio
    async def test_permanent_failure_passes_the_flag(self):
        # A permanent failure trips regardless of count; the flag rides as $5.
        store, pool = _store(fetchrow={"just_suspended": True})
        await store.record_scheduled_failure(
            "ws-1", "script-1", threshold=3, reason="dead tool", permanent=True
        )
        assert pool.fetchrow.call_args.args[1:] == (
            "ws-1",
            "script-1",
            3,
            "dead tool",
            True,
        )

    @pytest.mark.asyncio
    async def test_returns_true_only_on_the_transition_into_suspension(self):
        # The DB reports the active → suspended transition; the store surfaces it
        # verbatim so the caller notifies exactly once.
        store, _ = _store(fetchrow={"just_suspended": True})
        assert (
            await store.record_scheduled_failure(
                "ws-1", "script-1", threshold=3, reason="x"
            )
            is True
        )

    @pytest.mark.asyncio
    async def test_no_transition_does_not_notify(self):
        # Below threshold, or an already-suspended plan failing again: the DB
        # reports no transition, so no notification.
        store, _ = _store(fetchrow={"just_suspended": False})
        assert (
            await store.record_scheduled_failure(
                "ws-1", "script-1", threshold=3, reason="x"
            )
            is False
        )

    @pytest.mark.asyncio
    async def test_absent_script_is_a_no_op(self):
        # No row updated (script deleted between fire and finalize) → nothing to
        # suspend, and no notification.
        store, _ = _store(fetchrow=None)
        assert (
            await store.record_scheduled_failure(
                "ws-1", "gone", threshold=1, reason="x"
            )
            is False
        )


class TestRowParsing:
    """The pool's codec hands jsonb back decoded."""

    @pytest.mark.asyncio
    async def test_parses_decoded_json_objects(self):
        store, _ = _store(
            fetchrow=_row(params={"a": 1}, sdk_scopes=["data"], provenance={"s": 1})
        )
        script = await store.get("ws-1", "script-1")
        assert script.params == {"a": 1}
        assert script.sdk_scopes == ["data"]
        assert script.provenance == {"s": 1}

    @pytest.mark.asyncio
    async def test_null_json_columns_become_empty_containers_not_none(self):
        # Script.params/sdk_scopes are non-optional; a NULL column must coerce to
        # {}/[] or model construction raises on a legacy row.
        store, _ = _store(fetchrow=_row(params=None, sdk_scopes=None))
        script = await store.get("ws-1", "script-1")
        assert script.params == {}
        assert script.sdk_scopes == []

    @pytest.mark.asyncio
    async def test_get_returns_none_when_absent(self):
        store, _ = _store(fetchrow=None)
        assert await store.get("ws-1", "nope") is None

    @pytest.mark.asyncio
    async def test_list_parses_every_row(self):
        store, _ = _store(
            fetch=[_row(id="script-1"), _row(id="script-2", params={"b": 2})]
        )
        scripts = await store.list(["ws-1"])
        assert [s.id for s in scripts] == ["script-1", "script-2"]
        assert scripts[1].params == {"b": 2}

    @pytest.mark.asyncio
    async def test_the_stored_scope_set_is_read_verbatim(self):
        # No translation on read: the column is the grant. A name the registry no
        # longer knows is fixed in the data (a migration), not reinterpreted here.
        store, _ = _store(
            fetchrow=_row(sdk_scopes=["workspace", "artifacts", "alerts"])
        )
        script = await store.get("ws-1", "script-1")
        assert script.sdk_scopes == ["workspace", "artifacts", "alerts"]


class TestSchedulerSqlTreatsScheduleContextAsOpaque:
    """No statement the scheduler drives reads a key inside ``schedule_context``.

    The blob is the declared owner, stored opaquely — discovery, the schedule CAS
    and the failure backstop must stand on real columns alone, so a predicate on
    a key inside it (which a later shape may not carry) cannot creep back in.
    """

    @pytest.mark.asyncio
    async def test_no_scheduler_statement_reads_into_schedule_context(self):
        store, pool = _store()
        await store.list_scheduled(None)
        await store.list_scheduled(["ws-1"])
        await store.update_schedule(
            "ws-1",
            "script-1",
            cron_schedule="0 9 * * *",
            schedule_timezone="UTC",
            schedule_enabled=True,
            schedule_context={"principal_id": "user-1"},
            expected_updated_at=OBSERVED_UPDATED_AT,
        )
        await store.mark_run("ws-1", "script-1", "exec-1")
        await store.record_scheduled_failure(
            "ws-1", "script-1", threshold=3, reason="boom"
        )
        await store.delete("ws-1", "script-1", expected_updated_at=None)

        calls = [
            *pool.fetch.call_args_list,
            *pool.fetchrow.call_args_list,
            *pool.execute.call_args_list,
        ]
        assert len(calls) == 6
        for call in calls:
            assert "schedule_context->" not in _sql(call).replace(" ", "")
