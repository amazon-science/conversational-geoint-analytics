"""In-sandbox ``help()`` — let the agent introspect the SDK at runtime.

The prompt carries a one-line-per-method SDK catalogue. But a Python author's
reflex is ``help(data)`` / ``help(obj.sql)`` — inspect the actual objects in
scope. This provides exactly that: a ``help`` bound to the session's live SDK
namespaces, so the agent can discover full signatures and docstrings for what
it *has*, without a textual search and without the full catalogue sitting in
context.

Behaviour:
* ``help()`` — list every SDK namespace in scope and its public methods
  (signatures + first-line docs). The at-a-glance map of "what can I call".
* ``help(data)`` / ``help("data")`` — full detail for one namespace: every
  method's signature and complete docstring.
* ``help(obj.sql)`` / ``help(anything_else)`` — falls through to Python's
  builtin help, so it stays familiar for methods, classes, and stdlib objects.

``help`` is injected per session bound to that session's namespaces, so it
reflects the agent's real scopes (chat vs a spawned worker) rather than a
static list.
"""

from __future__ import annotations

import builtins
from typing import Any

from fangorn.entmoot.infrastructure.sandbox.sdk_registry import (
    _describe_namespace,
    describe_namespaces,
)


def build_help(namespaces: dict[str, Any], omit: frozenset[str] = frozenset()) -> Any:
    """Build a ``help`` callable bound to the given SDK namespaces.

    Args:
        namespaces: The SDK namespace objects injected into this sandbox
            (name → instance), e.g. ``{"data": DataNamespace(...), ...}``.
        omit: Qualified methods this run does not offer (``"ui.snapshot"``
            when no browser answers it), left out like the SDK reference.

    Returns:
        A function suitable for injection into the sandbox as ``help``.
    """
    # Map both the namespace name ("data") and the instance id back to a name,
    # so help(data) and help("data") both resolve to our rich description.
    by_name = dict(namespaces)
    by_id = {id(ns): name for name, ns in namespaces.items()}

    def _sdk_help(obj: Any = None) -> None:
        # help() — the whole SDK surface in scope.
        if obj is None:
            print(_overview(namespaces, omit))
            return

        # help("data") — a namespace by name.
        if isinstance(obj, str) and obj in by_name:
            text = _describe_namespace(obj, by_name[obj], omit=omit)
            print(text or f"{obj}: (no methods)")
            return

        # help(data) — a namespace by instance.
        name = by_id.get(id(obj))
        if name is not None:
            print(_describe_namespace(name, obj, omit=omit) or f"{name}: (no methods)")
            return

        # Anything else (a bound method, a class, a stdlib object): defer to
        # Python's builtin help — the familiar behaviour the agent expects.
        builtins.help(obj)

    _sdk_help.__doc__ = (
        "Introspect the SDK (or anything else).\n"
        "  help()            → list all SDK namespaces and their methods\n"
        "  help(data)        → full signatures + docs for the `data` namespace\n"
        "  help(obj.sql)     → docs for a specific method (builtin help)\n"
    )
    return _sdk_help


def _overview(namespaces: dict[str, Any], omit: frozenset[str] = frozenset()) -> str:
    """One-screen map of every namespace in scope and its methods."""
    if not namespaces:
        return "No SDK namespaces are available in this session."
    header = (
        "SDK namespaces available this session (call help(<namespace>) for full "
        "signatures + docs, e.g. help(data)):\n"
    )
    body = describe_namespaces(namespaces, omit=omit)
    return header + body


__all__ = ["build_help"]
