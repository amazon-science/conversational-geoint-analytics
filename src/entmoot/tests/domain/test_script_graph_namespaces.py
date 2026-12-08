"""The script-graph namespace set must equal the sandbox's, plus the legacy name.

`_SDK_NAMESPACES` in `domain/script_graph.py` decides which calls become steps and
nodes in the "what this does" view. It cannot import `NAMESPACE_REGISTRY` — domain
must not depend on infrastructure — so the two were kept in sync by hand and
drifted: `alerts` and `ui` were missing. Every saved script is granted `alerts`, so
a script whose whole purpose was `alerts.alarm(...)` rendered no step and no node.

A test can import both layers, so the equality is asserted here.
"""

from __future__ import annotations

from fangorn.entmoot.domain.script_graph import _KIND_BY_NAMESPACE, _SDK_NAMESPACES
from fangorn.entmoot.infrastructure.sandbox.sdk_registry import NAMESPACE_REGISTRY

# `reports` is the pre-rename name of `artifacts`. A graph is derived from a
# script's STORED code at read time, so scripts saved before the rename still
# contain `reports.create` and must keep rendering. It is deliberately not a
# sandbox namespace — nothing new can call it.
LEGACY_NAMESPACES = frozenset({"reports"})


def test_sdk_namespaces_match_the_sandbox_registry() -> None:
    expected = set(NAMESPACE_REGISTRY) | LEGACY_NAMESPACES
    missing = sorted(expected - _SDK_NAMESPACES)
    extra = sorted(_SDK_NAMESPACES - expected)
    assert not missing, (
        f"Namespaces the sandbox grants but the graph ignores: {missing} — "
        "calls to these render no step and no node"
    )
    assert not extra, (
        f"Namespaces the graph describes that the sandbox does not grant: {extra} — "
        f"add to LEGACY_NAMESPACES with a reason if intentional"
    )


def test_every_namespace_has_a_node_kind() -> None:
    """An unmapped namespace silently renders as the generic "other" kind."""
    unmapped = sorted(_SDK_NAMESPACES - set(_KIND_BY_NAMESPACE))
    assert not unmapped, (
        f"Namespaces with no node kind: {unmapped} — they render as 'other', "
        "which tells the reader nothing about what the step does"
    )
