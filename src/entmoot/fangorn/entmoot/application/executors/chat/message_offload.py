"""Offload oversized user messages behind pinned in-context stubs.

Companion to ``pinning.py``. Pinning makes every user message un-evictable,
which turns a giant paste into a permanent occupant of the context window. This
module bounds that cost while keeping the invariant that the user's words are
never lossy:

- The full original text is stored byte-exact in durable storage
  (``PostgresOffloadStorage``), retrievable by the model via the existing
  ``retrieve_offloaded_content`` tool — including ``pattern`` (grep) and
  ``line_range`` access, so a paste can be searched without re-injecting it.
- The in-context message is replaced by a deterministic stub: head and tail
  previews (intent typically lives at the edges of a paste) plus the
  retrieval reference. The stub is plain user text, so ``pin_user_messages``
  pins it like any other user message.

Contracts:

- Idempotent per turn. The client resends the transcript every turn;
  content-addressed references and deterministic stub text produce an
  identical result on every rebuild, on any worker.
- Fail open. If the storage write fails, the message is left inline
  (pinned) — degraded to "large but safe", never to data loss.
- Facade-gated by the caller. Stubs reference ``retrieve_offloaded_content``,
  which only exists when a ContextOffloader plugin is attached (the
  "auto"/"agentic" paths); the executor skips offloading otherwise.
- Only string content is offloaded. Structured (dict) content is passed
  through untouched.
"""

from __future__ import annotations

from fangorn.entmoot.domain.interfaces import IOffloadStorage
from fangorn.entmoot.infrastructure.observability.toolconfig import estimate_tokens
from fangorn.heartwood.enums import MessageRole
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import Message

# Preview sizes for the stub, in tokens (converted to chars at ~4 chars/token,
# the same approximation strands' offloader uses). Head is larger than tail:
# pastes usually open with the request ("here's my data: ...") and close with
# a short instruction.
_HEAD_PREVIEW_TOKENS = 1_000
_TAIL_PREVIEW_TOKENS = 500
_CHARS_PER_TOKEN = 4


def _build_stub(text: str, reference: str, token_estimate: int) -> str:
    """Render the deterministic in-context replacement for an offloaded message."""
    head = text[: _HEAD_PREVIEW_TOKENS * _CHARS_PER_TOKEN]
    tail = text[-_TAIL_PREVIEW_TOKENS * _CHARS_PER_TOKEN :]
    return (
        f"[This user message (~{token_estimate:,} tokens) was too large to keep "
        f"in context. The full original is stored byte-exact and retrievable "
        f'with retrieve_offloaded_content, reference: "{reference}". It supports '
        f"pattern (grep) and line_range retrieval — prefer those over full "
        f"retrieval.]\n"
        f"--- beginning of message ---\n"
        f"{head}\n"
        f"--- end of message ---\n"
        f"{tail}"
    )


async def offload_oversized_user_messages(
    messages: list[Message],
    storage: IOffloadStorage,
    threshold_tokens: int,
) -> tuple[list[Message], int]:
    """Replace oversized user messages with pinned-ready stubs.

    Args:
        messages: The request transcript (not mutated; offloaded entries are
            replaced via ``model_copy`` in the returned list).
        storage: Session-scoped storage view (``for_session(...)``).
        threshold_tokens: Messages estimated strictly above this are offloaded.

    Returns:
        Tuple of (possibly-new message list, number of messages offloaded).
    """
    result: list[Message] = []
    offloaded = 0

    for msg in messages:
        if msg.role != MessageRole.USER or not isinstance(msg.content, str):
            result.append(msg)
            continue

        token_estimate = estimate_tokens(msg.content)
        if token_estimate <= threshold_tokens:
            result.append(msg)
            continue

        try:
            reference = await storage.store(
                key="user-message",
                content=msg.content.encode("utf-8"),
                content_type="text/plain",
            )
        except Exception as e:
            # Fail open: an unreachable store must not lose or block the
            # user's message. Inline + pinned is the safe degraded state.
            logger.warning(
                "User-message offload failed; keeping message inline",
                error=str(e),
                token_estimate=token_estimate,
            )
            result.append(msg)
            continue

        stub = _build_stub(msg.content, reference, token_estimate)
        result.append(msg.model_copy(update={"content": stub}))
        offloaded += 1

    return result, offloaded
