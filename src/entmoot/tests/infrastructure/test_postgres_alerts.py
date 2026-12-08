"""Tests for PostgresAlertStore — the SQL layer behind declared-state alerts.

The whole point of this store is that a notification is *derived*, not stored, so
its correctness lives almost entirely in the SQL text and parameters: which column
advances on a state change, how the feed join decides "undismissed", and that a
dismissal can't outlive its monitor. Those are testable against a mocked pool with
no database, and each one guards a real failure mode:

* **state_changed_at advances only on a genuine change.** It is the single column
  the feed and "alarming since" both read; if a repeated identical alarm bumped
  it, every hourly run would re-notify (the cooldown problem this design removes).
* **The feed is a LEFT JOIN with the ack-vs-change comparison.** Get the WHERE
  wrong and a user either never clears a notification or never re-sees a
  recovered-then-rebroken monitor.
* **acknowledge is guarded by the monitor's existence.** Otherwise a dismissal of
  a non-existent id inserts an orphan ack row that would suppress a future monitor
  reusing that id.
* **delete removes acks in the same transaction.** No FK spans user-keyed acks and
  workspace-keyed alerts, so only the transaction keeps a dismissal from
  outliving its monitor.
* **Every statement is workspace-scoped**, and jsonb travels as Python values:
  the pool's codec encodes, so a pre-dumped string would be stored as a jsonb
  string scalar.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.entmoot.infrastructure.persistence.postgres_alerts import (
    PostgresAlertStore,
)


def _row(**overrides) -> dict:
    """A complete alerts row as asyncpg would return it."""
    row = {
        "id": "alert-1",
        "workspace_id": "ws-1",
        "name": "severe-quakes",
        "description": "M6+ in the window",
        "script_id": "script-1",
        "state": "alarm",
        "reason": "18 quakes at or above M6",
        "details": {"count": 18},
        "source_dataset_ids": ["ds-1"],
        "state_changed_at": datetime(2026, 1, 1, tzinfo=UTC),
        "last_execution_id": "exec-1",
        "last_run_at": datetime(2026, 1, 2, tzinfo=UTC),
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
        "updated_at": datetime(2026, 1, 2, tzinfo=UTC),
    }
    row.update(overrides)
    return row


def _store(
    *, fetchrow=None, fetch=None, execute="INSERT 0 1"
) -> tuple[PostgresAlertStore, MagicMock]:
    """A store wired to a mocked asyncpg pool, plus the pool for assertions."""
    pool = MagicMock()
    pool.execute = AsyncMock(return_value=execute)
    pool.fetchrow = AsyncMock(return_value=fetchrow)
    pool.fetch = AsyncMock(return_value=fetch if fetch is not None else [])
    store = PostgresAlertStore(pool=pool)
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


class TestDeclareStateChangedAt:
    """The transition column is what makes notify-on-change work."""

    @pytest.mark.asyncio
    async def test_state_changed_at_advances_only_on_a_real_change(self):
        store, pool = _store(fetchrow=_row())
        await store.declare(
            "ws-1",
            "script-1",
            "severe-quakes",
            state="alarm",
            reason="r",
            details={},
            source_dataset_ids=[],
            description="",
            execution_id="exec-1",
            alert_id="alert-new",
        )
        conflict = _sql(pool.fetchrow.call_args).split("DO UPDATE SET", 1)[1]
        # The CASE compares the PRE-update row (alerts.state) to the incoming
        # value (EXCLUDED.state) and only then bumps NOW(); a plain
        # ``state_changed_at = NOW()`` would re-notify on every identical run.
        assert "state_changed_at = CASE" in conflict
        assert "WHEN alerts.state <> EXCLUDED.state THEN NOW()" in conflict
        assert "ELSE alerts.state_changed_at" in conflict

    @pytest.mark.asyncio
    async def test_upsert_keys_on_workspace_script_name(self):
        store, pool = _store(fetchrow=_row())
        await store.declare(
            "ws-1",
            "script-1",
            "severe-quakes",
            state="alarm",
            reason="r",
            details={},
            source_dataset_ids=[],
            description="",
            execution_id=None,
            alert_id="alert-new",
        )
        # Addressed by the name the script wrote, not by a UI-minted id.
        assert "ON CONFLICT (workspace_id, script_id, name)" in _sql(
            pool.fetchrow.call_args
        )

    @pytest.mark.asyncio
    async def test_declare_returns_the_stored_row(self):
        store, _ = _store(fetchrow=_row(state="alarm"))
        alert = await store.declare(
            "ws-1",
            "script-1",
            "severe-quakes",
            state="alarm",
            reason="r",
            details={},
            source_dataset_ids=[],
            description="",
            execution_id="exec-1",
            alert_id="alert-new",
        )
        # declare() returns Alert, NOT a (alert, transitioned) tuple — the feed
        # derives transitions itself, so there is no edge for a caller to act on.
        assert alert.id == "alert-1"
        assert alert.state == "alarm"

    @pytest.mark.asyncio
    async def test_json_columns_are_bound_as_python_values(self):
        store, pool = _store(fetchrow=_row())
        await store.declare(
            "ws-1",
            "script-1",
            "severe-quakes",
            state="alarm",
            reason="r",
            details={"count": 3},
            source_dataset_ids=["ds-a", "ds-b"],
            description="",
            execution_id=None,
            alert_id="alert-new",
        )
        args = pool.fetchrow.call_args.args
        # details and source_dataset_ids are the two jsonb params ($8, $9).
        assert args[8] == {"count": 3}
        assert args[9] == ["ds-a", "ds-b"]

    @pytest.mark.asyncio
    async def test_description_is_preserved_when_empty_on_a_later_declare(self):
        # A first declare sets the description; later runs pass "" and must NOT
        # blank it. The CASE keeps the stored value when the incoming one is empty.
        store, pool = _store(fetchrow=_row())
        await store.declare(
            "ws-1",
            "script-1",
            "severe-quakes",
            state="ok",
            reason="r",
            details={},
            source_dataset_ids=[],
            description="",
            execution_id=None,
            alert_id="alert-new",
        )
        conflict = _sql(pool.fetchrow.call_args).split("DO UPDATE SET", 1)[1]
        assert "description = CASE" in conflict
        assert "WHEN EXCLUDED.description <> '' THEN EXCLUDED.description" in conflict


class TestFeedDerivation:
    """The notification feed is one join — the entire delivery mechanism."""

    @pytest.mark.asyncio
    async def test_feed_is_a_left_join_on_acknowledgements(self):
        store, pool = _store(fetch=[])
        await store.list_feed("ws-1", "user-1", limit=25)
        sql = _sql(pool.fetch.call_args)
        assert "LEFT JOIN alert_acknowledgements" in sql
        # LEFT JOIN (not NOT EXISTS): the common case is no ack row at all.
        assert "ack.user_id = $2" in sql

    @pytest.mark.asyncio
    async def test_feed_shows_alarming_and_undismissed_or_dismissed_before_change(
        self,
    ):
        store, pool = _store(fetch=[])
        await store.list_feed("ws-1", "user-1")
        sql = _sql(pool.fetch.call_args)
        assert "a.state = 'alarm'" in sql
        # Undismissed (no ack) OR acknowledged BEFORE the current change — the
        # latter is what re-surfaces a recovered-then-rebroken monitor.
        assert "ack.acknowledged_at IS NULL" in sql
        assert "ack.acknowledged_at < a.state_changed_at" in sql

    @pytest.mark.asyncio
    async def test_feed_is_scoped_to_workspace_and_user(self):
        store, pool = _store(fetch=[])
        await store.list_feed("ws-1", "user-1", limit=10)
        assert pool.fetch.call_args.args[1:] == ("ws-1", "user-1", 10)

    @pytest.mark.asyncio
    async def test_feed_orders_newest_change_first(self):
        store, pool = _store(fetch=[])
        await store.list_feed("ws-1", "user-1")
        assert "ORDER BY a.state_changed_at DESC NULLS LAST" in _sql(
            pool.fetch.call_args
        )


class TestAcknowledge:
    """A dismissal is per-user, idempotent, and guarded by monitor existence."""

    @pytest.mark.asyncio
    async def test_acknowledge_is_guarded_by_the_alert_existing(self):
        store, pool = _store(execute="INSERT 0 1")
        await store.acknowledge("ws-1", "user-1", "alert-1")
        sql = _sql(pool.execute.call_args)
        # An INSERT ... SELECT ... WHERE EXISTS: acking a non-existent id inserts
        # nothing, so no orphan ack can suppress a future monitor reusing the id.
        assert "WHERE EXISTS" in sql
        assert "FROM alerts WHERE workspace_id = $1::text AND id = $3::text" in sql

    @pytest.mark.asyncio
    async def test_acknowledge_params_are_cast_to_avoid_ambiguous_type(self):
        # $1 and $3 appear in BOTH the SELECT projection and the WHERE EXISTS
        # subquery. Without an explicit ::text cast, asyncpg deduces each param's
        # type from two positions and rejects the mismatch with
        # AmbiguousParameterError (a live 500 the mocked pool can't surface).
        store, pool = _store(execute="INSERT 0 1")
        await store.acknowledge("ws-1", "user-1", "alert-1")
        sql = _sql(pool.execute.call_args)
        assert "SELECT $2::text, $1::text, $3::text" in sql

    @pytest.mark.asyncio
    async def test_acknowledge_upserts_in_place(self):
        store, pool = _store(execute="INSERT 0 1")
        await store.acknowledge("ws-1", "user-1", "alert-1")
        sql = _sql(pool.execute.call_args)
        # Upsert keeps the table bounded by users × monitors, not by dismissals.
        assert "ON CONFLICT (user_id, workspace_id, alert_id) DO UPDATE" in sql
        assert "acknowledged_at = NOW()" in sql

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("tag", "expected"), [("INSERT 0 1", True), ("INSERT 0 0", False)]
    )
    async def test_reports_whether_a_row_was_written(self, tag, expected):
        store, _ = _store(execute=tag)
        assert await store.acknowledge("ws-1", "user-1", "alert-1") is expected


class TestDelete:
    """Deleting a monitor must take its dismissals with it, atomically."""

    @pytest.mark.asyncio
    async def test_delete_removes_acks_and_alert_in_one_transaction(self):
        pool = MagicMock()
        conn = MagicMock()
        conn.execute = AsyncMock(side_effect=["DELETE 2", "DELETE 1"])
        # async context managers: pool.acquire() -> conn, conn.transaction()
        acquire_cm = MagicMock()
        acquire_cm.__aenter__ = AsyncMock(return_value=conn)
        acquire_cm.__aexit__ = AsyncMock(return_value=False)
        pool.acquire = MagicMock(return_value=acquire_cm)
        txn_cm = MagicMock()
        txn_cm.__aenter__ = AsyncMock(return_value=None)
        txn_cm.__aexit__ = AsyncMock(return_value=False)
        conn.transaction = MagicMock(return_value=txn_cm)

        store = PostgresAlertStore(pool=pool)

        result = await store.delete("ws-1", "alert-1")

        assert result is True
        # Acks first, then the alert — both inside the one transaction.
        first = " ".join(conn.execute.call_args_list[0].args[0].split())
        second = " ".join(conn.execute.call_args_list[1].args[0].split())
        assert "DELETE FROM alert_acknowledgements" in first
        assert "workspace_id = $1 AND alert_id = $2" in first
        assert "DELETE FROM alerts" in second
        assert "workspace_id = $1 AND id = $2" in second

    @pytest.mark.asyncio
    async def test_delete_reports_false_when_the_alert_was_absent(self):
        pool = MagicMock()
        conn = MagicMock()
        conn.execute = AsyncMock(side_effect=["DELETE 0", "DELETE 0"])
        acquire_cm = MagicMock()
        acquire_cm.__aenter__ = AsyncMock(return_value=conn)
        acquire_cm.__aexit__ = AsyncMock(return_value=False)
        pool.acquire = MagicMock(return_value=acquire_cm)
        txn_cm = MagicMock()
        txn_cm.__aenter__ = AsyncMock(return_value=None)
        txn_cm.__aexit__ = AsyncMock(return_value=False)
        conn.transaction = MagicMock(return_value=txn_cm)

        store = PostgresAlertStore(pool=pool)
        assert await store.delete("ws-1", "nope") is False


class TestListForScript:
    """One script's monitors, scoped in SQL rather than filtered from a page."""

    @pytest.mark.asyncio
    async def test_scopes_by_workspace_and_script_with_optional_name(self):
        store, pool = _store(fetch=[])
        await store.list_for_script("ws-1", "s1")
        await store.list_for_script("ws-1", "s1", "m")
        sql = _sql(pool.fetch.call_args_list[0])
        assert "workspace_id = $1 AND script_id = $2" in sql
        assert "$3::text IS NULL OR name = $3" in sql
        assert "ORDER BY (state = 'alarm') DESC" in sql
        assert pool.fetch.call_args_list[0].args[1:] == ("ws-1", "s1", None)
        assert pool.fetch.call_args_list[1].args[1:] == ("ws-1", "s1", "m")

    @pytest.mark.asyncio
    async def test_rows_parse_into_alerts(self):
        store, _ = _store(fetch=[_row(id="a1", script_id="s1", name="m")])
        alerts = await store.list_for_script("ws-1", "s1")
        assert [(a.id, a.name) for a in alerts] == [("a1", "m")]


