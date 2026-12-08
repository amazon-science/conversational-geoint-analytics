"""Unit tests for the durable model catalog snapshot store, PostgresModelCatalogStore.

A fake pool/connection pins the store's own behaviour with no database: the SQL
it issues, the parameters it binds (the catalog as a dict, which the pool's
jsonb codec encodes), that ``update()`` reads under ``SELECT ... FOR UPDATE``
inside one transaction, claims an absent row with ``INSERT ... ON CONFLICT
(scope_key) DO NOTHING``, re-reads and reapplies its transform when that insert
loses, writes nothing when the transform declines, and treats an unparsable
stored snapshot as absent.

Known gaps — PostgreSQL behaviour no suite checks
(``components/entmoot/test_llm_admin.py`` deliberately avoids mutating the
shared catalog, and ``test_llm_admin_write_path.py`` uses a fake catalog
service):

- concurrent ``update()`` calls on one row being serialised by ``FOR UPDATE``
  (a lost verified mark or refresh merge across replicas would go unnoticed);
- ``update()`` waiting on a concurrent lock holder and applying its transform to
  that holder's committed row (the READ COMMITTED re-read);
- ``ON CONFLICT DO NOTHING`` waiting on an uncommitted concurrent first insert
  and returning no row, which triggers the re-read loop;
- the ``llm_model_catalog.catalog`` jsonb round trip through the real driver,
  including a declined update leaving an unparsable row's stored bytes as found.
"""

from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.entmoot.domain.models.llm import (
    DiscoveredModel,
    LLMProvider,
    ModelAvailability,
    ModelCapabilities,
    ModelCatalog,
    ModelRef,
)
from fangorn.entmoot.infrastructure.persistence.postgres_model_catalog import (
    PostgresModelCatalogStore,
)

SCOPE = "llm:model-catalog:test:aws:all-regions:us-east-1"
_UNPARSABLE = {"models": "not-a-list"}


def _catalog() -> ModelCatalog:
    return ModelCatalog(
        models=[
            DiscoveredModel(
                ref=ModelRef(
                    provider=LLMProvider.BEDROCK_RUNTIME,
                    model_id="global.anthropic.claude-sonnet",
                    region="us-east-1",
                ),
                display_name="Claude Sonnet",
                provider_name="Anthropic",
                source_type="inference_profile",
                capabilities=ModelCapabilities(
                    chat=True, seads=True, streaming=True, tool_use=True
                ),
                availability=ModelAvailability.AVAILABLE,
                selectable=True,
                discovered_at=datetime.now(UTC),
            )
        ],
        refreshed_at=datetime.now(UTC),
    )


def _store_with_connection(
    connection: object,
) -> PostgresModelCatalogStore:
    acquire = MagicMock()
    acquire.__aenter__ = AsyncMock(return_value=connection)
    acquire.__aexit__ = AsyncMock(return_value=None)
    pool = MagicMock()
    pool.acquire.return_value = acquire

    return PostgresModelCatalogStore(pool=pool)


@pytest.mark.asyncio
async def test_load_returns_none_when_scope_absent() -> None:
    connection = AsyncMock()
    connection.fetchrow.return_value = None
    store = _store_with_connection(connection)

    assert await store.load("aws:all-regions:us-east-1") is None


@pytest.mark.asyncio
async def test_load_round_trips_a_persisted_catalog() -> None:
    catalog = _catalog()
    connection = AsyncMock()
    # The pool's jsonb codec hands the column back already decoded.
    connection.fetchrow.return_value = {"catalog": catalog.model_dump(mode="json")}
    store = _store_with_connection(connection)

    loaded = await store.load("aws:all-regions:us-east-1")

    assert loaded is not None
    assert loaded.models[0].ref.model_id == "global.anthropic.claude-sonnet"


@pytest.mark.asyncio
async def test_save_upserts_by_scope_key() -> None:
    connection = AsyncMock()
    store = _store_with_connection(connection)

    await store.save("aws:all-regions:us-east-1", _catalog())

    connection.execute.assert_awaited_once()
    sql, scope_key, payload = connection.execute.call_args.args
    assert "ON CONFLICT (scope_key)" in sql
    assert scope_key == "aws:all-regions:us-east-1"
    # A JSON-safe dict for the pool's codec, not a pre-dumped string (which the
    # codec would store as a jsonb string scalar).
    assert isinstance(payload, dict)
    assert payload["models"][0]["ref"]["model_id"] == "global.anthropic.claude-sonnet"
    assert isinstance(payload["refreshed_at"], str)


