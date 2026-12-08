"""Entmoot's real entrypoints start and serve on one shared pool.

``src/entmoot/tests/api/test_main_pool_wiring.py`` pins the wiring with the
stores and the pool replaced by mocks, so it cannot show that the real stores
work when they share one pool. This module runs the real API lifespan, the real
worker startup and one real scheduler tick against a database ``dbmate up``
built. Every store does a write and a read through the process's pool, and
``pg_stat_activity`` shows that the process holds only that pool's connections.

Only Valkey is faked. These tests are about the database, and Valkey is not
reachable from the migrations job. Xylem and Warden clients are built for real,
but nothing at startup calls them. The ``WorkerLoop`` is swapped for a probe
that drives the stores it was given, then returns. That probe stands in for
consuming the job stream.

This does not replace the ``components`` stage of ``make integ`` (gateway
routing, chat turns against a deployed cluster). It is the highest gate unit CI
can run for the shared pool.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock

import asyncpg
import pytest

from fangorn.entmoot import scheduler_main, worker_main
from fangorn.entmoot.api import main as api_main
from fangorn.entmoot.domain.models.chat import ChatSession, Message, TextPart
from fangorn.entmoot.domain.models.llm import ModelCatalog
from fangorn.entmoot.domain.models.script import Script
from fangorn.entmoot.infrastructure.persistence.postgres_scripts import (
    PostgresScriptStore,
)
from fangorn.heartwood.db import build_pool
from packages.tests.migrations.dbmate_harness import (
    SERVICE_PASSWORD,
    dsn_for,
    managed_db,
)

WS = "ws-shared-pool"

migrated = managed_db(name="migrated", migrated=True)


class _FakeValkey:
    """Valkey stand-in: lifecycle no-ops, every command an inert coroutine."""

    def __init__(self, *_args: Any, **_kwargs: Any) -> None:
        self._commands: dict[str, AsyncMock] = {}

    async def initialize(self) -> None:
        return None

    async def close(self) -> None:
        return None

    def __getattr__(self, name: str) -> AsyncMock:
        if name.startswith("_"):
            raise AttributeError(name)
        return self._commands.setdefault(name, AsyncMock(return_value=None))


class _PoolSpy:
    """Wraps the real factory to record every pool an entrypoint builds."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.pools: list[asyncpg.Pool] = []

    async def __call__(self, dsn: str, **kwargs: Any) -> asyncpg.Pool:
        self.calls.append(kwargs)
        pool = await build_pool(dsn, **kwargs)
        self.pools.append(pool)
        return pool


@pytest.fixture
def service_dsn(migrated: str) -> str:
    """The DSN entmoot uses in password mode, as ``entmoot_user``."""
    return dsn_for(migrated, user="entmoot_user", password=SERVICE_PASSWORD)


@pytest.fixture
def entmoot_env(
    monkeypatch: pytest.MonkeyPatch, service_dsn: str
) -> Iterator[pytest.MonkeyPatch]:
    """Process config pointed at the migrated database, Valkey faked."""
    monkeypatch.setenv("ENTMOOT_POSTGRES_DSN", service_dsn)
    monkeypatch.setenv("ENTMOOT_SCHEDULER_POSTGRES_DSN", service_dsn)
    monkeypatch.setenv("ENTMOOT_DB_IAM_AUTH", "false")
    monkeypatch.setenv("ENTMOOT_SCHEDULER_DB_IAM_AUTH", "false")
    for module in (api_main, worker_main, scheduler_main):
        monkeypatch.setattr(module, "ValkeyClient", _FakeValkey)
    yield monkeypatch


async def _backends(admin: str, application_name: str) -> int:
    """Connections the cluster holds under ``application_name``."""
    conn = await asyncpg.connect(admin)
    try:
        return await conn.fetchval(
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE datname = current_database() AND application_name = $1",
            application_name,
        )
    finally:
        await conn.close()


async def _entmoot_backends(admin: str) -> dict[str, int]:
    """Connections per ``application_name`` from any entmoot_user login."""
    conn = await asyncpg.connect(admin)
    try:
        rows = await conn.fetch(
            "SELECT application_name, count(*) AS n FROM pg_stat_activity "
            "WHERE datname = current_database() AND usename = 'entmoot_user' "
            "GROUP BY application_name"
        )
    finally:
        await conn.close()
    return {r["application_name"]: r["n"] for r in rows}


def _store_pool(store: Any) -> asyncpg.Pool:
    return store._pool


