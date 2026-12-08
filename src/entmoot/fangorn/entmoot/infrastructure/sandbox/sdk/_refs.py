"""Shared handle → id resolution for SDK namespaces.

``scripts`` and ``artifacts`` both need the same thing: turn whatever the agent
is holding — a WorkspaceObject/handle exposing ``.id``, a ref dict with
``["id"]``, or a bare id string — into a plain id string, and reject anything
else with an agent-facing message that names the fix. That message carries the
contract: pass the handle you got back, don't hand-transcribe an id (asked to
retype an id, the model reaches for the ``tooluse_…`` id in context instead of
the dataset id).

This is that one resolution, in one place, with the caller-specific guidance
passed in — so the two namespaces can't drift (previously two near-verbatim
copies differing only in the guidance string).
"""

from __future__ import annotations

from typing import Any


def resolve_id(value: Any, *, prefix: str, suffix: str = "") -> str:
    """Resolve a handle / ref dict / bare id string to an id string.

    Accepts a handle exposing ``.id``, a dict carrying ``["id"]``, or a
    non-empty id string, and returns the id. When ``value`` carries no usable
    id, raises ``ValueError`` shaped as ``"{prefix} Got <Type> with no usable
    id.[ {suffix}]"`` — ``prefix`` states what the arg must be, ``suffix``
    (optional) steers the agent to the right call.

    Args:
        value: The object the agent passed (handle, ref dict, or id string).
        prefix: Sentence stating the required shape (e.g. names the arg).
        suffix: Optional trailing sentence with the concrete fix.

    Returns:
        The resolved id string.

    Raises:
        ValueError: If no non-empty id can be resolved from ``value``.
    """
    if isinstance(value, str):
        if value.strip():
            return value
    else:
        ident = getattr(value, "id", None)
        if ident is None and isinstance(value, dict):
            ident = value.get("id")
        if isinstance(ident, str) and ident.strip():
            return ident
    message = f"{prefix} Got {type(value).__name__} with no usable id."
    if suffix:
        message += f" {suffix}"
    raise ValueError(message)


def handle_size(value: Any) -> int | None:
    """Row count from a dataset handle / ref dict, or None when unknown.

    Reads the row count off a ``WorkspaceObject`` handle (``.size``) or a ref
    dict (``["size"]``). A bare id string carries no count → ``None`` (unknown,
    NOT empty) — callers only act on emptiness they can actually observe, never
    a guess. Used by ``geo.correlate`` (reject an empty input) and kept shared so
    any future namespace that needs the size ladder reuses this one rather than
    re-deriving it (same rationale as ``resolve_id``).
    """
    size: Any = None
    if isinstance(value, dict):
        size = value.get("size")
    elif not isinstance(value, str):
        size = getattr(value, "size", None)
    if size is None:
        return None
    try:
        return int(size)
    except (TypeError, ValueError):
        return None
