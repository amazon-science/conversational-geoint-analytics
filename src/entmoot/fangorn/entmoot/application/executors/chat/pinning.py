"""User-message pinning: the user's words never leave the context window.

On long tool-heavy turns, context reduction (any mode — the agentic tools, the
reactive summarizer safety net, or the legacy sliding window) evicts or
paraphrases the oldest messages, and the oldest message in a long turn is the
user's active request. Once it's gone the agent
is left with the system persona plus orphaned tool exchanges, forgets what it
was doing, and reintroduces itself mid-run.

strands 1.45.0 ships the counter-mechanism: any message carrying
``metadata.custom.pinned = True`` is protected by EVERY eviction path —

- the agentic ``summarize_context``/``truncate_context`` tools
  (``_collect_preserved`` keeps pinned messages),
- the reactive ``SummarizingConversationManager`` overflow safety net
  (``partition_pinned`` excludes pinned messages from the summarized span),
- ``SlidingWindowConversationManager.reduce_context`` (trims only unpinned
  indices), including its tool-result truncation targeting.

But nothing SETS the flag by default: the only built-in structural guarantee
covers the *first* user message of the conversation — in a multi-turn chat,
a stale greeting, not the active task. The model could volunteer to call
``pin_context``, but receives no guidance to do so. This module closes that
gap mechanically: every plain user text message is pinned, so the user's own
words are structurally un-evictable regardless of model behavior.

Assumptions and design decisions, stated up front:

- **"User message" means plain user TEXT.** Bedrock's Converse format
  requires tool results to ride in ``role: "user"`` messages, so
  ``messages_to_bedrock`` emits toolResult-carrier messages with the user
  role. Those are tool output, not the user's words — pinning them would
  make the bulk of a tool-heavy conversation immortal and starve compression
  completely. The predicate therefore requires at least one ``text`` block
  and no ``toolResult`` block.

- **Two code paths are required, not one.** Chat is stateless per-turn: the
  client resends the full transcript, entmoot converts it and passes it to
  ``Agent(messages=...)`` at construction — no strands event fires for those,
  so history is pinned by direct transformation (``pin_user_messages``). The
  *current-turn* user message, however, is appended inside strands'
  ``stream_async`` (entmoot never touches it), and strands fires
  ``MessageAddedEvent`` for runtime appends — so the live message is pinned
  by hook (``UserMessagePinningHooks``). Because the agent is rebuilt from
  the resent transcript every turn, pins are deliberately re-applied per
  turn rather than persisted anywhere.

- **The pin metadata never reaches the model.** strands passes only
  ``role`` and ``content`` when building the provider request
  (``event_loop/streaming.py``), so pinning is invisible to Bedrock — zero
  off-distribution risk, zero token cost, zero latency.

- **We set the metadata shape directly** (``{"metadata": {"custom":
  {"pinned": True}}}``) instead of importing strands'
  ``conversation_manager.compression.pin_message`` helpers: that module is
  docstring-marked internal ("Not part of the public API"). The shape is the
  actual contract every eviction path reads; the test suite asserts our
  writes satisfy strands' own ``is_pinned`` so any upstream change to the
  shape fails loudly in CI rather than silently un-pinning users.

- **Worst-case behavior is loud, not silent.** If a conversation ever
  consisted almost entirely of pinned messages, reduction raises
  ``ContextWindowOverflowException`` instead of evicting ("Cannot summarize:
  all messages in summarize range are pinned"). That is the correct
  trade-off: failing visibly beats silently forgetting the user's task.
  In practice user text is a tiny fraction of a tool-heavy window (tool
  results and assistant reasoning dominate, and those stay evictable);
  oversized user messages (giant pastes) get an offload-and-stub treatment
  in a follow-up so a single message cannot monopolize the window.
"""

from __future__ import annotations

from typing import Any

from strands.hooks import HookProvider, HookRegistry
from strands.hooks.events import MessageAddedEvent


def is_plain_user_text(message: dict[str, Any]) -> bool:
    """True if the message is the user's own words (pinnable).

    A message qualifies when all three hold:

    1. ``role`` is ``"user"``;
    2. at least one content block is a ``text`` block — the user actually
       said something;
    3. no content block is a ``toolResult`` — Bedrock requires tool results
       to ride in user-role messages (see module docstring), and those are
       tool output, not the user's words. A mixed message (text + toolResult)
       is treated as a tool-result carrier and NOT pinned: its text is
       adjacent framework output, and pinning it would immortalize the
       attached tool payload too (pinned tool pairs are kept together by
       strands' ``is_pinned`` adjacency rule).

    Defensive on shape: content may be absent or non-list in hand-built or
    adapter-produced messages; anything unrecognizable is not pinnable.
    """
    if message.get("role") != "user":
        return False
    content = message.get("content")
    if not isinstance(content, list):
        return False
    has_text = False
    for block in content:
        if not isinstance(block, dict):
            continue
        if "toolResult" in block:
            return False
        if "text" in block:
            has_text = True
    return has_text


def pin_message_dict(message: dict[str, Any]) -> None:
    """Stamp the strands pin flag onto a message dict (idempotent).

    Writes exactly the shape strands' ``is_pinned`` reads:
    ``message["metadata"]["custom"]["pinned"] = True``, preserving any
    existing metadata keys (``setdefault`` all the way down — other metadata
    producers must not be clobbered).
    """
    metadata = message.setdefault("metadata", {})
    custom = metadata.setdefault("custom", {})
    custom["pinned"] = True


def pin_user_messages(messages: list[dict[str, Any]]) -> int:
    """Pin every plain user text message in a Bedrock-format history list.

    Called on the converted transcript each turn, immediately after
    ``messages_to_bedrock`` and before the list is handed to
    ``Agent(messages=...)``. Idempotent by construction (setting a set flag
    is a no-op), which matters because the client resends the transcript
    every turn and this runs on every rebuild.

    Args:
        messages: Bedrock Converse-format message dicts, mutated in place.

    Returns:
        Number of messages that qualified for pinning (pinned this call or
        already pinned) — logged by the caller for observability.
    """
    pinned = 0
    for message in messages:
        if is_plain_user_text(message):
            pin_message_dict(message)
            pinned += 1
    return pinned


class UserMessagePinningHooks(HookProvider):
    """Pins user messages appended to the agent at runtime.

    The current-turn user message never passes through entmoot's history
    conversion — strands appends it inside ``stream_async`` — so this hook
    covers it (and any future mid-turn user-role injections that carry real
    user text). strands fires ``MessageAddedEvent`` for every framework
    append: user turns, assistant responses, and tool results; the
    ``is_plain_user_text`` predicate ignores everything but the user's words.

    Registered unconditionally on the chat agent: pinning protects the task
    in all four context-management modes, and is inert (a dict flag) when no
    reduction ever fires.
    """

    def register_hooks(self, registry: HookRegistry) -> None:
        """Register the message-added callback."""
        registry.add_callback(MessageAddedEvent, self._on_message_added)

    def _on_message_added(self, event: MessageAddedEvent) -> None:
        message = event.message
        # strands Message is a TypedDict — a plain dict at runtime — so the
        # same predicate/stamp used for the converted history applies as-is.
        if isinstance(message, dict) and is_plain_user_text(message):
            pin_message_dict(message)