async def _exercise_script_and_alert(scripts: Any, alerts: Any, suffix: str) -> str:
    script_id = f"script-{suffix}"
    await scripts.put(Script(id=script_id, workspace_id=WS, name=suffix, code="1"))
    assert (await scripts.get(WS, script_id)) is not None
    alert = await alerts.declare(
        WS,
        script_id,
        f"monitor-{suffix}",
        state="alarm",
        reason="threshold crossed",
        details={},
        source_dataset_ids=[],
        description="",
        execution_id=None,
        alert_id=f"alert-{suffix}",
    )
    assert (await alerts.get(WS, alert.id)) is not None
    return script_id


async def _exercise_session(sessions: Any, suffix: str) -> str:
    chat = await sessions.create_chat(
        ChatSession(chat_id=f"chat-{suffix}", user_id="u1", workspace_id=WS)
    )
    await sessions.create_message(
        Message(chat_id=chat.chat_id, parts=[TextPart(content="hello")])
    )
    assert len(await sessions.get_session_messages(chat.chat_id)) == 1
    return chat.chat_id


@pytest.fixture
async def api_app(entmoot_env: pytest.MonkeyPatch) -> AsyncIterator[Any]:
    """The real API app, its lifespan running, with the pool factory spied."""
    spy = _PoolSpy()
    entmoot_env.setattr(api_main, "build_pool", spy)
    app = api_main.create_app()
    async with app.router.lifespan_context(app):
        app.state.pool_spy = spy
        yield app
    assert spy.pools[0].is_closing()


class TestApiLifespan:
    async def test_every_store_round_trips_through_the_one_pool(
        self, api_app: Any, migrated: str
    ) -> None:
        state = api_app.state
        spy: _PoolSpy = state.pool_spy
        assert len(spy.pools) == 1
        assert spy.calls[0]["application_name"] == "entmoot-api"
        pool = spy.pools[0]

        stores = (
            state.agent_store,
            state.session_store,
            state.script_store,
            state.alert_store,
            state.llm_settings_store,
            state.model_catalog_store,
        )
        assert all(_store_pool(s) is pool for s in stores)

        # The lifespan's seeder wrote through the agent store.
        assert any(
            a.workspace_id is None for a in await state.agent_store.list_agents()
        )
        await _exercise_session(state.session_store, "api")
        await _exercise_script_and_alert(state.script_store, state.alert_store, "api")
        assert (await state.llm_settings_store.get()).revision == 0
        catalog = ModelCatalog(models=[], refreshed_at=datetime.now(UTC), errors={})
        await state.model_catalog_store.save("scope-api", catalog)
        assert await state.model_catalog_store.load("scope-api") is not None

        held = await _entmoot_backends(migrated)
        assert set(held) == {"entmoot-api"}
        assert 1 <= held["entmoot-api"] <= state.config.db_pool_size


class _WorkerProbe:
    """Stands in for WorkerLoop: drives the stores it is handed, then returns."""

    instances: list[_WorkerProbe] = []
    #: Superuser DSN for reading ``pg_stat_activity``; set per test.
    admin = ""

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.held: dict[str, int] = {}
        _WorkerProbe.instances.append(self)

    def request_shutdown(self) -> None:
        return None

    async def aclose(self) -> None:
        # The entrypoint closes the worker on shutdown (stack.push_async_callback).
        return None

    async def start(self) -> None:
        kw = self.kwargs
        chat_id = await _exercise_session(kw["session_store"], "worker")
        offload = kw["offload_storage"].for_session(chat_id)
        ref = await offload.store("tool-result", b"payload", "text/plain")
        assert await offload.retrieve(ref) == (b"payload", "text/plain")
        script_id = await _exercise_script_and_alert(
            kw["script_store"], kw["alert_store"], "worker"
        )
        await kw["script_store"].mark_run(WS, script_id, "exec-worker")
        assert await kw["agent_store"].list_agents() is not None
        assert (await kw["llm_settings_store"].get()).revision == 0
        self.held = await _entmoot_backends(self.admin)