@pytest.mark.asyncio
async def test_runs_on_the_injected_pool() -> None:
    connection = AsyncMock()
    connection.fetchrow = AsyncMock(return_value=None)
    store = _store_with_connection(connection)

    await store.load("aws:all-regions:us-east-1")

    connection.fetchrow.assert_awaited_once()
    assert not hasattr(store, "close"), "the entrypoint owns the shared pool"


class _FakeUpdateConnection:
    """An asyncpg connection fake that records calls and transaction state.

    ``fetchrow`` and ``fetchval`` replay scripted results in order; each call is
    recorded as ``(method, sql, args, in_transaction)`` so tests can pin the
    statements ``update`` issues and that they all run inside its transaction.
    """

    def __init__(
        self,
        rows: list[dict[str, Any] | None],
        inserted: list[str | None] | None = None,
    ) -> None:
        self._rows = list(rows)
        self._inserted = list(inserted or [])
        self.calls: list[tuple[str, str, tuple[Any, ...], bool]] = []
        self.in_transaction = False
        self.transactions = 0
        self.committed = False
        self.rolled_back = False

    @asynccontextmanager
    async def _transaction(self):
        # Mirrors asyncpg's Transaction: a clean exit commits, an exception
        # escaping the block rolls back and propagates.
        self.transactions += 1
        self.in_transaction = True
        try:
            yield
        except BaseException:
            self.rolled_back = True
            raise
        else:
            self.committed = True
        finally:
            self.in_transaction = False

    def transaction(self):
        return self._transaction()

    async def fetchrow(self, sql: str, *args: Any) -> dict[str, Any] | None:
        self.calls.append(("fetchrow", sql, args, self.in_transaction))
        return self._rows.pop(0)

    async def fetchval(self, sql: str, *args: Any) -> str | None:
        self.calls.append(("fetchval", sql, args, self.in_transaction))
        return self._inserted.pop(0)

    async def execute(self, sql: str, *args: Any) -> str:
        self.calls.append(("execute", sql, args, self.in_transaction))
        return "UPDATE 1"

    def methods(self) -> list[str]:
        return [method for method, *_ in self.calls]


def _counted(count: int) -> ModelCatalog:
    """A catalog whose ``errors`` carries a counter the transform increments."""
    return ModelCatalog(
        models=[], refreshed_at=datetime.now(UTC), errors={"count": str(count)}
    )


def _row(count: int) -> dict[str, Any]:
    # The pool's jsonb codec hands the column back already decoded.
    return {"catalog": _counted(count).model_dump(mode="json")}


def _recording_increment(
    seen: list[str | None],
) -> Callable[[ModelCatalog | None], ModelCatalog]:
    def increment(current: ModelCatalog | None) -> ModelCatalog:
        seen.append(None if current is None else current.errors["count"])
        count = 0 if current is None else int(current.errors["count"])
        return _counted(count + 1)

    return increment


def _normalized(sql: str) -> str:
    return " ".join(sql.split())


def _assert_locked_read(call: tuple[str, str, tuple[Any, ...], bool]) -> None:
    method, sql, args, in_transaction = call
    assert method == "fetchrow"
    assert _normalized(sql) == (
        "SELECT catalog FROM llm_model_catalog WHERE scope_key = $1 FOR UPDATE"
    )
    assert args == (SCOPE,)
    assert in_transaction, "the locked read must run inside update's transaction"


