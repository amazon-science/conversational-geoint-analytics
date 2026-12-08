"""Render the runtime notices attached to a tool result so the agent reads them.

The invoker attaches guidance to a result it returns (``note`` for a replayed or
repeated call; a cap or truncation flag from the tool itself; ``warnings``). They
land in the pydantic ``model_extra`` of the handle, which a compact ``repr`` does
not print, so the agent never saw them. Every handle/result ``repr`` appends
``notice_suffix(self)`` instead, so one rule decides what surfaces and a new
notice key only has to be added here.
"""

from __future__ import annotations

from typing import Any

NOTICE_KEYS: tuple[str, ...] = ("note", "notice", "warnings", "truncated")
"""Extras that carry guidance for the agent, in display order."""


def collect_notices(source: Any) -> list[str]:
    """Return the human-readable notices carried by a handle or dict.

    Args:
        source: A pydantic model (read via ``model_extra``) or a plain dict.

    Returns:
        One line per notice; empty when none is attached or all are falsy.
    """
    if isinstance(source, dict):
        extra = source
    else:
        extra = getattr(source, "model_extra", None) or {}
    lines: list[str] = []
    for key in NOTICE_KEYS:
        value = extra.get(key)
        if not value:
            continue
        if isinstance(value, (list, tuple)):
            lines.extend(f"{key}: {item}" for item in value if item)
        elif value is True:
            lines.append(f"{key}: result was cut short")
        else:
            lines.append(str(value) if key in {"note", "notice"} else f"{key}: {value}")
    return lines


def notice_suffix(source: Any) -> str:
    """Notices as a block to append to a one-line ``repr`` (empty when none).

    Each notice goes on its own line below the handle line.
    """
    lines = collect_notices(source)
    if not lines:
        return ""
    return "\n" + "\n".join(f"  ! {line}" for line in lines)


__all__ = ["NOTICE_KEYS", "collect_notices", "notice_suffix"]
