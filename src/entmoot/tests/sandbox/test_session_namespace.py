"""Tests for durable cross-turn chat sandbox namespace persistence (#701).

Covers the pieces that make cross-turn variable reuse correct:
* ``serialize_carried`` / ``deserialize_variables`` — cloudpickle+base64
  round-trip (incl. notebook-defined functions/classes by value), a
  schema-version guard, per-variable defensive dropping of the truly
  unserialisable, and the size cap.
* ``detach_invokers`` / ``rebind_handles`` — moving a ``WorkspaceObject``'s
  request-scoped invoker across the turn boundary (top-level + nested), which is
  also what makes a handle serialisable.
* ``SessionNamespaceStore`` degradation paths — Valkey down / corrupt blob /
  TTL / empty-put — which the live-cluster integration test can't force cheaply.

The store's HAPPY path (real round-trip, cross-replica rehydrate, session
isolation) is proven end-to-end against a live cluster + real Valkey in
``packages/tests/integration/components/entmoot/test_chat_session_namespace.py``;
this file keeps the fast, pure-logic + error-path coverage a fake is genuinely
better for. Real objects otherwise — the filter and the rebind behave on the
actual interpreter + handle types.
"""

import base64

import pytest

from fangorn.entmoot.domain.models.sandbox import (
    AllowedModule,
    SandboxConfig,
    SandboxMode,
)
from fangorn.entmoot.infrastructure.sandbox.interpreter import InProcessCodeExecutor
from fangorn.entmoot.infrastructure.sandbox.sdk.workspace_object import WorkspaceObject
from fangorn.entmoot.infrastructure.sandbox.session_key import SessionKey
from fangorn.entmoot.infrastructure.sandbox.session_namespace import (
    SessionNamespaceStore,
    deserialize_variables,
    detach_invokers,
    rebind_handles,
    serialize_carried,
)


class FakeValkey:
    """In-memory string KV with the ValkeyClient surface the store uses."""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.put_ttls: dict[str, int | None] = {}
        self.fail = False  # flip on to simulate Valkey being unreachable
        self.fail_puts = False  # writes fail but deletes still work

    async def get(self, key: str) -> str | None:
        if self.fail:
            raise RuntimeError("valkey down")
        return self.kv.get(key)

    async def put(self, key: str, value: str, ttl: int | None = None) -> None:
        if self.fail or self.fail_puts:
            raise RuntimeError("valkey down")
        self.kv[key] = value
        self.put_ttls[key] = ttl

    async def delete(self, key: str) -> None:
        if self.fail:
            raise RuntimeError("valkey down")
        self.kv.pop(key, None)


def _config() -> SandboxConfig:
    return SandboxConfig(
        mode=SandboxMode.UNRESTRICTED,
        max_execution_time_ms=10_000,
        allowed_modules=[
            AllowedModule(name="json"),
            AllowedModule(name="numpy", alias="np"),
            AllowedModule(name="pandas", alias="pd"),
        ],
    )


def _handle(invoker: object, ds_id: str = "ds-1") -> WorkspaceObject:
    """A valid WorkspaceObject handle bound to a sentinel invoker."""
    return WorkspaceObject.from_result(
        {
            "id": ds_id,
            "structure": "structured",
            "mime_type": "application/x-parquet",
            "table_name": f"t_{ds_id}",
            "title": "Hot",
            "columns": [],
        },
        invoker=invoker,
    )


class _FakeSDK:
    """Stand-in for an injected SDK namespace object."""


