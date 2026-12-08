"""Size limits on admin-authored prompt content.

Skills, context blocks and the base prompt all end up in model context, so each
is capped by a config field and refused on write rather than truncated later.
"""

from __future__ import annotations


class ContentTooLargeError(ValueError):
    """Content exceeds its configured size limit."""


def check_size(label: str, text: str, limit: int) -> None:
    """Refuse ``text`` longer than ``limit`` characters.

    Raises:
        ContentTooLargeError: Naming ``label``, the size, and the limit.
    """
    if len(text) > limit:
        raise ContentTooLargeError(
            f"{label} is {len(text)} chars; the limit is {limit}"
        )


__all__ = ["ContentTooLargeError", "check_size"]
