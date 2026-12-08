"""Tests for ``FangornMCP.parse_tool_arguments``.

Roots' location guard reads typed tool arguments through this method. If an
MCP SDK change moves how tools validate their arguments, these fail rather than
the guard silently seeing no arguments and passing every call.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from pydantic import BaseModel, ValidationError

from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.mcp.models import MCPServerSettings
from fangorn.heartwood.mcp.server import FangornMCP
from fangorn.heartwood.models import WorkspaceObject

LOCATION = "s3://bucket/xylem/ws-1/src/data.parquet"


class _Options(BaseModel):
    limit: int = 10


@pytest.fixture
def app():
    app = FangornMCP(config=MCPServerSettings(server_name="t"), name="t")

    @app.tool()
    def read(dataset: WorkspaceObject, options: _Options, schema: str = "") -> str:
        return dataset.location

    return app


def _dataset() -> dict:
    return WorkspaceObject(
        id="ds-1",
        workspace_id="ws-1",
        title="t",
        structure=DataStructure.STRUCTURED,
        mime_type="application/vnd.apache.parquet",
        location=LOCATION,
    ).model_dump(mode="json")


class TestParseToolArguments:
    def test_returns_validated_models_for_a_known_tool(self, app):
        parsed = app.parse_tool_arguments(
            "read", {"dataset": _dataset(), "options": {"limit": 3}, "schema": "s"}
        )
        assert parsed is not None
        assert isinstance(parsed["dataset"], WorkspaceObject)
        assert parsed["dataset"].location == LOCATION
        assert parsed["options"] == _Options(limit=3)
        assert parsed["schema"] == "s"

    def test_json_encoded_argument_is_pre_parsed(self, app):
        """Clients may send a model argument as a JSON string; the tool parses
        it, so the guard must see the same model."""
        parsed = app.parse_tool_arguments(
            "read", {"dataset": json.dumps(_dataset()), "options": "{}"}
        )
        assert parsed is not None
        assert isinstance(parsed["dataset"], WorkspaceObject)

    def test_unknown_tool_returns_none(self, app):
        assert app.parse_tool_arguments("nope", {}) is None

    def test_invalid_arguments_raise_validation_error(self, app):
        with pytest.raises(ValidationError):
            app.parse_tool_arguments("read", {"dataset": 1})

    def test_tool_without_an_argument_model_fails_closed(self, app):
        tool = app._tool_manager.get_tool("read")
        object.__setattr__(tool, "fn_metadata", SimpleNamespace())
        with pytest.raises(RuntimeError, match="no argument model"):
            app.parse_tool_arguments("read", {})
