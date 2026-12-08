"""Tests for honest timeout, queueing and traceback handling in execute_python."""

from __future__ import annotations

import threading
import time

from fangorn.entmoot.domain.models.sandbox import SandboxConfig
from fangorn.entmoot.infrastructure.sandbox import tool as tool_module
from fangorn.entmoot.infrastructure.sandbox.interpreter import (
    ExecutionResult,
    InProcessCodeExecutor,
    clamp_keeping_error,
)
from fangorn.entmoot.infrastructure.sandbox.tool import create_execute_python_tool


def _fn(tool):
    return getattr(tool, "_tool_func", tool)


def _make(monkeypatch, timeout_ms: int = 300, grace: float = 2.0, executor=None):
    monkeypatch.setattr(tool_module, "_INTERRUPT_GRACE_S", grace)
    config = SandboxConfig.for_data_science(max_execution_time_ms=timeout_ms)
    ex = executor or InProcessCodeExecutor(config=config)
    tool = create_execute_python_tool(config, {}, executor=ex)
    return ex, _fn(tool)


def _run(fn, code: str) -> str:
    return fn(code=code, description="t")


class TestTimeoutInterrupts:
    def test_pure_python_loop_is_stopped(self, monkeypatch):
        ex, fn = _make(monkeypatch)
        out = _run(
            fn,
            "print('before')\nwhile True:\n    x = 1\nprint('never')\n",
        )
        assert "Cell stopped after" in out
        assert "before" in out
        assert "never" not in out
        assert "STILL RUNNING" not in out
        assert "killed" not in out.lower()
        # Variable assigned before the stop stays bound.
        assert ex.namespace["x"] == 1

    def test_stopped_cell_has_no_later_side_effect(self, monkeypatch):
        ex, fn = _make(monkeypatch)
        _run(fn, "n = 0\nwhile True:\n    n += 1\n")
        first = ex.namespace["n"]
        time.sleep(0.2)
        assert ex.namespace["n"] == first

    def test_user_except_exception_cannot_swallow_interrupt(self, monkeypatch):
        ex, fn = _make(monkeypatch)
        out = _run(
            fn,
            "while True:\n"
            "    try:\n"
            "        while True:\n"
            "            pass\n"
            "    except Exception:\n"
            "        pass\n",
        )
        assert "Cell stopped after" in out

    def test_cell_blocked_in_c_code_reported_still_running(self, monkeypatch):
        release = threading.Event()
        ex, fn = _make(monkeypatch, grace=0.2)
        ex.namespace["release"] = release
        out = _run(fn, "print('partial')\nr = release.wait()\nlate = 1")
        try:
            assert "STILL RUNNING" in out
            assert "side effects" in out
            assert "partial" in out
            assert "killed" not in out.lower()
            assert "NOT be assigned" in out
        finally:
            release.set()
        # The pending interrupt fires once the blocking call returns, so the
        # rest of the cell never runs: exactly what the message promises.
        deadline = time.monotonic() + 3
        while ex.namespace.get("r", "unset") == "unset" and time.monotonic() < deadline:
            if _run(fn, "pass") != tool_module._NOT_STARTED_MESSAGE:
                break
            time.sleep(0.05)
        assert "late" not in ex.namespace

    def test_next_cell_after_running_timeout_is_not_falsely_timed_out(
        self, monkeypatch
    ):
        release = threading.Event()
        ex, fn = _make(monkeypatch, grace=0.2)
        ex.namespace["release"] = release
        _run(fn, "release.wait()")
        try:
            out = _run(fn, "print(1+1)")
            assert out == tool_module._NOT_STARTED_MESSAGE
        finally:
            release.set()
        # Once the first cell has finished, normal service resumes.
        deadline = time.monotonic() + 5
        out = ""
        while time.monotonic() < deadline:
            out = _run(fn, "print(1+1)")
            if "NOT started" not in out:
                break
            time.sleep(0.05)
        assert out.strip() == "2"

    def test_next_cell_after_stopped_timeout_runs(self, monkeypatch):
        _, fn = _make(monkeypatch)
        _run(fn, "while True:\n    pass")
        assert _run(fn, "print(1+1)").strip() == "2"


