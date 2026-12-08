"""``20261026001402``: lineage edges and reads cascade with their dataset.

What the migration decides is database behaviour, against rows a live database
already holds:

- which workspace each existing edge's dataset lives in (the writing workspace,
  else a holder the writer could have read: a public workspace or one sharing a
  member with it) — so cross-workspace inputs, a supported shape ("a report may
  draw on shared data"), survive, and a same-named dataset in an unrelated
  workspace is never mistaken for the edge's;
- which rows are purged: a dataset only unrelated workspaces hold, a dataset
  that exists nowhere, an invocation row that is gone — each count recorded in
  ``public.migration_reports``, which ``db-init`` prints (dbmate shows no
  server messages);
- that the four FKs exist, validated, with ``ON DELETE CASCADE``, and that
  ``tool_invocations`` is not cascaded from anything (kept as audit);
- that ``migrate:down`` returns the previous schema, and a re-run is a no-op.

The database is the real dbmate-managed schema (``dbmate_harness``): migrated to
the version before this one, seeded, then migrated on by dbmate exactly as
``db-init`` applies it. Locally:

    FANGORN_TEST_DATABASE_URL=postgres://postgres:postgres@localhost:55432/postgres \\
        uv run pytest packages/tests/migrations/test_dataset_lineage_fks.py
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import asyncpg
import pytest

from packages.tests.migrations.dbmate_harness import (
    managed_db,
    migrate,
    migration_reports,
    migration_section,
    rollback,
    version_before,
)

WS = "ws-a"
SHARED = "ws-shared"
PUBLIC = "ws-public"
UNRELATED = "ws-unrelated"

#: The migration under test.
VERSION = "20261026001402"

FKS = {
    "fk_dataset_lineage_dataset": (
        "dataset_lineage",
        "FOREIGN KEY (dataset_workspace_id, dataset_id) REFERENCES "
        "xylem.dataset_metadata(workspace_id, dataset_id) ON DELETE CASCADE",
    ),
    "fk_dataset_lineage_invocation": (
        "dataset_lineage",
        "FOREIGN KEY (workspace_id, invocation_id) REFERENCES "
        "xylem.tool_invocations(workspace_id, id) ON DELETE CASCADE",
    ),
    "fk_dataset_reads_dataset": (
        "dataset_reads",
        "FOREIGN KEY (dataset_workspace_id, dataset_id) REFERENCES "
        "xylem.dataset_metadata(workspace_id, dataset_id) ON DELETE CASCADE",
    ),
    "fk_dataset_reads_invocation": (
        "dataset_reads",
        "FOREIGN KEY (workspace_id, invocation_id) REFERENCES "
        "xylem.tool_invocations(workspace_id, id) ON DELETE CASCADE",
    ),
}

database = managed_db(up_to=version_before(VERSION))


@pytest.fixture
async def conn(database) -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(database)
    try:
        yield connection
    finally:
        await connection.close()


async def _seed(conn: asyncpg.Connection) -> None:
    """Every edge/read shape a live database can hold at the prior version.

    Warden's tables say who could read what: ``u-1`` belongs to the writing
    workspace, the shared one and both holders of ``ds-twice``; ``PUBLIC`` is a
    public workspace; ``UNRELATED`` shares no member with the writer.
    """
    await conn.executemany(
        "INSERT INTO warden.workspaces (id, name, workspace_type) VALUES ($1, $1, $2)",
        [
            (WS, "team"),
            (SHARED, "team"),
            ("ws-m", "team"),
            ("ws-n", "team"),
            (PUBLIC, "public"),
            (UNRELATED, "team"),
        ],
    )
    await conn.executemany(
        "INSERT INTO warden.user_workspace_memberships (user_id, workspace_id) "
        "VALUES ($1, $2)",
        [
            ("u-1", WS),
            ("u-1", SHARED),
            ("u-1", "ws-m"),
            ("u-1", "ws-n"),
            ("u-2", UNRELATED),
        ],
    )
    await conn.executemany(
        "INSERT INTO xylem.dataset_metadata (workspace_id, dataset_id, metadata) "
        "VALUES ($1, $2, '{}'::jsonb)",
        [
            (WS, "ds-local"),
            (SHARED, "ds-shared"),
            # One id held by two workspaces, neither the writer's.
            ("ws-m", "ds-twice"),
            ("ws-n", "ds-twice"),
            (PUBLIC, "ds-public"),
            # Same name as the edge's (deleted) dataset, in a workspace the
            # writer has no tie to.
            (UNRELATED, "ds-same-name"),
        ],
    )
    await conn.executemany(
        "INSERT INTO xylem.tool_invocations (id, workspace_id, server_id, tool_name)"
        " VALUES ($1, $2, 'roots-platform-analytics', 'RunSQLQuery')",
        [("inv-1", WS)],
    )
    rows = [
        ("inv-1", "ds-local"),  # kept, same workspace
        ("inv-1", "ds-shared"),  # kept, attributed to the shared workspace
        ("inv-1", "ds-twice"),  # kept, attributed to the lowest-sorting holder
        ("inv-1", "ds-public"),  # kept, attributed to the public workspace
        ("inv-1", "ds-same-name"),  # purged: only an unrelated workspace holds it
        ("inv-1", "ds-gone"),  # purged: the dataset exists nowhere
        ("inv-gone", "ds-local"),  # purged: the invocation row is gone
    ]
    await conn.executemany(
        "INSERT INTO xylem.dataset_lineage "
        "(workspace_id, invocation_id, dataset_id, direction) "
        "VALUES ($1, $2, $3, 'input')",
        [(WS, inv, ds) for inv, ds in rows],
    )
    await conn.executemany(
        "INSERT INTO xylem.dataset_reads (workspace_id, invocation_id, dataset_id) "
        "VALUES ($1, $2, $3)",
        [(WS, inv, ds) for inv, ds in rows],
    )


async def _rows(conn: asyncpg.Connection, table: str) -> set[tuple[str, str, str]]:
    return {
        (r["invocation_id"], r["dataset_id"], r["dataset_workspace_id"])
        for r in await conn.fetch(
            f"SELECT invocation_id, dataset_id, dataset_workspace_id "  # noqa: S608
            f"FROM xylem.{table}"
        )
    }


async def _constraints(conn: asyncpg.Connection) -> dict[str, tuple[str, bool, str]]:
    return {
        r["conname"]: (r["tbl"], r["convalidated"], r["def"])
        for r in await conn.fetch(
            "SELECT conname, conrelid::regclass::text AS tbl, convalidated, "
            "pg_get_constraintdef(oid) AS def FROM pg_constraint "
            "WHERE contype = 'f' AND connamespace = 'xylem'::regnamespace"
        )
    }


async def _run_section(conn: asyncpg.Connection, section: str = "up") -> list[str]:
    """Run a shipped section verbatim by hand; return the messages it raised
    (``public.report_migration`` raises each report as a WARNING)."""
    notices: list[str] = []

    def _listener(_conn, message) -> None:
        notices.append(message.message)

    conn.add_log_listener(_listener)
    try:
        await conn.execute(migration_section(VERSION, section))
    finally:
        conn.remove_log_listener(_listener)
    return notices


EXPECTED_SURVIVORS = {
    ("inv-1", "ds-local", WS),
    ("inv-1", "ds-shared", SHARED),
    ("inv-1", "ds-twice", "ws-m"),
    ("inv-1", "ds-public", PUBLIC),
}


class TestPurgeAndAttribution:
    @pytest.mark.parametrize("table", ["dataset_lineage", "dataset_reads"])
    async def test_orphans_go_and_cross_workspace_rows_stay(
        self, database, conn, table
    ):
        await _seed(conn)

        await migrate(database, up_to=VERSION)

        assert await _rows(conn, table) == EXPECTED_SURVIVORS

    async def test_a_same_named_dataset_elsewhere_is_not_adopted(self, database, conn):
        """The edge's own dataset is gone; an unrelated workspace's copy of the
        name must not inherit it — nor cascade it away when that copy goes."""
        await _seed(conn)

        await migrate(database, up_to=VERSION)

        for table in ("dataset_lineage", "dataset_reads"):
            assert not any(
                ds == "ds-same-name" for _, ds, _ in await _rows(conn, table)
            )

    async def test_reports_every_count_where_db_init_prints_it(self, database, conn):
        """Through dbmate, as db-init applies it: the counts land in
        ``public.migration_reports``, the only place an operator can read them."""
        await _seed(conn)

        await migrate(database, up_to=VERSION)

        assert await migration_reports(conn, VERSION) == [
            line
            for table in ("dataset_lineage", "dataset_reads")
            for line in (
                f"{table}: attributed 3 cross-workspace rows to a workspace the "
                "writer shares a member with or a public one, 1 of them matching "
                "several (the lowest-sorting one kept)",
                f"{table}: purged 1 rows whose dataset only unrelated workspaces hold",
                f"{table}: purged 1 rows naming a dataset that no longer exists",
                f"{table}: purged 1 rows naming an invocation that no longer exists",
            )
        ]

    async def test_raises_every_count_to_the_server_log(self, conn):
        await _seed(conn)

        notices = await _run_section(conn)

        for table in ("dataset_lineage", "dataset_reads"):
            assert (
                f"{table}: purged 1 rows whose dataset only unrelated workspaces hold"
            ) in notices
            assert (
                f"{table}: purged 1 rows naming a dataset that no longer exists"
            ) in notices
            assert (
                f"{table}: purged 1 rows naming an invocation that no longer exists"
            ) in notices


class TestConstraints:
    async def test_four_validated_cascading_fks(self, database, conn):
        await migrate(database, up_to=VERSION)

        found = await _constraints(conn)
        for name, (table, definition) in FKS.items():
            assert found[name] == (f"xylem.{table}", True, definition)

    async def test_tool_invocations_is_kept_as_audit(self, database, conn):
        """No FK points from tool_invocations at a dataset: deleting a dataset
        never removes the record that a call happened."""
        await _seed(conn)
        await migrate(database, up_to=VERSION)

        assert not any(
            table == "xylem.tool_invocations"
            for table, _, _ in (await _constraints(conn)).values()
        )
        await conn.execute("DELETE FROM xylem.dataset_metadata")

        assert await _rows(conn, "dataset_lineage") == set()
        assert await _rows(conn, "dataset_reads") == set()
        assert await conn.fetchval("SELECT count(*) FROM xylem.tool_invocations") == 1

    async def test_a_shared_dataset_delete_cascades_across_workspaces(
        self, database, conn
    ):
        await _seed(conn)
        await migrate(database, up_to=VERSION)

        await conn.execute(
            "DELETE FROM xylem.dataset_metadata "
            "WHERE workspace_id = $1 AND dataset_id = 'ds-shared'",
            SHARED,
        )

        assert await _rows(conn, "dataset_lineage") == EXPECTED_SURVIVORS - {
            ("inv-1", "ds-shared", SHARED)
        }


async def _previous_image_record(
    conn: asyncpg.Connection, invocation_id: str, dataset_ids: list[str]
) -> None:
    """The base image's ``record_invocation``, verbatim: audit row, edges and
    reads in one transaction, edges carrying no ``dataset_workspace_id``."""
    async with conn.transaction():
        await conn.execute(
            "INSERT INTO xylem.tool_invocations "
            "(id, workspace_id, server_id, tool_name, status, completed_at) "
            "VALUES ($1, $2, 'roots-platform-analytics', 'RunSQLQuery', 'complete', NOW()) "
            "ON CONFLICT (workspace_id, id) DO UPDATE SET status = EXCLUDED.status",
            invocation_id,
            WS,
        )
        await conn.executemany(
            "INSERT INTO xylem.dataset_lineage "
            "(workspace_id, invocation_id, dataset_id, direction) "
            "VALUES ($1, $2, $3, $4) ON CONFLICT DO NOTHING",
            [(WS, invocation_id, ds, "input") for ds in dataset_ids],
        )
        await conn.executemany(
            "INSERT INTO xylem.dataset_reads (workspace_id, invocation_id, dataset_id)"
            " VALUES ($1, $2, $3) ON CONFLICT DO NOTHING",
            [(WS, invocation_id, ds) for ds in dataset_ids],
        )


class TestPreviousImageWrites:
    """Pods on the previous image keep writing after the upgrade — through the
    rollout window, and indefinitely after a ``helm rollback`` (which never runs
    ``migrate:down``). Their writes must still land, audit row included."""

    async def test_edges_without_a_home_workspace_are_resolved(self, database, conn):
        """The writing workspace's own dataset is filled in; one it does not hold
        is dropped, since the trigger cannot see the caller's readable set and
        must not attach the edge to another workspace's same-named dataset."""
        await _seed(conn)
        await migrate(database, up_to=VERSION)

        await _previous_image_record(
            conn, "inv-old", ["ds-local", "ds-shared", "ds-same-name"]
        )

        assert (
            await conn.fetchval(
                "SELECT count(*) FROM xylem.tool_invocations WHERE id = 'inv-old'"
            )
            == 1
        )
        for table in ("dataset_lineage", "dataset_reads"):
            assert {r for r in await _rows(conn, table) if r[0] == "inv-old"} == {
                ("inv-old", "ds-local", WS)
            }

    async def test_an_uncatalogued_id_is_skipped_not_fatal(self, database, conn):
        await _seed(conn)
        await migrate(database, up_to=VERSION)

        await _previous_image_record(conn, "inv-old", ["ds-local", "ds-nowhere"])

        assert (
            await conn.fetchval(
                "SELECT count(*) FROM xylem.tool_invocations WHERE id = 'inv-old'"
            )
            == 1
        )
        for table in ("dataset_lineage", "dataset_reads"):
            assert {r for r in await _rows(conn, table) if r[0] == "inv-old"} == {
                ("inv-old", "ds-local", WS)
            }

    async def test_an_explicit_home_workspace_is_kept(self, database, conn):
        """The current writer names the home workspace; the fill never overrides
        it, so an uncatalogued explicit pair still fails the FK."""
        await _seed(conn)
        await migrate(database, up_to=VERSION)

        await conn.execute(
            "INSERT INTO xylem.dataset_lineage (workspace_id, invocation_id, "
            "dataset_id, direction, dataset_workspace_id) "
            "VALUES ($1, 'inv-1', 'ds-twice', 'output', 'ws-n')",
            WS,
        )
        assert ("inv-1", "ds-twice", "ws-n") in await _rows(conn, "dataset_lineage")
        await conn.execute(
            "INSERT INTO xylem.tool_invocations (id, workspace_id, server_id, "
            "tool_name) VALUES ('inv-2', $1, 'roots-platform-analytics', 'RunSQLQuery')",
            WS,
        )
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await conn.execute(
                "INSERT INTO xylem.dataset_reads (workspace_id, invocation_id, "
                "dataset_id, dataset_workspace_id) "
                "VALUES ($1, 'inv-2', 'ds-local', 'ws-n')",
                WS,
            )


