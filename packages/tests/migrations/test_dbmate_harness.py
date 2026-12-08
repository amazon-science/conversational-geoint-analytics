"""The dbmate harness provisions the schema the way production does.

Every SQL test in this directory runs against a database built by
``dbmate_harness``: the init bootstrap (roles, schemas, grants — as superuser),
the two seed-skipped legacy versions, then ``dbmate up`` over the shipped
migrations directory. These tests pin that contract, and statically enforce that
no sibling test establishes schema out-of-band again.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from pathlib import Path

import asyncpg
import pytest

from packages.tests.migrations import dbmate_harness
from packages.tests.migrations.dbmate_harness import (
    MIGRATIONS_DIR,
    SEED_SKIPPED_VERSIONS,
    SERVICE_PASSWORD,
    admin_dsn,
    database_name,
    lock_application_name,
    managed_db,
    migrate,
    migration_versions,
    password_matches,
    retired_role_lock,
    role_retiring_versions,
    rollback,
)

HERE = Path(__file__).resolve().parent

#: Out-of-band DDL a test file must not issue: the schema is dbmate's alone.
#: Only the harness may (it runs the bootstrap and models non-dbmate state such
#: as Aurora's master user).
_OUT_OF_BAND_DDL = re.compile(r"\bCREATE\s+(?:SCHEMA|ROLE|TABLE|USER)\b", re.I)

database = managed_db()


async def _regclass(conn: asyncpg.Connection, name: str) -> str | None:
    return await conn.fetchval("SELECT to_regclass($1)::text", name)


async def _applied(conn: asyncpg.Connection) -> set[str]:
    rows = await conn.fetch("SELECT version FROM public.schema_migrations")
    return {r["version"] for r in rows}


class TestMigrate:
    async def test_up_builds_every_service_schema(self, database) -> None:
        await migrate(database)

        conn = await asyncpg.connect(database)
        try:
            for table in (
                "entmoot.llm_settings",
                "xylem.dataset_metadata",
                "entmoot.scripts",
            ):
                assert await _regclass(conn, table) == table
            applied = await _applied(conn)
        finally:
            await conn.close()

        assert migration_versions()[-1] in applied
        assert applied >= set(migration_versions())
        assert applied >= set(SEED_SKIPPED_VERSIONS)

    async def test_up_to_stops_at_the_named_version(self, database) -> None:
        await migrate(database, up_to="20260828000001")

        conn = await asyncpg.connect(database)
        try:
            # 20260901000001 creates llm_settings; stopping one short leaves it out.
            assert await _regclass(conn, "entmoot.llm_settings") is None
            assert await _regclass(conn, "entmoot.scripts") == "entmoot.scripts"
            assert "20260901000001" not in await _applied(conn)
        finally:
            await conn.close()

        await migrate(database)

        conn = await asyncpg.connect(database)
        try:
            assert await _regclass(conn, "entmoot.llm_settings") == (
                "entmoot.llm_settings"
            )
        finally:
            await conn.close()

    async def test_rollback_reverts_only_the_newest(self, database) -> None:
        await migrate(database, up_to="20260901000001")

        await rollback(database)

        conn = await asyncpg.connect(database)
        try:
            assert await _regclass(conn, "entmoot.llm_settings") is None
            applied = await _applied(conn)
        finally:
            await conn.close()
        assert "20260901000001" not in applied
        assert "20260828000001" in applied

    def test_up_to_must_name_a_real_version(self) -> None:
        with pytest.raises(ValueError, match="no migration"):
            migration_versions(up_to="20260828000002")


class TestNoOutOfBandSchema:
    def test_versions_are_unique(self) -> None:
        versions = [p.name.split("_", 1)[0] for p in MIGRATIONS_DIR.glob("*.sql")]
        assert len(versions) == len(set(versions))

    def test_no_test_file_creates_schema_roles_or_tables(self) -> None:
        offenders = {
            path.name: match.group(0)
            for path in sorted(HERE.glob("*.py"))
            if path.name != "dbmate_harness.py"
            for match in [_OUT_OF_BAND_DDL.search(path.read_text())]
            if match
        }
        assert offenders == {}, (
            "Schema is dbmate-managed: seed rows, not DDL. Move legacy-state "
            f"modelling into dbmate_harness.py. Offenders: {offenders}"
        )


async def _waiting_on_advisory_lock(conn: asyncpg.Connection, dsn: str) -> bool:
    return bool(
        await conn.fetchval(
            "SELECT count(*) FROM pg_stat_activity WHERE application_name = $1"
            " AND wait_event_type = 'Lock' AND wait_event = 'advisory'",
            lock_application_name(dsn),
        )
    )


class TestRetiredRoleLock:
    """Role-retiring migrations act on cluster-wide roles another test may own.

    ``test_drop_retired_login_roles`` creates ``argo_user`` / ``ui_user`` owning
    objects in its own database; a concurrent ``dbmate up`` elsewhere would try
    to drop them (2BP01) or drop them out from under it. So every migrate over a
    role-retiring version holds the lock shared, and that fixture holds it
    exclusively.
    """

    def test_role_retiring_versions_are_the_drop_role_migrations(self) -> None:
        assert role_retiring_versions() == (
            "20260805000002",
            "20260930000001",
            "20261004000001",
        )

    async def test_migrate_through_one_waits_for_the_exclusive_holder(
        self, database
    ) -> None:
        admin = await admin_dsn()
        watcher = await asyncpg.connect(admin)
        try:
            async with retired_role_lock(admin, shared=False):
                task = asyncio.create_task(migrate(database))
                for _ in range(200):
                    if await _waiting_on_advisory_lock(watcher, database):
                        break
                    await asyncio.sleep(0.05)
                else:
                    task.cancel()
                    pytest.fail("migrate() never waited on the retired-role lock")
                assert not task.done()
            await asyncio.wait_for(task, timeout=120)
        finally:
            await watcher.close()

    async def test_migrate_short_of_them_does_not_wait(self, database) -> None:
        admin = await admin_dsn()
        async with retired_role_lock(admin, shared=False):
            await asyncio.wait_for(migrate(database, up_to="20260804000003"), 120)


class TestThrowawayGuard:
    """The harness rewrites cluster-wide roles, so it refuses a live cluster."""

    async def test_bootstrap_password_verifies_against_the_stored_hash(
        self, database
    ) -> None:
        conn = await asyncpg.connect(database)
        try:
            stored = await conn.fetchval(
                "SELECT rolpassword FROM pg_authid WHERE rolname = 'warden_user'"
            )
        finally:
            await conn.close()
        assert password_matches(stored, "warden_user", SERVICE_PASSWORD)
        assert not password_matches(stored, "warden_user", "warden_pass")

    def test_md5_verifier(self) -> None:
        # "md5" || md5(password || username), the pre-SCRAM format.
        stored = "md5" + hashlib.md5(b"testwarden_user").hexdigest()
        assert password_matches(stored, "warden_user", SERVICE_PASSWORD)
        assert not password_matches(stored, "warden_user", "warden_pass")
        assert not password_matches(None, "warden_user", SERVICE_PASSWORD)

    async def test_refuses_a_cluster_holding_a_deployed_database(
        self, database, monkeypatch
    ) -> None:
        monkeypatch.setattr(
            dbmate_harness, "DEPLOYED_DATABASES", (database_name(database),)
        )
        with pytest.raises(pytest.fail.Exception, match="not a throwaway"):
            await admin_dsn()