class TestUpdateReadModifyWrite:
    """``update`` reads under ``FOR UPDATE`` and writes in the same transaction.

    Whether PostgreSQL then serializes concurrent writers (the lock blocking,
    ``ON CONFLICT DO NOTHING`` waiting on an uncommitted insert) is the
    database's behaviour and belongs to the integration suite.
    """

    async def test_existing_row_is_locked_transformed_and_updated(self) -> None:
        conn = _FakeUpdateConnection(rows=[_row(41)])
        store = _store_with_connection(conn)
        seen: list[str | None] = []

        updated = await store.update(SCOPE, _recording_increment(seen))

        assert seen == ["41"]
        assert updated is not None
        assert updated.errors["count"] == "42"
        assert conn.transactions == 1
        assert conn.committed
        assert conn.methods() == ["fetchrow", "execute"]
        _assert_locked_read(conn.calls[0])
        _, sql, args, in_transaction = conn.calls[1]
        assert _normalized(sql) == (
            "UPDATE llm_model_catalog SET catalog = $2::jsonb, "
            "refreshed_at = NOW() WHERE scope_key = $1"
        )
        assert in_transaction, "the write must land before the lock is released"
        scope_key, payload = args
        assert scope_key == SCOPE
        # A JSON-safe dict for the pool's codec, not a pre-dumped string.
        assert payload == updated.model_dump(mode="json")

    async def test_absent_row_is_claimed_by_insert_on_conflict_do_nothing(
        self,
    ) -> None:
        conn = _FakeUpdateConnection(rows=[None], inserted=[SCOPE])
        store = _store_with_connection(conn)
        seen: list[str | None] = []

        updated = await store.update(SCOPE, _recording_increment(seen))

        assert seen == [None]
        assert updated is not None
        assert updated.errors["count"] == "1"
        assert conn.methods() == ["fetchrow", "fetchval"]
        _assert_locked_read(conn.calls[0])
        _, sql, args, in_transaction = conn.calls[1]
        assert _normalized(sql) == (
            "INSERT INTO llm_model_catalog (scope_key, catalog, refreshed_at) "
            "VALUES ($1, $2::jsonb, NOW()) ON CONFLICT (scope_key) DO NOTHING "
            "RETURNING scope_key"
        )
        assert in_transaction
        assert args == (SCOPE, updated.model_dump(mode="json"))

    async def test_lost_first_insert_rereads_winner_and_reapplies_transform(
        self,
    ) -> None:
        # The INSERT returned no row: a concurrent first insert won. update must
        # re-read the winner's row under the lock and re-apply fn to it, then
        # UPDATE it — not overwrite it with the transform of an absent row.
        conn = _FakeUpdateConnection(rows=[None, _row(41)], inserted=[None])
        store = _store_with_connection(conn)
        seen: list[str | None] = []

        updated = await store.update(SCOPE, _recording_increment(seen))

        assert seen == [None, "41"]
        assert updated is not None
        assert updated.errors["count"] == "42"
        assert conn.transactions == 1
        assert conn.methods() == ["fetchrow", "fetchval", "fetchrow", "execute"]
        _assert_locked_read(conn.calls[2])
        _, sql, args, in_transaction = conn.calls[3]
        assert _normalized(sql).startswith("UPDATE llm_model_catalog")
        assert in_transaction
        assert args == (SCOPE, updated.model_dump(mode="json"))

    async def test_row_never_claimed_raises_after_bounded_attempts(self) -> None:
        conn = _FakeUpdateConnection(
            rows=[None, None, None], inserted=[None, None, None]
        )
        store = _store_with_connection(conn)

        with pytest.raises(RuntimeError, match="Could not claim model catalog row"):
            await store.update(SCOPE, _recording_increment([]))

        assert conn.methods() == ["fetchrow", "fetchval"] * 3
        assert all(call[3] for call in conn.calls)
        # The failure is raised inside the transaction, so it rolls back
        # rather than committing an empty transaction.
        assert conn.rolled_back
        assert not conn.committed

    async def test_declined_update_on_existing_row_writes_nothing(self) -> None:
        conn = _FakeUpdateConnection(rows=[_row(7)])
        store = _store_with_connection(conn)

        assert await store.update(SCOPE, lambda _current: None) is None

        assert conn.methods() == ["fetchrow"]
        _assert_locked_read(conn.calls[0])

    async def test_declined_update_on_absent_row_inserts_nothing(self) -> None:
        conn = _FakeUpdateConnection(rows=[None])
        store = _store_with_connection(conn)

        assert await store.update(SCOPE, lambda _current: None) is None

        assert conn.methods() == ["fetchrow"]


class TestUpdateReplacesUnparsableSnapshot:
    """A row that no longer validates must not block every future write.

    Schema drift or a corrupt write can leave a snapshot ``ModelCatalog`` no
    longer accepts. The prior blind ``save`` overwrote it on the next refresh;
    ``update`` must too, or refresh never persists and every read re-discovers.
    """

    async def test_unparsable_row_is_handed_over_as_absent_and_updated(
        self,
    ) -> None:
        conn = _FakeUpdateConnection(rows=[{"catalog": _UNPARSABLE}])
        store = _store_with_connection(conn)
        seen: list[ModelCatalog | None] = []

        def record(current: ModelCatalog | None) -> ModelCatalog:
            seen.append(current)
            return _counted(1)

        updated = await store.update(SCOPE, record)

        assert seen == [None]
        assert updated is not None
        assert updated.errors["count"] == "1"
        # The row exists (it is locked), so it is replaced in place by UPDATE
        # rather than claimed by an INSERT that would conflict and retry.
        assert conn.methods() == ["fetchrow", "execute"]
        _, sql, args, in_transaction = conn.calls[1]
        assert _normalized(sql).startswith("UPDATE llm_model_catalog")
        assert in_transaction
        assert args == (SCOPE, updated.model_dump(mode="json"))

    async def test_declining_on_unparsable_row_leaves_it(self) -> None:
        conn = _FakeUpdateConnection(rows=[{"catalog": _UNPARSABLE}])
        store = _store_with_connection(conn)

        assert await store.update(SCOPE, lambda _current: None) is None

        assert conn.methods() == ["fetchrow"]
