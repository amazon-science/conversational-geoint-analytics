"""Fetch and parse an OpenAPI 3.x specification.

The loader accepts an HTTP(S) URL or a filesystem path. JSON and YAML
are both supported — the format is chosen by file extension first,
falling back to a JSON-then-YAML parse attempt when ambiguous.

Local ``$ref`` resolution is done in-place: every ``{"$ref": "#/…"}``
node is replaced with a shallow copy of its target. External refs
(``$ref: "https://…"``) are NOT resolved — the connector treats them
as opaque schemas (``jsonschema_to_pydantic_fields`` is permissive and
will fall back to ``str``). This keeps startup deterministic and
avoids pulling secondary docs through the pod's network.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import yaml

from fangorn.roots.connectors.openapi.models.exceptions import OpenAPISpecError

# Hard ceiling on ref-chain depth. OpenAPI schemas of any legitimate
# design converge well under this; anything deeper is a self-referential
# cycle that would OOM the resolver.
_MAX_REF_DEPTH = 32


async def load_spec(
    spec_url: str,
    *,
    timeout: float = 30.0,
    cert: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """Fetch and parse an OpenAPI spec. Local refs are resolved in-place.

    Args:
        spec_url: HTTP(S) URL or filesystem path to the spec document.
        timeout: HTTP timeout for the fetch, in seconds.
        cert: Optional mTLS ``(cert, key)`` pair, used when the spec is served
            from the same NPE-protected host as the API so the fetch presents
            the same client cert as the operational client.

    Returns:
        The parsed spec as a nested dict, with local ``$ref`` nodes
        substituted for their targets.

    Raises:
        OpenAPISpecError: If the spec cannot be fetched or parsed.
    """
    raw = await _fetch(spec_url, timeout=timeout, cert=cert)
    parsed = _parse(raw, hint=spec_url)
    if not isinstance(parsed, dict):
        raise OpenAPISpecError(
            f"OpenAPI spec at {spec_url} did not parse to an object (got {type(parsed).__name__})."
        )
    if "openapi" not in parsed and "swagger" not in parsed:
        raise OpenAPISpecError(
            f"Document at {spec_url} does not look like OpenAPI/Swagger "
            f"(no ``openapi`` or ``swagger`` version key)."
        )
    return _resolve_refs(parsed)


async def _fetch(
    spec_url: str, *, timeout: float, cert: tuple[str, str] | None = None
) -> str:
    """Fetch the spec bytes from HTTP or the filesystem."""
    scheme = urlparse(spec_url).scheme.lower()
    if scheme in {"http", "https"}:
        try:
            async with httpx.AsyncClient(
                timeout=timeout, follow_redirects=True, cert=cert
            ) as client:
                response = await client.get(spec_url)
                response.raise_for_status()
                return response.text
        except httpx.HTTPError as e:
            raise OpenAPISpecError(f"Fetching {spec_url} failed: {e}") from e
    # Filesystem path (empty scheme, or ``file://``).
    path = Path(urlparse(spec_url).path) if scheme == "file" else Path(spec_url)
    try:
        return path.read_text(encoding="utf-8")
    except OSError as e:
        raise OpenAPISpecError(f"Reading {path} failed: {e}") from e


def _parse(raw: str, *, hint: str) -> Any:
    """Parse JSON or YAML by extension, falling back to trial parsing."""
    lowered = hint.lower()
    try:
        if lowered.endswith((".yaml", ".yml")):
            return yaml.safe_load(raw)
        if lowered.endswith(".json"):
            return json.loads(raw)
        # Ambiguous — try JSON first (faster, stricter), then YAML.
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return yaml.safe_load(raw)
    except (json.JSONDecodeError, yaml.YAMLError) as e:
        raise OpenAPISpecError(f"Parsing spec from {hint} failed: {e}") from e


def _resolve_refs(spec: dict[str, Any]) -> dict[str, Any]:
    """Inline every local ``$ref`` in the spec.

    JSON pointer support is intentionally minimal — the resolver walks
    ``#/…/…`` paths against the root spec. External refs are left as-is
    so downstream schema consumers see the raw ``$ref`` and can degrade
    gracefully. The depth counter guards against self-referential
    schemas (a ``Node`` that ``$ref``s ``Node``) which are legal
    OpenAPI but would infinitely recurse here.
    """

    def _walk(node: Any, depth: int) -> Any:
        if depth > _MAX_REF_DEPTH:
            return node
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/"):
                target = _resolve_pointer(spec, ref)
                if target is not None:
                    # Recurse so nested refs in the target also inline.
                    return _walk(target, depth + 1)
                return node
            return {k: _walk(v, depth + 1) for k, v in node.items()}
        if isinstance(node, list):
            return [_walk(v, depth + 1) for v in node]
        return node

    return _walk(spec, 0)


def _resolve_pointer(root: dict[str, Any], ref: str) -> Any:
    """Resolve a ``#/a/b/c`` JSON pointer against ``root``."""
    parts = ref.removeprefix("#/").split("/")
    node: Any = root
    for part in parts:
        # Per RFC 6901, ``~1`` decodes to ``/`` and ``~0`` decodes to ``~``.
        key = part.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and key in node:
            node = node[key]
        elif isinstance(node, list):
            try:
                node = node[int(key)]
            except (ValueError, IndexError):
                return None
        else:
            return None
    return node
