"""Migration counts reach the operator: ``public.report_migration``.

A migration that deletes, nulls or rewrites live rows owes the operator the
counts. ``RAISE NOTICE`` delivers them nowhere ``db-init`` can show: dbmate
prints no server messages, and NOTICE is below the server's default
``log_min_messages``. So the bootstrap provides ``public.report_migration``,
which records each message in ``public.migration_reports`` and raises it as a
WARNING (server log), and ``db-init`` prints this run's rows after ``dbmate up``.

These tests pin the function (callable by every service role a migration
``SET ROLE``s to, unable to rewrite earlier reports), the ``db-init`` step that
prints the rows — also when dbmate fails — and that no migration newer than the
reporting function counts with ``RAISE NOTICE`` again.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from pathlib import Path

import asyncpg
import pytest

from packages.tests.migrations.dbmate_harness import (
    MIGRATIONS_DIR,
    REPO_ROOT,
    SERVICE_PASSWORD,
    SERVICE_ROLES,
    dsn_for,
    managed_db,
    migration_reports,
)

DB_INIT_JOB = (
    REPO_ROOT / "packages/infrastructure/helm/fangorn/templates/db-init-job.yaml"
)

#: The newest migration that predates ``public.report_migration``. Every later
#: one reports its counts through the function.
LAST_UNREPORTED_VERSION = "20261015000001"

_VERSION = re.compile(r"^(\d{14})_")

database = managed_db(migrated=True)


@pytest.fixture(params=SERVICE_ROLES)
async def service_conn(request, database) -> AsyncIterator[asyncpg.Connection]:
    conn = await asyncpg.connect(
        dsn_for(database, user=request.param, password=SERVICE_PASSWORD)
    )
    try:
        yield conn
    finally:
        await conn.close()


class TestReportFunction:
    async def test_a_service_role_records_and_raises_a_report(
        self, database, service_conn
    ):
        raised: list[tuple[str, str]] = []
        service_conn.add_log_listener(
            lambda _c, m: raised.append((m.severity, m.message))
        )

        await service_conn.execute(
            "SELECT public.report_migration('20990101000001', 'widgets: purged 3 rows')"
        )

        admin = await asyncpg.connect(database)
        try:
            assert await migration_reports(admin, "20990101000001") == [
                "widgets: purged 3 rows"
            ]
        finally:
            await admin.close()
        assert ("WARNING", "widgets: purged 3 rows") in raised

    async def test_a_service_role_cannot_rewrite_reports(self, service_conn):
        await service_conn.execute(
            "SELECT public.report_migration('20990101000001', 'kept')"
        )

        for statement in (
            "DELETE FROM public.migration_reports",
            "UPDATE public.migration_reports SET message = 'x'",
        ):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await service_conn.execute(statement)

    async def test_a_failed_migration_leaves_no_report(self, database):
        """The report rolls back with the changes it counted."""
        conn = await asyncpg.connect(database)
        try:
            with pytest.raises(asyncpg.RaiseError):
                async with conn.transaction():
                    await conn.execute(
                        "SELECT public.report_migration('20990101000002', 'gone')"
                    )
                    await conn.execute("DO $$ BEGIN RAISE EXCEPTION 'boom'; END $$")
            assert await migration_reports(conn, "20990101000002") == []
        finally:
            await conn.close()


class TestDbInitPrintsReports:
    def _script(self) -> str:
        return DB_INIT_JOB.read_text()

    def test_reports_are_printed_after_dbmate_up(self):
        script = self._script()
        up = script.index("--no-dump-schema up")
        printed = script.index("FROM public.migration_reports WHERE id >", up)
        watermark = script.index(
            "SELECT coalesce(max(id), 0) FROM public.migration_reports"
        )

        assert watermark < up < printed

    def test_a_failed_dbmate_still_prints_then_fails_the_job(self):
        script = self._script()

        assert "--no-dump-schema up || dbmate_status=$?" in script
        printed = script.index("FROM public.migration_reports WHERE id >")
        assert script.index('exit "$dbmate_status"') > printed


def _reporting_era_migrations() -> list[Path]:
    return sorted(
        p
        for p in MIGRATIONS_DIR.iterdir()
        if (m := _VERSION.match(p.name)) and m.group(1) > LAST_UNREPORTED_VERSION
    )


class TestMigrationsReport:
    def test_no_new_migration_counts_with_raise_notice(self):
        offenders = [
            p.name
            for p in _reporting_era_migrations()
            if "RAISE NOTICE" in p.read_text()
        ]

        assert offenders == [], (
            "RAISE NOTICE reaches neither the db-init log nor the server log; "
            f"report counts with public.report_migration instead: {offenders}"
        )

    def test_a_reporting_migration_names_its_own_version(self):
        for path in _reporting_era_migrations():
            version = _VERSION.match(path.name).group(1)
            for named in re.findall(
                r"report_migration\(\s*'(\d{14})'", path.read_text()
            ):
                assert named == version, path.name
