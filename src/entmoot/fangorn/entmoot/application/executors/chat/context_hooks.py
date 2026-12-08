"""Observability hook for context window degradation.

Logs when the conversation manager trims or truncates messages,
providing visibility into degraded operation rather than silent loss.
"""

from __future__ import annotations

import json
from collections import defaultdict

from strands.hooks import HookProvider, HookRegistry
from strands.hooks.events import BeforeModelCallEvent

from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.infrastructure.observability.toolconfig import estimate_tokens
from fangorn.heartwood.logging import logger

# Thresholds come from EntmootConfig (context_breakdown_trigger_tokens /
# context_breakdown_step_tokens / context_input_warn_window_fraction) rather
# than being hardcoded here: they are window-size dependent, so a deployment on
# a different model has to be able to retune them without a code change.


def _content_text(content: object) -> str:
    """Best-effort flatten of a message's content to text for token estimation.

    Strands messages carry either a plain string or a list of typed blocks
    (text / toolUse / toolResult). We serialize non-text blocks to JSON so the
    estimate reflects what actually rides in the prompt (tool-call args and
    tool-result payloads are real tokens, not free).
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and "text" in block and len(block) == 1:
                parts.append(str(block["text"]))
            else:
                parts.append(json.dumps(without_bytes(block), default=str))
        return "\n".join(parts)
    return json.dumps(without_bytes(content), default=str)


def without_bytes(value: object) -> object:
    """Replace raw bytes (an attached image) with a short size marker.

    An image block's bytes are not text the model reads: ``default=str`` would
    render a ~100 KB JPEG as ~400 KB of escaped repr and inflate the estimate a
    hundredfold for a block Bedrock bills at under a thousand tokens.
    """
    if isinstance(value, (bytes, bytearray)):
        return f"<{len(value)} bytes>"
    if isinstance(value, dict):
        return {k: without_bytes(v) for k, v in value.items()}
    if isinstance(value, list):
        return [without_bytes(v) for v in value]
    return value


def _classify(msg: object) -> str:
    """Bucket a message by what it actually is, for the composition breakdown."""
    role = getattr(msg, "role", None) or (
        msg.get("role") if isinstance(msg, dict) else None
    )
    content = getattr(msg, "content", None)
    if content is None and isinstance(msg, dict):
        content = msg.get("content")
    # Detect tool-use / tool-result blocks regardless of role.
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict):
                if "toolResult" in block or "tool_result" in block:
                    return "tool_result"
                if "toolUse" in block or "tool_use" in block:
                    return "assistant_tool_use"
    if role == "user":
        return "user"
    if role == "assistant":
        return "assistant_text"
    return f"other:{role}"


class ContextDegradationHooks(HookProvider):
    """Logs observable signals when context degradation occurs."""

    def __init__(
        self,
        *,
        breakdown_trigger_tokens: int | None = None,
        breakdown_step_tokens: int | None = None,
        input_warn_tokens: int | None = None,
    ) -> None:
        """Args default to the configured thresholds; override them in tests.

        Resolved here rather than at import time so an env-var change takes
        effect without reimporting the module.
        """
        config = EntmootConfig()
        self._last_removed_count: int = 0
        self._last_breakdown_tokens: int = 0
        self._breakdown_trigger_tokens: int = (
            breakdown_trigger_tokens
            if breakdown_trigger_tokens is not None
            else config.context_breakdown_trigger_tokens
        )
        self._breakdown_step_tokens: int = (
            breakdown_step_tokens
            if breakdown_step_tokens is not None
            else config.context_breakdown_step_tokens
        )
        # A single oversized turn can silently degrade. WARN once when projected
        # input crosses the configured fraction of the model window, so a
        # near-limit turn is greppable before it collapses. input_warn_tokens
        # overrides the resolved absolute count in tests.
        self._input_warn_tokens: int = (
            input_warn_tokens
            if input_warn_tokens is not None
            else int(
                config.model_context_window * config.context_input_warn_window_fraction
            )
        )
        self._peak_input_warned: bool = False

    def register_hooks(self, registry: HookRegistry) -> None:
        """Register before-model-call hook to detect trimming."""
        registry.add_callback(BeforeModelCallEvent, self._on_before_model_call)

    def _on_before_model_call(self, event: BeforeModelCallEvent) -> None:
        agent = event.agent
        if not hasattr(agent, "conversation_manager"):
            return

        cm = agent.conversation_manager
        removed = getattr(cm, "removed_message_count", 0)
        if removed > self._last_removed_count:
            delta = removed - self._last_removed_count
            self._last_removed_count = removed
            logger.warning(
                f"[ContextDegradation] {delta} messages trimmed from history "
                f"(total removed: {removed}, current messages: {len(agent.messages)})"
            )
            projected = getattr(event, "projected_input_tokens", None)
            if projected is not None:
                logger.info(
                    f"[ContextDegradation] Projected tokens after trim: {projected}"
                )

        projected = getattr(event, "projected_input_tokens", None)
        if (
            projected is not None
            and projected >= self._input_warn_tokens
            and not self._peak_input_warned
        ):
            self._peak_input_warned = True
            logger.warning(
                f"[ContextDegradation] projected input {projected:,} tokens "
                f"crossed the {self._input_warn_tokens:,}-token warn threshold; "
                f"a turn this large risks the oversized-turn collapse. "
                f"Messages: {len(agent.messages)}"
            )

        self._maybe_log_composition(agent)

    def _maybe_log_composition(self, agent: object) -> None:
        """Log a per-type token breakdown of the live transcript when it's large.

        Answers "what specifically is in context?" — buckets every message by
        kind (user / assistant_text / assistant_tool_use / tool_result) and sums
        estimated tokens per bucket, plus the biggest single messages. Diagnostic
        only; wrapped so telemetry can never break the agent loop.
        """
        try:
            messages = getattr(agent, "messages", None)
            if not messages:
                return
            per_type: dict[str, int] = defaultdict(int)
            per_type_count: dict[str, int] = defaultdict(int)
            sizes: list[tuple[int, str]] = []
            for msg in messages:
                toks = estimate_tokens(_content_text(getattr(msg, "content", msg)))
                kind = _classify(msg)
                per_type[kind] += toks
                per_type_count[kind] += 1
                sizes.append((toks, kind))
            total = sum(per_type.values())
            if total < self._breakdown_trigger_tokens:
                return
            if total < self._last_breakdown_tokens + self._breakdown_step_tokens:
                return
            self._last_breakdown_tokens = total
            sizes.sort(reverse=True)
            breakdown = {
                k: f"{per_type[k]:,}tok/{per_type_count[k]}msg"
                for k in sorted(per_type, key=lambda x: -per_type[x])
            }
            top = [f"{t:,}tok {k}" for t, k in sizes[:5]]
            logger.info(
                f"[ContextComposition] {len(messages)} msgs ~{total:,} tok. "
                f"By type: {breakdown}. Largest: {top}"
            )
        except Exception as exc:  # never break the loop over diagnostics
            logger.debug(f"[ContextComposition] breakdown failed: {exc}")
