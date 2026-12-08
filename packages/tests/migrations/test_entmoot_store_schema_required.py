"""Entmoot stores require the dbmate-managed schema and never build it.

``PostgresSessionStore`` and ``PostgresOffloadStorage`` used to run their own
DDL in ``initialize()``, so a database dbmate never migrated still "worked" —
the app silently diverged from the migration history. Now dbmate is the only
schema owner: against the schema ``dbmate up`` builds both stores start, and
against a bootstrap-only database (roles and schemas, no migrations) startup
fails with :class:`~fangorn.heartwood.db.SchemaNotMigratedError` and leaves the
database untouched. The stores run on a pool built the way the entrypoints
build theirs (``fangorn.heartwood.db.build_pool``), which they never close.

The stores connect as ``entmoot_user`` with the password bootstrap sets — the
same login the service uses in password mode (``dbmate_harness``).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import asyncpg
import pytest

from fangorn.entmoot.infrastructure.persistence.offload_store import (
    PostgresOffloadStorage,
)
from fangorn.entmoot.infrastructure.persistence.session_store import (
    PostgresSessionStore,
)
from fangorn.heartwood.db import SchemaNotMigratedError, build_pool
from packages.tests.migrations.dbmate_harness import (
    SERVICE_PASSWORD,
    dsn_for,
    managed_db,
)

#: The schema as it ships: every migration applied.
migrated = managed_db(name="migrated", migrated=True)

#: Bootstrap only — the ``entmoot`` schema exists, its tables do not.
unmigrated = managed_db(name="unmigrated")

_StoreFactory = Callable[[asyncpg.Pool], PostgresSessionStore | PostgresOffloadStorage]

STORES: dict[str, tuple[_StoreFactory, tuple[str, ...]]] = {
    "session": (
        lambda pool: PostgresSessionStore(pool=pool),
        ("entmoot.sessions", "entmoot.messages"),
    ),
    "offload": (
        lambda pool: PostgresOffloadStorage(pool=pool),
        ("entmoot.offloaded_payloads",),
    ),
}


async def _service_pool(dsn: str) -> asyncpg.Pool:
    """The pool an entmoot process builds, connected as ``entmoot_user``."""
    return await build_pool(
        dsn_for(dsn, user="entmoot_user", password=SERVICE_PASSWORD),
        search_path="entmoot",
        max_size=1,
    )


async def _entmoot_tables(dsn: str) -> set[str]:
    conn = await asyncpg.connect(dsn)
    try:
        rows = await conn.fetch(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'entmoot'"
        )
    finally:
        await conn.close()
    return {f"entmoot.{r['tablename']}" for r in rows}


async def _smoke(store: PostgresSessionStore | PostgresOffloadStorage) -> None:
    """One read through the pool proves the store resolves its tables."""
    if isinstance(store, PostgresSessionStore):
        assert (
            await store.get_chat(
                "missing-chat-id", user_id="user-1", workspace_id="ws-1"
            )
            is None
        )
    else:
        with pytest.raises(KeyError):
            await store.for_session("chat-1").retrieve("pg:chat-1:0000")


@pytest.mark.parametrize("kind", sorted(STORES))
class TestStoreSchemaRequired:
    async def test_initializes_against_the_migrated_schema(
        self, kind: str, migrated: str
    ) -> None:
        factory, _ = STORES[kind]
        pool = await _service_pool(migrated)
        try:
            store = factory(pool)
            await store.initialize()
            await _smoke(store)
        finally:
            await pool.close()

    async def test_unmigrated_database_fails_startup(
        self, kind: str, unmigrated: str
    ) -> None:
        factory, tables = STORES[kind]
        pool = await _service_pool(unmigrated)
        try:
            with pytest.raises(SchemaNotMigratedError) as excinfo:
                await factory(pool).initialize()
        finally:
            await pool.close()

        assert set(excinfo.value.missing) == set(tables)
        assert "make db-migrate" in str(excinfo.value)
        # Startup failed without building the schema.
        assert not (await _entmoot_tables(unmigrated)) & set(tables)


async def test_unmigrated_tables_are_not_created_by_any_store(
    unmigrated: str,
) -> None:
    """Both stores together, as the worker composes them: no table appears."""
    before = await _entmoot_tables(unmigrated)
    pool = await _service_pool(unmigrated)
    try:
        openers: list[Callable[[], Awaitable[None]]] = [
            factory(pool).initialize for factory, _ in STORES.values()
        ]
        for open_store in openers:
            with pytest.raises(SchemaNotMigratedError):
                await open_store()
    finally:
        await pool.close()

    assert await _entmoot_tables(unmigrated) == before
