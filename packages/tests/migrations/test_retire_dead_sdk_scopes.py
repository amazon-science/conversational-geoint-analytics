"""The dead-SDK-scope migration's rewrite, against a real PostgreSQL.

`20260815000001_retire_dead_sdk_scopes.sql` heals stored `sdk_scopes` arrays that
name namespaces the SDK registry no longer has: `reports` (renamed to
`artifacts`) and `catalog` (removed). A row naming either cannot run at all —
`build_scoped_namespaces` raises on any scope missing from `NAMESPACE_REGISTRY`
before the body's first line — so this UPDATE is what unblocks those scripts.

Nothing about the transform can be checked against a mocked driver: it *is*
database behaviour. `jsonb_agg ... ORDER BY` over `WITH ORDINALITY` is what
preserves authored order, `GROUP BY` + `MIN(ordinality)` is what collapses the
`reports`+`artifacts` collision to one grant, and `jsonb_typeof` is what keeps a
malformed row from aborting the whole migration. A regression in any of them —
dropping `catalog` but missing the rename, reintroducing the double grant —
would otherwise pass CI silently.

The SQL is read out of the shipped migration and executed verbatim, so the
statement under test is the one that ships and cannot drift from a copy.

This needs one real dependency and no deployed platform, which makes it neither a
unit test nor part of the cluster suite: `src/` stays pure Python so `make unit`
needs nothing running, and `packages/tests/integration/` runs under `make integ`
and would never gate a merge request. So it lives here with its own
`migrations:sql` job, which supplies the postgres service. (The older
`src/*/tests/db/` suites predate this split and still ride the unit jobs.)

The database is the real dbmate-managed schema (`dbmate_harness`): migrated to
the version before this one, seeded with legacy rows, then migrated on by
dbmate exactly as `db-init` applies it. Locally, against a throwaway container
(never the k3s dev database on 5432 — the harness rewrites cluster-wide roles,
and refuses a cluster that looks deployed):

    docker run -d --rm --name fangorn-pg -e POSTGRES_PASSWORD=postgres \
        -p 55432:5432 public.ecr.aws/docker/library/postgres:17-alpine
    FANGORN_TEST_DATABASE_URL=postgres://postgres:postgres@localhost:55432/postgres \
        uv run pytest packages/tests/migrations -v
"""

from __future__ import annotations

import json

import asyncpg
import pytest

from packages.tests.migrations.dbmate_harness import (
    managed_db,
    migrate,
    migration_section,
    version_before,
)

WS = "ws-scopes"

#: The migration under test.
VERSION = "20260815000001"

database = managed_db(up_to=version_before(VERSION))


def _migrate_up() -> str:
    """The migration's whole up-body, verbatim — for the re-run case only.

    dbmate will not re-apply a recorded migration, so the idempotence test runs
    the shipped body a second time by hand, role switching (`SET ROLE` / `RESET
    ROLE`) included.
    """
    body = migration_section(VERSION, "up")
    assert "UPDATE scripts" in body, f"no UPDATE found in {VERSION}"
    return body


@pytest.fixture
async def conn(database):
    """A superuser connection to the managed schema, one migration short."""
    connection = await asyncpg.connect(database)
    try:
        yield connection
    finally:
        await connection.close()


async def _seed(conn, rows: dict[str, str]) -> None:
    """Insert {script_id: sdk_scopes_json} rows."""
    await conn.executemany(
        "INSERT INTO entmoot.scripts (workspace_id, id, name, code, sdk_scopes) "
        "VALUES ($1, $2, $3, 'pass', $4::jsonb)",
        [(WS, sid, sid, scopes) for sid, scopes in rows.items()],
    )


async def _run_migration(database: str) -> None:
    """Apply the migration under test with dbmate, as db-init does."""
    await migrate(database, up_to=VERSION)


async def _scopes(conn) -> dict[str, list[str]]:
    """Every row's scopes, in stored order — order is part of the contract."""
    return {
        r["id"]: json.loads(r["sdk_scopes"])
        for r in await conn.fetch(
            "SELECT id, sdk_scopes FROM entmoot.scripts WHERE workspace_id = $1", WS
        )
    }