class TestIdempotenceAndDown:
    async def test_a_second_run_changes_nothing(self, database, conn):
        await _seed(conn)
        await migrate(database, up_to=VERSION)

        notices = await _run_section(conn)

        assert await _rows(conn, "dataset_lineage") == EXPECTED_SURVIVORS
        assert await _rows(conn, "dataset_reads") == EXPECTED_SURVIVORS
        counts = [
            n for n in notices if n.startswith(("dataset_lineage:", "dataset_reads:"))
        ]
        assert len(counts) == 8
        assert all(" 0 " in n for n in counts), counts

    async def test_rollback_restores_the_previous_schema(self, database, conn):
        await _seed(conn)
        await migrate(database, up_to=VERSION)

        await rollback(database)

        assert not set(FKS) & set(await _constraints(conn))
        columns = await conn.fetch(
            "SELECT table_name FROM information_schema.columns "
            "WHERE table_schema = 'xylem' AND column_name = 'dataset_workspace_id'"
        )
        assert columns == []
        # The previous image's insert shape works again.
        await conn.execute(
            "INSERT INTO xylem.dataset_lineage "
            "(workspace_id, invocation_id, dataset_id, direction) "
            "VALUES ($1, 'inv-1', 'ds-new', 'output')",
            WS,
        )
        # And it migrates forward again, purging what was written meanwhile.
        await migrate(database, up_to=VERSION)
        assert set(FKS) <= set(await _constraints(conn))

    async def test_both_sections_leave_the_session_role_reset(self, conn):
        before = await conn.fetchval("SELECT current_user")

        await _run_section(conn)
        assert await conn.fetchval("SELECT current_user") == before
        await _run_section(conn, "down")
        assert await conn.fetchval("SELECT current_user") == before
