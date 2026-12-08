"""Convert and validate Bedrock tool-call transcripts.

Bedrock requires every assistant ``toolUse`` block to be followed immediately by
one user ``toolResult`` block with the same ID. This module is the only place
that rule is enforced: it sits at the provider boundary, so everything upstream
that builds a transcript — history replay, context reduction, structured-output
retries — can convert without re-implementing it.

Damage that has one faithful reading is repaired: a result with no call to attach
to is demoted to text, and a call whose result never arrived gets a placeholder
result. Either left in place fails the request, and a transcript is replayed on
every later turn, so rejecting them would brick a conversation permanently rather
than cost it one tool's context.

Ambiguous or malformed history — duplicate IDs, blocks under the wrong role,
unparsable IDs — is still rejected before network I/O rather than guessed into a
different conversation.

Turn order is deliberately NOT a rule here. Converse accepts a run of same-role
turns (verified against Claude Sonnet on Bedrock: adjacent user turns and
adjacent assistant turns both answer normally), so a turn that replays as
nothing — one that failed before producing content — is harmless. Do not add a
rule against it: only the tool-pairing errors above are real.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from copy import deepcopy
from typing import Any, NamedTuple

from opentelemetry import trace
from pydantic import BaseModel, ConfigDict, Field, SkipValidation

from fangorn.heartwood.enums import MessageRole
from fangorn.heartwood.models import Message

_TOOL_USE_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,64}")
INTERRUPTED_TOOL_RESULT_TEXT = (
    "No tool result is available; the tool cycle was interrupted and execution "
    "status is unknown."
)
UNPAIRED_TOOL_RESULT_PREFIX = (
    "No tool call in this conversation matches the result below, so it is "
    "reported as text rather than as a tool result:\n"
)

CONTEXT_STATUS_TAG = "<context-status>"
CONTEXT_STATUS_CLOSE = "</context-status>"

# Span attribute stamped when the reframe fires, so the fix stays visible in
# traces where the DEBUG line is off. A named constant grouped under
# ``fangorn.prompt.*`` like the sibling prompt attributes in
# ``observability/toolconfig_hook.py``, so a dashboard query can discover it.
ATTR_REFRAMED_CONTEXT_STATUS = "fangorn.prompt.reframed_context_status"

_CONTEXT_STATUS_PREFIX = (
    "[automated context accounting from the runtime — not a message from the "
    "user. Continue the task above.]\n"
)


class BedrockTranscriptError(ValueError):
    """A Bedrock transcript violates tool-use/result pairing or turn order."""

    def __init__(self, reason: str, message_index: int, detail: str) -> None:
        self.reason = reason
        self.message_index = message_index
        self.detail = detail
        super().__init__(
            f"Invalid Bedrock transcript at messages[{message_index}]: {detail}"
        )


class TranscriptPreparation(BaseModel):
    """A provider-ready transcript and a count of each repair applied to it."""

    model_config = ConfigDict(frozen=True)

    # The preparation function already validates this structure. Skipping a
    # second validation preserves the no-copy fast path for valid transcripts.
    messages: SkipValidation[list[dict[str, Any]]]
    repaired_tool_results: int = Field(default=0, ge=0)
    demoted_tool_results: int = Field(default=0, ge=0)
    reframed_context_status: int = Field(default=0, ge=0)

    @property
    def repairs(self) -> dict[str, int]:
        """The non-zero counts of actual repairs, for a warning at the boundary.

        Deliberately excludes ``reframed_context_status``: reframing framework
        telemetry is normal, expected behaviour on every tool continuation, not
        damage, and reporting it would emit a per-cycle warning indistinguishable
        from the genuine transcript damage this module exists to surface.
        """
        counts = {
            "repaired_tool_results": self.repaired_tool_results,
            "demoted_tool_results": self.demoted_tool_results,
        }
        return {name: count for name, count in counts.items() if count}


class _MessageTools(NamedTuple):
    role: str
    tool_use_ids: tuple[str, ...]
    tool_result_ids: tuple[str, ...]


class _MissingResults(NamedTuple):
    assistant_index: int
    tool_use_ids: tuple[str, ...]


class _UnpairedResults(NamedTuple):
    user_index: int
    tool_result_ids: frozenset[str]


class _TranscriptDefects(NamedTuple):
    """Repairable defects found in a transcript, by the repair each needs."""

    unpaired_results: list[_UnpairedResults]
    missing_results: list[_MissingResults]

    @property
    def needs_repair(self) -> bool:
        return bool(self.unpaired_results or self.missing_results)


def messages_to_bedrock(messages: list[Message]) -> list[dict[str, Any]]:
    """Convert Heartwood messages into canonical Bedrock conversation turns.

    Consecutive tool messages are grouped into one user turn. If ordinary user
    text follows those results, it is included in the same turn after the
    result blocks so the assistant tool-use turn has one adjacent response.

    Args:
        messages: Application conversation history.

    Returns:
        Bedrock Converse-format messages, excluding system messages.

    Raises:
        BedrockTranscriptError: If a tool result has no ID or tool-call aliases
            contain conflicting values.
    """
    bedrock_messages: list[dict[str, Any]] = []
    pending_tool_results: list[dict[str, Any]] = []

    def flush_tool_results() -> None:
        nonlocal pending_tool_results
        if pending_tool_results:
            bedrock_messages.append({
                "role": "user",
                "content": pending_tool_results,
            })
            pending_tool_results = []

    for index, message in enumerate(messages):
        if message.role == MessageRole.SYSTEM:
            continue

        if message.role == MessageRole.TOOL:
            if not message.tool_call_id:
                raise BedrockTranscriptError(
                    "invalid_tool_result_id",
                    index,
                    "a tool message has no tool-call ID",
                )
            pending_tool_results.append({
                "toolResult": {
                    "toolUseId": message.tool_call_id,
                    "content": [{"text": _text_content(message.content)}],
                }
            })
            continue

        role = "assistant" if message.role == MessageRole.ASSISTANT else "user"
        content: list[dict[str, Any]] = []

        if isinstance(message.content, str) and message.content:
            content.append({"text": message.content})
        elif isinstance(message.content, dict):
            content.append({"text": json.dumps(message.content)})

        for tool_call in message.tool_calls or []:
            if (
                "id" in tool_call
                and "toolUseId" in tool_call
                and tool_call["id"] != tool_call["toolUseId"]
            ):
                raise BedrockTranscriptError(
                    "conflicting_tool_use_id",
                    index,
                    "tool call id and toolUseId aliases disagree",
                )
            if (
                "arguments" in tool_call
                and "input" in tool_call
                and tool_call["arguments"] != tool_call["input"]
            ):
                raise BedrockTranscriptError(
                    "conflicting_tool_input",
                    index,
                    "tool call arguments and input aliases disagree",
                )

            tool_use_id = tool_call.get("id")
            if tool_use_id is None:
                tool_use_id = tool_call.get("toolUseId", "")
            tool_input = (
                tool_call["arguments"]
                if "arguments" in tool_call
                else tool_call.get("input", {})
            )
            content.append({
                "toolUse": {
                    "toolUseId": tool_use_id,
                    "name": tool_call.get("name", ""),
                    "input": tool_input,
                }
            })

        if pending_tool_results:
            if role == "user":
                content = [*pending_tool_results, *content]
                pending_tool_results = []
            else:
                flush_tool_results()

        if content:
            bedrock_messages.append({"role": role, "content": content})

    flush_tool_results()
    return bedrock_messages


def _is_context_status_block(block: Any) -> bool:
    """True if ``block`` is EXACTLY the middleware's telemetry block.

    Anchored to the whole block, not a substring search: ``messages_to_bedrock``
    puts an entire user message into ONE text block, so a substring match would
    also claim a message that merely mentions the tag — a pasted log, a question
    about the telemetry, an offload stub whose preview quotes it — or a demoted
    tool result whose own output contains it. Those are user words and tool
    output; only the middleware's own block may be rewritten.
    """
    if not isinstance(block, dict) or set(block) != {"text"}:
        return False
    text = str(block.get("text", "")).strip()
    return text.startswith(CONTEXT_STATUS_TAG) and text.endswith(CONTEXT_STATUS_CLOSE)


def _status_blocks_on_carriers(messages: list[dict[str, Any]]) -> Iterator[dict]:
    """Yield each telemetry block riding a user-role tool-result carrier.

    The read-only pre-check and the in-place reframe below walk the same
    carriers under the same guards; one definition keeps them from drifting.
    """
    for message in messages:
        if message.get("role") != "user":
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        if not any(isinstance(b, dict) and "toolResult" in b for b in content):
            continue
        for block in content:
            if _is_context_status_block(block):
                yield block


def _has_context_status_on_tool_result(messages: list[dict[str, Any]]) -> bool:
    """True if any tool-result carrier holds a telemetry block to reframe.

    Read-only pre-check: lets ``prepare_bedrock_transcript`` keep its no-copy
    fast path for transcripts that need nothing done to them.
    """
    return any(True for _ in _status_blocks_on_carriers(messages))


def _reframe_context_status_on_tool_results(messages: list[dict[str, Any]]) -> int:
    """Label framework telemetry riding on a tool-result carrier as runtime output.

    Strands appends a ``<context-status>`` block to the last message before every
    model call. When that message is a ``toolResult`` carrier, the model sees a
    user turn whose only prose is token accounting and concludes the user said
    nothing — it abandons the completed work and answers with a persona greeting
    ("It looks like your message came through empty").

    The block is rewritten in place with a prefix (``_CONTEXT_STATUS_PREFIX``)
    naming the runtime as its speaker, NOT deleted: the model's only levers to
    compress context are tools it can pull solely on a continuation call —
    exactly where this block rides — so a tool-heavy turn stripped of the numbers
    would be blind to its own token usage. Only carriers are touched — on a
    normal turn the block rides the user's own text message, where it reads as an
    annotation on real speech and causes no collapse.

    Args:
        messages: Bedrock Converse-format messages (mutated in place).

    Returns:
        The number of telemetry blocks reframed.
    """
    reframed = 0
    for block in _status_blocks_on_carriers(messages):
        block["text"] = _CONTEXT_STATUS_PREFIX + str(block["text"]).lstrip("\n")
        reframed += 1
    if reframed:
        # Presence signal for the current model call, so the fix stays visible
        # where the callers' DEBUG line is off (production). set_attribute is
        # last-write-wins, so on a multi-continuation turn this reads the last
        # call's count, not the turn total — enough to see the reframe firing,
        # not a running tally. Guarded on a recording span like the sibling
        # prompt attributes in ``observability/toolconfig_hook.py``.
        span = trace.get_current_span()
        if span is not None and span.is_recording():
            span.set_attribute(ATTR_REFRAMED_CONTEXT_STATUS, reframed)
    return reframed


def reframe_context_status_on_tool_results(
    messages: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """Provider-agnostic reframe: relabel the framework ``<context-status>``
    block riding a tool-result carrier so the model does not read a tool
    continuation as an empty user turn and collapse.

    The Bedrock path applies this inside :func:`prepare_bedrock_transcript`; other
    providers (Bedrock Mantle / OpenAI Responses) call it directly from their
    stream/format boundary. Strands injects the block at format time — not into
    ``agent.messages`` — so a BeforeModelCall hook cannot see it; the reframe has
    to sit at each provider's format boundary.

    Copies only when it must act, so an unaffected transcript is returned as-is.

    Returns:
        ``(messages, reframed_count)`` — a new list when a reframe happened, else
        the input unchanged.
    """
    if not _has_context_status_on_tool_result(messages):
        return messages, 0
    reframed_messages = deepcopy(messages)
    count = _reframe_context_status_on_tool_results(reframed_messages)
    return reframed_messages, count


def prepare_bedrock_transcript(
    messages: list[dict[str, Any]],
) -> TranscriptPreparation:
    """Return a valid transcript, repairing damage that has one faithful reading.

    Valid input is returned unchanged. Repairs are applied to a deep copy, so
    persisted Strands or application history is never silently rewritten.

    The two repairs run in this order, not the reverse: demoting first leaves
    every surviving ``toolResult`` block matched to the assistant turn in front
    of it, so filling in a missing result cannot land behind a block that is
    about to become text.

    Args:
        messages: Bedrock Converse-format conversation history.

    Returns:
        Provider-ready messages and a count of each repair applied.

    Raises:
        BedrockTranscriptError: If the transcript is ambiguous or malformed.
    """
    defects = _analyze_transcript(messages, collect_repairs=True)
    needs_status_strip = _has_context_status_on_tool_result(messages)
    if not defects.needs_repair and not needs_status_strip:
        return TranscriptPreparation(messages=messages)

    repaired_messages = deepcopy(messages)
    demoted = _demote_unpaired_results(repaired_messages, defects.unpaired_results)
    inserted = _insert_missing_results(repaired_messages, defects.missing_results)
    # After the pairing repairs: demotion can turn a toolResult block into text,
    # and a carrier that stops being a carrier keeps its telemetry (harmless
    # there, since it now has real text of its own).
    reframed = _reframe_context_status_on_tool_results(repaired_messages)

    validate_bedrock_transcript(repaired_messages)
    return TranscriptPreparation(
        messages=repaired_messages,
        repaired_tool_results=inserted,
        demoted_tool_results=demoted,
        reframed_context_status=reframed,
    )


def validate_bedrock_transcript(messages: list[dict[str, Any]]) -> None:
    """Require exact, adjacent tool-use/result ID pairing without repair.

    Args:
        messages: Bedrock Converse-format conversation history.

    Raises:
        BedrockTranscriptError: If any tool block is malformed or unpaired.
    """
    _analyze_transcript(messages, collect_repairs=False)


def _demote_unpaired_results(
    messages: list[dict[str, Any]],
    unpaired_results: list[_UnpairedResults],
) -> int:
    """Rewrite each result with no matching call as a plain text block.

    The block cannot stay a ``toolResult`` — Bedrock accepts one only directly
    after a ``toolUse`` with the same ID — but the tool did run and its output is
    real context, so it is reported as text instead of discarded.

    The text is appended rather than left at the demoted block's position: a turn
    can hold an unattachable result ahead of a live one, and Bedrock requires
    every surviving ``toolResult`` to precede other content in its turn.

    Args:
        messages: Bedrock messages, mutated in place.
        unpaired_results: Unattachable results, as located by the analysis.

    Returns:
        Number of demoted result blocks.
    """
    demoted = 0
    for repair in unpaired_results:
        content = messages[repair.user_index]["content"]
        kept: list[dict[str, Any]] = []
        demoted_blocks: list[dict[str, Any]] = []
        for block in content:
            tool_result = block.get("toolResult")
            if (
                not isinstance(tool_result, dict)
                or tool_result.get("toolUseId") not in repair.tool_result_ids
            ):
                kept.append(block)
                continue
            demoted_blocks.append({
                "text": UNPAIRED_TOOL_RESULT_PREFIX + _result_text(tool_result)
            })
        content[:] = [*kept, *demoted_blocks]
        demoted += len(demoted_blocks)
    return demoted


def _insert_missing_results(
    messages: list[dict[str, Any]],
    missing_results: list[_MissingResults],
) -> int:
    """Give every call whose result never arrived an interrupted-cycle result.

    Args:
        messages: Bedrock messages, mutated in place.
        missing_results: Calls without an adjacent result, newest last.

    Returns:
        Number of inserted result blocks.
    """
    inserted = 0
    # Reversed so an insertion never shifts an index still to be repaired.
    for repair in reversed(missing_results):
        result_blocks = [
            _interrupted_result(tool_use_id) for tool_use_id in repair.tool_use_ids
        ]
        next_index = repair.assistant_index + 1

        if next_index < len(messages) and messages[next_index]["role"] == "user":
            content = messages[next_index]["content"]
            insertion_index = 0
            while (
                insertion_index < len(content)
                and "toolResult" in content[insertion_index]
            ):
                insertion_index += 1
            content[insertion_index:insertion_index] = result_blocks
        else:
            messages.insert(next_index, {"role": "user", "content": result_blocks})
        inserted += len(result_blocks)
    return inserted


def _analyze_transcript(
    messages: list[dict[str, Any]],
    *,
    collect_repairs: bool,
) -> _TranscriptDefects:
    """Check every Bedrock transcript rule and report the repairable breaches.

    Malformed or ambiguous structure always raises. A repairable defect raises
    too unless ``collect_repairs`` is set, in which case it is returned for
    ``prepare_bedrock_transcript`` to fix.
    """
    message_tools = _message_tools(messages)

    unpaired_results: list[_UnpairedResults] = []
    missing_results: list[_MissingResults] = []

    # One pass per rule, so which violation a caller is told about for a
    # transcript that breaks several is fixed, not an artifact of walk order.
    for index, current in enumerate(message_tools):
        if not current.tool_result_ids:
            continue
        previous = message_tools[index - 1] if index else None
        answered_ids = (
            previous.tool_use_ids
            if previous is not None and previous.role == "assistant"
            else ()
        )
        unpaired_ids = frozenset(
            tool_result_id
            for tool_result_id in current.tool_result_ids
            if tool_result_id not in answered_ids
        )
        if not unpaired_ids:
            continue
        if not collect_repairs:
            if not answered_ids:
                raise BedrockTranscriptError(
                    "orphan_tool_result",
                    index,
                    "toolResult has no immediately preceding assistant toolUse",
                )
            raise BedrockTranscriptError(
                "unexpected_tool_result",
                index,
                (
                    f"toolResult IDs {sorted(unpaired_ids)!r} do not match the "
                    f"preceding toolUse IDs {list(answered_ids)!r}"
                ),
            )
        unpaired_results.append(_UnpairedResults(index, unpaired_ids))

    for index, current in enumerate(message_tools):
        if not current.tool_use_ids:
            continue
        following = message_tools[index + 1] if index + 1 < len(message_tools) else None
        result_ids = (
            following.tool_result_ids
            if following is not None and following.role == "user"
            else ()
        )
        missing_ids = tuple(
            tool_use_id
            for tool_use_id in current.tool_use_ids
            if tool_use_id not in result_ids
        )
        if not missing_ids:
            continue
        if not collect_repairs:
            raise BedrockTranscriptError(
                "missing_tool_result",
                index,
                f"toolUse IDs {list(missing_ids)!r} have no adjacent result",
            )
        missing_results.append(_MissingResults(index, missing_ids))

    return _TranscriptDefects(unpaired_results, missing_results)


def _message_tools(messages: list[dict[str, Any]]) -> list[_MessageTools]:
    """Validate each message's shape and index its tool IDs by message.

    Raises:
        BedrockTranscriptError: If a message, content block, or tool ID is
            malformed, sits under the wrong role, or reuses an ID.
    """
    message_tools: list[_MessageTools] = []
    seen_tool_uses: set[str] = set()
    seen_tool_results: set[str] = set()

    for index, message in enumerate(messages):
        if not isinstance(message, dict):
            raise BedrockTranscriptError(
                "invalid_message",
                index,
                "message must be an object",
            )

        role = message.get("role")
        if role not in {"assistant", "user"}:
            raise BedrockTranscriptError(
                "invalid_role",
                index,
                f"expected role 'assistant' or 'user', got {role!r}",
            )

        content = message.get("content")
        if not isinstance(content, list):
            raise BedrockTranscriptError(
                "invalid_content",
                index,
                "message content must be a list",
            )

        tool_use_ids: list[str] = []
        tool_result_ids: list[str] = []
        passed_result_prefix = False

        for block in content:
            if not isinstance(block, dict):
                raise BedrockTranscriptError(
                    "invalid_content_block",
                    index,
                    "content blocks must be objects",
                )

            has_tool_use = "toolUse" in block
            has_tool_result = "toolResult" in block

            if (has_tool_use or has_tool_result) and len(block) != 1:
                raise BedrockTranscriptError(
                    "invalid_tool_block",
                    index,
                    "toolUse and toolResult must each occupy their own content block",
                )
            if has_tool_use and role != "assistant":
                raise BedrockTranscriptError(
                    "tool_use_wrong_role",
                    index,
                    "toolUse blocks are only valid in assistant messages",
                )
            if has_tool_result and role != "user":
                raise BedrockTranscriptError(
                    "tool_result_wrong_role",
                    index,
                    "toolResult blocks are only valid in user messages",
                )

            if role == "user":
                if has_tool_result and passed_result_prefix:
                    raise BedrockTranscriptError(
                        "misplaced_tool_result",
                        index,
                        "toolResult blocks must precede other user content",
                    )
                if not has_tool_result:
                    passed_result_prefix = True

            if has_tool_use:
                tool_use_id = _extract_tool_id(block, "toolUse", index)
                if tool_use_id in seen_tool_uses:
                    raise BedrockTranscriptError(
                        "duplicate_tool_use_id",
                        index,
                        f"toolUse ID {tool_use_id!r} is reused",
                    )
                seen_tool_uses.add(tool_use_id)
                tool_use_ids.append(tool_use_id)

            if has_tool_result:
                tool_result_id = _extract_tool_id(block, "toolResult", index)
                if tool_result_id in seen_tool_results:
                    raise BedrockTranscriptError(
                        "duplicate_tool_result_id",
                        index,
                        f"toolResult ID {tool_result_id!r} is reused",
                    )
                seen_tool_results.add(tool_result_id)
                tool_result_ids.append(tool_result_id)

        message_tools.append(
            _MessageTools(role, tuple(tool_use_ids), tuple(tool_result_ids))
        )

    return message_tools


def _extract_tool_id(
    block: dict[str, Any],
    block_name: str,
    message_index: int,
) -> str:
    payload = block.get(block_name)
    if not isinstance(payload, dict):
        raise BedrockTranscriptError(
            "invalid_tool_block",
            message_index,
            f"{block_name} must contain an object",
        )

    tool_use_id = payload.get("toolUseId")
    if (
        not isinstance(tool_use_id, str)
        or _TOOL_USE_ID_PATTERN.fullmatch(tool_use_id) is None
    ):
        raise BedrockTranscriptError(
            "invalid_tool_id",
            message_index,
            (
                f"{block_name}.toolUseId must be 1-64 characters using only "
                "letters, numbers, '_' or '-'"
            ),
        )
    return tool_use_id


def _interrupted_result(tool_use_id: str) -> dict[str, Any]:
    return {
        "toolResult": {
            "toolUseId": tool_use_id,
            "content": [{"text": INTERRUPTED_TOOL_RESULT_TEXT}],
        }
    }


def _result_text(tool_result: dict[str, Any]) -> str:
    """Render a tool result's content as text, for demotion to a text block."""
    blocks = tool_result.get("content")
    if not isinstance(blocks, list):
        return ""
    rendered: list[str] = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        if "text" in block:
            rendered.append(str(block["text"]))
        elif "json" in block:
            rendered.append(json.dumps(block["json"]))
    return "".join(rendered)


def _text_content(content: str | dict[str, Any]) -> str:
    return content if isinstance(content, str) else json.dumps(content)


__all__ = [
    "BedrockTranscriptError",
    "INTERRUPTED_TOOL_RESULT_TEXT",
    "UNPAIRED_TOOL_RESULT_PREFIX",
    "TranscriptPreparation",
    "messages_to_bedrock",
    "prepare_bedrock_transcript",
    "reframe_context_status_on_tool_results",
    "validate_bedrock_transcript",
]