class TestRewrite:
    async def test_renames_reports_to_artifacts_keeping_the_grant(self, database, conn):
        """The rename must carry the grant across, not drop it.

        A migration that only removed dead names would silently revoke
        `artifacts` from every script authored against `reports`, which then
        fails on its first `artifacts.*` call instead of at construction.
        """
        await _seed(conn, {"s": '["data", "reports"]'})

        await _run_migration(database)

        assert (await _scopes(conn))["s"] == ["data", "artifacts"]

    async def test_drops_catalog_with_no_successor_grant(self, database, conn):
        """`catalog` was removed, not renamed — its verbs live under `data`."""
        await _seed(conn, {"s": '["workspace", "catalog"]'})

        await _run_migration(database)

        assert (await _scopes(conn))["s"] == ["workspace"]

    @pytest.mark.parametrize(
        "authored",
        ['["reports", "artifacts"]', '["artifacts", "reports"]'],
        ids=["reports-first", "artifacts-first"],
    )
    async def test_collision_dedupes_to_one_grant(self, database, conn, authored):
        """The one collision the rename can produce, in both orderings.

        A row already holding `artifacts` alongside `reports` must end with a
        single grant. Two `artifacts` entries are what a rewrite without the
        `GROUP BY` produces, and a duplicated scope makes
        `build_scoped_namespaces` construct the namespace twice.
        """
        await _seed(conn, {"s": authored})

        await _run_migration(database)

        assert (await _scopes(conn))["s"] == ["artifacts"]

    async def test_preserves_authored_order(self, database, conn):
        """Order is the authored order, not whatever the aggregate emits.

        Without `WITH ORDINALITY` feeding `jsonb_agg`'s ORDER BY, grouping
        reorders the list arbitrarily (hash-aggregate order). The scope list is
        read by humans in the viewport, so a scrambled list looks like the
        migration corrupted the row.
        """
        authored = [
            "workspace",
            "ml",
            "reports",
            "data",
            "spatial",
            "analytics",
            "geo",
            "tools",
            "ui",
            "alerts",
            "scripts",
            "capabilities",
        ]
        await _seed(conn, {"s": '["' + '", "'.join(authored) + '"]'})

        await _run_migration(database)

        expected = ["artifacts" if s == "reports" else s for s in authored]
        assert (await _scopes(conn))["s"] == expected

    async def test_leaves_rows_with_no_dead_name_untouched(self, database, conn):
        """The predicate is the PRESENCE of a dead name, so healthy rows are
        not rewritten — including one whose scopes are already `[]`."""
        await _seed(
            conn,
            {
                "healthy": '["data", "artifacts", "workspace"]',
                "empty": "[]",
            },
        )

        await _run_migration(database)

        after = await _scopes(conn)
        assert after["healthy"] == ["data", "artifacts", "workspace"]
        assert after["empty"] == []

    async def test_a_malformed_value_does_not_abort_the_migration(self, database, conn):
        """One bad row must not take the whole migration down with it.

        `jsonb_array_elements_text` errors on a non-array ("cannot extract
        elements from a scalar/an object") and this runs as a single statement,
        so a malformed row reaching the rebuild rolls back every repair. Two
        things keep it out: `@>` containment, which is false for any non-array,
        and the `jsonb_typeof` guard behind it. Asserting the outcome rather than
        either mechanism is deliberate — it holds whichever layer a later edit
        touches (a predicate loosened to a text match, say, makes the guard the
        only thing standing).
        """
        await _seed(
            conn,
            {
                "scalar": '"reports"',
                "object": '{"scopes": ["reports"]}',
                "json-null": "null",
                "nested": '[["reports"]]',
                "repairable": '["data", "catalog", "reports"]',
            },
        )

        await _run_migration(database)

        after = await _scopes(conn)
        # The real row was still healed.
        assert after["repairable"] == ["data", "artifacts"]
        # The malformed ones are left exactly as found — a migration is not the
        # place to guess at a shape the writer never produces.
        assert after["scalar"] == "reports"
        assert after["object"] == {"scopes": ["reports"]}
        assert after["json-null"] is None
        assert after["nested"] == [["reports"]]


class TestIdempotence:
    async def test_a_second_run_changes_nothing(self, database, conn):
        """The migration's own claim: the rewrite's output holds neither dead
        name, so a re-run matches no rows.

        dbmate will not re-apply a recorded migration, but a re-run happens for
        real — a restored database whose `schema_migrations` predates the row
        data, or a hand-applied repair.
        """
        await _seed(
            conn,
            {
                "renamed": '["data", "reports"]',
                "dropped": '["workspace", "catalog"]',
                "collided": '["reports", "artifacts"]',
                "healthy": '["data", "spatial"]',
            },
        )

        await _run_migration(database)
        after_first = await _scopes(conn)
        await conn.execute(_migrate_up())

        assert await _scopes(conn) == after_first
        assert after_first == {
            "renamed": ["data", "artifacts"],
            "dropped": ["workspace"],
            "collided": ["artifacts"],
            "healthy": ["data", "spatial"],
        }

    async def test_no_row_still_names_a_dead_namespace(self, database, conn):
        """The end state the sandbox needs: nothing the registry cannot build.

        Asserted over the table rather than per row, so a rewrite that healed
        the shapes above but missed some other arrangement of dead names still
        fails here.
        """
        await _seed(
            conn,
            {
                "a": '["reports"]',
                "b": '["catalog"]',
                "c": '["catalog", "reports", "data"]',
                "d": '["reports", "catalog"]',
            },
        )

        await _run_migration(database)

        assert (
            await conn.fetchval(
                "SELECT count(*) FROM entmoot.scripts "
                "WHERE sdk_scopes @> '[\"reports\"]'::jsonb "
                "   OR sdk_scopes @> '[\"catalog\"]'::jsonb"
            )
            == 0
        )
        assert (await _scopes(conn))["c"] == ["artifacts", "data"]