class TestWorkerStartup:
    async def test_worker_stores_share_one_pool_and_close_it(
        self, entmoot_env: pytest.MonkeyPatch, migrated: str
    ) -> None:
        spy = _PoolSpy()
        entmoot_env.setattr(worker_main, "build_pool", spy)
        _WorkerProbe.instances.clear()
        entmoot_env.setattr(worker_main, "WorkerLoop", _WorkerProbe)
        entmoot_env.setattr(_WorkerProbe, "admin", migrated)

        await worker_main.run_worker()

        (probe,) = _WorkerProbe.instances
        assert len(spy.pools) == 1
        assert spy.calls[0]["application_name"] == "entmoot-worker"
        pool = spy.pools[0]
        for name in (
            "agent_store",
            "session_store",
            "offload_storage",
            "script_store",
            "alert_store",
            "llm_settings_store",
        ):
            assert _store_pool(probe.kwargs[name]) is pool, name
        assert set(probe.held) == {"entmoot-worker"}
        assert probe.held["entmoot-worker"] <= spy.calls[0]["max_size"]
        assert pool.is_closing()
        assert await _backends(migrated, "entmoot-worker") == 0


class _SaturatingProbe:
    """Holds one connection per concurrent job, then asks for one more.

    The worker runs ``worker_concurrency`` jobs on its one pool and
    ``pool.acquire()`` has no timeout, so a pool no bigger than the job count
    would make the extra acquire (the autoclaim loop, a lease write) wait for
    a job to finish.
    """

    instances: list[_SaturatingProbe] = []

    def __init__(self, **kwargs: Any) -> None:
        self.pool: asyncpg.Pool = _store_pool(kwargs["agent_store"])
        self.concurrency: int = kwargs["config"].worker_concurrency
        self.extra_served = False
        _SaturatingProbe.instances.append(self)

    def request_shutdown(self) -> None:
        return None

    async def aclose(self) -> None:
        # The entrypoint closes the worker on shutdown (stack.push_async_callback).
        return None

    async def start(self) -> None:
        held = []
        try:
            for _ in range(self.concurrency):
                held.append(await asyncio.wait_for(self.pool.acquire(), timeout=1.0))
            extra = await asyncio.wait_for(self.pool.acquire(), timeout=1.0)
            self.extra_served = await extra.fetchval("SELECT true")
            await self.pool.release(extra)
        finally:
            for conn in held:
                await self.pool.release(conn)


class TestWorkerPoolCapacity:
    async def test_a_connection_is_free_with_every_job_holding_one(
        self, entmoot_env: pytest.MonkeyPatch
    ) -> None:
        # 10 = the API's db_pool_size: a worker sized like the API would
        # have nothing left once every job holds a connection.
        entmoot_env.setenv("ENTMOOT_WORKER_CONCURRENCY", "10")
        _SaturatingProbe.instances.clear()
        entmoot_env.setattr(worker_main, "WorkerLoop", _SaturatingProbe)

        await worker_main.run_worker()

        (probe,) = _SaturatingProbe.instances
        assert probe.concurrency == 10
        assert probe.extra_served is True


class TestSchedulerTick:
    async def test_tick_reads_scheduled_scripts_on_its_pool(
        self, entmoot_env: pytest.MonkeyPatch, migrated: str, service_dsn: str
    ) -> None:
        # One enabled schedule, twelve hours from due, so the tick queries it
        # without submitting anything to (fake) Valkey.
        seed = await build_pool(service_dsn, search_path="entmoot", max_size=1)
        try:
            store = PostgresScriptStore(pool=seed)
            await store.put(Script(id="script-sched", workspace_id=WS, code="1"))
            row = await store.get(WS, "script-sched")
            assert row is not None
            hour = (datetime.now(UTC).hour + 12) % 24
            assert await store.update_schedule(
                WS,
                "script-sched",
                cron_schedule=f"0 {hour} * * *",
                schedule_timezone="UTC",
                schedule_enabled=True,
                schedule_context={"workspace_id": WS, "principal_id": "u1"},
                expected_updated_at=row.updated_at,
            )
        finally:
            await seed.close()

        spy = _PoolSpy()
        entmoot_env.setattr(scheduler_main, "build_pool", spy)
        results: list[Any] = []
        real_service = scheduler_main.SchedulerService

        class _Recording(real_service):  # type: ignore[misc, valid-type]
            async def tick(self) -> Any:
                result = await super().tick()
                results.append(result)
                return result

        entmoot_env.setattr(scheduler_main, "SchedulerService", _Recording)

        errors = await scheduler_main.run_scheduler()

        assert errors == []
        assert len(spy.pools) == 1
        assert spy.calls[0]["application_name"] == "entmoot-scheduler"
        assert results[0].scripts_queried == 1
        assert spy.pools[0].is_closing()