class TestSerialization:
    def test_round_trips_plain_values(self):
        variables = {"x": 42, "name": "corridors", "rows": [1, 2, 3]}
        text = serialize_carried(variables)[0]
        assert isinstance(text, str)
        assert deserialize_variables(text) == variables

    def test_is_versioned_base64_text_not_raw_bytes(self):
        # ValkeyClient decodes responses to str, so the payload must be text,
        # and it carries a schema-version prefix over a base64 body.
        text = serialize_carried({"x": 1})[0]
        assert isinstance(text, str)
        version, sep, payload = text.partition(":")
        assert sep == ":" and version.isdigit()
        base64.b64decode(payload)  # body is valid base64 (raises if not)
        assert deserialize_variables(text) == {"x": 1}

    def test_notebook_defined_function_survives_round_trip(self):
        # cloudpickle serialises a notebook-defined helper BY VALUE, so from the
        # agent's perspective the function it wrote last turn is still callable.
        variables = {}
        exec("def helper(x):\n    return x * 2", variables)
        del variables["__builtins__"]  # exec injects this; not user state
        restored = deserialize_variables(serialize_carried(variables)[0])
        assert restored["helper"](21) == 42

    def test_notebook_defined_class_instance_survives(self):
        variables = {}
        exec(
            "class Model:\n    def __init__(self):\n        self.w = 5\nm = Model()",
            variables,
        )
        del variables["__builtins__"]
        restored = deserialize_variables(serialize_carried(variables)[0])
        assert restored["m"].w == 5

    def test_drops_truly_unserialisable_value_keeps_the_rest(self):
        # A live thread lock can't cross a process boundary even with cloudpickle;
        # it's dropped while the rest of the slice persists.
        import threading

        variables = {"good": 42, "lock": threading.Lock(), "also_good": "keep"}
        restored = deserialize_variables(serialize_carried(variables)[0])
        assert restored == {"good": 42, "also_good": "keep"}

    def test_schema_version_mismatch_is_treated_as_miss(self):
        text = serialize_carried({"x": 1})[0]
        # Corrupt the version prefix as a prior-deploy blob would look.
        _, _, payload = text.partition(":")
        assert deserialize_variables(f"999:{payload}") is None

    def test_unversioned_blob_is_treated_as_miss(self):
        assert deserialize_variables(base64.b64encode(b"x").decode()) is None

    def test_none_when_nothing_serializable(self):
        import threading

        # A live lock is irreducibly unserialisable (cloudpickle handles lambdas
        # and closures, so those no longer qualify).
        assert serialize_carried({"bad": threading.Lock()})[0] is None

    def test_none_when_empty(self):
        assert serialize_carried({})[0] is None

    def test_none_when_over_size_cap(self):
        from fangorn.entmoot.infrastructure.sandbox import session_namespace as mod

        # A value that pickles larger than the cap is skipped entirely.
        big = "x" * (mod._DEFAULT_MAX_SERIALIZED_BYTES + 1)
        assert serialize_carried({"blob": big})[0] is None

    def test_max_bytes_override_is_honored(self):
        # A small explicit cap skips an otherwise-fine slice — the config-driven
        # cap threaded from EntmootConfig through the store.
        payload = {"blob": "x" * 4096}
        assert serialize_carried(payload, max_bytes=64)[0] is None
        assert serialize_carried(payload, max_bytes=1_000_000)[0] is not None

    def test_oversize_keeps_what_fits_and_names_the_rest(self):
        variables = {"small": 1, "big": "x" * 10_000, "also_small": "ok"}
        text, not_carried = serialize_carried(variables, max_bytes=2048)
        assert not_carried == ["big"]
        assert deserialize_variables(text) == {"small": 1, "also_small": "ok"}

    def test_under_cap_reports_nothing_not_carried(self):
        text, not_carried = serialize_carried({"x": 1})
        assert not_carried == []
        assert deserialize_variables(text) == {"x": 1}

    def test_dataframe_round_trips(self):
        pd = pytest.importorskip("pandas")
        df = pd.DataFrame({"a": [1, 2, 3]})
        restored = deserialize_variables(serialize_carried({"df": df})[0])
        assert restored["df"].equals(df)

    def test_detached_handle_round_trips(self):
        variables = {"hot": _handle("LIVE")}
        detach_invokers(variables)  # required: a live invoker isn't picklable
        restored = deserialize_variables(serialize_carried(variables)[0])
        assert restored["hot"].id == "ds-1"
        assert restored["hot"]._invoker is None


