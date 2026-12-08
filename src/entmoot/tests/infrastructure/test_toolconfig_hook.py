"""Tests for ToolConfigSizeHook.

Guards the peak/summary accessors and the invariant that telemetry never breaks
the agent loop: a measurement failure in the before-model-call callback is
swallowed and leaves the call series untouched.
"""

from __future__ import annotations

from types import SimpleNamespace

from fangorn.entmoot.infrastructure.observability import toolconfig_hook as hook_module
from fangorn.entmoot.infrastructure.observability.toolconfig import ToolConfigReport
from fangorn.entmoot.infrastructure.observability.toolconfig_hook import (
    ATTR_CONTEXT_PRESSURE,
    ATTR_PEAK_PROJECTED_TOKENS,
    ATTR_PROJECTED_INPUT_TOKENS,
    ToolConfigSizeHook,
)


def _report(total: int, count: int) -> ToolConfigReport:
    return ToolConfigReport(
        tokenizer="heuristic",
        tool_count=count,
        total_tokens=total,
        context_window=200_000,
    )


class TestPeaksAndSummary:
    def test_empty_hook_defaults(self):
        hook = ToolConfigSizeHook(execution_id="e1")
        assert hook.peak_tokens == 0
        assert hook.peak_tool_count == 0
        summary = hook.summary()
        assert summary["toolconfig_tokenizer"] == "n/a"
        assert summary["toolconfig_model_calls"] == 0

    def test_peaks_are_max_over_calls(self):
        hook = ToolConfigSizeHook()
        hook.calls.append(_report(100, 5))
        hook.calls.append(_report(250, 9))
        assert hook.peak_tokens == 250
        assert hook.peak_tool_count == 9
        assert hook.summary()["toolconfig_model_calls"] == 2


class TestCallbackNeverBreaksLoop:
    def test_measurement_exception_is_swallowed(self):
        hook = ToolConfigSizeHook()

        class _BadAgent:
            @property
            def tool_registry(self):
                raise RuntimeError("registry exploded")

        event = SimpleNamespace(agent=_BadAgent(), projected_input_tokens=None)
        # Must not raise, and must not record a call.
        hook._on_before_model_call(event)
        assert hook.calls == []
        assert hook.peak_tokens == 0


class TestNativeInputTokens:
    """The after-call path records the model's own reported prompt size."""

    @staticmethod
    def _after_event(input_tokens: int | None):
        metrics = SimpleNamespace(latest_context_size=input_tokens)
        agent = SimpleNamespace(event_loop_metrics=metrics)
        return SimpleNamespace(agent=agent)

    def test_records_native_input_tokens_paired_with_call(self):
        hook = ToolConfigSizeHook()
        hook.calls.append(_report(4000, 12))  # simulate a before-call measurement

        hook._on_after_model_call(self._after_event(150_000))

        assert hook.native_input_tokens == [150_000]
        assert hook.peak_input_tokens == 150_000
        assert hook.summary()["peak_input_tokens"] == 150_000

    def test_peak_is_max_over_calls(self):
        hook = ToolConfigSizeHook()
        hook.calls.append(_report(4000, 12))
        hook._on_after_model_call(self._after_event(120_000))
        hook.calls.append(_report(4200, 13))
        hook._on_after_model_call(self._after_event(90_000))
        assert hook.peak_input_tokens == 120_000

    def test_missing_metrics_is_ignored(self):
        hook = ToolConfigSizeHook()
        hook.calls.append(_report(4000, 12))
        hook._on_after_model_call(self._after_event(None))
        assert hook.native_input_tokens == []
        assert hook.peak_input_tokens == 0


class TestContextPressure:
    """The projected-context signal, which nothing consumes as a stop yet.

    These pin the arithmetic so the signal is trustworthy whenever a caller does
    start bounding on it.
    """

    @staticmethod
    def _before_event(projected):
        """A before-model-call event whose measurement succeeds."""

        class _Agent:
            tool_registry = SimpleNamespace(get_all_tools_config=lambda: {})

        return SimpleNamespace(agent=_Agent(), projected_input_tokens=projected)

    def test_no_window_yields_zero_not_a_zero_division(self):
        hook = ToolConfigSizeHook(context_window=0)
        hook.peak_projected_tokens = 50_000

        assert hook.context_pressure == 0.0

    def test_pressure_is_the_ratio_to_the_window(self):
        hook = ToolConfigSizeHook(context_window=200_000)
        hook.peak_projected_tokens = 50_000

        assert hook.context_pressure == 0.25

    def test_one_point_zero_means_the_window_is_projected_full(self):
        hook = ToolConfigSizeHook(context_window=200_000)
        hook.peak_projected_tokens = 200_000

        assert hook.context_pressure == 1.0

    def test_pressure_can_exceed_one(self):
        """A projection past the window must not be clamped — that IS the signal."""
        hook = ToolConfigSizeHook(context_window=100_000)
        hook.peak_projected_tokens = 150_000

        assert hook.context_pressure == 1.5

    def test_the_span_carries_the_pressure_even_on_a_call_without_one(
        self, monkeypatch
    ):
        """The peak is monotonic hook state, known on every call.

        Emitting it only when THIS call reported a projection leaves an operator
        filtering or max-ing on `fangorn.prompt.context_pressure` looking at gaps
        rather than the peak so far — which is the reason it is on the span.
        """
        recorded: dict[str, object] = {}

        class _Span:
            @staticmethod
            def is_recording() -> bool:
                return True

            @staticmethod
            def set_attribute(key, value) -> None:
                recorded[key] = value

        monkeypatch.setattr(
            hook_module.trace, "get_current_span", lambda: _Span(), raising=False
        )
        hook = ToolConfigSizeHook(context_window=200_000)

        hook._on_before_model_call(self._before_event(100_000))
        recorded.clear()
        hook._on_before_model_call(self._before_event(None))

        assert recorded[ATTR_CONTEXT_PRESSURE] == 0.5
        assert recorded[ATTR_PEAK_PROJECTED_TOKENS] == 100_000
        assert ATTR_PROJECTED_INPUT_TOKENS not in recorded

    def test_peak_is_the_max_across_calls_not_the_last(self):
        hook = ToolConfigSizeHook(context_window=200_000)

        for projected in (10_000, 90_000, 40_000):
            hook._on_before_model_call(self._before_event(projected))

        assert hook.peak_projected_tokens == 90_000
        assert hook.context_pressure == 0.45

    def test_a_missing_projection_never_lowers_the_peak(self):
        """Strands does not always supply it, and a later call may omit it — an
        absent projection must not erase what an earlier call measured."""
        hook = ToolConfigSizeHook(context_window=200_000)

        hook._on_before_model_call(self._before_event(80_000))
        hook._on_before_model_call(self._before_event(None))
        hook._on_before_model_call(self._before_event(0))

        assert hook.peak_projected_tokens == 80_000
        assert hook.context_pressure == 0.4
        # The call series still records every call, projection or not.
        assert len(hook.calls) == 3

    def test_a_measurement_failure_records_no_projection(self):
        """The projection is read after the measurement, so a failure skips it."""
        hook = ToolConfigSizeHook(context_window=200_000)

        class _BadAgent:
            @property
            def tool_registry(self):
                raise RuntimeError("registry exploded")

        hook._on_before_model_call(
            SimpleNamespace(agent=_BadAgent(), projected_input_tokens=99_000)
        )

        assert hook.peak_projected_tokens == 0
        assert hook.context_pressure == 0.0
