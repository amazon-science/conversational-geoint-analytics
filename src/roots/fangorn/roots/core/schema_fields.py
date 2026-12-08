"""JSON Schema property helpers shared by the dynamic-tool servers.

Servers that build MCP tools at runtime from a JSON Schema — the capabilities
server (MLOps) from a registered model's input schema, the openapi connector
from an API spec — turn that schema into the Pydantic field specs FastMCP's
``create_model`` accepts, and read the training-time column order a schema
carries in ``x-fangorn-feature-order``.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field

# JSON Schema extension that carries training-time column order for
# tabular capabilities. Load-bearing for two reasons:
#
# 1. sklearn's ``_check_feature_names`` rejects DataFrames whose
#    column order differs from ``fit()``-time; our wire payload must
#    match training order exactly.
# 2. PostgreSQL's JSONB column type normalises object keys to sorted
#    order on write (documented behaviour for fast b-tree indexing).
#    That means ``input_schema["properties"]`` round-trips through
#    the DB as alphabetical. We can't rely on JSON-object insertion
#    order surviving the capabilities catalogue.
#
# Arrays in JSONB preserve order, so the extension stores the names
# as an ordered list. ``RegisterCapability`` injects this field from
# ``properties.keys()`` at write-time (pre-persist), before JSONB
# normalisation has a chance to lose the order. Downstream consumers
# (transport, Xylem tool projection, any future kserve ingestor) all
# read from the same extension.
FEATURE_ORDER_EXTENSION = "x-fangorn-feature-order"


def _first_non_null_type(t: Any) -> str | None:
    """Return ``t`` if it names a non-null type, or the first such list entry."""
    if isinstance(t, str):
        return t if t != "null" else None
    if isinstance(t, list):
        for entry in t:
            if isinstance(entry, str) and entry != "null":
                return entry
    return None


def json_schema_type(prop: dict[str, Any]) -> str:
    """Resolve the primitive type of a JSON-Schema property.

    Tolerates Pydantic's ``anyOf: [{type: X}, {type: null}]`` shape that
    round-trips through ``model_json_schema()`` for optional fields —
    the outer dict has no top-level ``type`` key, so we pick the first
    non-null branch. A list-valued ``type`` (``["integer", "null"]``) is
    resolved the same way. Without this fallback, the whole property reads
    as the default "string" and the smoke sample gets a type-mismatched
    placeholder.

    Args:
        prop: One JSON-Schema property definition.

    Returns:
        The JSON-Schema primitive type name, ``"string"`` when unresolvable.
    """
    t = prop.get("type")
    resolved = _first_non_null_type(t)
    if resolved is not None:
        return resolved
    any_of = prop.get("anyOf") or prop.get("oneOf")
    if isinstance(any_of, list):
        for branch in any_of:
            if isinstance(branch, dict):
                bt = _first_non_null_type(branch.get("type"))
                if bt is not None:
                    return bt
    return "string"


def jsonschema_to_pydantic_fields(
    schema: dict[str, Any],
) -> dict[str, tuple[type, Any]]:
    """Derive FastMCP-compatible Pydantic field specs from a JSON Schema.

    The training flow emits proper JSON Schema from the MLflow
    signature; this helper turns it into kwargs FastMCP's
    ``create_model`` accepts. Kept small and permissive — the KServe
    predictor does the real schema enforcement, so we prefer "allow
    and forward" over "reject at the boundary."

    Fields are declared in ``x-fangorn-feature-order`` when present.
    Pydantic's ``model_json_schema()`` (what FastMCP advertises to
    callers) emits properties in field-declaration order, so this
    keeps training-time column order visible to the LLM writing the
    tool arguments.
    """
    type_map: dict[str, type] = {
        "string": str,
        "integer": int,
        "number": float,
        "boolean": bool,
        "array": list,
        "object": dict,
    }
    properties = (schema or {}).get("properties") or {}
    required = set((schema or {}).get("required") or [])
    # Use the feature-order extension when present so Pydantic's field
    # declaration order matches training-time column order, not the
    # JSONB-normalised alphabetical order we read from Postgres.
    order = (schema or {}).get(FEATURE_ORDER_EXTENSION)
    if isinstance(order, list) and all(isinstance(x, str) for x in order):
        ordered_items: list[tuple[str, dict[str, Any]]] = [
            (name, properties[name]) for name in order if name in properties
        ]
        # Tolerate properties the caller added but didn't list in the
        # extension — append at the end.
        for name, prop in properties.items():
            if name not in order:
                ordered_items.append((name, prop))
    else:
        ordered_items = list(properties.items())
    fields: dict[str, tuple[type, Any]] = {}
    for prop_name, prop in ordered_items:
        # json_schema_type resolves Pydantic's ``anyOf [X, null]`` optional
        # shape and a list-valued ``type`` to the non-null primitive.
        py_type: Any = type_map.get(json_schema_type(prop), str)
        description = prop.get("description") or None
        if prop_name in required:
            fields[prop_name] = (
                py_type,
                Field(description=description) if description else Field(),
            )
        else:
            fields[prop_name] = (
                py_type | None,
                Field(default=None, description=description)
                if description
                else Field(default=None),
            )
    return fields


__all__ = [
    "FEATURE_ORDER_EXTENSION",
    "json_schema_type",
    "jsonschema_to_pydantic_fields",
]
