"""XylemResources builds ONE xylem-schema pool and injects it into every store.

The metadata store, the server registry and the lineage store all read and write
the ``xylem`` schema on the same DSN. Before #18 the first two each opened their
own pool inline (no timeouts, different ``min_size``) and lineage borrowed the
metadata store's. The command-timeout audit
(``docs/investigations/db-command-timeout-audit.md``, "#18 (xylem): one shared
pool") found no reason to keep two, so resources builds one pool through
:func:`fangorn.heartwood.db.build_pool` — inheriting its connect/command timeouts and
the jsonb codec — and owns its lifecycle.
"""

import inspect
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fangorn.heartwood.db import DEFAULT_COMMAND_TIMEOUT_S, DEFAULT_CONNECT_TIMEOUT_S
from fangorn.heartwood.models import DuckDBConfig, XylemConfig
from fangorn.xylem.api.resources import XylemResources

PROXY_DSN = "postgresql://xylem_user:unused@proxy.host:5432/fangorn"


@pytest.fixture
def fake_pool() -> MagicMock:
    """A pool whose connections answer every fetch with no rows."""
    conn = AsyncMock()
    conn.fetch.return_value = []
    conn.fetchrow.return_value = None
    conn.fetchval.return_value = 0
    pool = MagicMock()
    pool.acquire.return_value.__aenter__.return_value = conn
    pool.acquire.return_value.__aexit__.return_value = None
    pool.close = AsyncMock()
    return pool


@pytest.fixture
def warden_client():
    client = MagicMock()
    client.close = AsyncMock()
    with patch("fangorn.xylem.api.resources.WardenClient", return_value=client):
        yield client


@pytest.fixture
def build_pool(fake_pool, warden_client):
    with patch(
        "fangorn.xylem.api.resources.build_pool",
        new_callable=AsyncMock,
        return_value=fake_pool,
    ) as mock:
        yield mock


def _config(**overrides) -> XylemConfig:
    return XylemConfig(
        postgres_dsn=PROXY_DSN,
        s3_bucket="test-bucket",
        warden_url="http://localhost:8001",
        **overrides,
    )


def _resources(config: XylemConfig) -> XylemResources:
    return XylemResources(
        xylem_config=config,
        duckdb_config=DuckDBConfig(pool_size=1, memory_limit_gb=1),
    )


class TestOneSharedPool:
    async def test_pool_is_built_once(self, build_pool):
        async with _resources(_config()):
            pass

        assert build_pool.await_count == 1

    async def test_every_store_gets_the_same_pool(self, build_pool, fake_pool):
        async with _resources(_config()) as resources:
            assert resources.postgres_pool is fake_pool
            assert resources.metadata_store.pool is fake_pool
            assert resources.gateway_service.registry._pool is fake_pool
            assert resources.lineage_store._pool is fake_pool

    async def test_lineage_traversals_are_capped_from_config(self, build_pool):
        """The registry's isolation from slow traversals is a cap on lineage's
        share of the pool, since there is no second pool."""
        async with _resources(_config(lineage_max_concurrent_traversals=3)) as res:
            slots = res.lineage_store._traversal_slots
            for _ in range(3):
                await slots.acquire()
            assert slots.locked()

    async def test_pool_settings(self, build_pool):
        config = _config(
            postgres_pool_size=7, postgres_iam_auth=True, postgres_region="eu-west-1"
        )
        async with _resources(config):
            pass

        args, kwargs = build_pool.await_args
        assert args == (PROXY_DSN,)
        assert kwargs == {
            "search_path": "xylem",
            "min_size": 2,
            "max_size": 7,
            "iam_auth": True,
            "region": "eu-west-1",
            "application_name": "xylem",
        }

    async def test_pool_closed_once_on_exit(self, build_pool, fake_pool):
        async with _resources(_config()):
            fake_pool.close.assert_not_awaited()

        fake_pool.close.assert_awaited_once()

    async def test_connect_failure_names_the_dsn_setting(self, build_pool):
        build_pool.side_effect = OSError("connection refused")

        with pytest.raises(RuntimeError, match="XYLEM_POSTGRES_DSN"):
            async with _resources(_config()):
                pass


class TestFactoryDefaultsReachAsyncpg:
    """End to end through the real factory: only asyncpg is mocked.

    Pins what the xylem pool inherits from ``fangorn.heartwood.db.build_pool`` — the
    timeouts, the jsonb codec and IAM auth — rather than that it calls a
    function of that name.
    """

    @pytest.fixture
    def create_pool(self, fake_pool, warden_client):
        with (
            patch(
                "asyncpg.create_pool", new_callable=AsyncMock, return_value=fake_pool
            ) as mock_create,
            patch("fangorn.heartwood.db.iam.boto3") as mock_boto3,
        ):
            mock_boto3.client.return_value.generate_db_auth_token.return_value = "tok"
            self.boto3 = mock_boto3
            yield mock_create

    async def test_timeouts_and_search_path(self, create_pool):
        async with _resources(_config(postgres_pool_size=6)):
            pass

        assert create_pool.await_count == 1
        kwargs = create_pool.await_args.kwargs
        assert kwargs["timeout"] == DEFAULT_CONNECT_TIMEOUT_S
        assert kwargs["command_timeout"] == DEFAULT_COMMAND_TIMEOUT_S
        assert kwargs["min_size"] == 2
        assert kwargs["max_size"] == 6
        assert kwargs["server_settings"] == {
            "search_path": "xylem",
            "application_name": "xylem",
        }

    async def test_jsonb_codec_registered_on_each_connection(self, create_pool):
        async with _resources(_config()):
            pass

        conn = AsyncMock()
        await create_pool.await_args.kwargs["init"](conn)

        codecs = {c.args[0] for c in conn.set_type_codec.await_args_list}
        assert "jsonb" in codecs

    async def test_password_auth_by_default(self, create_pool):
        async with _resources(_config()):
            pass

        kwargs = create_pool.await_args.kwargs
        assert kwargs["dsn"] == PROXY_DSN
        assert "password" not in kwargs
        assert "ssl" not in kwargs

    async def test_iam_token_minted_for_the_dsn_user(self, create_pool):
        config = _config(postgres_iam_auth=True, postgres_region="eu-west-1")
        async with _resources(config):
            pass

        kwargs = create_pool.await_args.kwargs
        assert kwargs["ssl"] == "require"
        # Invoke the provider the way asyncpg does; whether it is sync or async
        # is the seam's contract (src/heartwood/tests/db/test_iam.py).
        result = kwargs["password"]()
        if inspect.isawaitable(result):
            result = await result
        assert result == "tok"
        client = self.boto3.client.return_value
        client.generate_db_auth_token.assert_called_once_with(
            DBHostname="proxy.host",
            Port=5432,
            DBUsername="xylem_user",
            Region="eu-west-1",
        )
