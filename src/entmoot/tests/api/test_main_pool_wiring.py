"""One asyncpg pool per entmoot process, shared by every store it opens.

Each entmoot entrypoint (the API lifespan, the worker, the scheduler) used to
open one pool per store — all on the same DSN, role and ``search_path`` — so a
single API pod held six pools (26 connections) against the RDS Proxy. These
tests pin the consolidation: every process calls the heartwood factory exactly
once, with entmoot's ``search_path``, its own ``application_name`` and the IAM
flags from config, and hands that one pool object to every store. The pool is
closed on teardown, after everything that could still use it.

``TestIamPassThrough`` is the IAM-wiring gate that used to live per store: with
the real factory in the loop, it pins that each process's IAM flags reach
``asyncpg.create_pool`` as a token provider plus TLS. The failure it guards is
silent — a dropped or swapped argument falls back to password auth with no
error, and the toggle is off in dev, so unit CI is the only gate.
"""

import inspect
from collections.abc import Iterator
from contextlib import ExitStack
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI

from fangorn.entmoot.config import WORKER_DB_POOL_HEADROOM, EntmootConfig
from fangorn.heartwood.db import build_pool

PROXY_DSN = "postgresql://entmoot_user:unused@proxy.host:5432/fangorn"

API_STORES = [
    "PostgresAgentStore",
    "PostgresSessionStore",
    "PostgresScriptStore",
    "PostgresAlertStore",
    "PostgresLLMSettingsStore",
    "PostgresModelCatalogStore",
    "PostgresSkillStore",
    "PostgresContextBlockStore",
    "PostgresSystemPromptStore",
    "PostgresToolSettingsStore",
    "PostgresWorkspaceSkillStore",
]
WORKER_STORES = [
    "PostgresAgentStore",
    "PostgresLLMSettingsStore",
    "PostgresSessionStore",
    "PostgresOffloadStorage",
    "PostgresScriptStore",
    "PostgresAlertStore",
    "PostgresSkillStore",
    "PostgresContextBlockStore",
    "PostgresToolSettingsStore",
    "PostgresWorkspaceSkillStore",
]


class _Wiring:
    """Records the factory calls, the store constructions and teardown order."""

    def __init__(self) -> None:
        self.events: list[str] = []
        self.pool = MagicMock(name="shared-pool")
        self.pool.close = AsyncMock(
            side_effect=lambda: self.events.append("pool.close")
        )
        self.build_pool = AsyncMock(return_value=self.pool)
        self.store_kwargs: dict[str, dict[str, Any]] = {}
        self.create_pool = AsyncMock(return_value=self.pool)

    def use_real_factory(self) -> None:
        """Route through heartwood's real build_pool down to create_pool."""
        self.build_pool = AsyncMock(side_effect=build_pool)

    def store_factory(self, name: str) -> MagicMock:
        def _make(*args: Any, **kwargs: Any) -> MagicMock:
            assert not args, f"{name} must take the pool by keyword"
            self.store_kwargs[name] = kwargs
            store = MagicMock(name=name)
            store.initialize = AsyncMock()
            return store

        return MagicMock(side_effect=_make)


def _client(name: str) -> MagicMock:
    """A non-database dependency with awaitable lifecycle methods."""
    client = MagicMock(name=name)
    client.initialize = AsyncMock()
    client.close = AsyncMock()
    client.http_client = MagicMock()
    return client


@pytest.fixture
def wiring() -> _Wiring:
    return _Wiring()


@pytest.fixture
def entmoot_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENTMOOT_AWS_REGION", "us-east-1")
    monkeypatch.setenv("ENTMOOT_POSTGRES_DSN", PROXY_DSN)
    monkeypatch.setenv("ENTMOOT_DB_IAM_AUTH", "true")
    monkeypatch.setenv("ENTMOOT_DB_REGION", "eu-west-1")
    monkeypatch.setenv("ENTMOOT_DB_POOL_SIZE", "12")
    monkeypatch.setenv("ENTMOOT_DB_POOL_MIN_SIZE", "3")


