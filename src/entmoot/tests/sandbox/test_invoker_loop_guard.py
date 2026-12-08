"""Regression: the SDK invoker's sync→async bridge must never be entered from
the event-loop thread itself.

``SDKToolInvoker`` bridges sync sandbox code to the async gateway via
``asyncio.run_coroutine_threadsafe(coro, self._loop).result()`` — valid only
from a thread OTHER than the one driving ``self._loop``. Called on the loop
thread, ``.result()`` parks the very thread that must run ``coro`` → a
self-deadlock that only unwedges at the (300s) timeout, with the coroutine
never starting. This bit chat ``spawn`` (#582/404): ``describe_namespaces`` ran
``dir(data.sources/capabilities)`` — which forces a live enumerate through this
bridge — while building a spawned worker's prompt ON the loop thread.

The guard turns that silent multi-minute hang into an immediate, located error.
These tests pin both halves: on the loop thread → raises fast; off it → works.
"""

from __future__ import annotations

import asyncio
import threading
import time

import pytest

from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    SDKToolInvoker,
    run_on_loop,
)
from fangorn.heartwood.models import (
    PaginatedResponse,
    ServerRegistration,
    ToolDefinition,
    ToolSearchResult,
    TransportType,
)


def _search_result(tool_group: str = "data-layers") -> ToolSearchResult:
    return ToolSearchResult(
        tool=ToolDefinition(
            name="RunSQLQuery",
            server_id="roots-platform-analytics",
            description="Run a SQL query.",
            input_schema={"type": "object"},
        ),
        server=ServerRegistration(
            id="roots-platform-analytics",
            name="roots-platform-analytics",
            endpoint="http://x",
            transport=TransportType.STREAMABLE_HTTP,
            tool_group=tool_group,
        ),
        relevance_score=0.5,
    )


class _FakeGateway:
    """Gateway whose search/enumerate would succeed IF the coroutine ever runs.

    The point of the on-loop test is that it must NOT run — the guard fires
    before scheduling — so a call reaching here on the loop-thread path is a bug.
    """

    async def search_tools(self, **_kw) -> list[ToolSearchResult]:
        return [_search_result()]

    async def search_tools_page(self, **_kw) -> PaginatedResponse[ToolSearchResult]:
        return PaginatedResponse[ToolSearchResult](items=[_search_result()])

    async def enumerate_tools(self, **_kw) -> list[ToolSearchResult]:
        return [_search_result()]

    async def invoke_tool(self, **_kw):  # pragma: no cover - not exercised here
        raise AssertionError("invoke_tool should not run in these tests")


class _RunningLoop:
    """A real event loop running in a background thread."""

    def __enter__(self) -> asyncio.AbstractEventLoop:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()
        return self._loop

    def __exit__(self, *exc) -> None:
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)
        self._loop.close()


class TestBridgeOffLoopThread:
    """The normal, safe path: a worker thread drives the bridge; the loop runs
    the coroutine. Both search and describe round-trip."""

    def test_search_group_works_off_loop(self):
        with _RunningLoop() as loop:
            inv = SDKToolInvoker(gateway=_FakeGateway(), loop=loop, timeout=5.0)
            # Called from the test's own (non-loop) thread — the real sandbox case.
            results = inv.search_group("sql", "data-layers", limit=5)
        assert [r.tool.name for r in results] == ["RunSQLQuery"]

    def test_describe_works_off_loop(self):
        with _RunningLoop() as loop:
            inv = SDKToolInvoker(gateway=_FakeGateway(), loop=loop, timeout=5.0)
            described = inv.describe("roots-platform-analytics_RunSQLQuery")
        assert described["qualified_name"] == "roots-platform-analytics_RunSQLQuery"


class TestBridgeOnLoopThreadRaisesFast:
    """The deadlock case: entering the bridge FROM the loop thread must raise
    immediately (a RuntimeError naming the misuse), not block to the timeout."""

    def test_enumerate_on_loop_thread_raises_not_hangs(self):
        with _RunningLoop() as loop:
            # A large timeout: if the guard were absent this would hang that long,
            # so the test would time out instead of asserting. The guard makes it
            # return (raise) immediately regardless.
            inv = SDKToolInvoker(gateway=_FakeGateway(), loop=loop, timeout=300.0)

            async def _call_on_loop() -> BaseException | None:
                # Runs ON the loop thread — exactly the spawn-prompt situation.
                try:
                    inv.search_group("q", "capabilities", limit=5)
                except BaseException as exc:  # noqa: BLE001 - capture for assert
                    return exc
                return None

            fut = asyncio.run_coroutine_threadsafe(_call_on_loop(), loop)
            # Well under the 300s bridge timeout: proves it raised, not hung.
            err = fut.result(timeout=10.0)

        assert isinstance(err, RuntimeError)
        assert "event-loop thread" in str(err)

    def test_invoke_on_loop_thread_raises_not_hangs(self):
        with _RunningLoop() as loop:
            inv = SDKToolInvoker(gateway=_FakeGateway(), loop=loop, timeout=300.0)

            async def _call_on_loop() -> BaseException | None:
                try:
                    inv.invoke(
                        "roots-platform-analytics_RunSQLQuery", {"sql_query": "x"}
                    )
                except BaseException as exc:  # noqa: BLE001
                    return exc
                return None

            err = asyncio.run_coroutine_threadsafe(_call_on_loop(), loop).result(
                timeout=10.0
            )

        assert isinstance(err, RuntimeError)
        assert "event-loop thread" in str(err)


