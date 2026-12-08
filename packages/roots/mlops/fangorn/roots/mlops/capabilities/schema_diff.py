"""Hash a capability's interface, and classify how a candidate changes it.

A capability's interface is its transport ``kind``, its ``input_schema`` (the
tool's arguments) and its ``output_schema`` (what a call returns). The
classification is conservative: a change is ``compatible`` only in the few
cases known to keep every existing call working, and ``breaking`` otherwise.

Pure functions, no I/O.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from fangorn.heartwood.enums import CapabilityKind
from fangorn.heartwood.models import CapabilityInfo
from fangorn.roots.core.schema_fields import FEATURE_ORDER_EXTENSION

# Documentation keywords, left out of the hash and the comparison. ``default``
# is not one: it changes what an omitted argument means.
_ANNOTATIONS = frozenset({"title", "description", "examples", "$comment"})
# Keywords whose value maps names to subschemas; the names are data, not keywords.
_SCHEMA_MAPS = frozenset({
    "properties",
    "patternProperties",
    "$defs",
    "definitions",
    "dependentSchemas",
})
# Keywords whose value is one subschema, or a list of them.
_SCHEMA_VALUES = frozenset({
    "items",
    "additionalProperties",
    "additionalItems",
    "contains",
    "not",
    "if",
    "then",
    "else",
    "propertyNames",
    "unevaluatedProperties",
    "unevaluatedItems",
    "allOf",
    "anyOf",
    "oneOf",
    "prefixItems",
})
# What the input comparison classifies; any other difference is breaking.
_INPUT_CLASSIFIED = frozenset({"properties", "required", FEATURE_ORDER_EXTENSION})
# Longest value a reason quotes before it is cut short.
_QUOTE_LIMIT = 60


class SchemaReport(BaseModel):
    """A candidate's interface hash, and how it changes the active version's."""

    model_config = ConfigDict(frozen=True)

    hash: str
    change: Literal["new", "none", "compatible", "breaking"]
    reasons: list[str] = []


def canonical_schema(schema: Any) -> Any:
    """``schema`` without annotations, in a form that compares and hashes stably.

    ``required`` and ``enum`` are sorted, since their order means nothing; object
    keys are sorted when serialized. ``x-fangorn-feature-order`` is an order and
    is kept. Property names are kept even when they spell a keyword.
    """
    if isinstance(schema, list):
        return [canonical_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key in _ANNOTATIONS:
            continue
        if key in _SCHEMA_MAPS and isinstance(value, dict):
            out[key] = {name: canonical_schema(sub) for name, sub in value.items()}
        elif key in _SCHEMA_VALUES:
            out[key] = canonical_schema(value)
        elif key in ("required", "enum") and isinstance(value, list):
            out[key] = sorted(value, key=_json)
        else:
            out[key] = value
    return out


def with_inherited_input_keys(
    candidate: dict[str, Any], active: dict[str, Any]
) -> dict[str, Any]:
    """``candidate`` with the top-level keys it omits taken from ``active``.

    An agent writes a retrain's schema afresh and routinely leaves out a key the
    active version has (``"type": "object"``, ``additionalProperties``), which
    :func:`schema_report` would call breaking although no caller sees a
    difference. Only omitted keys outside the classified ones are inherited: a
    key the candidate sets is its own, so a real change is still judged.

    Args:
        candidate: The input_schema being registered.
        active: The active version's input_schema.

    Returns:
        ``candidate`` with the inherited keys added.
    """
    inherited = {
        k: v
        for k, v in active.items()
        if k not in _INPUT_CLASSIFIED and k not in candidate
    }
    return {**inherited, **candidate}


def interface_hash(info: CapabilityInfo) -> str:
    """SHA-256 of ``info``'s canonical interface, as 64 hex characters."""
    canonical = {
        "kind": CapabilityKind(info.kind).value,
        "input": canonical_schema(info.input_schema),
        "output": canonical_schema(info.output_schema),
    }
    return hashlib.sha256(_json(canonical).encode()).hexdigest()


def schema_report(
    active: CapabilityInfo | None, candidate: CapabilityInfo
) -> SchemaReport:
    """How ``candidate``'s interface changes ``active``'s.

    Args:
        active: The active version, or None when the capability has none.
        candidate: The version being registered.

    Returns:
        ``new`` with no active version, ``none`` when the interfaces hash the
        same, else ``compatible`` or ``breaking``, with the reasons.
    """
    digest = interface_hash(candidate)
    if active is None:
        return SchemaReport(hash=digest, change="new")
    if interface_hash(active) == digest:
        return SchemaReport(hash=digest, change="none")
    breaking: list[str] = []
    compatible: list[str] = []
    old_kind, new_kind = CapabilityKind(active.kind), CapabilityKind(candidate.kind)
    if old_kind != new_kind:
        breaking.append(f"kind changed from {old_kind.value} to {new_kind.value}")
    if canonical_schema(active.output_schema) != canonical_schema(
        candidate.output_schema
    ):
        breaking.append("output_schema changed")
    old = canonical_schema(active.input_schema)
    new = canonical_schema(candidate.input_schema)
    old_props = old.get("properties") or {}
    new_props = new.get("properties") or {}
    removed = old_props.keys() - new_props.keys()
    added = new_props.keys() - old_props.keys()
    old_required = set(old.get("required", []))
    new_required = set(new.get("required", []))
    for name in sorted(removed):
        breaking.append(f"input {name!r} was removed")
    for name in sorted(added):
        if name in new_required:
            breaking.append(f"required input {name!r} was added")
        elif new_kind == CapabilityKind.TABULAR:
            # A tabular model is sent every feature it declares.
            breaking.append(f"input {name!r} was added to a tabular model")
        else:
            compatible.append(f"optional input {name!r} was added")
    for name in sorted(old_props.keys() & new_props.keys()):
        if old_props[name] != new_props[name]:
            breaking.append(f"input {name!r} changed")
    for name in sorted(new_required - old_required - added):
        breaking.append(f"input {name!r} became required")
    for name in sorted(old_required - new_required - removed):
        compatible.append(f"input {name!r} became optional")
    old_rest, new_rest = _rest(old), _rest(new)
    for key in sorted(old_rest.keys() | new_rest.keys()):
        if (key in old_rest, old_rest.get(key)) != (key in new_rest, new_rest.get(key)):
            breaking.append(
                f"input_schema changed outside its properties: {key!r} was "
                f"{_quote(old_rest, key)}, now {_quote(new_rest, key)}"
            )
    if old.get(FEATURE_ORDER_EXTENSION) != new.get(FEATURE_ORDER_EXTENSION):
        compatible.append("the feature order changed")
    if breaking or not compatible:
        return SchemaReport(
            hash=digest, change="breaking", reasons=breaking or ["interface changed"]
        )
    return SchemaReport(hash=digest, change="compatible", reasons=compatible)


def _rest(schema: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in schema.items() if k not in _INPUT_CLASSIFIED}


def _quote(schema: dict[str, Any], key: str) -> str:
    """``schema[key]`` as short JSON for a reason, or ``absent``."""
    if key not in schema:
        return "absent"
    text = _json(schema[key])
    return text if len(text) <= _QUOTE_LIMIT else f"{text[: _QUOTE_LIMIT - 3]}..."


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))
