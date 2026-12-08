"""SandboxFactory seeds + snapshots the lead executor across turns (#701).

The store is durable (Valkey-backed) and lives on the worker; the factory is
per-turn. These tests pin the factory's half of the contract: the lead executor
is seeded from the store on build and snapshotted back on
``snapshot_session_namespace``, while the plain (worker) tool builder never
persists. Wiring only — serialisation + rebind mechanics are covered in
test_session_namespace.py. Uses an in-memory Valkey double.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from fangorn.entmoot.domain.models.sandbox import SandboxConfig
from fangorn.entmoot.infrastructure.sandbox.factory import SandboxFactory
from fangorn.entmoot.infrastructure.sandbox.session_key import SessionKey
from fangorn.entmoot.infrastructure.sandbox.session_namespace import (
    SessionNamespaceStore,
)


class FakeValkey:
    """In-memory string KV with the ValkeyClient surface the store uses."""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.kv.get(key)

    async def put(self, key: str, value: str, ttl: int | None = None) -> None:
        self.kv[key] = value

    async def delete(self, key: str) -> None:
        self.kv.pop(key, None)


def _store(max_bytes: int = 8 * 1024 * 1024) -> SessionNamespaceStore:
    return SessionNamespaceStore(FakeValkey(), ttl_s=3600, max_bytes=max_bytes)


def _factory(**kwargs) -> SandboxFactory:
    return SandboxFactory(
        gateway=MagicMock(),
        loop=MagicMock(),
        request_context=MagicMock(),
        **kwargs,
    )


def _sandbox_config() -> SandboxConfig:
    return SandboxConfig.for_data_science(max_execution_time_ms=10_000)


class TestLeadExecutorPersistence:
    @pytest.mark.asyncio
    async def test_snapshot_persists_lead_user_variables(self):
        store = _store()
        key = SessionKey(workspace_id="ws", user_id="u1", session_id="s1")
        factory = _factory(session_store=store, session_key=key)
        namespaces = factory.build_namespaces(["workspace"])
        await factory.create_lead_execute_python_tool(_sandbox_config(), namespaces)

        # Simulate the agent defining a variable this turn, then turn-end.
        factory._lead_executor.execute("answer = 7")
        await factory.snapshot_session_namespace()

        assert await store.get(key) == {"answer": 7}

    @pytest.mark.asyncio
    async def test_second_turn_is_seeded_from_the_first(self):
        store = _store()
        key = SessionKey(workspace_id="ws", user_id="u1", session_id="s1")

        # Turn 1
        f1 = _factory(session_store=store, session_key=key)
        ns1 = f1.build_namespaces(["workspace"])
        await f1.create_lead_execute_python_tool(_sandbox_config(), ns1)
        f1._lead_executor.execute("threshold = 5")
        await f1.snapshot_session_namespace()

        # Turn 2: a brand-new factory (as ChatExecutor builds per turn) seeds
        # from the durable store — this is what any replica would do.
        f2 = _factory(session_store=store, session_key=key)
        ns2 = f2.build_namespaces(["workspace"])
        await f2.create_lead_execute_python_tool(_sandbox_config(), ns2)
        result = f2._lead_executor.execute("print(threshold + 1)")
        assert result.success is True
        assert "6" in result.output

    @pytest.mark.asyncio
    async def test_oversize_variable_is_reported_and_never_stale(self):
        store = _store(max_bytes=2048)
        key = SessionKey(workspace_id="ws", user_id="u1", session_id="s1")

        f1 = _factory(session_store=store, session_key=key)
        await f1.create_lead_execute_python_tool(
            _sandbox_config(), f1.build_namespaces(["workspace"])
        )
        f1._lead_executor.execute("df = 'turn1-small'\nthreshold = 5")
        await f1.snapshot_session_namespace()

        f2 = _factory(session_store=store, session_key=key)
        await f2.create_lead_execute_python_tool(
            _sandbox_config(), f2.build_namespaces(["workspace"])
        )
        assert f2.not_carried_names == []
        f2._lead_executor.execute("df = 'x' * 10000\nthreshold = 10")
        await f2.snapshot_session_namespace()

        f3 = _factory(session_store=store, session_key=key)
        await f3.create_lead_execute_python_tool(
            _sandbox_config(), f3.build_namespaces(["workspace"])
        )
        assert f3.not_carried_names == ["df"]
        assert "df" not in f3._lead_executor.namespace
        assert f3._lead_executor.namespace["threshold"] == 10
        # The note stays until the agent rebinds the name.
        f3._lead_executor.execute("other = 1")
        await f3.snapshot_session_namespace()
        f4 = _factory(session_store=store, session_key=key)
        await f4.create_lead_execute_python_tool(
            _sandbox_config(), f4.build_namespaces(["workspace"])
        )
        assert f4.not_carried_names == ["df"]

    @pytest.mark.asyncio
    async def test_no_store_means_no_persistence(self):
        # No session store/key → lead builder falls back to the plain path and
        # nothing is registered for snapshot.
        factory = _factory()
        namespaces = factory.build_namespaces(["workspace"])
        await factory.create_lead_execute_python_tool(_sandbox_config(), namespaces)
        assert factory._lead_executor is None
        # Snapshot is a safe no-op.
        await factory.snapshot_session_namespace()

    @pytest.mark.asyncio
    async def test_snapshot_is_noop_without_lead_executor(self):
        store = _store()
        factory = _factory(
            session_store=store,
            session_key=SessionKey(workspace_id="ws", user_id="u1", session_id="s1"),
        )
        # Never built a lead tool → nothing to snapshot, no raise.
        await factory.snapshot_session_namespace()
        assert (
            await store.get(
                SessionKey(workspace_id="ws", user_id="u1", session_id="s1")
            )
            is None
        )

    @pytest.mark.asyncio
    async def test_empty_turn_does_not_pin_a_namespace(self):
        store = _store()
        key = SessionKey(workspace_id="ws", user_id="u1", session_id="s1")
        factory = _factory(session_store=store, session_key=key)
        namespaces = factory.build_namespaces(["workspace"])
        await factory.create_lead_execute_python_tool(_sandbox_config(), namespaces)
        # Agent defined nothing this turn.
        await factory.snapshot_session_namespace()
        assert await store.get(key) is None
