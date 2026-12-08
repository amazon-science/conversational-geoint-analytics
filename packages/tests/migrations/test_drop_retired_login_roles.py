"""The retired-login-role drops, against a real PostgreSQL.

`20260930000001_drop_retired_argo_user.sql` and
`20261004000001_drop_retired_ui_user.sql` remove login roles that earlier
deploys created with a password and no code uses any more. Under IAM database
auth each one was the last thing ``verify-db-passwordless.sh`` could still log
in as. Whether the drop works is database behaviour — the role must be granted
before ``REASSIGN OWNED`` is allowed, and ownership must move rather than the
objects disappear — so it is checked against Postgres, not a mock.

The database is the real dbmate-managed schema (`dbmate_harness`), migrated to
the version before the one under test. dbmate then applies the migration as a
stand-in for Aurora's ``fangorn_admin`` — CREATEROLE, owner of the database, not
a superuser — because a superuser would skip the membership checks the
migration's ``GRANT`` exists to satisfy. That stand-in and the retired role are
state no migration produces (Aurora's master user; a role an old bootstrap left
behind), so the harness builds them and this file only drives them.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import asyncpg
import pytest
from pydantic import BaseModel

from packages.tests.migrations.dbmate_harness import (
    admin_dsn,
    aurora_master_standin,
    drop_database,
    drop_role_if_exists,
    dsn_for,
    migrate,
    migration_section,
    provision_database,
    retired_role_lock,
    seed_retired_login_role,
    version_before,
)

CASES = [
    ("argo_user", "20260930000001"),
    ("ui_user", "20261004000001"),
]


class RetiredRoleDatabase(BaseModel):
    """A managed database one migration short, and its master-user stand-in."""

    superuser_dsn: str
    migrator_dsn: str
    migrator: str


async def _role_exists(conn: asyncpg.Connection, role: str) -> bool:
    return bool(
        await conn.fetchval("SELECT count(*) FROM pg_roles WHERE rolname = $1", role)
    )


@pytest.fixture
async def db(role: str, migration: str) -> AsyncIterator[RetiredRoleDatabase]:
    """A database the stand-in owns, migrated to just before ``migration``.

    Both retired roles are cluster-wide and every other test's ``dbmate up``
    runs the migrations that drop them, so this holds the retired-role lock
    exclusively for the test's duration (every other :func:`migrate` over those
    versions takes it shared), and its own migrates say so.
    """
    admin = await admin_dsn()
    async with (
        retired_role_lock(admin, shared=False),
        aurora_master_standin(admin) as (migrator, password),
    ):
        for retired, _ in CASES:
            await drop_role_if_exists(admin, retired)
        dsn = await provision_database(admin, owner=migrator)
        try:
            await migrate(
                dsn, up_to=version_before(migration), holds_retired_role_lock=True
            )
            yield RetiredRoleDatabase(
                superuser_dsn=dsn,
                migrator_dsn=dsn_for(dsn, user=migrator, password=password),
                migrator=migrator,
            )
        finally:
            await drop_database(admin, dsn)
            for retired, _ in CASES:
                await drop_role_if_exists(admin, retired)


@pytest.mark.parametrize(("role", "migration"), CASES)
class TestRetiredRoleDrop:
    async def test_drops_the_role_and_hands_what_it_owned_to_the_migrator(
        self, db, role, migration
    ):
        await seed_retired_login_role(db.superuser_dsn, role, creator=db.migrator)

        await migrate(db.migrator_dsn, up_to=migration, holds_retired_role_lock=True)

        conn = await asyncpg.connect(db.superuser_dsn)
        try:
            assert not await _role_exists(conn, role)
            owner = await conn.fetchval(
                "SELECT tableowner FROM pg_tables WHERE schemaname = 'retired'"
                " AND tablename = 'kept'"
            )
            applied = await conn.fetchval(
                "SELECT count(*) FROM public.schema_migrations WHERE version = $1",
                migration,
            )
        finally:
            await conn.close()
        assert owner == db.migrator
        assert applied == 1

    async def test_the_grant_is_load_bearing(self, db, role, migration):
        # Without GRANT <role> TO CURRENT_USER a non-superuser migrator may not
        # reassign what the role owns. This is what proves the test above runs
        # with Aurora's privileges, not a superuser's. dbmate only applies the
        # shipped file, so the doctored body is executed directly.
        body = migration_section(migration, "up")
        grant = f"EXECUTE 'GRANT {role} TO CURRENT_USER';"
        assert grant in body
        await seed_retired_login_role(db.superuser_dsn, role, creator=db.migrator)

        conn = await asyncpg.connect(db.migrator_dsn)
        try:
            with pytest.raises(asyncpg.InsufficientPrivilegeError, match="reassign"):
                await conn.execute(body.replace(grant, ""))
            assert await _role_exists(conn, role)
        finally:
            await conn.close()

    async def test_is_a_no_op_when_the_role_never_existed(self, db, role, migration):
        conn = await asyncpg.connect(db.superuser_dsn)
        try:
            assert not await _role_exists(conn, role)

            await migrate(
                db.migrator_dsn, up_to=migration, holds_retired_role_lock=True
            )

            assert not await _role_exists(conn, role)
        finally:
            await conn.close()