class TestDeleteByName:
    """The script-facing delete: resolve (workspace, script, name) → id, then
    delete through the same transactional ack-cleanup as delete()."""

    @staticmethod
    def _conn_store(*, fetchval, execute_tags):
        pool = MagicMock()
        conn = MagicMock()
        conn.fetchval = AsyncMock(return_value=fetchval)
        conn.execute = AsyncMock(side_effect=execute_tags)
        acquire_cm = MagicMock()
        acquire_cm.__aenter__ = AsyncMock(return_value=conn)
        acquire_cm.__aexit__ = AsyncMock(return_value=False)
        pool.acquire = MagicMock(return_value=acquire_cm)
        txn_cm = MagicMock()
        txn_cm.__aenter__ = AsyncMock(return_value=None)
        txn_cm.__aexit__ = AsyncMock(return_value=False)
        conn.transaction = MagicMock(return_value=txn_cm)
        store = PostgresAlertStore(pool=pool)
        return store, conn

    @pytest.mark.asyncio
    async def test_resolves_by_workspace_script_name_then_deletes(self):
        store, conn = self._conn_store(
            fetchval="alert-1", execute_tags=["DELETE 1", "DELETE 1"]
        )
        result = await store.delete_by_name("ws-1", "script-1", "severe-quakes")
        assert result is True
        # Lookup keys on the same tuple declare upserts on.
        lookup = " ".join(conn.fetchval.call_args.args[0].split())
        assert "workspace_id = $1 AND script_id = $2 AND name = $3" in lookup
        assert conn.fetchval.call_args.args[1:] == ("ws-1", "script-1", "severe-quakes")
        # Acks cleaned then the alert, both by the resolved id.
        first = " ".join(conn.execute.call_args_list[0].args[0].split())
        assert "DELETE FROM alert_acknowledgements" in first

    @pytest.mark.asyncio
    async def test_absent_monitor_returns_false_without_deleting(self):
        store, conn = self._conn_store(fetchval=None, execute_tags=[])
        assert await store.delete_by_name("ws-1", "script-1", "nope") is False
        conn.execute.assert_not_called()


