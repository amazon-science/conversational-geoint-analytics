"""OpenAPI operation extraction.

Walks the parsed spec and yields one :class:`Operation` per (path,
method) pair, merging path-level parameters, operation-level
parameters, and the JSON request body into a single JSON Schema
suitable for :func:`fangorn.roots.core.schema_fields.jsonschema_to_pydantic_fields`.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

# The subset of HTTP methods that OpenAPI 3.x recognises as operation
# verbs on a path item. ``trace`` and ``head`` are legal but rare and
# almost never useful as MCP tools; we still surface them if the user
# opts in via ``include_methods``.
_OPENAPI_METHODS: tuple[str, ...] = (
    "get",
    "put",
    "post",
    "delete",
    "options",
    "head",
    "patch",
    "trace",
)


class Operation(BaseModel):
    """One OpenAPI operation, in the shape the tool builder needs.

    A frozen Pydantic model (not a stdlib dataclass) to stay consistent
    with the rest of the Fangorn data-model surface — mirrors
    ``fangorn.roots.mlops.capabilities.store.Capability``.
    """

    model_config = ConfigDict(frozen=True)

    tool_name: str
    """Canonical MCP tool name derived from ``operationId``."""

    method: str
    """HTTP method (lowercase)."""

    path: str
    """The raw OpenAPI path template — may contain ``{name}`` placeholders."""

    summary: str
    description: str
    tags: tuple[str, ...]

    parameters: tuple[dict[str, Any], ...] = ()
    """Merged (path-level + operation-level) parameters, each with
    ``name``/``in``/``required``/``schema``."""

    request_body_schema: dict[str, Any] | None = None
    """JSON Schema for ``application/json`` request body content, if any."""

    request_body_required: bool = False
    request_body_content_type: str | None = None
    """The content type we speak on the wire (currently only ``application/json``
    is supported; xml/form bodies fall through as an opaque ``body`` string)."""

    tool_input_schema: dict[str, Any] = Field(default_factory=dict)
    """The JSON Schema published to the MCP client — one flat object
    with properties for every path/query/header parameter and every
    request-body property, plus (when the body is not a JSON object)
    a single ``body`` property carrying the raw payload."""

    @property
    def inlined_body_property_names(self) -> tuple[str, ...]:
        """Names of the request-body properties inlined as top-level tool args.

        THE single predicate for "is this body an inlined JSON object?" — both
        the published schema (:func:`_build_input_schema`) and the invocation
        handler (``fangorn.roots.connectors.openapi._dynamic``) branch on this, so the two can
        never drift into advertising inlined properties while the handler looks
        for a ``body`` kwarg that never arrives. Empty tuple ⇒ the body is
        absent or not a plain JSON object (raw array/string/non-JSON), which
        both sides surface as a single ``body`` arg instead.
        """
        return _inlined_body_property_names(self.request_body_schema)


def _inlined_body_property_names(
    body_schema: dict[str, Any] | None,
) -> tuple[str, ...]:
    """Property names of a JSON-object request body (see the property above)."""
    if (
        isinstance(body_schema, dict)
        and body_schema.get("type") == "object"
        and isinstance(body_schema.get("properties"), dict)
    ):
        return tuple(body_schema["properties"])
    return ()


def extract_operations(
    spec: dict[str, Any],
    *,
    include_methods: set[str] | None = None,
    include_tags: set[str] | None = None,
    exclude_tags: set[str] | None = None,
) -> list[Operation]:
    """Walk ``spec.paths`` and return one :class:`Operation` per (path, method).

    Args:
        spec: Fully-resolved OpenAPI 3.x document (local refs inlined).
        include_methods: HTTP methods to include (lowercase). ``None`` =
            all standard OpenAPI methods.
        include_tags: If non-empty, an operation is kept only when it
            declares at least one tag in this set.
        exclude_tags: Operations declaring any tag in this set are dropped.

    Returns:
        A list of operations in spec order.
    """
    method_filter = (
        {m.lower() for m in include_methods}
        if include_methods
        else set(_OPENAPI_METHODS)
    )
    include_tags = include_tags or set()
    exclude_tags = exclude_tags or set()

    paths = (spec.get("paths") or {}) if isinstance(spec, dict) else {}
    ops: list[Operation] = []
    seen_names: set[str] = set()

    for path, path_item in paths.items():
        if not isinstance(path_item, dict):
            continue
        path_level_params = _params_of(path_item.get("parameters"))
        for method in _OPENAPI_METHODS:
            if method not in method_filter:
                continue
            op = path_item.get(method)
            if not isinstance(op, dict):
                continue

            tags = tuple(t for t in (op.get("tags") or []) if isinstance(t, str))
            if include_tags and not (set(tags) & include_tags):
                continue
            if exclude_tags and (set(tags) & exclude_tags):
                continue

            merged_params = _merge_params(
                path_level_params, _params_of(op.get("parameters"))
            )
            body_schema, body_required, body_content_type = _extract_request_body(
                op.get("requestBody")
            )
            input_schema = _build_input_schema(
                merged_params, body_schema, body_required
            )

            base_name = op.get("operationId") or _fallback_op_id(method, path)
            tool_name = _canonicalize_name(base_name)
            tool_name = _dedupe(tool_name, seen_names)
            seen_names.add(tool_name)

            ops.append(
                Operation(
                    tool_name=tool_name,
                    method=method,
                    path=path,
                    summary=str(op.get("summary") or ""),
                    description=str(op.get("description") or ""),
                    tags=tags,
                    parameters=tuple(merged_params),
                    request_body_schema=body_schema,
                    request_body_required=body_required,
                    request_body_content_type=body_content_type,
                    tool_input_schema=input_schema,
                )
            )

    return ops


def _params_of(node: Any) -> list[dict[str, Any]]:
    """Coerce a ``parameters`` node into a list of param dicts."""
    if not isinstance(node, list):
        return []
    return [p for p in node if isinstance(p, dict) and p.get("name") and p.get("in")]


def _merge_params(
    path_level: list[dict[str, Any]], op_level: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Merge path-level and operation-level parameters.

    Per OpenAPI 3.x §4.7.9.1, operation-level parameters override
    path-level parameters with the same ``(name, in)`` pair.
    """
    by_key: dict[tuple[str, str], dict[str, Any]] = {
        (p["name"], p["in"]): p for p in path_level
    }
    for p in op_level:
        by_key[(p["name"], p["in"])] = p
    return list(by_key.values())


