"""Loader unit tests — parsing and $ref resolution over a YAML spec."""

from __future__ import annotations

from pathlib import Path

import pytest

from fangorn.roots.connectors.openapi.models.exceptions import OpenAPISpecError
from fangorn.roots.connectors.openapi.spec import load_spec

FIXTURE = Path(__file__).parent / "fixtures" / "tic_tac_toe.yaml"


@pytest.mark.asyncio
async def test_loads_yaml_and_resolves_refs():
    spec = await load_spec(f"file://{FIXTURE}")

    # Top-level shape survived the parse.
    assert spec["openapi"].startswith("3.")
    assert "/board" in spec["paths"]

    # The `$ref: "#/components/schemas/mark"` on put-square's body must be
    # inlined — jsonschema_to_pydantic_fields cannot follow refs.
    body_schema = spec["paths"]["/board/{row}/{column}"]["put"]["requestBody"][
        "content"
    ]["application/json"]["schema"]
    assert body_schema["type"] == "string"
    assert body_schema["enum"] == [".", "X", "O"]

    # Nested `$ref` inside board.properties.winner must also be inlined.
    winner_prop = spec["paths"]["/board"]["get"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"]["properties"]["winner"]
    assert winner_prop["type"] == "string"


@pytest.mark.asyncio
async def test_rejects_non_openapi_document(tmp_path):
    bogus = tmp_path / "not-openapi.yaml"
    bogus.write_text("hello: world\n")
    with pytest.raises(OpenAPISpecError, match="does not look like OpenAPI"):
        await load_spec(str(bogus))


@pytest.mark.asyncio
async def test_missing_file_raises_spec_error(tmp_path):
    with pytest.raises(OpenAPISpecError):
        await load_spec(str(tmp_path / "does-not-exist.yaml"))
