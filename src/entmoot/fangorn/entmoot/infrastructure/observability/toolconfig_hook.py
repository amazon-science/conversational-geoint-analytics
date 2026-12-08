"""Strands hook that records ``toolConfig`` size on every model call.

Registered on a chat agent, this hook fires before each Bedrock Converse
invocation and estimates how many tokens the tool schemas occupy — the
per-tool slice Bedrock's ``usage`` never breaks out (it reports only the
*total* prompt). After each call it reads the model's own returned input
token count (Strands' ``event_loop_metrics.latest_context_size``, sourced
from the Bedrock ``usage`` block) and uses that native figure — not an
estimate — as the authoritative prompt total. The estimated tool-schema
cost is then expressed as a share of that real, LLM-reported prompt.

It attaches both figures to the active OTEL span, logs them, and tracks
the per-call series plus the session peak so the executor can attach a
summary to the terminal event if it wants.

The per-tool measurement reuses the pure counting core in
:mod:`fangorn.entmoot.infrastructure.observability.toolconfig`, so the offline
CLI and this live hook always agree on how a spec is counted.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from opentelemetry import trace
from strands.hooks.events import AfterModelCallEvent, BeforeModelCallEvent

from fangorn.entmoot.infrastructure.observability.toolconfig import (
    DEFAULT_CONTEXT_WINDOW,
    ToolConfigReport,
    measure_agent_toolconfig,
)
from fangorn.heartwood.logging import logger

if TYPE_CHECKING:
    from strands.hooks.registry import HookRegistry

ATTR_TOOLCONFIG_TOKENS = "fangorn.toolconfig.tokens"
ATTR_TOOLCONFIG_TOOL_COUNT = "fangorn.toolconfig.tool_count"
ATTR_TOOLCONFIG_FRACTION = "fangorn.toolconfig.window_fraction"
ATTR_TOOLCONFIG_TOKENIZER = "fangorn.toolconfig.tokenizer"
ATTR_PROJECTED_INPUT_TOKENS = "fangorn.prompt.projected_input_tokens"
ATTR_PEAK_PROJECTED_TOKENS = "fangorn.prompt.peak_projected_input_tokens"
ATTR_CONTEXT_PRESSURE = "fangorn.prompt.context_pressure"
# Native input-token count reported by the model (Bedrock ``usage``), as
# opposed to the pre-call projection above.
ATTR_NATIVE_INPUT_TOKENS = "fangorn.prompt.input_tokens"


class ToolConfigSizeHook:
    """Records toolConfig token cost per model invocation.

    Implements the Strands ``HookProvider`` protocol. Construct one per
    execution and pass it in ``Agent(hooks=[...])``.

    Attributes:
        execution_id: Correlates log lines and spans to the execution.
        context_window: Model window used for the fraction calculation.
        calls: One :class:`ToolConfigReport` per model invocation, in order.
    """

    def __init__(
        self,
        execution_id: str | None = None,
        context_window: int = DEFAULT_CONTEXT_WINDOW,
    ) -> None:
        self.execution_id = execution_id
        self.context_window = context_window
        self.calls: list[ToolConfigReport] = []
        # Native input-token count the model reported for each call, paired by
        # index with ``calls``. Populated after the call from Bedrock ``usage``.
        self.native_input_tokens: list[int] = []
        self.peak_projected_tokens = 0

    @property
    def context_pressure(self) -> float:
        """Peak projected prompt as a fraction of the model's context window.

        1.0 means the next call is projected to fill the window. Reported on the
        span and in :meth:`summary`, but nothing STOPS a turn on it yet — the
        total-call ceiling is still the backstop. Exposed so a future bound can
        stop for the reason that is actually true (running out of context) rather
        than for exceeding an arbitrary call count, and so an operator
        investigating a filled window has the figure without re-aggregating
        per-call attributes across a trace.
        """
        if not self.context_window:
            return 0.0
        return self.peak_projected_tokens / self.context_window

    def register_hooks(self, registry: HookRegistry) -> None:
        """Register the before/after-model-call callbacks."""
        registry.add_callback(BeforeModelCallEvent, self._on_before_model_call)
        registry.add_callback(AfterModelCallEvent, self._on_after_model_call)

    def _on_before_model_call(self, event: BeforeModelCallEvent) -> None:
        """Measure the toolConfig about to be sent and emit it."""
        try:
            report = measure_agent_toolconfig(
                event.agent, context_window=self.context_window
            )
        except Exception as exc:  # never break the agent loop over telemetry
            logger.debug(f"ToolConfigSizeHook measurement failed: {exc}")
            return

        self.calls.append(report)
        projected = getattr(event, "projected_input_tokens", None)
        if projected:
            self.peak_projected_tokens = max(self.peak_projected_tokens, int(projected))

        span = trace.get_current_span()
        if span is not None and span.is_recording():
            span.set_attribute(ATTR_TOOLCONFIG_TOKENS, report.total_tokens)
            span.set_attribute(ATTR_TOOLCONFIG_TOOL_COUNT, report.tool_count)
            span.set_attribute(
                ATTR_TOOLCONFIG_FRACTION, round(report.window_fraction, 4)
            )
            span.set_attribute(ATTR_TOOLCONFIG_TOKENIZER, report.tokenizer)
            if projected:
                span.set_attribute(ATTR_PROJECTED_INPUT_TOKENS, int(projected))
            # Carried forward, not per-call: Strands does not always supply a
            # projection, so gating these on one makes an operator filtering or
            # max-ing on pressure see gaps instead of the peak so far.
            if self.peak_projected_tokens:
                span.set_attribute(
                    ATTR_PEAK_PROJECTED_TOKENS, self.peak_projected_tokens
                )
                span.set_attribute(
                    ATTR_CONTEXT_PRESSURE, round(self.context_pressure, 4)
                )

        # Share of the projected prompt that is tool schemas, when available.
        # The native per-call total lands in _on_after_model_call once the model
        # returns; the projection is the only figure available pre-call.
        schema_share = (
            f", ~{report.total_tokens / projected:.0%} of projected prompt"
            if projected
            else ""
        )
        logger.info(
            f"toolConfig: {report.tool_count} tools · ~{report.total_tokens:,} tokens "
            f"({report.window_fraction:.1%} of window{schema_share})",
            execution_id=self.execution_id,
            toolconfig_tokens=report.total_tokens,
            tool_count=report.tool_count,
            projected_input_tokens=int(projected) if projected else None,
            tokenizer=report.tokenizer,
        )

    def _on_after_model_call(self, event: AfterModelCallEvent) -> None:
        """Record the model's own reported input-token count for this call.

        ``event_loop_metrics.latest_context_size`` is the ``inputTokens`` value
        from the most recent Bedrock ``usage`` block — the authoritative,
        model-tokenized prompt size. We pair it with the toolConfig estimate so
        the estimated schema cost is reported as a share of a real total rather
        than of another estimate.
        """
        native_input = self._latest_native_input_tokens(event)
        if native_input is None:
            return

        # Align with the report recorded in the matching before-call. If the
        # before-call measurement was skipped (e.g. exception), skip pairing.
        if len(self.native_input_tokens) >= len(self.calls):
            return
        self.native_input_tokens.append(native_input)
        report = self.calls[-1]

        span = trace.get_current_span()
        if span is not None and span.is_recording():
            span.set_attribute(ATTR_NATIVE_INPUT_TOKENS, native_input)

        share = (
            f", ~{report.total_tokens / native_input:.0%} of prompt"
            if native_input
            else ""
        )
        logger.info(
            f"prompt: {native_input:,} input tokens (model-reported){share}",
            execution_id=self.execution_id,
            input_tokens=native_input,
            toolconfig_tokens=report.total_tokens,
        )

    @staticmethod
    def _latest_native_input_tokens(event: AfterModelCallEvent) -> int | None:
        """Read the model-reported input tokens for the most recent call."""
        agent = getattr(event, "agent", None)
        metrics = getattr(agent, "event_loop_metrics", None)
        if metrics is None:
            return None
        try:
            value = metrics.latest_context_size
        except Exception:  # never break the loop over telemetry
            return None
        return int(value) if value else None

    @property
    def peak_tokens(self) -> int:
        """Largest toolConfig token count observed this execution."""
        return max((c.total_tokens for c in self.calls), default=0)

    @property
    def peak_tool_count(self) -> int:
        """Largest tool count observed this execution."""
        return max((c.tool_count for c in self.calls), default=0)

    @property
    def peak_input_tokens(self) -> int:
        """Largest model-reported prompt (input) size observed this execution."""
        return max(self.native_input_tokens, default=0)

    def summary(self) -> dict[str, int | str]:
        """Compact summary suitable for terminal-event metadata."""
        return {
            "toolconfig_peak_tokens": self.peak_tokens,
            "toolconfig_peak_tool_count": self.peak_tool_count,
            "toolconfig_model_calls": len(self.calls),
            "toolconfig_tokenizer": self.calls[0].tokenizer if self.calls else "n/a",
            # Native, model-reported peak prompt size (authoritative total).
            "peak_input_tokens": self.peak_input_tokens,
            "peak_projected_input_tokens": self.peak_projected_tokens,
            "context_pressure": round(self.context_pressure, 4),
        }