class TestSnapshotUserVariables:
    def test_excludes_injected_surface(self):
        ex = InProcessCodeExecutor(
            _config(), sdk_namespaces={"data": _FakeSDK(), "ml": _FakeSDK()}
        )
        ex.execute("x = 42")
        ex.execute("frame_name = 'corridors'")
        snap = ex.snapshot_user_variables()
        assert snap == {"x": 42, "frame_name": "corridors"}
        for reserved in ("data", "ml", "np", "pd", "help", "__builtins__"):
            assert reserved not in snap

    def test_empty_when_no_user_vars(self):
        ex = InProcessCodeExecutor(_config(), sdk_namespaces={"data": _FakeSDK()})
        assert ex.snapshot_user_variables() == {}

    def test_is_a_copy_not_the_live_namespace(self):
        ex = InProcessCodeExecutor(_config())
        ex.execute("x = 1")
        snap = ex.snapshot_user_variables()
        snap["x"] = 999
        assert ex.namespace["x"] == 1


class TestHandleRebind:
    def test_detach_then_rebind_top_level(self):
        variables = {"hot": _handle("INV1")}
        detach_invokers(variables)
        assert variables["hot"]._invoker is None
        rebind_handles(variables, "INV2")
        assert variables["hot"]._invoker == "INV2"

    def test_rebind_reaches_nested_handles(self):
        variables = {
            "layers": [_handle("INV1")],
            "by_name": {"hot": _handle("INV1", "ds-2")},
            "scalar": 7,
        }
        detach_invokers(variables)
        assert variables["layers"][0]._invoker is None
        assert variables["by_name"]["hot"]._invoker is None
        rebind_handles(variables, "INV2")
        assert variables["layers"][0]._invoker == "INV2"
        assert variables["by_name"]["hot"]._invoker == "INV2"

    def test_rebind_with_none_invoker_leaves_handles_detached(self):
        variables = {"hot": _handle("INV1")}
        detach_invokers(variables)
        rebind_handles(variables, None)
        assert variables["hot"]._invoker is None

    def test_non_handle_values_untouched(self):
        variables = {"n": 5, "s": "text", "items": [1, 2, 3]}
        detach_invokers(variables)
        rebind_handles(variables, "INV2")
        assert variables == {"n": 5, "s": "text", "items": [1, 2, 3]}

    def test_detach_rebind_reaches_sql_result_frame_handle(self):
        """A sql() result DataFrame carries its handle on ``.attrs['dataset']``.
        The walker must reach it — otherwise a carried frame would cloudpickle a
        live-invoker-bound handle (RLock crash) on snapshot and never rebind on
        seed (a dead loop next turn). This is the !422 coordination fix.
        """
        import pandas as pd

        df = pd.DataFrame({"day": ["d1", "d2"], "n": [10, 20]})
        df.attrs["dataset"] = _handle("INV1", "res-1")
        variables = {"result_df": df}

        detach_invokers(variables)
        assert variables["result_df"].attrs["dataset"]._invoker is None
        rebind_handles(variables, "INV2")
        assert variables["result_df"].attrs["dataset"]._invoker == "INV2"


