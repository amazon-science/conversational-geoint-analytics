"""Evict authored artifact HTML from the context window after it is saved.

Companion to ``pinning.py`` / ``message_offload.py``. Those keep the *user's*
words in context and offload oversized *user pastes*; this closes the mirror
gap on the *assistant* side.

Chat is code-native: every real tool call (including ``artifacts.write``)
runs inside an ``execute_python`` cell, so a report's full HTML is authored
*inline* in the cell's ``code`` — an assistant tool-use input. Nothing evicts
that. The strands ``ContextOffloader`` only offloads oversized tool *results*,
and ``execute_python``'s own result is already clamped; but the authored HTML
sits in the assistant message forever, re-sent to the model every turn. A
handful of reports quietly consumes tens of thousands of tokens the agent never
needs back — the artifact is already persisted in the workspace and the sandbox
keeps the cell's variables between calls.

The trigger: once a cell that authored an artifact has *finished executing*
(its ``toolResult`` has been appended — so the code has already run and the
artifact is saved), we replace that cell's ``code`` with a compact stub. This
is deliberately narrow:

- **Only artifact-authoring cells.** The ``code`` must call ``artifacts.write`` /
  ``artifacts.update``. A cell doing analysis is left untouched — the agent may
  legitimately re-read its own analysis code.
- **Only oversized ones.** Small cells are below the threshold and cost nothing.
- **Only after execution.** We act on the ``toolResult`` add, never on the
  assistant tool-use add, so we can never strip ``code`` before the sandbox has
  run it (that would save an empty artifact).
- **Idempotent.** A stubbed cell is recognized by its marker and skipped, so the
  per-turn agent rebuild doesn't re-process it.
"""

from __future__ import annotations

from typing import Any

from strands.hooks import HookProvider, HookRegistry
from strands.hooks.events import MessageAddedEvent

from fangorn.entmoot.infrastructure.observability.toolconfig import estimate_tokens

# The SDK verbs that persist an authored document. A cell calling either has
# already saved its content to the workspace, so the inline copy in context is
# redundant once the cell has run. Matched on the method name (``.write(`` /
# ``.update(`` on the ``artifacts`` namespace) — kept as the bare verb so a cell
# that aliases the namespace still matches.
_ARTIFACT_AUTHORING_VERBS = ("artifacts.write(", "artifacts.update(")

# Marker prefixing an evicted cell's replacement text — also the idempotency
# guard (a cell already starting with this is skipped).
_EVICTION_MARKER = "# [artifact-authoring code evicted from context"

# Cells estimated at or below this many tokens are left inline: the whole point
# is reclaiming the big HTML payloads, and a small authoring cell isn't worth a
# stub. ~1000 tokens ≈ 4 KB of code, comfortably above a terse save call but
# well below a full report's HTML.
_DEFAULT_THRESHOLD_TOKENS = 1_000


def _tool_result_id(message: dict[str, Any]) -> str | None:
    """Return the toolUseId a message reports a result for, else None.

    Bedrock rides tool results in ``role: "user"`` messages carrying a
    ``toolResult`` block. That block's ``toolUseId`` identifies the cell that
    just finished — the signal that its authored code has run and is safe to
    evict.
    """
    if message.get("role") != "user":
        return None
    content = message.get("content")
    if not isinstance(content, list):
        return None
    for block in content:
        if isinstance(block, dict) and "toolResult" in block:
            result = block["toolResult"]
            if isinstance(result, dict):
                tool_use_id = result.get("toolUseId")
                if isinstance(tool_use_id, str) and tool_use_id:
                    return tool_use_id
    return None


def _is_evictable_artifact_code(code: str, threshold_tokens: int) -> bool:
    """True if ``code`` authored an artifact and is large enough to evict."""
    if code.startswith(_EVICTION_MARKER):
        return False
    if not any(verb in code for verb in _ARTIFACT_AUTHORING_VERBS):
        return False
    return estimate_tokens(code) > threshold_tokens


def _build_stub(token_estimate: int) -> str:
    """Render the replacement text for an evicted artifact-authoring cell."""
    return (
        f"{_EVICTION_MARKER} (~{token_estimate:,} tokens) after the artifact was "
        "saved to your workspace. The notebook keeps this cell's variables between "
        "calls, and the saved artifact is retrievable with artifacts.get (or "
        "workspace.find) — do not re-author it from scratch.]"
    )


def evict_saved_artifact_code(
    messages: list[dict[str, Any]],
    completed_tool_use_id: str,
    threshold_tokens: int = _DEFAULT_THRESHOLD_TOKENS,
) -> bool:
    """Replace a finished artifact cell's authored HTML with a compact stub.

    Finds the assistant ``execute_python`` tool-use whose id matches the just-
    completed cell and, if it authored an artifact and is oversized, rewrites
    its ``code`` in place to a stub. No-op otherwise (wrong tool, analysis-only
    cell, small cell, or already evicted).

    Args:
        messages: The agent's live message history (mutated in place).
        completed_tool_use_id: The toolUseId of the cell that just finished.
        threshold_tokens: Cells at or below this estimate are left inline.

    Returns:
        True if a cell was evicted, else False.
    """
    for message in messages:
        if message.get("role") != "assistant":
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            tool_use = block.get("toolUse")
            if not isinstance(tool_use, dict):
                continue
            if tool_use.get("toolUseId") != completed_tool_use_id:
                continue
            if tool_use.get("name") != "execute_python":
                return False
            tool_input = tool_use.get("input")
            if not isinstance(tool_input, dict):
                return False
            code = tool_input.get("code")
            if not isinstance(code, str) or not _is_evictable_artifact_code(
                code, threshold_tokens
            ):
                return False
            tool_input["code"] = _build_stub(estimate_tokens(code))
            return True
    return False


class ArtifactCodeEvictionHooks(HookProvider):
    """Evicts authored artifact HTML from context once its cell has run.

    Registered on the chat agent. Fires on every ``MessageAddedEvent`` but acts
    only when the added message is a tool-result carrier (a cell finished),
    then evicts that cell's authored code if it saved an oversized artifact.
    Inert for every other message and for non-authoring cells.
    """

    def __init__(self, threshold_tokens: int = _DEFAULT_THRESHOLD_TOKENS) -> None:
        self._threshold_tokens = threshold_tokens

    def register_hooks(self, registry: HookRegistry) -> None:
        """Register the message-added callback."""
        registry.add_callback(MessageAddedEvent, self._on_message_added)

    def _on_message_added(self, event: MessageAddedEvent) -> None:
        message = event.message
        if not isinstance(message, dict):
            return
        completed_tool_use_id = _tool_result_id(message)
        if completed_tool_use_id is None:
            return
        evict_saved_artifact_code(
            event.agent.messages,
            completed_tool_use_id,
            self._threshold_tokens,
        )
