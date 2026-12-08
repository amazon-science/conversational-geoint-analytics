"""Strands HookProvider for eval telemetry capture.

Captures timing, token usage, and tool call metadata during agent
invocations for evaluation purposes.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from strands.hooks.events import AfterInvocationEvent, BeforeInvocationEvent
    from strands.hooks.registry import HookRegistry


class InvocationMetrics(BaseModel):
    """Metrics captured from a single agent invocation."""

    start_time_ms: float = 0.0
    end_time_ms: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    tool_names: list[str] = Field(default_factory=list)
    error: str | None = None

    @property
    def duration_ms(self) -> int:
        return int(self.end_time_ms - self.start_time_ms)


class EvalTelemetryHook:
    """Captures eval metadata during Strands agent invocations.

    Implements the Strands HookProvider protocol. Register this hook
    when constructing agents for evaluation.
    """

    def __init__(self, run_id: str, scenario_id: str) -> None:
        self.run_id = run_id
        self.scenario_id = scenario_id
        self.invocations: list[InvocationMetrics] = []
        self._current: InvocationMetrics | None = None

    def register_hooks(self, registry: HookRegistry) -> None:
        """Register lifecycle callbacks."""
        from strands.hooks.events import AfterInvocationEvent, BeforeInvocationEvent

        registry.add_callback(BeforeInvocationEvent, self._on_before)
        registry.add_callback(AfterInvocationEvent, self._on_after)

    def _on_before(self, event: BeforeInvocationEvent) -> None:
        """Record invocation start time."""
        self._current = InvocationMetrics(
            start_time_ms=time.time() * 1000,
        )

    def _on_after(self, event: AfterInvocationEvent) -> None:
        """Capture invocation metrics from the event."""
        if self._current is None:
            return

        self._current.end_time_ms = time.time() * 1000

        # Extract usage from the event's metrics if available
        metrics = getattr(event, "metrics", None)
        if metrics:
            self._current.input_tokens = getattr(metrics, "input_tokens", 0)
            self._current.output_tokens = getattr(metrics, "output_tokens", 0)

        # Extract tool calls from invocation state
        invocation_state = getattr(event, "invocation_state", {})
        tool_results = invocation_state.get("tool_results", [])
        for result in tool_results:
            name = result.get("name", "unknown")
            self._current.tool_names.append(name)
            self._current.tool_calls.append({
                "name": name,
                "input": result.get("input", {}),
            })

        self.invocations.append(self._current)
        self._current = None

    @property
    def total_input_tokens(self) -> int:
        return sum(inv.input_tokens for inv in self.invocations)

    @property
    def total_output_tokens(self) -> int:
        return sum(inv.output_tokens for inv in self.invocations)

    @property
    def total_duration_ms(self) -> int:
        return sum(inv.duration_ms for inv in self.invocations)

    @property
    def all_tool_names(self) -> list[str]:
        names: list[str] = []
        for inv in self.invocations:
            names.extend(inv.tool_names)
        return names

    @property
    def all_tool_calls(self) -> list[dict[str, Any]]:
        calls: list[dict[str, Any]] = []
        for inv in self.invocations:
            calls.extend(inv.tool_calls)
        return calls