class TestSessionNamespaceStoreDegradation:
    """Store-level guarantees the integration test can't reach cheaply.

    The happy path (real put/get round-trip, cross-replica rehydrate, session
    isolation) is proven end-to-end against a live cluster + real Valkey in
    ``packages/tests/integration/components/entmoot/test_chat_session_namespace.py``.
    What's kept here is what a live API test CAN'T easily force: Valkey being
    down mid-call, a corrupt/undecodable blob, and the exact TTL argument — all
    load-bearing because they're why a Valkey hiccup degrades to "rebuild this
    turn" rather than failing it.
    """

    @pytest.mark.asyncio
    async def test_valkey_error_on_get_degrades_to_miss(self):
        valkey = FakeValkey()
        store = SessionNamespaceStore(valkey, ttl_s=3600)
        valkey.fail = True
        # Never raises — a turn must proceed (rebuild) when Valkey is down.
        assert (
            await store.get(
                SessionKey(workspace_id="ws", user_id="u1", session_id="s1")
            )
            is None
        )

    @pytest.mark.asyncio
    async def test_valkey_error_on_put_is_swallowed(self):
        valkey = FakeValkey()
        store = SessionNamespaceStore(valkey, ttl_s=3600)
        valkey.fail = True
        await store.put(
            SessionKey(workspace_id="ws", user_id="u1", session_id="s1"), {"x": 1}
        )  # must not raise

    @pytest.mark.asyncio
    async def test_corrupt_blob_degrades_to_miss(self):
        valkey = FakeValkey()
        store = SessionNamespaceStore(valkey, ttl_s=3600)
        valkey.kv[
            SessionNamespaceStore._redis_key(
                SessionKey(workspace_id="ws", user_id="u1", session_id="s1")
            )
        ] = "not-base64!!!"
        assert (
            await store.get(
                SessionKey(workspace_id="ws", user_id="u1", session_id="s1")
            )
            is None
        )

    @pytest.mark.asyncio
    async def test_ttl_is_passed_through(self):
        valkey = FakeValkey()
        store = SessionNamespaceStore(valkey, ttl_s=1800)
        await store.put(
            SessionKey(workspace_id="ws", user_id="u1", session_id="s1"), {"x": 1}
        )
        # TTL refreshed on write so an active session doesn't expire mid-use.
        (stored_key,) = valkey.put_ttls
        assert valkey.put_ttls[stored_key] == 1800

    @pytest.mark.asyncio
    async def test_empty_put_clears_prior(self):
        # A turn ending with no user state must drop any prior slice (so stale
        # state isn't reused) — a pure-logic edge the API test wouldn't isolate.
        store = SessionNamespaceStore(FakeValkey(), ttl_s=3600)
        await store.put(
            SessionKey(workspace_id="ws", user_id="u1", session_id="s1"), {"x": 1}
        )
        await store.put(
            SessionKey(workspace_id="ws", user_id="u1", session_id="s1"), {}
        )
        assert (
            await store.get(
                SessionKey(workspace_id="ws", user_id="u1", session_id="s1")
            )
            is None
        )

    @pytest.mark.asyncio
    async def test_unserialisable_put_does_not_keep_prior_slice(self):
        # Nothing from this turn serialises: the prior slice would be older
        # values under current names, so it is deleted and the names recorded.
        import threading

        store = SessionNamespaceStore(FakeValkey(), ttl_s=3600)
        key = SessionKey(workspace_id="ws", user_id="u1", session_id="s1")
        await store.put(key, {"x": 1})
        await store.put(key, {"bad": threading.Lock()})
        assert await store.get(key) is None
        assert await store.get_not_carried(key) == ["bad"]

    @pytest.mark.asyncio
    async def test_oversize_turn_never_restores_older_values(self):
        # turn 1 small, turn 2 rebinds both names with `df` oversized.
        store = SessionNamespaceStore(FakeValkey(), ttl_s=3600, max_bytes=2048)
        key = SessionKey(workspace_id="ws", user_id="u1", session_id="s1")
        await store.put(key, {"df": "turn1-small", "threshold": 5})
        await store.put(key, {"df": "x" * 10_000, "threshold": 10})
        restored = await store.get(key)
        assert restored == {"threshold": 10}
        assert await store.get_not_carried(key) == ["df"]

    @pytest.mark.asyncio
    async def test_fitting_turn_clears_not_carried_note(self):
        store = SessionNamespaceStore(FakeValkey(), ttl_s=3600, max_bytes=2048)
        key = SessionKey(workspace_id="ws", user_id="u1", session_id="s1")
        await store.put(key, {"df": "x" * 10_000, "t": 1})
        assert await store.get_not_carried(key) == ["df"]
        await store.put(key, {"df": "small", "t": 2})
        assert await store.get_not_carried(key) == []
        assert await store.get(key) == {"df": "small", "t": 2}

    @pytest.mark.asyncio
    async def test_empty_turn_keeps_unrestored_names_recorded(self):
        store = SessionNamespaceStore(FakeValkey(), ttl_s=3600, max_bytes=2048)
        key = SessionKey(workspace_id="ws", user_id="u1", session_id="s1")
        await store.put(key, {"df": "x" * 10_000})
        await store.put(key, {}, prior_not_carried=await store.get_not_carried(key))
        assert await store.get_not_carried(key) == ["df"]
        await store.put(key, {})
        assert await store.get_not_carried(key) == []

    @pytest.mark.asyncio
    async def test_failed_write_clears_stale_not_carried_note(self):
        valkey = FakeValkey()
        store = SessionNamespaceStore(valkey, ttl_s=3600, max_bytes=2048)
        key = SessionKey(workspace_id="ws", user_id="u1", session_id="s1")
        await store.put(key, {"df": "x" * 10_000, "t": 1})
        valkey.fail_puts = True
        await store.put(key, {"t": 2})
        valkey.fail_puts = False
        assert await store.get(key) is None
        assert await store.get_not_carried(key) == []

    @pytest.mark.asyncio
    async def test_failed_write_drops_prior_slice(self):
        valkey = FakeValkey()
        store = SessionNamespaceStore(valkey, ttl_s=3600)
        key = SessionKey(workspace_id="ws", user_id="u1", session_id="s1")
        await store.put(key, {"x": 1})
        valkey.fail_puts = True
        await store.put(key, {"x": 2})
        valkey.fail_puts = False
        assert await store.get(key) is None