class TestListOrdering:
    """The monitoring wall is alarming-first — a DB decision, not the UI's."""

    @pytest.mark.asyncio
    async def test_get_filters_on_workspace_and_id(self):
        store, pool = _store(fetchrow=_row())
        await store.get("ws-1", "alert-1")
        sql = _sql(pool.fetchrow.call_args)
        assert "workspace_id = $1" in sql and "id = $2" in sql
        assert pool.fetchrow.call_args.args[1:] == ("ws-1", "alert-1")

    @pytest.mark.asyncio
    async def test_list_orders_alarming_first_then_recent_change(self):
        store, pool = _store(fetch=[])
        await store.list(["ws-1"], limit=25, offset=50)
        sql = _sql(pool.fetch.call_args)
        assert "ORDER BY (state = 'alarm') DESC" in sql
        assert "state_changed_at DESC NULLS LAST" in sql
        assert "workspace_id = ANY($1::text[])" in sql
        assert pool.fetch.call_args.args[1:] == (["ws-1"], 25, 50)

    @pytest.mark.asyncio
    async def test_empty_workspace_list_short_circuits_without_a_query(self):
        store, pool = _store()
        assert await store.list([]) == []
        pool.fetch.assert_not_called()


class TestRowParsing:
    """The pool's codec hands jsonb back decoded."""

    @pytest.mark.asyncio
    async def test_parses_decoded_json(self):
        store, _ = _store(fetchrow=_row(details={"count": 3}, source_dataset_ids=["x"]))
        alert = await store.get("ws-1", "alert-1")
        assert alert.details == {"count": 3}
        assert alert.source_dataset_ids == ["x"]

    @pytest.mark.asyncio
    async def test_null_json_columns_become_empty_containers(self):
        store, _ = _store(fetchrow=_row(details=None, source_dataset_ids=None))
        alert = await store.get("ws-1", "alert-1")
        assert alert.details == {}
        assert alert.source_dataset_ids == []

    @pytest.mark.asyncio
    async def test_get_returns_none_when_absent(self):
        store, _ = _store(fetchrow=None)
        assert await store.get("ws-1", "nope") is None