@pytest.fixture
def api_patches(wiring: _Wiring, entmoot_env: None) -> Iterator[None]:
    module = "fangorn.entmoot.api.main"
    with ExitStack() as stack:
        stack.enter_context(patch(f"{module}.build_pool", wiring.build_pool))
        for name in API_STORES:
            stack.enter_context(patch(f"{module}.{name}", wiring.store_factory(name)))
        for name in ("ClientPool", "ValkeyClient", "WardenClient"):
            stack.enter_context(
                patch(f"{module}.{name}", MagicMock(return_value=_client(name)))
            )
        for name in (
            "XylemClient",
            "ModelCatalogService",
            "ModelRegistry",
            "create_provider_adapters",
        ):
            stack.enter_context(patch(f"{module}.{name}"))
        # The lifespan closes the factory's adapters on shutdown.
        factory = MagicMock(aclose=AsyncMock())
        stack.enter_context(
            patch(f"{module}.LLMModelFactory", MagicMock(return_value=factory))
        )
        stack.enter_context(
            patch(f"{module}.seed_system_templates", AsyncMock(return_value=0))
        )
        # Startup seeds the built-in skills through the (faked) store.
        skill_service = MagicMock(name="SkillService")
        skill_service.seed_builtins = AsyncMock()
        stack.enter_context(
            patch(f"{module}.SkillService", MagicMock(return_value=skill_service))
        )
        stack.enter_context(patch(f"{module}.shutdown_tracing"))
        yield


@pytest.fixture
def worker_patches(wiring: _Wiring, entmoot_env: None) -> Iterator[None]:
    module = "fangorn.entmoot.worker_main"
    with ExitStack() as stack:
        stack.enter_context(patch(f"{module}.build_pool", wiring.build_pool))
        for name in WORKER_STORES:
            stack.enter_context(patch(f"{module}.{name}", wiring.store_factory(name)))
        for name in ("ClientPool", "ValkeyClient", "WardenClient"):
            stack.enter_context(
                patch(f"{module}.{name}", MagicMock(return_value=_client(name)))
            )
        worker = MagicMock(aclose=AsyncMock())
        worker.start = AsyncMock(
            side_effect=lambda: wiring.events.append("worker.done")
        )
        stack.enter_context(patch(f"{module}.WorkerLoop", return_value=worker))
        stack.enter_context(patch(f"{module}.XylemClient"))
        stack.enter_context(patch(f"{module}.shutdown_tracing"))
        stack.enter_context(patch("asyncio.AbstractEventLoop.add_signal_handler"))
        yield


@pytest.fixture
def scheduler_patches(
    wiring: _Wiring, monkeypatch: pytest.MonkeyPatch
) -> Iterator[MagicMock]:
    monkeypatch.setenv("ENTMOOT_SCHEDULER_POSTGRES_DSN", PROXY_DSN)
    monkeypatch.setenv("ENTMOOT_SCHEDULER_DB_IAM_AUTH", "true")
    monkeypatch.setenv("ENTMOOT_SCHEDULER_DB_REGION", "eu-west-1")
    module = "fangorn.entmoot.scheduler_main"
    tick = MagicMock(scripts_submitted=0, scripts_skipped=0, scripts_queried=0)
    tick.errors = []
    scheduler = MagicMock()
    scheduler.tick = AsyncMock(return_value=tick)
    with ExitStack() as stack:
        stack.enter_context(patch(f"{module}.build_pool", wiring.build_pool))
        stack.enter_context(
            patch(
                f"{module}.PostgresScriptStore",
                wiring.store_factory("PostgresScriptStore"),
            )
        )
        stack.enter_context(
            patch(f"{module}.ValkeyClient", MagicMock(return_value=_client("v")))
        )
        service = stack.enter_context(
            patch(f"{module}.SchedulerService", return_value=scheduler)
        )
        stack.enter_context(patch(f"{module}.shutdown_tracing"))
        yield service