class TestEndToEndSeedCycle:
    """snapshot -> detach -> store -> (other replica) get -> rehydrate -> rebind."""

    @pytest.mark.asyncio
    async def test_full_cross_turn_cycle_across_replicas(self):
        valkey = FakeValkey()
        key = SessionKey(workspace_id="ws", user_id="u1", session_id="session-1")

        # --- Turn 1 on replica A: agent builds state; snapshot + persist ---
        replica_a = SessionNamespaceStore(valkey, ttl_s=3600)
        ex1 = InProcessCodeExecutor(_config(), sdk_namespaces={"data": _FakeSDK()})
        ex1.execute("threshold = 5")
        ex1.set_variables({"hot": _handle("INV1")})
        snap = ex1.snapshot_user_variables()
        detach_invokers(snap)
        await replica_a.put(key, snap)

        # --- Turn 2 on a DIFFERENT replica B: rehydrate, rebind, re-seed ---
        replica_b = SessionNamespaceStore(valkey, ttl_s=3600)
        seed = await replica_b.get(key)
        assert seed is not None
        rebind_handles(seed, "INV2")
        ex2 = InProcessCodeExecutor(_config(), sdk_namespaces={"data": _FakeSDK()})
        ex2.set_variables(seed)

        # Prior-turn scalar survived and is usable in new code on replica B.
        result = ex2.execute("print(threshold * 2)")
        assert result.success is True
        assert "10" in result.output
        # The handle carried over and is bound to turn 2's invoker.
        assert ex2.namespace["hot"]._invoker == "INV2"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


class TestASessionsStateIsItsOwners:
    """One user's carried variables never load into another user's turn."""

    @pytest.mark.asyncio
    async def test_a_colleague_on_the_same_chat_id_gets_no_seed(self):
        store = SessionNamespaceStore(FakeValkey(), ttl_s=3600)
        await store.put(
            SessionKey(workspace_id="ws", user_id="owner", session_id="chat-1"),
            {"secret": 42},
        )

        assert (
            await store.get(
                SessionKey(workspace_id="ws", user_id="colleague", session_id="chat-1")
            )
            is None
        )
        assert await store.get(
            SessionKey(workspace_id="ws", user_id="owner", session_id="chat-1")
        ) == {"secret": 42}

    @pytest.mark.asyncio
    async def test_a_colleagues_write_leaves_the_owners_slice_alone(self):
        store = SessionNamespaceStore(FakeValkey(), ttl_s=3600)
        await store.put(
            SessionKey(workspace_id="ws", user_id="owner", session_id="chat-1"),
            {"secret": 42},
        )

        await store.put(
            SessionKey(workspace_id="ws", user_id="colleague", session_id="chat-1"),
            {"secret": "crafted"},
        )

        assert await store.get(
            SessionKey(workspace_id="ws", user_id="owner", session_id="chat-1")
        ) == {"secret": 42}

    def test_an_id_with_a_separator_cannot_reach_another_key(self):
        one = SessionKey(workspace_id="ws", user_id="u1", session_id="a:b")
        other = SessionKey(workspace_id="ws", user_id="u1:a", session_id="b")

        assert SessionNamespaceStore._redis_key(one) != (
            SessionNamespaceStore._redis_key(other)
        )
