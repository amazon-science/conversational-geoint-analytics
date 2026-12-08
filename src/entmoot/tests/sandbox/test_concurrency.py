"""Multi-user sandbox concurrency — the acceptance test for isolated stdout.

Chat runs many users' sandboxes at once (the worker processes up to
``worker_concurrency`` jobs in parallel, each with its own executor + thread).
Output capture must be per-execution, never a process-global ``sys.stdout``
swap, or one user's prints leak into another's result. These tests drive real
concurrent ``execute()`` calls and assert perfect isolation.
"""

from __future__ import annotations

import sys
import threading
from concurrent.futures import ThreadPoolExecutor

from fangorn.entmoot.domain.models.sandbox import SandboxConfig, SandboxMode
from fangorn.entmoot.infrastructure.sandbox.interpreter import (
    InProcessCodeExecutor,
    _ThreadRoutingStdout,
)


def _config() -> SandboxConfig:
    return SandboxConfig(mode=SandboxMode.UNRESTRICTED, max_execution_time_ms=10000)


class TestConcurrentStdoutIsolation:
    def test_two_executors_do_not_cross_contaminate(self):
        """Each executor gets only its own output when run concurrently."""
        n = 8
        lines_per = 200
        executors = [InProcessCodeExecutor(config=_config()) for _ in range(n)]

        def run(i: int) -> tuple[int, str]:
            code = f"\nfor _ in range({lines_per}):\n    print('user-{i}')\n"
            return i, executors[i].execute(code).output

        with ThreadPoolExecutor(max_workers=n) as pool:
            results = dict(pool.map(run, range(n)))

        for i in range(n):
            out = results[i]
            # Every line belongs to this user, and there are exactly as many
            # as we printed — no other user's output bled in, none was lost.
            printed = [ln for ln in out.splitlines() if ln]
            assert printed == [f"user-{i}"] * lines_per, (
                f"user-{i} output was contaminated or truncated"
            )

    def test_concurrent_executions_are_isolated_under_contention(self):
        """Interleave short and long runs on a shared pool; each stays clean."""
        executors = [InProcessCodeExecutor(config=_config()) for _ in range(6)]

        def run(i: int) -> tuple[int, str]:
            # Odd users print a lot, even users print once — maximally
            # interleaved so a global swap would obviously cross-contaminate.
            reps = 500 if i % 2 else 1
            code = f"\nfor _ in range({reps}):\n    print('id{i}')\n"
            return i, executors[i].execute(code).output

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = dict(pool.map(run, range(6)))

        for i in range(6):
            reps = 500 if i % 2 else 1
            printed = [ln for ln in results[i].splitlines() if ln]
            assert set(printed) == {f"id{i}"}
            assert len(printed) == reps


class TestStdoutRouterFallthrough:
    def test_real_stdout_restored_outside_capture(self):
        """Threads with no active capture write to the real stdout."""
        exe = InProcessCodeExecutor(config=_config())
        # Trigger router installation via one execute.
        exe.execute("print('warm up')")
        assert isinstance(sys.stdout, _ThreadRoutingStdout)
        # Outside any execute(), a normal print must reach the base stream,
        # not vanish into a stale capture buffer.
        base = sys.stdout._base  # type: ignore[attr-defined]
        marker = "plain-stdout-write"
        base_writes: list[str] = []
        orig_write = base.write
        base.write = lambda s: (base_writes.append(s), orig_write(s))[1]  # type: ignore[assignment]
        try:
            print(marker)
        finally:
            base.write = orig_write  # type: ignore[assignment]
        assert any(marker in w for w in base_writes)

    def test_capture_is_per_thread(self):
        """A capture active on one thread does not affect another thread."""
        exe = InProcessCodeExecutor(config=_config())
        exe.execute("print('install router')")
        router = sys.stdout
        assert isinstance(router, _ThreadRoutingStdout)

        import io

        buf = io.StringIO()
        token = router.push(buf)
        try:
            # This thread now captures to buf.
            print("main-thread-captured")

            other_output: list[str] = []

            def other() -> None:
                # A different thread has no capture pushed → falls through to
                # the base stream, so router routes to base, not buf.
                print("other-thread")
                other_output.append("ran")

            t = threading.Thread(target=other)
            t.start()
            t.join()
        finally:
            router.pop(token)

        captured = buf.getvalue()
        assert "main-thread-captured" in captured
        assert "other-thread" not in captured


class TestFactoryPoolCleanup:
    """SandboxFactory.cleanup() releases pools it created, spares caller pools."""

    def test_cleanup_shuts_down_owned_pool(self):
        from unittest.mock import MagicMock

        from fangorn.entmoot.domain.models.sandbox import SandboxConfig
        from fangorn.entmoot.infrastructure.sandbox.factory import SandboxFactory

        f = SandboxFactory(
            gateway=MagicMock(), loop=MagicMock(), request_context=MagicMock()
        )
        # No thread_pool passed → factory creates + tracks one.
        f.create_execute_python_tool(SandboxConfig(), {})
        assert len(f._owned_pools) == 1
        pool = f._owned_pools[0]
        f.cleanup()
        assert f._owned_pools == []
        # A shut-down pool rejects new work.
        import pytest as _pytest

        with _pytest.raises(RuntimeError):
            pool.submit(lambda: None)

    def test_cleanup_leaves_caller_supplied_pool_untouched(self):
        from concurrent.futures import ThreadPoolExecutor
        from unittest.mock import MagicMock

        from fangorn.entmoot.domain.models.sandbox import SandboxConfig
        from fangorn.entmoot.infrastructure.sandbox.factory import SandboxFactory

        caller_pool = ThreadPoolExecutor(max_workers=1)
        f = SandboxFactory(
            gateway=MagicMock(), loop=MagicMock(), request_context=MagicMock()
        )
        f.create_execute_python_tool(SandboxConfig(), {}, thread_pool=caller_pool)
        assert f._owned_pools == []  # not tracked — caller owns it
        f.cleanup()
        # Still usable — cleanup must not touch it.
        assert caller_pool.submit(lambda: 7).result(timeout=5) == 7
        caller_pool.shutdown(wait=False)
