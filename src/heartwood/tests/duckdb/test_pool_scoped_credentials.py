"""AsyncDuckDBPool with workspace-scoped storage credentials.

Runs real DuckDB with httpfs; nothing reaches S3. The deny secret points at an
``.invalid`` host, so a denied read fails on name resolution.
"""

import asyncio
import time

import duckdb
import pytest

from fangorn.heartwood.aws.scoped_credentials import ScopedCredentials
from fangorn.heartwood.duckdb import AsyncDuckDBPool, DuckDBResultTypes
from fangorn.heartwood.duckdb.storage_secret import (
    STORAGE_SECRET_NAME,
    deny_secret_sql,
    workspace_secret_sql,
)
from fangorn.heartwood.exceptions import ScopedStorageUnavailableError

_SECRET_QUERY = (
    f"SELECT name, secret_string FROM duckdb_secrets() "  # nosec B608 - constant
    f"WHERE name = '{STORAGE_SECRET_NAME}'"
)


class FakeProvider:
    """Hands out fixed credentials and records which workspaces asked."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    async def get(self, workspace_id: str) -> ScopedCredentials:
        self.asked.append(workspace_id)
        return ScopedCredentials(
            workspace_id=workspace_id,
            access_key_id=f"ASIA{workspace_id.upper().replace('-', '')}",
            secret_access_key="secret",
            session_token="token",
        )


@pytest.fixture
def provider():
    return FakeProvider()


@pytest.fixture
async def pool(provider, monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAPLATFORM")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "platform-secret")
    pool = AsyncDuckDBPool(
        memory_limit_gb=1,
        pool_size=1,
        thread_limit=1,
        extensions=["httpfs", "aws", "iceberg", "avro"],
        s3_region="us-east-1",
        scoped_credentials=True,
        credential_provider=provider,
    )
    yield pool
    await pool.shutdown()


def _secret_of(pool: AsyncDuckDBPool) -> str:
    conn = next(iter(pool.connections.values())).conn
    rows = conn.execute(_SECRET_QUERY).fetchall()
    assert len(rows) == 1
    return rows[0][1]


class TestScopedPool:
    async def test_connection_starts_denied_with_no_other_s3_secret(self, pool):
        conn = next(iter(pool.connections.values())).conn
        names = [
            r[0] for r in conn.execute("SELECT name FROM duckdb_secrets()").fetchall()
        ]

        assert names == [STORAGE_SECRET_NAME]
        assert "fangorn-storage-denied.invalid" in _secret_of(pool)

    async def test_query_without_a_workspace_is_refused(self, pool, provider):
        with pytest.raises(ScopedStorageUnavailableError):
            await pool.query("SELECT 1")

        assert provider.asked == []

    async def test_query_runs_with_its_workspace_credentials(self, pool, provider):
        rows = await pool.query(
            _SECRET_QUERY,
            result_type=DuckDBResultTypes.ITEMS,
            workspace_id="ws-a",
        )

        assert provider.asked == ["ws-a"]
        assert "ASIAWSA" in rows[0][1]
        assert "denied" not in rows[0][1]

    async def test_secret_returns_to_deny_after_the_query(self, pool):
        await pool.query("SELECT 1", workspace_id="ws-a")

        assert "ASIAWSA" not in _secret_of(pool)
        assert "fangorn-storage-denied.invalid" in _secret_of(pool)

    async def test_secret_returns_to_deny_after_a_failing_query(self, pool):
        with pytest.raises(duckdb.Error):
            await pool.query("SELECT * FROM no_such_table", workspace_id="ws-a")

        assert "ASIAWSA" not in _secret_of(pool)

    async def test_a_read_outside_a_query_never_signs_with_env_credentials(self, pool):
        conn = next(iter(pool.connections.values())).conn

        with pytest.raises(duckdb.Error, match="fangorn-storage-denied.invalid"):
            conn.execute(
                "SELECT * FROM read_parquet('s3://bucket/xylem/ws-b/x.parquet')"
            )

    async def test_udf_query_also_uses_workspace_credentials(self, pool, provider):
        import pyarrow as pa

        rows = await pool.query_with_udf(
            "SELECT ident(1)",
            udf_name="ident",
            udf_fn=lambda x: x,
            udf_param_types=["INTEGER"],
            udf_return_type="INTEGER",
            result_type=DuckDBResultTypes.ITEMS,
            workspace_id="ws-b",
        )

        assert rows == [(1,)]
        assert provider.asked == ["ws-b"]
        assert pa is not None

    async def test_persistent_secrets_are_off(self, pool):
        conn = next(iter(pool.connections.values())).conn

        with pytest.raises(duckdb.Error):
            conn.execute("CREATE PERSISTENT SECRET p (TYPE s3, KEY_ID 'k', SECRET 's')")


class TestTimedOutQuery:
    """A timed-out query keeps its connection until its secret is denied again.

    The executor thread outlives ``asyncio.wait_for``. If the connection went
    back to the pool first, the next caller would get it while it still held
    the timed-out workspace's credentials, and the late ``interrupt`` or deny
    would land on that caller's query.
    """

    @pytest.fixture
    def slow(self, pool, monkeypatch):
        """Make every query sleep past the timeout, then record it finished."""
        finished: list[bool] = []

        def sleep_then_finish(*_args, **_kwargs):
            time.sleep(0.4)
            finished.append(True)
            return []

        pool.query_timeout = 0.1
        monkeypatch.setattr(pool, "_execute_sync", sleep_then_finish)
        return finished

    @pytest.mark.parametrize("method", ["query", "query_with_udf"])
    async def test_next_caller_gets_the_connection_only_after_deny(
        self, pool, slow, method
    ):
        if method == "query":
            timed_out = pool.query("SELECT 1", workspace_id="ws-a")
        else:
            timed_out = pool.query_with_udf(
                "SELECT ident(1)",
                udf_name="ident",
                udf_fn=lambda x: x,
                udf_param_types=["INTEGER"],
                udf_return_type="INTEGER",
                workspace_id="ws-a",
            )
        first = asyncio.ensure_future(timed_out)
        await asyncio.sleep(0.05)  # the first query now holds the only connection

        async with pool.get_conn() as conn:
            seen_finished = bool(slow)
            secret = conn.execute(_SECRET_QUERY).fetchall()[0][1]

        with pytest.raises(TimeoutError):
            await first
        assert seen_finished
        assert "ASIAWSA" not in secret
        assert "fangorn-storage-denied.invalid" in secret

    async def test_a_cancelled_query_also_waits_for_deny(self, pool, slow):
        pool.query_timeout = 5
        first = asyncio.ensure_future(pool.query("SELECT 1", workspace_id="ws-a"))
        await asyncio.sleep(0.05)
        first.cancel()  # e.g. the client disconnected

        async with pool.get_conn() as conn:
            seen_finished = bool(slow)
            secret = conn.execute(_SECRET_QUERY).fetchall()[0][1]

        with pytest.raises(asyncio.CancelledError):
            await first
        assert seen_finished
        assert "fangorn-storage-denied.invalid" in secret


class TestSecretSql:
    def test_workspace_secret_quotes_key_material(self):
        creds = ScopedCredentials(
            workspace_id="ws-a",
            access_key_id="ASIA'X",
            secret_access_key="s'ec",
            session_token="t'ok",
        )

        sql = workspace_secret_sql(creds, region="us-east-1")

        assert "'ASIA''X'" in sql
        assert "'s''ec'" in sql
        assert "'t''ok'" in sql
        assert STORAGE_SECRET_NAME in sql

    def test_both_states_replace_the_same_secret(self):
        creds = ScopedCredentials(
            workspace_id="ws-a", access_key_id="A", secret_access_key="S"
        )

        for sql in (deny_secret_sql(), workspace_secret_sql(creds)):
            assert sql.startswith(
                f"CREATE OR REPLACE TEMPORARY SECRET {STORAGE_SECRET_NAME} "
            )


class TestUnscopedPool:
    async def test_unscoped_pool_ignores_workspace_and_keeps_credential_chain(
        self, provider
    ):
        pool = AsyncDuckDBPool(
            memory_limit_gb=1,
            pool_size=1,
            thread_limit=1,
            extensions=["httpfs", "aws", "iceberg", "avro"],
            scoped_credentials=False,
            credential_provider=provider,
        )
        try:
            assert await pool.query(
                "SELECT 1 AS x",
                result_type=DuckDBResultTypes.ITEMS,
                workspace_id="ws-a",
            ) == [(1,)]
        finally:
            await pool.shutdown()

        assert provider.asked == []
