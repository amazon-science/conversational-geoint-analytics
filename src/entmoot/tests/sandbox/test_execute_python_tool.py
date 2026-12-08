"""Tests for the execute_python @tool wrapper's LLM-facing output budget.

Distinct from the interpreter's 1 MB hard ceiling: this clamp keeps a single
tool result small enough that it doesn't blow the model's context, and — when
it truncates — appends a hint steering toward server-side reduction rather than
printing raw data. A dumped dataframe should never silently flood context.
"""

from __future__ import annotations

import threading

from fangorn.entmoot.domain.models.sandbox import SandboxConfig
from fangorn.entmoot.infrastructure.sandbox import tool as tool_module
from fangorn.entmoot.infrastructure.sandbox.tool import create_execute_python_tool


def _fn(tool):
    return getattr(tool, "_tool_func", tool)


def _config() -> SandboxConfig:
    return SandboxConfig.for_data_science(max_execution_time_ms=5000)


class TestParentLineageStamping:
    """execute_python stamps its Strands tool_use_id onto the SDK invoker for
    the duration of the step, so nested SDK events carry source=<step id>."""

    class _FakeInvoker:
        def __init__(self):
            self.history: list[str | None] = []

        def set_parent_tool_id(self, tool_use_id):
            self.history.append(tool_use_id)

        def bind_cell(self, tool_use_id):
            pass

        def abandon_cell(self, tool_use_id):
            pass

        def take_attached_images(self, tool_use_id):
            return []

    class _FakeToolContext:
        def __init__(self, tool_use_id: str):
            self.tool_use = {"toolUseId": tool_use_id}

    def test_parent_set_then_cleared_around_step(self):
        invoker = self._FakeInvoker()
        tool = create_execute_python_tool(_config(), {}, invoker=invoker)
        out = _fn(tool)(
            code="print('hi')",
            description="step",
            tool_context=self._FakeToolContext("tooluse_XYZ"),
        )
        assert out.strip() == "hi"
        assert invoker.history == ["tooluse_XYZ", None]

    def test_parent_cleared_even_on_code_error(self):
        invoker = self._FakeInvoker()
        tool = create_execute_python_tool(_config(), {}, invoker=invoker)
        _fn(tool)(
            code="1 / 0",
            description="boom",
            tool_context=self._FakeToolContext("tooluse_ERR"),
        )
        assert invoker.history == ["tooluse_ERR", None]

    def test_no_context_no_stamping(self):
        invoker = self._FakeInvoker()
        tool = create_execute_python_tool(_config(), {}, invoker=invoker)
        _fn(tool)(code="print('x')", description="no ctx", tool_context=None)
        assert invoker.history == []

    def test_no_invoker_is_safe(self):
        tool = create_execute_python_tool(_config(), {})
        out = _fn(tool)(
            code="print('ok')",
            description="bare",
            tool_context=self._FakeToolContext("tooluse_A"),
        )
        assert out.strip() == "ok"


class TestOutputClamp:
    def test_small_output_passes_through(self):
        tool = create_execute_python_tool(_config(), {}, max_result_chars=500)
        out = _fn(tool)(code="print('hello')", description="small")
        assert out.strip() == "hello"
        assert "truncated" not in out

    def test_large_output_clamped_with_hint(self):
        tool = create_execute_python_tool(_config(), {}, max_result_chars=200)
        out = _fn(tool)(code="print('x' * 10000)", description="dump")
        # Clamped near the budget (plus the appended hint), nowhere near 10k.
        assert len(out) < 1000
        assert "output truncated" in out
        # The hint names the server-side escape hatch + the persistence property.
        assert "obj.sql" in out
        assert "variables" in out.lower()

    def test_error_output_still_returned(self):
        tool = create_execute_python_tool(_config(), {}, max_result_chars=5000)
        out = _fn(tool)(code="1 / 0", description="boom")
        assert "ZeroDivisionError" in out


class _FakeNamespace:
    """Stands in for an SDK namespace so a cell can reach "the platform"."""

    def fetch(self, *args, **kwargs) -> str:
        return "ok"


class TestIndependentCellSignal:
    """The round-trip emitter compares THIS cell against the PREVIOUS one.

    It read ``state["previous_code"]`` after the ``finally`` had already written
    this cell into it, so every cell was compared against itself — and since every
    name a cell assigns appears in its own source, the check could never be true
    and the rate it feeds was always zero.

    Driven through ``execute_python`` twice rather than calling
    ``_is_independent_sdk_cell`` directly, because that ordering is the whole
    defect and a direct call cannot see it.
    """

    def _emitted(self, monkeypatch, *cells: str) -> int:
        seen: list[str] = []
        original = tool_module.logger.info

        def record(message, *args, **kwargs):
            seen.append(str(message))
            return original(message, *args, **kwargs)

        monkeypatch.setattr(tool_module.logger, "info", record)
        tool = create_execute_python_tool(_config(), {"data": _FakeNamespace()})
        for code in cells:
            out = _fn(tool)(code=code, description="cell")
            assert "Error" not in out, out
        return sum(
            1 for message in seen if "independent consecutive SDK cell" in message
        )

    def test_two_unrelated_sdk_cells_are_flagged(self, monkeypatch):
        assert (
            self._emitted(
                monkeypatch,
                "airports = data.fetch('airports')",
                "highways = data.fetch('highways')",
            )
            == 1
        )

    def test_a_cell_using_the_previous_result_is_not_flagged(self, monkeypatch):
        """The legitimate reason to split a cell must stay silent."""
        assert (
            self._emitted(
                monkeypatch,
                "airports = data.fetch('airports')",
                "nearby = data.fetch(airports)",
            )
            == 0
        )

    def test_the_first_cell_alone_is_never_flagged(self, monkeypatch):
        """Nothing precedes it, so there is no round-trip to have avoided."""
        assert self._emitted(monkeypatch, "airports = data.fetch('airports')") == 0

    def test_an_overlapping_cell_still_sees_its_predecessor(self, monkeypatch):
        """Strands runs two ``execute_python`` uses in one response on separate
        threads, so the second can start while the first is still executing.

        Recording the predecessor only once the first cell FINISHES leaves that
        whole execution as a window in which the second reads an empty slot and
        counts as having no predecessor — the rate silently under-counts in
        exactly the long-running cells most likely to overlap. Claiming the slot
        before running closes it.
        """
        seen: list[str] = []
        original = tool_module.logger.info

        def record(message, *args, **kwargs):
            seen.append(str(message))
            return original(message, *args, **kwargs)

        monkeypatch.setattr(tool_module.logger, "info", record)
        tool = create_execute_python_tool(_config(), {"data": _FakeNamespace()})
        call = _fn(tool)
        slow_cell_entered = threading.Event()

        def slow() -> None:
            slow_cell_entered.set()
            call(
                code=("import time\ntime.sleep(0.4)\nslow = data.fetch('slow')\n"),
                description="slow cell",
            )

        thread = threading.Thread(target=slow)
        thread.start()
        slow_cell_entered.wait(timeout=5)
        # Lands while the first cell is mid-execution, which is the window.
        call(code="other = data.fetch('other')", description="overlapping cell")
        thread.join(timeout=10)

        assert any("independent consecutive SDK cell" in m for m in seen), (
            "the overlapping cell saw an empty predecessor slot, so a real "
            "round trip went uncounted"
        )
