"""The dataset search-terms migrations, against a real PostgreSQL.

``20261029000001`` points the search trigger at a new function and re-derives
every row's vector; ``20261029000002`` moves the split into
``xylem.split_search_terms``; ``20261029000003`` schema-qualifies its call. The
backfill must not move ``updated_at``, it must run on a table that came through
the object_metadata rename without a ``dataset_metadata_updated_at`` trigger,
and rollback must restore the baseline trigger. That is trigger and catalogue
behaviour, so the shipped sections run verbatim over the real managed schema
one version short of the first (``dbmate_harness``).
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import asyncpg
import pytest

from packages.tests.migrations.dbmate_harness import (
    managed_db,
    migration_section,
    version_before,
)

#: The migrations under test, oldest first.
MIGRATION = "20261029000001"
SPLIT_FUNCTION = "20261029000002"
QUALIFIED_SPLIT = "20261029000003"

database = managed_db(up_to=version_before(MIGRATION))

#: A table renamed from object_metadata never got the baseline's stamp trigger.
_DROP_STAMP_TRIGGER = (
    "DROP TRIGGER IF EXISTS dataset_metadata_updated_at ON xylem.dataset_metadata"
)

_ROW = """
INSERT INTO xylem.dataset_metadata (workspace_id, dataset_id, metadata, updated_at)
VALUES ('ws', 'upload-1', '{"title": "quarterly report.pdf"}',
        '2026-01-01T00:00:00Z')
"""


def _section(name: str, migration: str = MIGRATION) -> str:
    return migration_section(migration, name)


@pytest.fixture
async def connect(database: str) -> AsyncIterator:
    """Open superuser connections to the managed schema, seeded with one upload."""
    opened: list[asyncpg.Connection] = []

    async def _connect(*, with_stamp_trigger: bool) -> asyncpg.Connection:
        connection = await asyncpg.connect(database)
        opened.append(connection)
        if not with_stamp_trigger:
            await connection.execute(_DROP_STAMP_TRIGGER)
        await connection.execute(_ROW)
        return connection

    yield _connect
    for connection in opened:
        await connection.close()


async def _matches_report(connection: asyncpg.Connection) -> bool:
    return await connection.fetchval(
        "SELECT search_vector @@ plainto_tsquery('english', 'report') "
        "FROM xylem.dataset_metadata"
    )


@pytest.mark.parametrize("with_stamp_trigger", [True, False])
async def test_backfill_splits_existing_titles_and_keeps_updated_at(
    connect, with_stamp_trigger
) -> None:
    connection = await connect(with_stamp_trigger=with_stamp_trigger)
    assert await _matches_report(connection) is False

    await connection.execute(_section("up"))

    assert await _matches_report(connection) is True
    stamp = await connection.fetchval("SELECT updated_at FROM xylem.dataset_metadata")
    assert stamp.isoformat() == "2026-01-01T00:00:00+00:00"


@pytest.mark.parametrize("with_stamp_trigger", [True, False])
async def test_rollback_restores_the_baseline_trigger(
    connect, with_stamp_trigger
) -> None:
    connection = await connect(with_stamp_trigger=with_stamp_trigger)
    await connection.execute(_section("up"))
    await connection.execute(_section("down"))

    function = await connection.fetchval(
        "SELECT p.proname FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid "
        "WHERE t.tgname = 'trg_update_dataset_search_vector'"
    )
    assert function == "update_dataset_search_vector"
    assert await _matches_report(connection) is False


async def test_the_split_function_keeps_the_vector_and_rolls_back(connect) -> None:
    """Moving the split into a function leaves every vector as it was."""
    connection = await connect(with_stamp_trigger=True)
    await connection.execute(_section("up"))
    before = await connection.fetchval(
        "SELECT search_vector::text FROM xylem.dataset_metadata"
    )

    await connection.execute(_section("up", SPLIT_FUNCTION))
    await connection.execute("UPDATE xylem.dataset_metadata SET metadata = metadata")
    after = await connection.fetchval(
        "SELECT search_vector::text FROM xylem.dataset_metadata"
    )
    await connection.execute(_section("down", SPLIT_FUNCTION))
    function = await connection.fetchval(
        "SELECT to_regprocedure('xylem.split_search_terms(text)')"
    )

    assert after == before
    assert function is None
    assert await _matches_report(connection) is True


async def test_a_write_from_another_search_path_still_indexes(connect) -> None:
    """The trigger finds the split function whatever the writer's search_path."""
    connection = await connect(with_stamp_trigger=True)
    for migration in (MIGRATION, SPLIT_FUNCTION, QUALIFIED_SPLIT):
        await connection.execute(_section("up", migration))

    await connection.execute("SET search_path TO public")
    await connection.execute("UPDATE xylem.dataset_metadata SET metadata = metadata")

    assert await _matches_report(connection) is True