def _extract_request_body(
    request_body: Any,
) -> tuple[dict[str, Any] | None, bool, str | None]:
    """Pick the JSON body schema out of ``requestBody.content``.

    We only speak ``application/json`` on the wire; other content types
    are surfaced as an opaque ``body`` string so the LLM can still call
    the operation (it just has to serialize the payload itself).
    """
    if not isinstance(request_body, dict):
        return None, False, None
    required = bool(request_body.get("required", False))
    content = request_body.get("content") or {}
    if not isinstance(content, dict):
        return None, required, None
    # Prefer JSON, then any concrete media type we can find.
    for candidate in ("application/json", *sorted(content.keys())):
        media = content.get(candidate)
        if not isinstance(media, dict):
            continue
        schema = media.get("schema")
        if isinstance(schema, dict):
            return schema, required, candidate
    return None, required, None


def _build_input_schema(
    params: list[dict[str, Any]],
    body_schema: dict[str, Any] | None,
    body_required: bool,
) -> dict[str, Any]:
    """Fuse parameters + request body into one flat JSON Schema object.

    Path/query/header params contribute a property named after the
    parameter. A JSON-object request body is inlined — its properties
    become top-level properties on the tool arg model, which keeps the
    LLM's call site flat. Non-object bodies (raw arrays, strings, or a
    non-JSON media type) surface as a single ``body`` property.
    """
    properties: dict[str, Any] = {}
    required: list[str] = []

    for param in params:
        name = param["name"]
        schema = dict(param.get("schema") or {"type": "string"})
        # Layer OpenAPI param description onto the schema description so
        # jsonschema_to_pydantic_fields picks it up.
        if param.get("description"):
            schema.setdefault("description", param["description"])
        properties[name] = schema
        if param.get("required"):
            required.append(name)

    if body_schema is not None:
        # Same predicate the handler uses (Operation.inlined_body_property_names)
        # so the published schema and the invocation path can't disagree.
        body_props = _inlined_body_property_names(body_schema)
        if body_props:
            for prop_name in body_props:
                # Body properties don't collide with same-named URL params
                # in practice; if they do, the URL param wins (it was
                # declared explicitly, the body property is inlined).
                if prop_name in properties:
                    continue
                properties[prop_name] = body_schema["properties"][prop_name]
            required.extend(body_schema.get("required") or [])
        else:
            properties["body"] = body_schema
            if body_required:
                required.append("body")

    schema: dict[str, Any] = {"type": "object", "properties": properties}
    # Deduplicate ``required`` while preserving order.
    if required:
        seen: set[str] = set()
        ordered = [r for r in required if not (r in seen or seen.add(r))]
        schema["required"] = ordered
    return schema


def _fallback_op_id(method: str, path: str) -> str:
    """Fabricate an operationId when the spec didn't supply one."""
    slug = re.sub(r"[^0-9a-zA-Z]+", "_", path).strip("_") or "root"
    return f"{method}_{slug}"


def _canonicalize_name(name: str) -> str:
    """Fold to the MCP tool-name canonical form.

    Strands (the MCP client layer) treats ``-`` and ``_`` as equivalent
    when deduping tool names, so we canonicalise to ``_`` and strip
    everything else that isn't alphanumeric/underscore.
    """
    cleaned = re.sub(r"[^0-9a-zA-Z_]+", "_", name.replace("-", "_"))
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    return cleaned or "operation"


def _dedupe(name: str, seen: set[str]) -> str:
    """Suffix ``_N`` when two operations canonicalise to the same name."""
    if name not in seen:
        return name
    n = 2
    while f"{name}_{n}" in seen:
        n += 1
    return f"{name}_{n}"
