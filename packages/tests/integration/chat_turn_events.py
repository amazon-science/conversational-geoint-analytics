"""Read a finished chat turn's SSE events: its text, and what its sandbox persisted.

A chat turn's real work runs nested inside ``execute_python``, so the objects it
created never appear as top-level events. The terminal ``response_end`` event
carries ``metadata.call_log`` — one record per SDK tool call, with the
``datastore_ref`` of the object the gateway persisted for it — which is the
structured way to learn which dataset or artifact a turn produced. Tests take
ids from there instead of asking the agent to print them: an LLM may skip the
print, and its prose arrives as token chunks that a parser can split mid-id.
"""

from __future__ import annotations

import json

_TEXT_EVENT_TYPES = ("content", "response", "delta")


def turn_text(events: list[dict]) -> str:
    """Everything a turn said or printed, for failure messages.

    Consecutive text events are token chunks of one stream, so they are joined
    with no separator — a newline between them would split words and ids. Tool
    results and the terminal metadata are separate blocks, one per line.

    Args:
        events: The turn's SSE event payloads, in order.

    Returns:
        The turn's prose, tool results and terminal content as one string.
    """
    blocks: list[str] = []
    prose: list[str] = []

    def flush_prose() -> None:
        if prose:
            blocks.append("".join(prose))
            prose.clear()

    for event in events:
        etype = event.get("type", "")
        if etype in _TEXT_EVENT_TYPES:
            prose.append(str(event.get("content") or event.get("text") or ""))
            continue
        flush_prose()
        if etype == "tool_return" and event.get("result") is not None:
            blocks.append(str(event["result"]))
        elif etype == "response_end":
            meta = event.get("metadata") or {}
            for key in ("final_content", "output_text", "content"):
                if meta.get(key):
                    blocks.append(str(meta[key]))
    flush_prose()
    return "\n".join(blocks)


def call_log(events: list[dict]) -> list[dict]:
    """Every SDK call record stamped onto the turn's terminal event.

    Args:
        events: The turn's SSE event payloads.

    Returns:
        The ``metadata.call_log`` entries, in call order.
    """
    entries: list[dict] = []
    for event in events:
        if not isinstance(event, dict) or event.get("type") != "response_end":
            continue
        log = (event.get("metadata") or {}).get("call_log")
        if isinstance(log, list):
            entries += [e for e in log if isinstance(e, dict)]
    return entries


def persisted_ids(entries: list[dict], tool_name: str | None = None) -> list[str]:
    """Ids of the objects successful calls persisted, in call order.

    The id is the call's ``datastore_ref``; a record without one falls back to
    an ``id`` in its (JSON-encoded) result. Errored calls are skipped.

    Args:
        entries: Call log records, from :func:`call_log`.
        tool_name: Only consider calls to this fully qualified tool.

    Returns:
        The persisted object ids.
    """
    ids: list[str] = []
    for entry in entries:
        if entry.get("is_error"):
            continue
        if tool_name is not None and entry.get("tool_name") != tool_name:
            continue
        ref = entry.get("datastore_ref") or _result_id(entry.get("result"))
        if isinstance(ref, str) and ref:
            ids.append(ref)
    return ids


def _result_id(result: object) -> object:
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError:
            return None
    return result.get("id") if isinstance(result, dict) else None
