"""Truncate long text without losing its ending.

A script's answer is its last ``print`` and a failure's name is the last line of
its traceback, so head-only slicing cuts exactly the part the reader needs. This
keeps both ends and says how much was dropped.
"""

from __future__ import annotations

_TAIL_SHARE = 0.6
"""Fraction of the kept text taken from the end (the answer / exception line)."""


def truncate_keep_tail(text: str, limit: int) -> str:
    """Shorten ``text`` to at most ``limit`` chars, keeping its head and tail.

    Text within the limit is returned unchanged. Otherwise the middle is replaced
    by ``[truncated: N of M chars]`` (N dropped, M original), so the result is
    never silently cut.

    Args:
        text: The text to bound.
        limit: Maximum length of the result, marker included.

    Returns:
        ``text`` itself, or head + marker + tail within ``limit`` chars.
    """
    total = len(text)
    if total <= limit:
        return text
    # The marker's digits depend on how much is dropped, so size it for the
    # worst case (everything dropped) and then fit the head and tail around it.
    marker_budget = len(f"\n[truncated: {total} of {total} chars]\n")
    if limit <= marker_budget:
        # No room for the marker: the tail alone is the part worth keeping.
        return text[total - limit :] if limit > 0 else ""
    keep = max(limit - marker_budget, 0)
    tail_len = int(keep * _TAIL_SHARE)
    head_len = keep - tail_len
    dropped = total - head_len - tail_len
    marker = f"\n[truncated: {dropped} of {total} chars]\n"
    tail = text[total - tail_len :] if tail_len else ""
    return text[:head_len] + marker + tail


__all__ = ["truncate_keep_tail"]
