"""A throwaway PostgreSQL whose schema is managed by dbmate and nothing else.

Every SQL test in ``packages/tests/migrations/`` builds its database here, the way
the runtime ``db-init`` job (``templates/db-init-job.yaml``) and the
``lint:migrations`` CI job do:

1. ``sql/init/00-bootstrap.sql`` as superuser — service roles, schemas, grants;
2. the two seed-skipped legacy-alerts versions recorded in
   ``public.schema_migrations`` (both ``SET ROLE alerts_user``, a role bootstrap
   no longer provisions);
3. ``dbmate up`` over the shipped migrations directory.

So a test exercises the schema that actually ships, never a hand-written copy
that can drift from it. A migration test migrates to the version *before* the
one under test (:func:`migrate` with ``up_to``), seeds legacy rows, then migrates
on and asserts.

This is a plain module the tests import, not a ``conftest.py`` (the repo allows
exactly one, under ``packages/tests/integration/``). It is also the only file in
this directory allowed to issue out-of-band DDL — ``test_dbmate_harness.py``
enforces that — and it does so only for state no migration produces: the
bootstrap itself, Aurora's non-superuser master user, and login roles that
earlier deploys created and later migrations retire.

dbmate is resolved as ``$DBMATE_BIN``, else ``dbmate`` on ``PATH`` (the
``migrations:sql`` job installs it), else the pinned container image run with
``docker`` — always at ``DBMATE_VERSION`` from ``operator-versions.env``, the
same dbmate ``db-init`` runs.

Point it only at a **throwaway** PostgreSQL. Bootstrap resets the password of
every service role that exists and the retired-role tests drop ``argo_user`` /
``ui_user`` cluster-wide, so against the k3s dev database (``make port-forward``
serves it on ``localhost:5432``) it would lock the running platform out.
:func:`admin_dsn` refuses a cluster that holds a deployed ``fangorn`` database or
a service role whose password is not the harness's. Locally, on a port that is
not 5432:

    docker run -d --rm --name fangorn-pg -e POSTGRES_PASSWORD=postgres \\
        -p 55432:5432 public.ecr.aws/docker/library/postgres:17-alpine
    FANGORN_TEST_DATABASE_URL=postgres://postgres:postgres@localhost:55432/postgres \\
        uv run pytest packages/tests/migrations -v
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import os
import re
import shutil
import tempfile
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

import asyncpg
import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
MIGRATIONS_DIR = REPO_ROOT / "packages/infrastructure/helm/fangorn/db/migrations"
BOOTSTRAP_SQL = (
    REPO_ROOT / "packages/infrastructure/helm/fangorn/sql/init/00-bootstrap.sql"
)
OPERATOR_VERSIONS = REPO_ROOT / "packages/infrastructure/operator-versions.env"

#: Recorded as applied before ``dbmate up`` on every cluster, fresh included —
#: mirrors ``templates/db-init-job.yaml`` and ``lint:migrations``.
SEED_SKIPPED_VERSIONS = ("20250526000005", "20260804000002")

#: The ``-v`` variables ``lint:migrations`` passes to the bootstrap (password
#: mode; ``iam_auth`` stays unset so it defaults to false).
BOOTSTRAP_VARIABLES = {
    "warden_password": "test",
    "xylem_password": "test",
    "entmoot_password": "test",
    "capabilities_password": "test",
}

#: Password bootstrap gives every service login role in this harness.
SERVICE_PASSWORD = "test"

#: The login roles bootstrap provisions.
SERVICE_ROLES = ("warden_user", "xylem_user", "entmoot_user", "capabilities_user")

DATABASE_URL_ENV = "FANGORN_TEST_DATABASE_URL"
DATABASE_PREFIX = "fangorn_mig_"

#: Databases a deployed environment keeps (``fangorn-data`` values, Aurora). A
#: cluster holding one is not a throwaway, and the harness refuses it.
DEPLOYED_DATABASES = ("fangorn",)

#: Taken shared by every :func:`migrate` over a role-retiring version, and
#: exclusively by a test that creates the roles those versions drop.
RETIRED_ROLE_LOCK = "fangorn-dbmate-harness:retired-login-roles"

_VERSION_RE = re.compile(r"^(\d{14})_.+\.sql$")
_DROP_ROLE_RE = re.compile(r"\bDROP\s+ROLE\b", re.I)
_BOOTSTRAP_LOCK = "fangorn-dbmate-harness:bootstrap"


# =============================================================================
# dbmate
# =============================================================================


def dbmate_version() -> str:
    """The pinned dbmate version, read from ``operator-versions.env``."""
    for line in OPERATOR_VERSIONS.read_text().splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and key == "DBMATE_VERSION":
            return value.strip()
    raise RuntimeError(f"DBMATE_VERSION missing from {OPERATOR_VERSIONS}")


def dbmate_binary() -> list[str] | None:
    """A local dbmate executable, or ``None`` to fall back to the container.

    Returns:
        ``[path]`` for ``$DBMATE_BIN`` or ``dbmate`` on ``PATH``; ``None`` when
        neither exists and :func:`_dbmate` must run the pinned image instead.
    """
    explicit = os.environ.get("DBMATE_BIN")
    if explicit:
        return [explicit]
    found = shutil.which("dbmate")
    return [found] if found else None


def migration_versions(up_to: str | None = None) -> list[str]:
    """Every shipped migration version, oldest first.

    Args:
        up_to: When given, only versions ``<= up_to``. Must name a real version,
            so a typo cannot silently select the wrong prefix of the chain.

    Returns:
        The 14-digit version prefixes, sorted.

    Raises:
        ValueError: If ``up_to`` names no shipped migration.
    """
    versions = sorted(
        m.group(1) for p in MIGRATIONS_DIR.iterdir() if (m := _VERSION_RE.match(p.name))
    )
    if up_to is None:
        return versions
    if up_to not in versions:
        raise ValueError(f"no migration with version {up_to} in {MIGRATIONS_DIR}")
    return [v for v in versions if v <= up_to]


def version_before(version: str) -> str:
    """The shipped migration immediately preceding ``version``."""
    versions = migration_versions()
    index = versions.index(version)
    if index == 0:
        raise ValueError(f"{version} is the first migration")
    return versions[index - 1]


def migration_file(version: str) -> Path:
    """The shipped migration file for ``version``."""
    (path,) = MIGRATIONS_DIR.glob(f"{version}_*.sql")
    return path


def migration_section(version: str, section: str) -> str:
    """The verbatim ``up`` or ``down`` body of a shipped migration.

    Args:
        version: The migration's version prefix.
        section: ``"up"`` or ``"down"``.

    Returns:
        The SQL between that section's marker and the next.
    """
    text = migration_file(version).read_text()
    up, _, down = text.partition("-- migrate:down")
    if section == "up":
        assert "-- migrate:up" in up, f"no up section in {version}"
        return up.split("-- migrate:up", 1)[1]
    assert down, f"no down section in {version}"
    return down


def role_retiring_versions() -> tuple[str, ...]:
    """Shipped versions whose ``up`` drops a role, oldest first.

    Roles are cluster-wide, so these act on state outside the database being
    migrated — including roles another test in another database is using.
    """
    return tuple(
        v
        for v in migration_versions()
        if _DROP_ROLE_RE.search(migration_section(v, "up"))
    )


def _dbmate_url(dsn: str) -> str:
    """``dsn`` with ``sslmode=disable`` unless it already names a mode."""
    parts = urlsplit(dsn)
    query = dict(parse_qsl(parts.query))
    query.setdefault("sslmode", "disable")
    return urlunsplit(parts._replace(query=urlencode(query)))


async def _dbmate(dsn: str, migrations_dir: Path, *args: str) -> str:
    """Run dbmate the way db-init does, raising with its output on failure."""
    url = _dbmate_url(dsn)
    flags = [
        "--url",
        url,
        "--migrations-table",
        "public.schema_migrations",
        "--no-dump-schema",
    ]
    local = dbmate_binary()
    if local is not None:
        cmd = [*local, "--migrations-dir", str(migrations_dir), *flags, *args]
    else:
        image = f"ghcr.io/amacneil/dbmate:{dbmate_version()}"
        cmd = [
            "docker",
            "run",
            "--rm",
            "--network",
            "host",
            "-v",
            f"{migrations_dir}:/migrations:ro",
            image,
            "--migrations-dir",
            "/migrations",
            *flags,
            *args,
        ]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await proc.communicate()
    output = out.decode(errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(
            f"dbmate {' '.join(args)} failed ({proc.returncode}):\n{output}"
        )
    return output


async def migrate(
    dsn: str, up_to: str | None = None, *, holds_retired_role_lock: bool = False
) -> str:
    """``dbmate up`` over the shipped migrations, optionally stopping early.

    dbmate has no target-version flag, so ``up_to`` copies the migrations with
    version ``<= up_to`` into a scratch directory and runs ``up`` there. A
    later :func:`migrate` without ``up_to`` then applies the rest — which is how
    a test seeds legacy rows between version N-1 and N.

    When the range covers a :func:`role_retiring_versions` entry, ``up`` runs
    under :func:`retired_role_lock` held shared, so it cannot drop a retired
    role another process's test has seeded (or race that test's own drop).

    Args:
        dsn: The managed database.
        up_to: Last version to apply (inclusive); ``None`` applies everything.
        holds_retired_role_lock: The caller already holds
            :func:`retired_role_lock` exclusively (it seeds retired roles), so
            taking it shared here would deadlock.

    Returns:
        dbmate's output.
    """
    versions = migration_versions(up_to)
    retires_roles = not set(versions).isdisjoint(role_retiring_versions())
    with tempfile.TemporaryDirectory(prefix="dbmate-migrations-") as scratch:
        target = Path(scratch)
        os.chmod(target, 0o755)
        for version in versions:
            shutil.copy2(migration_file(version), target)
        if not retires_roles or holds_retired_role_lock:
            return await _dbmate(dsn, target, "up")
        async with retired_role_lock(dsn, shared=True):
            return await _dbmate(dsn, target, "up")


async def rollback(dsn: str) -> str:
    """``dbmate rollback``: revert the newest applied migration only."""
    return await _dbmate(dsn, MIGRATIONS_DIR, "rollback")


async def migration_reports(conn: asyncpg.Connection, version: str) -> list[str]:
    """What ``version`` reported through ``public.report_migration``, in order.

    dbmate prints no server messages, so these rows — which ``db-init`` prints
    after ``dbmate up`` — are what an operator actually sees of a migration's
    purge and repair counts.
    """
    rows = await conn.fetch(
        "SELECT message FROM public.migration_reports WHERE version = $1 ORDER BY id",
        version,
    )
    return [r["message"] for r in rows]


# =============================================================================
# Bootstrap
# =============================================================================


def _psql_bool(value: str) -> bool:
    lowered = value.strip().lower()
    if lowered in {"true", "on", "yes", "1", "t", "y"}:
        return True
    if lowered in {"false", "off", "no", "0", "f", "n"}:
        return False
    raise ValueError(f"not a psql boolean: {value!r}")


def _quote_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def render_psql_script(text: str, variables: dict[str, str]) -> str:
    """Resolve the psql meta-commands the bootstrap uses into plain SQL.

    The CI image has no ``psql``, and asyncpg speaks only SQL, so this applies
    the subset of psql the bootstrap relies on — ``\\set``, ``\\if`` / ``\\else`` /
    ``\\endif`` over ``:{?var}`` and ``:var``, and ``:'var'`` literal
    interpolation — and refuses anything else rather than guess at it.

    Args:
        text: The script.
        variables: ``-v`` variables, as psql would receive them.

    Returns:
        The SQL psql would send to the server.

    Raises:
        ValueError: On an unsupported meta-command or an unset variable.
    """
    values = dict(variables)
    active: list[bool] = []
    out: list[str] = []

    def evaluate(expr: str) -> bool:
        expr = expr.strip()
        if m := re.fullmatch(r":\{\?(\w+)\}", expr):
            return m.group(1) in values
        if m := re.fullmatch(r":(\w+)", expr):
            return _psql_bool(values[m.group(1)])
        return _psql_bool(expr)

    for line in text.splitlines():
        stripped = line.strip()
        enabled = all(active)
        if stripped.startswith("\\"):
            command, _, rest = stripped[1:].partition(" ")
            if command == "if":
                active.append(enabled and evaluate(rest))
            elif command == "else":
                active[-1] = not active[-1] and all(active[:-1])
            elif command == "endif":
                active.pop()
            elif command == "set":
                if enabled:
                    name, _, value = rest.strip().partition(" ")
                    values[name] = value.strip()
            else:
                raise ValueError(f"unsupported psql meta-command: {stripped}")
            continue
        if not enabled:
            continue

        def literal(m: re.Match[str]) -> str:
            name = m.group(1)
            if name not in values:
                raise ValueError(f"psql variable {name!r} is not set")
            return _quote_literal(values[name])

        out.append(re.sub(r":'(\w+)'", literal, line))
    if active:
        raise ValueError("unterminated \\if in psql script")
    return "\n".join(out) + "\n"


def dsn_for(
    dsn: str,
    *,
    database: str | None = None,
    user: str | None = None,
    password: str | None = None,
) -> str:
    """``dsn`` pointed at another database and/or as another user."""
    parts = urlsplit(dsn)
    netloc = parts.netloc
    if user is not None:
        host = netloc.rsplit("@", 1)[-1]
        auth = quote(user, safe="")
        if password is not None:
            auth += ":" + quote(password, safe="")
        netloc = f"{auth}@{host}"
    path = f"/{database}" if database is not None else parts.path
    return urlunsplit(parts._replace(netloc=netloc, path=path))


def database_name(dsn: str) -> str:
    """The database a DSN names."""
    return urlsplit(dsn).path.lstrip("/")


def lock_application_name(dsn: str) -> str:
    """``application_name`` of the connection taking a lock on behalf of ``dsn``.

    Lets a test find, in ``pg_stat_activity``, the backend waiting on a lock for
    its own database.
    """
    return f"dbmate-harness:{database_name(dsn)}"[:63]


@asynccontextmanager
async def cluster_lock(
    dsn: str, name: str, *, shared: bool = False
) -> AsyncIterator[None]:
    """Serialize work on cluster-wide objects (roles) across test processes.

    Advisory locks are per-database, so the lock is always taken in the
    ``postgres`` maintenance database, whichever database the caller was given.
    Every party touching the guarded objects must take the lock — shared where
    concurrent holders are safe with one another, exclusive otherwise.

    Args:
        dsn: Any DSN on the cluster; its credentials take the lock.
        name: The lock's name.
        shared: Take it shared rather than exclusively.
    """
    kind = "_shared" if shared else ""
    conn = await asyncpg.connect(
        dsn_for(dsn, database="postgres"),
        server_settings={"application_name": lock_application_name(dsn)},
    )
    try:
        await conn.execute(f"SELECT pg_advisory_lock{kind}(hashtext($1))", name)
        try:
            yield
        finally:
            await conn.execute(f"SELECT pg_advisory_unlock{kind}(hashtext($1))", name)
    finally:
        await conn.close()


def retired_role_lock(dsn: str, *, shared: bool) -> Any:
    """:func:`cluster_lock` over the roles :func:`role_retiring_versions` drop.

    Args:
        dsn: Any DSN on the cluster.
        shared: ``True`` to migrate through those versions; ``False`` to create
            the roles they drop and keep them alive for a test's duration.

    Returns:
        The async context manager.
    """
    return cluster_lock(dsn, RETIRED_ROLE_LOCK, shared=shared)


async def bootstrap(dsn: str) -> None:
    """Run the init bootstrap and seed-skip the retired versions, as superuser.

    Bootstrap creates cluster-wide roles, and two bootstraps racing on the same
    role fail with a catalog conflict, so it runs under :func:`cluster_lock`.

    Bootstrap only resets the password of a role that already exists. On a
    long-lived local cluster, tests that predate this harness left bare
    ``NOLOGIN`` service roles behind, which bootstrap would keep; they are given
    back the ``LOGIN`` bootstrap creates them with, so a test connecting as a
    service user sees what a fresh cluster (CI's) has.
    """
    sql = render_psql_script(BOOTSTRAP_SQL.read_text(), BOOTSTRAP_VARIABLES)
    async with cluster_lock(dsn, _BOOTSTRAP_LOCK):
        conn = await asyncpg.connect(dsn)
        try:
            await conn.execute(sql)
            for role in SERVICE_ROLES:
                await conn.execute(f'ALTER ROLE "{role}" LOGIN')
            await conn.execute(
                "CREATE TABLE IF NOT EXISTS public.schema_migrations "
                "(version VARCHAR(255) PRIMARY KEY)"
            )
            await conn.executemany(
                "INSERT INTO public.schema_migrations (version) VALUES ($1) "
                "ON CONFLICT (version) DO NOTHING",
                [(v,) for v in SEED_SKIPPED_VERSIONS],
            )
        finally:
            await conn.close()


async def provision_database(admin_dsn: str, *, owner: str | None = None) -> str:
    """Create a uniquely named database and bootstrap it.

    Args:
        admin_dsn: A superuser DSN on the test cluster.
        owner: Role to own the database (and ``public.schema_migrations``), as
            Aurora's master user owns ``fangorn``. Defaults to the superuser.

    Returns:
        A superuser DSN for the new database, bootstrapped but not migrated.
    """
    name = f"{DATABASE_PREFIX}{uuid.uuid4().hex[:16]}"
    admin = await asyncpg.connect(admin_dsn)
    try:
        owner_clause = f' OWNER "{owner}"' if owner else ""
        await admin.execute(f'CREATE DATABASE "{name}"{owner_clause}')
    finally:
        await admin.close()
    dsn = dsn_for(admin_dsn, database=name)
    try:
        await bootstrap(dsn)
        if owner:
            conn = await asyncpg.connect(dsn)
            try:
                await conn.execute(
                    f'ALTER TABLE public.schema_migrations OWNER TO "{owner}"'
                )
            finally:
                await conn.close()
    except BaseException:
        await drop_database(admin_dsn, dsn)
        raise
    return dsn


async def drop_database(admin_dsn: str, dsn: str) -> None:
    """Drop a database :func:`provision_database` created."""
    name = database_name(dsn)
    assert name.startswith(DATABASE_PREFIX), f"refusing to drop {name!r}"
    admin = await asyncpg.connect(admin_dsn)
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    finally:
        await admin.close()


# =============================================================================
# Non-dbmate state: Aurora's master user and retired login roles
# =============================================================================


async def drop_role_if_exists(admin_dsn: str, role: str) -> None:
    """Drop a cluster-wide role, and what it owns in the admin database."""
    conn = await asyncpg.connect(admin_dsn)
    try:
        exists = await conn.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", role)
        if exists:
            await conn.execute(f'DROP OWNED BY "{role}"')
            await conn.execute(f'DROP ROLE "{role}"')
    finally:
        await conn.close()


@asynccontextmanager
async def aurora_master_standin(admin_dsn: str) -> AsyncIterator[tuple[str, str]]:
    """A stand-in for Aurora's ``fangorn_admin``: CREATEROLE, not superuser.

    A superuser skips the membership checks a migration's ``GRANT <role> TO
    CURRENT_USER`` exists to satisfy, so role-retiring migrations must run as a
    role with Aurora's privileges for their tests to mean anything. No dbmate
    migration creates this role — on Aurora it is the cluster's master user.

    Yields:
        ``(role, password)``; pass ``role`` as :func:`provision_database`'s
        ``owner`` and connect with :func:`dsn_for`.
    """
    role = f"{DATABASE_PREFIX}admin_{uuid.uuid4().hex[:12]}"
    password = uuid.uuid4().hex
    conn = await asyncpg.connect(admin_dsn)
    try:
        await conn.execute(
            f"CREATE ROLE \"{role}\" LOGIN CREATEROLE NOSUPERUSER PASSWORD '{password}'"
        )
    finally:
        await conn.close()
    try:
        yield role, password
    finally:
        await drop_role_if_exists(admin_dsn, role)


async def seed_retired_login_role(dsn: str, role: str, *, creator: str) -> None:
    """Recreate a login role an earlier deploy's bootstrap left behind.

    Bootstrap (run as the master user) once created it with a password, and it
    owned objects — modelled by a ``retired`` schema and a ``retired.kept`` table
    — that a retiring migration must hand over rather than delete. No dbmate
    migration ever produced this state, so it is built here.

    Args:
        dsn: Superuser DSN of the managed database.
        role: The retired role's name (cluster-wide).
        creator: The master-user stand-in that creates it, so it holds ADMIN on
            the role as Aurora's master user does.
    """
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute(f'SET ROLE "{creator}"')
        await conn.execute(f"CREATE ROLE \"{role}\" LOGIN PASSWORD 'old-password'")
        await conn.execute("RESET ROLE")
        await conn.execute(f'CREATE SCHEMA retired AUTHORIZATION "{role}"')
        await conn.execute("CREATE TABLE retired.kept (id int)")
        await conn.execute(f'ALTER TABLE retired.kept OWNER TO "{role}"')
    finally:
        await conn.close()


# =============================================================================
# pytest fixture factory
# =============================================================================


def password_matches(stored: str | None, role: str, password: str) -> bool:
    """Whether a ``pg_authid.rolpassword`` verifier accepts ``password``.

    Checked offline from the verifier, so the answer does not depend on the
    cluster's ``pg_hba.conf``.

    Args:
        stored: The verifier — ``SCRAM-SHA-256$...``, ``md5...``, or ``None``.
        role: The role it belongs to (md5 salts with the role name).
        password: The candidate password.

    Returns:
        ``True`` if the verifier accepts the password.
    """
    if stored is None:
        return False
    if stored.startswith("md5"):
        digest = hashlib.md5((password + role).encode()).hexdigest()
        return hmac.compare_digest(stored, "md5" + digest)
    m = re.fullmatch(r"SCRAM-SHA-256\$(\d+):([^$]+)\$([^:]+):(.+)", stored)
    if not m:
        return False
    iterations, salt, stored_key = int(m[1]), base64.b64decode(m[2]), m[3]
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
    expected = base64.b64encode(hashlib.sha256(client_key).digest()).decode()
    return hmac.compare_digest(expected, stored_key)


async def _refuse_non_throwaway(conn: asyncpg.Connection) -> None:
    """Fail unless the cluster looks like a throwaway the harness may rewrite.

    Bootstrap resets every existing service role's password and the retired
    role tests drop roles cluster-wide, so pointed at a live cluster — the k3s
    dev database ``make port-forward`` exposes on ``localhost:5432`` — the suite
    would lock the running platform out of its own database.
    """
    deployed = await conn.fetchval(
        "SELECT string_agg(datname, ', ') FROM pg_database"
        " WHERE datname = ANY($1::text[])",
        list(DEPLOYED_DATABASES),
    )
    if deployed:
        pytest.fail(
            f"{DATABASE_URL_ENV} cluster holds deployed database(s) {deployed}: "
            "not a throwaway PostgreSQL, refusing to rewrite its roles"
        )
    rows = await conn.fetch(
        "SELECT rolname, rolpassword FROM pg_authid"
        " WHERE rolname = ANY($1::text[]) AND rolpassword IS NOT NULL",
        list(SERVICE_ROLES),
    )
    foreign = [
        r["rolname"]
        for r in rows
        if not password_matches(r["rolpassword"], r["rolname"], SERVICE_PASSWORD)
    ]
    if foreign:
        pytest.fail(
            f"{DATABASE_URL_ENV} cluster has service role(s) {', '.join(foreign)} "
            "with a password other than the harness's: not a throwaway "
            "PostgreSQL, refusing to reset them"
        )


async def admin_dsn() -> str:
    """The configured superuser DSN, once it accepts connections.

    Unset means "not configured" and skips — except under CI, where the
    ``migrations:sql`` job exists to run these tests and a skip would be a silent
    hole, so it fails. Set but never connecting always fails, so a broken
    database cannot report the suite as green. A cluster that is not a
    throwaway (see :func:`_refuse_non_throwaway`) fails before anything is
    written to it.
    """
    url = os.environ.get(DATABASE_URL_ENV)
    if not url:
        message = f"{DATABASE_URL_ENV} not set — needs a live PostgreSQL"
        if os.environ.get("CI") == "true":
            pytest.fail(f"{message} (required under CI)")
        pytest.skip(message)

    last: Exception | None = None
    for attempt in range(1, 31):
        try:
            conn = await asyncpg.connect(url)
        except (OSError, asyncpg.PostgresError) as exc:
            last = exc
            print(f"waiting for postgres ({attempt}/30): {type(exc).__name__}")
            await asyncio.sleep(2)
            continue
        try:
            await _refuse_non_throwaway(conn)
        finally:
            await conn.close()
        return url
    raise AssertionError(
        f"{DATABASE_URL_ENV} is set but never accepted a connection: {last!r}"
    )


def managed_db(
    *, name: str = "database", up_to: str | None = None, migrated: bool = False
) -> Callable[..., Any]:
    """A function-scoped fixture yielding a fresh dbmate-managed database.

    Bootstrapped and (optionally) migrated per test, and dropped after, so
    tests share no state.

    Args:
        name: The fixture's name, as tests request it.
        up_to: Migrate to this version (inclusive) before yielding.
        migrated: Apply every migration before yielding. With neither this nor
            ``up_to`` the database is bootstrapped but unmigrated, for the test
            to drive :func:`migrate` itself.

    Returns:
        The fixture; assign it to a module-level name so pytest collects it.
    """

    @pytest.fixture(name=name)
    async def _managed_db() -> AsyncIterator[str]:
        admin = await admin_dsn()
        dsn = await provision_database(admin)
        try:
            if up_to is not None or migrated:
                await migrate(dsn, up_to=up_to)
            yield dsn
        finally:
            await drop_database(admin, dsn)

    return _managed_db


__all__ = [
    "BOOTSTRAP_SQL",
    "DEPLOYED_DATABASES",
    "MIGRATIONS_DIR",
    "RETIRED_ROLE_LOCK",
    "SEED_SKIPPED_VERSIONS",
    "SERVICE_PASSWORD",
    "SERVICE_ROLES",
    "admin_dsn",
    "aurora_master_standin",
    "bootstrap",
    "cluster_lock",
    "database_name",
    "dbmate_binary",
    "dbmate_version",
    "drop_database",
    "drop_role_if_exists",
    "dsn_for",
    "lock_application_name",
    "managed_db",
    "migrate",
    "migration_file",
    "migration_reports",
    "migration_section",
    "migration_versions",
    "password_matches",
    "provision_database",
    "render_psql_script",
    "retired_role_lock",
    "role_retiring_versions",
    "rollback",
    "seed_retired_login_role",
    "version_before",
]
