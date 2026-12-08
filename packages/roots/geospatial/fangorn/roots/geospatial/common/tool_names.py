"""Length-safe, stable names for tools generated from upstream metadata.

Xylem drops any tool whose qualified name (``{server_id}_{tool_name}``) exceeds
``MAX_TOOL_NAME_LENGTH``, so a server that derives tool names from upstream
metadata (an ArcGIS service name, a WFS typename) must fit them to that budget
itself. Every derived suffix is a digest of the input rather than Python's
per-process salted ``hash()``, so a name is the same on every restart and
replica — saved plans and scripts keep resolving.
"""

import hashlib
from collections.abc import Container

from fangorn.heartwood.utils.naming import MAX_TOOL_NAME_LENGTH

DIGEST_LENGTH = 8


def stable_digest(text: str, length: int = DIGEST_LENGTH) -> str:
    """Return a short hex digest of ``text`` that is stable across processes.

    Args:
        text: Input to digest.
        length: Number of hex characters to keep.

    Returns:
        The first ``length`` hex characters of the SHA-1 of ``text``.
    """
    return hashlib.sha1(text.encode("utf-8"), usedforsecurity=False).hexdigest()[
        :length
    ]


def tool_name_budget(server_id: str | None) -> int:
    """Return the longest tool name whose qualified name still fits.

    Args:
        server_id: The server id the gateway prefixes the name with, or None
            when unknown (only the bare-name limit then applies).

    Returns:
        Maximum tool-name length in characters.
    """
    if not server_id:
        return MAX_TOOL_NAME_LENGTH
    return MAX_TOOL_NAME_LENGTH - len(server_id) - 1


def fit_tool_name(
    name: str,
    *,
    server_id: str | None,
    existing: Container[str] = frozenset(),
) -> str:
    """Fit a generated tool name to the qualified-name limit and dedupe it.

    A name over budget is truncated and ends in a digest of the full name, so
    two long names sharing a prefix stay distinct and each is stable. A name
    already in ``existing`` gets the lowest free numeric suffix (``2``, ``3``,
    ...), trimmed so the result still fits.

    Args:
        name: Candidate tool name (already cleaned to the allowed charset).
        server_id: Server id the gateway prefixes the name with.
        existing: Names already taken on this server.

    Returns:
        A name no longer than ``tool_name_budget(server_id)`` and not in
        ``existing``.
    """
    budget = tool_name_budget(server_id)
    if len(name) > budget:
        name = name[: budget - DIGEST_LENGTH] + stable_digest(name)
    if name not in existing:
        return name

    suffix = 2
    while True:
        candidate = name[: budget - len(str(suffix))] + str(suffix)
        if candidate not in existing:
            return candidate
        suffix += 1
