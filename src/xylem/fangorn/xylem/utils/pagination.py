"""Opaque cursor pagination helpers.

Two encodings, both opaque base64 to clients:

- **offset** cursors, used by most paginated routes.
- **keyset** cursors, which carry the sort key of the last row on a page. Use
  these for any list a client scrolls while it is being written to. An offset is
  an absolute position, so rows prepended between two page reads shift every
  later page: the reader silently skips exactly as many rows as were inserted,
  and there is no way to refresh one page without re-reading all of them. A
  keyset cursor names a row instead of a position, so later pages stay valid.
"""

import base64
import json
from datetime import datetime

#: Sort key of a row: its `created_at` and its id, which together are unique.
KeysetKey = tuple[datetime, str]

_KEYSET_VERSION = 1


def encode_cursor(offset: int) -> str:
    """Encode an offset as an opaque cursor string."""
    return base64.urlsafe_b64encode(str(offset).encode()).decode()


def decode_cursor(cursor: str | None) -> int:
    """Decode a cursor string to an offset (0 for absent or malformed)."""
    if cursor is None:
        return 0
    try:
        return int(base64.urlsafe_b64decode(cursor.encode()).decode())
    except (ValueError, UnicodeDecodeError):
        return 0


def encode_keyset_cursor(key: KeysetKey) -> str:
    """Encode a row's sort key as an opaque cursor string."""
    created_at, row_id = key
    payload = {"v": _KEYSET_VERSION, "t": created_at.isoformat(), "i": row_id}
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()


def decode_keyset_cursor(cursor: str | None) -> KeysetKey | None:
    """Decode a keyset cursor, or None if absent.

    Raises:
        ValueError: if the cursor is not a keyset cursor this version issued.
            Callers should reject rather than fall back to the first page —
            serving page one to a request for page five is how a scrolling
            reader ends up with silently duplicated rows.
    """
    if cursor is None:
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
        version = payload["v"]
        created_at = datetime.fromisoformat(payload["t"])
        row_id = str(payload["i"])
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"malformed pagination cursor: {cursor!r}") from exc
    if version != _KEYSET_VERSION:
        raise ValueError(f"unsupported pagination cursor version: {version!r}")
    return created_at, row_id


__all__ = [
    "KeysetKey",
    "decode_cursor",
    "decode_keyset_cursor",
    "encode_cursor",
    "encode_keyset_cursor",
]