class TestEdgeCases:
    def test_interrupt_on_idle_executor_is_a_noop(self):
        config = SandboxConfig.for_data_science()
        ex = InProcessCodeExecutor(config=config)
        assert ex.interrupt() is False
        assert ex.execute("print('ok')").output.strip() == "ok"

    def test_cell_finishing_inside_grace_is_reported_normally(self, monkeypatch):
        class _Slow:
            def execute(self, code):
                time.sleep(0.5)
                return ExecutionResult(output="finished")

        _, fn = _make(monkeypatch, timeout_ms=300, grace=3.0, executor=_Slow())
        assert _run(fn, "x") == "finished"

    def test_executor_without_interrupt_is_reported_still_running(self, monkeypatch):
        gate = threading.Event()

        class _Plain:
            def execute(self, code):
                gate.wait(5)
                return ExecutionResult(output="late")

        _, fn = _make(monkeypatch, timeout_ms=300, grace=0.2, executor=_Plain())
        try:
            out = _run(fn, "x")
            assert "STILL RUNNING" in out
            assert "may still finish" in out
            assert "NOT be assigned" not in out
        finally:
            gate.set()


class TestQueuedBehindStuckCell:
    def test_cell_stuck_behind_blocker_is_cancelled_not_started(self, monkeypatch):
        from concurrent.futures import ThreadPoolExecutor

        monkeypatch.setattr(tool_module, "_INTERRUPT_GRACE_S", 0.2)
        config = SandboxConfig.for_data_science(max_execution_time_ms=300)
        pool = ThreadPoolExecutor(max_workers=1)
        gate = threading.Event()
        blocker = pool.submit(gate.wait, 10)
        ex = InProcessCodeExecutor(config=config)
        fn = _fn(create_execute_python_tool(config, {}, thread_pool=pool, executor=ex))
        try:
            out = _run(fn, "sentinel = 1")
        finally:
            gate.set()
        blocker.result(timeout=5)
        pool.shutdown(wait=True)
        assert out == tool_module._WAITED_NOT_STARTED_MESSAGE
        assert "sentinel" not in ex.namespace

    def test_concurrent_cells_behind_a_stuck_cell_are_both_refused(self, monkeypatch):
        release = threading.Event()
        ex, fn = _make(monkeypatch, grace=0.2)
        ex.namespace["release"] = release
        _run(fn, "release.wait()")
        barrier = threading.Barrier(2)
        outs: list[str] = []

        def call(name: str) -> None:
            barrier.wait()
            outs.append(_run(fn, f"{name} = 1"))

        threads = [threading.Thread(target=call, args=(n,)) for n in ("p", "q")]
        try:
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)
        finally:
            release.set()
        assert outs == [tool_module._NOT_STARTED_MESSAGE] * 2
        assert "p" not in ex.namespace and "q" not in ex.namespace


class TestClockStartsAtExecution:
    def test_queued_cell_is_not_charged_for_the_wait(self, monkeypatch):
        # A shared single-worker pool is busy for ~0.4s with another job; the
        # cell itself takes ~0.1s, well under the 0.3s... budget of the cell.
        from concurrent.futures import ThreadPoolExecutor

        monkeypatch.setattr(tool_module, "_INTERRUPT_GRACE_S", 2.0)
        config = SandboxConfig.for_data_science(max_execution_time_ms=300)
        pool = ThreadPoolExecutor(max_workers=1)
        gate = threading.Event()
        blocker = pool.submit(gate.wait, 5)
        ex = InProcessCodeExecutor(config=config)
        fn = _fn(create_execute_python_tool(config, {}, thread_pool=pool, executor=ex))
        threading.Timer(0.5, gate.set).start()
        out = _run(fn, "print('ok')")
        blocker.result(timeout=5)
        pool.shutdown()
        assert out.strip() == "ok"


class TestTracebackSurvivesLongOutput:
    def test_keyerror_after_400_prints_is_visible(self, monkeypatch):
        _, fn = _make(monkeypatch, timeout_ms=5000)
        out = _run(
            fn,
            "for i in range(400):\n    print('line number', i)\nd = {}\nd['missing']\n",
        )
        assert "KeyError" in out
        assert "Traceback" in out
        assert "omitted" in out
        assert len(out) < 4000

    def test_interpreter_truncation_keeps_traceback(self):
        config = SandboxConfig.for_data_science()
        config.max_output_size = 200
        result = InProcessCodeExecutor(config=config).execute(
            "print('x' * 1000)\nraise ValueError('boom')"
        )
        assert "ValueError: boom" in result.output

    def test_clamp_keeping_error_short_input_unchanged(self):
        assert clamp_keeping_error("a", "E", 100) == "a\nE"

    def test_clamp_keeping_error_huge_traceback_keeps_last_line(self):
        out = clamp_keeping_error("out", "t" * 500 + "\nKeyError: 'k'", 50)
        assert out.endswith("KeyError: 'k'")
