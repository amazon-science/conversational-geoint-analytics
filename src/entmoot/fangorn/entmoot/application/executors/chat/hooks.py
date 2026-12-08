"""Strands hook provider for logging model I/O.

Logs the raw messages sent to and received from the model at DEBUG level,
giving full observability into what the LLM sees during chat execution.

Enable via ENTMOOT_DEBUG=true (controls whether the hook is attached).
"""

from __future__ import annotations

import json

from strands.hooks import HookProvider, HookRegistry
from strands.hooks.events import AfterModelCallEvent, BeforeModelCallEvent

from fangorn.entmoot.application.executors.chat.context_hooks import without_bytes
from fangorn.heartwood.logging import logger


class ModelIOLoggingHooks(HookProvider):
    """Logs raw model request/response payloads for debugging agent behavior."""

    def register_hooks(self, registry: HookRegistry) -> None:
        """Register before/after model call hooks."""
        registry.add_callback(BeforeModelCallEvent, self._on_before_model_call)
        registry.add_callback(AfterModelCallEvent, self._on_after_model_call)

    def _on_before_model_call(self, event: BeforeModelCallEvent) -> None:
        messages = event.agent.messages
        logger.debug(f"[ModelIO] Sending {len(messages)} messages to model")
        for idx, msg in enumerate(messages[-5:]):
            offset = max(0, len(messages) - 5)
            logger.debug(
                f"[ModelIO] messages[{offset + idx}]: "
                # An attached image (ui.snapshot) would log ~400 KB of bytes repr.
                f"{json.dumps(without_bytes(msg), default=str, ensure_ascii=False)}"
            )

    def _on_after_model_call(self, event: AfterModelCallEvent) -> None:
        if event.stop_response and event.stop_response.message:
            logger.debug(
                f"[ModelIO] Response: {json.dumps(event.stop_response.message, default=str, ensure_ascii=False)}"
            )
        elif event.exception:
            logger.debug(f"[ModelIO] Model call failed: {event.exception}")