def _assert_one_shared_pool(
    wiring: _Wiring, stores: list[str], application_name: str
) -> dict[str, Any]:
    wiring.build_pool.assert_awaited_once()
    args = wiring.build_pool.await_args
    assert args.args == (PROXY_DSN,)
    kwargs = args.kwargs
    assert kwargs["search_path"] == "entmoot"
    assert kwargs["application_name"] == application_name
    assert kwargs["iam_auth"] is True
    assert kwargs["region"] == "eu-west-1"
    # The audit (#16) found no entmoot statement that needs anything other
    # than the factory's default timeouts, so none may be overridden here.
    assert "timeout" not in kwargs
    assert "command_timeout" not in kwargs
    assert sorted(wiring.store_kwargs) == sorted(stores)
    for name, store_kwargs in wiring.store_kwargs.items():
        # The shared pool by keyword, and no per-store pool tuning (acquire
        # timeouts, sizes): store settings such as rate-limit defaults may ride
        # alongside.
        assert store_kwargs["pool"] is wiring.pool, name
        tuning = {k for k in store_kwargs if "timeout" in k or "size" in k}
        assert not tuning, (name, tuning)
    wiring.pool.close.assert_awaited_once()
    return kwargs


class TestApiLifespan:
    async def test_builds_one_pool_shared_by_every_store(
        self, wiring: _Wiring, api_patches: None
    ) -> None:
        from fangorn.entmoot.api.main import lifespan

        async with lifespan(FastAPI()):
            wiring.pool.close.assert_not_awaited()

        kwargs = _assert_one_shared_pool(wiring, API_STORES, "entmoot-api")
        assert kwargs["min_size"] == 3
        assert kwargs["max_size"] == 12

    async def test_pool_closes_after_the_catalog_refresh_is_cancelled(
        self, wiring: _Wiring, api_patches: None
    ) -> None:
        """An in-flight refresh still writes through the catalog store's pool."""
        from fangorn.entmoot.api import main

        async def _cancel(_app: FastAPI) -> None:
            wiring.events.append("refresh.cancelled")

        with patch.object(main, "_cancel_model_catalog_refresh", _cancel):
            async with main.lifespan(FastAPI()):
                pass

        assert wiring.events == ["refresh.cancelled", "pool.close"]