@pytest.mark.parametrize("bad_scope_set", [frozenset(), frozenset({"nonexistent"})])
def test_describe_scoped_catalog_empty_for_no_registry_scopes(bad_scope_set):
    """describe_scoped_catalog degrades to empty (never raises) for unknown/empty
    scopes — it must be a safe, side-effect-free string build on any thread."""
    from fangorn.entmoot.infrastructure.sandbox.sdk_registry import (
        describe_scoped_catalog,
    )

    assert describe_scoped_catalog(bad_scope_set) == ""


def test_describe_scoped_catalog_describes_without_enumeration():
    """The bare catalogue lists method signatures for real scopes without ever
    touching a gateway — so it is safe to build on the event-loop thread (the
    spawn-prompt path). Building it inside a running loop must not raise."""
    from fangorn.entmoot.infrastructure.sandbox.sdk_registry import (
        describe_scoped_catalog,
    )

    async def _build_on_loop() -> str:
        # capabilities/data are the introspectable namespaces whose live dir()
        # would hit the bridge; the bare catalogue must NOT.
        return describe_scoped_catalog(frozenset({"data", "capabilities", "analytics"}))

    ref = asyncio.run(_build_on_loop())
    # Non-empty and mentions a known namespace method — proves it introspected
    # signatures, with no invoker and no enumeration.
    assert "analytics" in ref


class TestRunOnLoop:
    """The shared bridge behind ``_emit``, lineage and the notes board."""

    def test_timeout_cancels_the_scheduled_coroutine(self):
        cancelled = threading.Event()

        async def _hang() -> None:
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        with _RunningLoop() as loop:
            with pytest.raises(TimeoutError):
                run_on_loop(loop, _hang(), timeout=0.05, operation="test")
            # The hung coroutine must not keep running after the caller gave up.
            assert cancelled.wait(timeout=2.0)

    def test_refuses_a_closed_loop(self):
        loop = asyncio.new_event_loop()
        loop.close()

        async def _never() -> None:  # pragma: no cover - must not run
            raise AssertionError("ran on a closed loop")

        with pytest.raises(RuntimeError, match="event loop has closed"):
            run_on_loop(loop, _never(), timeout=1.0, operation="test")

    def test_refuses_the_loop_thread(self):
        with _RunningLoop() as loop:

            async def _call_on_loop() -> BaseException | None:
                try:
                    run_on_loop(loop, asyncio.sleep(0), timeout=300.0, operation="t")
                except BaseException as exc:  # noqa: BLE001
                    return exc
                return None

            err = asyncio.run_coroutine_threadsafe(_call_on_loop(), loop).result(
                timeout=10.0
            )

        assert isinstance(err, RuntimeError)
        assert "event-loop thread" in str(err)


class TestEmitOnLoopThread:
    def test_emit_on_loop_thread_returns_without_blocking(self):
        """Best-effort publish must not park the loop thread for its timeout."""
        published: list[object] = []

        async def _publish(event) -> None:
            published.append(event)

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(
                gateway=_FakeGateway(), loop=loop, timeout=300.0, publish=_publish
            )

            async def _call_on_loop() -> float:
                start = time.monotonic()
                inv.publish_status("working")
                return time.monotonic() - start

            elapsed = asyncio.run_coroutine_threadsafe(_call_on_loop(), loop).result(
                timeout=10.0
            )

        assert elapsed < 1.0
        assert published == []


class TestInvokerBridgesUseRunOnLoop:
    """``invoke`` and the gateway searches share ``run_on_loop``'s refusals."""

    def test_invoke_on_a_closed_loop_raises_the_closed_loop_error(self):
        loop = asyncio.new_event_loop()
        loop.close()
        inv = SDKToolInvoker(gateway=_FakeGateway(), loop=loop, timeout=5.0)

        with pytest.raises(RuntimeError, match="event loop has closed"):
            inv.invoke("roots-platform-analytics_RunSQLQuery", {"sql_query": "x"})

    def test_search_on_a_closed_loop_raises_the_closed_loop_error(self):
        loop = asyncio.new_event_loop()
        loop.close()
        inv = SDKToolInvoker(gateway=_FakeGateway(), loop=loop, timeout=5.0)

        with pytest.raises(RuntimeError, match="event loop has closed"):
            inv.search_group("sql", "data-layers", limit=5)

    def test_on_loop_refusal_is_not_logged_as_a_tool_failure(self):
        with _RunningLoop() as loop:
            inv = SDKToolInvoker(gateway=_FakeGateway(), loop=loop, timeout=300.0)

            async def _call_on_loop() -> BaseException | None:
                try:
                    inv.invoke(
                        "roots-platform-analytics_RunSQLQuery", {"sql_query": "x"}
                    )
                except BaseException as exc:  # noqa: BLE001
                    return exc
                return None

            err = asyncio.run_coroutine_threadsafe(_call_on_loop(), loop).result(
                timeout=10.0
            )

        assert isinstance(err, RuntimeError)
        assert not str(err).startswith("SDK tool failed")
        assert inv.drain_call_log() == []

    def test_invoke_timeout_cancels_the_hung_tool_call(self):
        cancelled = threading.Event()

        class _HangingGateway(_FakeGateway):
            async def invoke_tool(self, **_kw):
                try:
                    await asyncio.sleep(60)
                except asyncio.CancelledError:
                    cancelled.set()
                    raise

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(gateway=_HangingGateway(), loop=loop, timeout=0.05)
            with pytest.raises(TimeoutError, match="SDK tool timed out"):
                inv.invoke("roots-platform-analytics_RunSQLQuery", {"sql_query": "x"})
            assert cancelled.wait(timeout=2.0)
