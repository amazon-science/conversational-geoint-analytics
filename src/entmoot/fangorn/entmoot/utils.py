"""Shared utilities for the entmoot package."""

from __future__ import annotations

import base64
import json
import secrets
import string
from typing import Any

from fangorn.heartwood.models import Message

_NANOID_ALPHABET = string.ascii_letters + string.digits + "_-"


def nanoid() -> str:
    """Generate a nanoid-style ID (21 chars, URL-safe)."""
    return "".join(secrets.choice(_NANOID_ALPHABET) for _ in range(21))


def encode_cursor(offset: int) -> str:
    """Encode an offset as an opaque pagination cursor.

    Base64-encoded offsets, matching the encoding xylem's paginated routes use, so
    a client can treat a cursor as opaque regardless of which service issued it.
    """
    return base64.urlsafe_b64encode(str(offset).encode()).decode()


def decode_cursor(cursor: str | None) -> int:
    """Decode a pagination cursor to an offset (0 for absent or malformed)."""
    if cursor is None:
        return 0
    try:
        return int(base64.urlsafe_b64decode(cursor.encode()).decode())
    except (ValueError, UnicodeDecodeError):
        return 0


_ABNORMAL_STATUS_MARKERS = {
    "cancelled": "[stopped by user]",
    "incomplete": "[incomplete]",
}


def _turn_end_marker(msg_data: dict[str, Any], parts: list[dict[str, Any]]) -> str:
    """Text that tells the model a replayed turn did not finish cleanly.

    Decided by ``status`` alone: a worker's error can sit in ``metadata`` of a
    turn that still completed, and must not mark it failed.

    Args:
        msg_data: The persisted response message (``status``, ``metadata``).
        parts: Its parts; a top-level ``error`` part supplies the error text.

    Returns:
        ``"[this turn ended with an error: ...]"``, ``"[stopped by user]"`` or
        ``"[incomplete]"``; ``""`` for a turn that completed.
    """
    status = msg_data.get("status") or "complete"
    if status in ("error", "failed"):
        error = (msg_data.get("metadata") or {}).get("error")
        for part in parts:
            if part.get("part_kind") == "error" and not (
                part.get("metadata") or {}
            ).get("source"):
                error = error or part.get("error_message")
        return f"[this turn ended with an error: {error or 'unknown error'}]"
    return _ABNORMAL_STATUS_MARKERS.get(status, "")


def chat_parts_to_messages(message_history: list[dict[str, Any]]) -> list[Message]:
    """Convert chat message history (parts format) to heartwood Messages.

    Each entry in message_history has ``kind`` ("request" or "response")
    and ``parts`` (list of TextPart, ToolCallPart, ToolReturnPart dicts).

    Bedrock requires each assistant toolUse be immediately followed by its
    toolResult, so this flushes at each boundary to keep a pair adjacent. It
    does not otherwise police the transcript: whether the persisted parts are
    Bedrock-legal is settled at the provider boundary by
    ``prepare_bedrock_transcript``, which repairs what it can there.

    A response that did not finish cleanly (error, stopped, incomplete) ends with
    a bracketed marker saying so, so the model does not read its partial text as
    a finished answer.

    Content from a nested frame (an ``execute_python`` step or a spawned worker)
    is tagged with a parent ``source`` and never replayed at the top level; the
    enclosing call's own untagged call/return carries what the model saw.
    """
    messages: list[Message] = []

    for msg_data in message_history:
        kind = msg_data.get("kind", "request")
        parts = msg_data.get("parts", [])

        if kind == "request":
            texts = [
                p.get("content", "")
                for p in parts
                if p.get("part_kind") == "text" and p.get("content")
            ]
            if texts:
                messages.append(Message.user("\n".join(texts)))
        else:
            assistant_text = ""
            assistant_tool_calls: list[dict[str, Any]] = []
            pending_tool_results: list[dict[str, Any]] = []

            def _flush():
                nonlocal assistant_text, assistant_tool_calls, pending_tool_results
                if assistant_text or assistant_tool_calls:
                    messages.append(
                        Message.assistant(
                            content=assistant_text,
                            tool_calls=assistant_tool_calls or None,
                        )
                    )
                    assistant_text = ""
                    assistant_tool_calls = []
                for tr in pending_tool_results:
                    messages.append(
                        Message.tool(
                            content=json.dumps(tr.get("result", "")),
                            name=tr.get("tool_name", ""),
                            tool_call_id=tr.get("tool_id", ""),
                        )
                    )
                pending_tool_results = []

            for part in parts:
                pk = part.get("part_kind", "text")
                # Anything from a nested frame (an execute_python step or a
                # spawned worker) carries a parent ``source``. Checked without
                # regard to part kind: the model emitted none of it at the top
                # level, whatever kind it is.
                if (part.get("metadata") or {}).get("source"):
                    continue
                if pk == "text" and part.get("content"):
                    # Streamed text persists as many small fragments; join them
                    # rather than emitting an assistant message per chunk. Only
                    # a pending result forces a boundary.
                    if pending_tool_results:
                        _flush()
                    assistant_text += part["content"]
                elif pk == "tool-call":
                    if pending_tool_results:
                        _flush()
                    assistant_tool_calls.append({
                        "id": part.get("tool_id", ""),
                        "name": part.get("tool_name", ""),
                        "arguments": part.get("tool_args", {}),
                    })
                elif pk == "tool-return":
                    pending_tool_results.append(part)

            marker = _turn_end_marker(msg_data, parts)
            if marker:
                if pending_tool_results:
                    _flush()
                assistant_text += ("\n\n" if assistant_text else "") + marker
            _flush()

    return messages