class TestWorker:
    async def test_builds_one_pool_shared_by_every_store(
        self, wiring: _Wiring, worker_patches: None
    ) -> None:
        from fangorn.entmoot.worker_main import run_worker

        await run_worker()

        kwargs = _assert_one_shared_pool(wiring, WORKER_STORES, "entmoot-worker")
        assert kwargs["min_size"] == 3
        # Sized from worker_concurrency, not the API's ENTMOOT_DB_POOL_SIZE.
        assert kwargs["max_size"] == EntmootConfig().worker_db_pool_size
        assert wiring.events == ["worker.done", "pool.close"]

    @pytest.mark.parametrize("concurrency", [1, 8, 50])
    async def test_pool_covers_worker_concurrency(
        self,
        concurrency: int,
        wiring: _Wiring,
        worker_patches: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Every concurrent job can hold a connection, plus background headroom.

        The worker runs worker_concurrency jobs at once on this one pool, and
        pool.acquire() has no timeout: a pool smaller than the job count queues
        jobs behind each other without bound.
        """
        monkeypatch.setenv("ENTMOOT_WORKER_CONCURRENCY", str(concurrency))
        from fangorn.entmoot.worker_main import run_worker

        await run_worker()

        max_size = wiring.build_pool.await_args.kwargs["max_size"]
        assert max_size >= concurrency + WORKER_DB_POOL_HEADROOM
        assert max_size == EntmootConfig().worker_db_pool_size

    async def test_explicit_worker_pool_size_wins(
        self,
        wiring: _Wiring,
        worker_patches: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("ENTMOOT_DB_WORKER_POOL_SIZE", "30")
        from fangorn.entmoot.worker_main import run_worker

        await run_worker()

        assert wiring.build_pool.await_args.kwargs["max_size"] == 30


class TestScheduler:
    async def test_builds_one_pool_for_the_script_store(
        self, wiring: _Wiring, scheduler_patches: MagicMock
    ) -> None:
        from fangorn.entmoot.scheduler_main import run_scheduler

        assert await run_scheduler() == []

        kwargs = _assert_one_shared_pool(
            wiring, ["PostgresScriptStore"], "entmoot-scheduler"
        )
        # One tick, one discovery query: the scheduler keeps its old 2-wide cap.
        assert kwargs["max_size"] == 2


async def _run(kind: str) -> None:
    if kind == "api":
        from fangorn.entmoot.api.main import lifespan

        async with lifespan(FastAPI()):
            pass
    elif kind == "worker":
        from fangorn.entmoot.worker_main import run_worker

        await run_worker()
    else:
        from fangorn.entmoot.scheduler_main import run_scheduler

        await run_scheduler()


ENTRYPOINTS = ["api", "worker", "scheduler"]


class TestIamPassThrough:
    """IAM flags reach the one create_pool call each process makes."""

    @pytest.fixture
    def run(
        self, request: pytest.FixtureRequest, wiring: _Wiring, kind: str
    ) -> Iterator[None]:
        wiring.use_real_factory()
        request.getfixturevalue(f"{kind}_patches")
        with (
            patch("asyncpg.create_pool", wiring.create_pool),
            patch("fangorn.heartwood.db.iam.boto3") as boto3,
        ):
            boto3.client.return_value.generate_db_auth_token.return_value = "tok"
            self.boto3 = boto3
            yield

    @pytest.mark.parametrize("kind", ENTRYPOINTS)
    async def test_iam_off_passes_the_dsn_only(
        self,
        kind: str,
        wiring: _Wiring,
        run: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("ENTMOOT_DB_IAM_AUTH", "false")
        monkeypatch.setenv("ENTMOOT_SCHEDULER_DB_IAM_AUTH", "false")

        await _run(kind)

        wiring.create_pool.assert_awaited_once()
        kwargs = wiring.create_pool.await_args.kwargs
        assert kwargs["dsn"] == PROXY_DSN
        assert "password" not in kwargs
        assert "ssl" not in kwargs

    @pytest.mark.parametrize("kind", ENTRYPOINTS)
    async def test_iam_on_mints_a_token_for_the_dsn_user_over_tls(
        self, kind: str, wiring: _Wiring, run: None
    ) -> None:
        await _run(kind)

        wiring.create_pool.assert_awaited_once()
        kwargs = wiring.create_pool.await_args.kwargs
        assert kwargs["dsn"] == PROXY_DSN
        assert kwargs["ssl"] == "require"
        # Invoke the provider the way asyncpg does; awaitable or not is the
        # seam's contract (src/heartwood/tests/db/test_iam.py).
        token = kwargs["password"]()
        if inspect.isawaitable(token):
            token = await token
        assert token == "tok"
        self.boto3.client.return_value.generate_db_auth_token.assert_called_once_with(
            DBHostname="proxy.host",
            Port=5432,
            DBUsername="entmoot_user",
            Region="eu-west-1",
        )
        assert kwargs["server_settings"]["search_path"] == "entmoot"

    @pytest.mark.parametrize("kind", ENTRYPOINTS)
    async def test_shared_pool_registers_the_jsonb_codec(
        self, kind: str, wiring: _Wiring, run: None
    ) -> None:
        """Every store binds and reads jsonb as Python values via the pool."""
        await _run(kind)

        conn = MagicMock()
        conn.set_type_codec = AsyncMock()
        await wiring.create_pool.await_args.kwargs["init"](conn)

        conn.set_type_codec.assert_awaited_once()
        assert conn.set_type_codec.await_args.args == ("jsonb",)
