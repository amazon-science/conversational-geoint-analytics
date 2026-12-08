"""Tests for the roots workspace location guard."""

from __future__ import annotations

import json

import mcp.types as types
import pytest
from mcp.shared.exceptions import McpError
from pydantic import BaseModel

from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.mcp import FangornMCP, MCPServerSettings, set_request_context
from fangorn.heartwood.models import WorkspaceObject
from fangorn.heartwood.utils import RequestContext
from fangorn.roots.core.workspace_location import (
    install_location_guard,
    require_workspace_location,
    workspace_objects,
)

WS = "ws-0123456789ab"
OTHER = "ws-ba9876543210"
BUCKET = "fangorn-data"
OWN = f"s3://{BUCKET}/xylem/{WS}/roots-platform-analytics/a.parquet"
FOREIGN = f"s3://{BUCKET}/xylem/{OTHER}/roots-platform-analytics/secret.parquet"


class Pair(BaseModel):
    left: WorkspaceObject
    right: WorkspaceObject | None = None


@pytest.fixture
def context():
    set_request_context(
        RequestContext(
            principal_id="user-1",
            principal_type="user",
            workspace_id=WS,
            scopes=["read"],
            auth_token="jwt",
        )
    )
    yield
    set_request_context(None)


@pytest.fixture
def app():
    server = FangornMCP(config=MCPServerSettings(), name="guarded")

    @server.tool(name="One")
    async def one(dataset: WorkspaceObject, limit: int = 10) -> str:
        return "ran"

    @server.tool(name="Many")
    async def many(datasets: list[WorkspaceObject], sql: str) -> str:
        return "ran"

    @server.tool(name="Nested")
    async def nested(pair: Pair, extra: dict[str, WorkspaceObject] | None) -> str:
        return "ran"

    @server.tool(name="Plain")
    async def plain(location: str) -> str:
        return "ran"

    install_location_guard(server, bucket=BUCKET)
    return server


def _obj(location: str, object_id: str = "ds-1") -> dict:
    return WorkspaceObject(
        id=object_id,
        workspace_id=WS,
        title="t",
        structure=DataStructure.STRUCTURED,
        mime_type="application/vnd.apache.parquet",
        location=location,
    ).model_dump(mode="json")


async def _call(app: FangornMCP, name: str, arguments: dict | str) -> tuple:
    """Run a CallToolRequest through the middleware; return (ran, result)."""
    calls: list = []

    async def final_handler(request):
        calls.append(request)
        return types.ServerResult(types.CallToolResult(content=[], isError=False))

    request = types.CallToolRequest(
        method="tools/call",
        params=types.CallToolRequestParams(name=name, arguments=arguments),
    )
    result = await app.middleware_stack.process_request(request, final_handler)
    return bool(calls), result.root


def _error(result: types.CallToolResult) -> dict:
    assert result.isError
    return json.loads(result.content[0].text)


class TestRequireWorkspaceLocation:
    def test_own_location_passes(self):
        require_workspace_location(OWN, workspace_id=WS, bucket=BUCKET, argument="d")

    def test_foreign_location_is_a_validation_error(self):
        with pytest.raises(McpError) as exc:
            require_workspace_location(
                FOREIGN, workspace_id=WS, bucket=BUCKET, argument="dataset"
            )
        payload = json.loads(exc.value.error.message)
        assert payload["error_code"] == ErrorCode.VALIDATION_ERROR
        assert "'dataset'" in payload["message"]
        assert OTHER not in payload["message"]
        assert "secret" not in payload["message"]

    @pytest.mark.parametrize("workspace_id", [None, ""])
    def test_no_workspace_is_refused(self, workspace_id):
        with pytest.raises(McpError) as exc:
            require_workspace_location(
                OWN, workspace_id=workspace_id, bucket=BUCKET, argument="d"
            )
        assert exc.value.error.data["error_code"] == ErrorCode.WORKSPACE_REQUIRED

    @pytest.mark.parametrize("bucket", [None, ""])
    def test_unconfigured_bucket_fails_closed(self, bucket):
        with pytest.raises(McpError) as exc:
            require_workspace_location(
                OWN, workspace_id=WS, bucket=bucket, argument="d"
            )
        assert exc.value.error.data["error_code"] == ErrorCode.VALIDATION_ERROR

    @pytest.mark.parametrize(
        "location",
        [
            "",
            "/etc/passwd",
            "file:///etc/passwd",
            f"s3://other/xylem/{WS}/a.parquet",
            f"s3://{BUCKET}/xylem/{WS}/../{OTHER}/a.parquet",
            f"s3://{BUCKET}/xylem/*/a.parquet",
            f"s3://{BUCKET}/predictors/{WS}/model",
        ],
    )
    def test_non_workspace_locations_are_refused(self, location):
        with pytest.raises(McpError):
            require_workspace_location(
                location, workspace_id=WS, bucket=BUCKET, argument="d"
            )


class TestWorkspaceObjects:
    def test_walks_lists_dicts_and_models(self):
        a = WorkspaceObject.model_validate(_obj(OWN, "a"))
        b = WorkspaceObject.model_validate(_obj(OWN, "b"))
        value = {"x": [Pair(left=a, right=b)], "y": (a,), "z": "s3://not-an-object"}
        assert [o.id for o in workspace_objects(value)] == ["a", "b", "a"]


@pytest.mark.usefixtures("context")
class TestLocationGuard:
    async def test_own_dataset_runs(self, app):
        ran, _ = await _call(app, "One", {"dataset": _obj(OWN), "limit": 1})
        assert ran

    async def test_foreign_dataset_never_reaches_the_handler(self, app):
        ran, result = await _call(app, "One", {"dataset": _obj(FOREIGN)})
        assert not ran
        payload = _error(result)
        assert payload["error_code"] == ErrorCode.VALIDATION_ERROR
        assert OTHER not in payload["message"]

    async def test_one_foreign_element_in_a_list_refuses_the_call(self, app):
        args = {"datasets": [_obj(OWN), _obj(FOREIGN, "ds-2")], "sql": "SELECT 1"}
        ran, result = await _call(app, "Many", args)
        assert not ran
        assert "'datasets'" in _error(result)["message"]

    async def test_json_encoded_arguments_are_checked(self, app):
        """FastMCP parses a JSON-string argument; so does the guard."""
        args = {"datasets": json.dumps([_obj(FOREIGN)]), "sql": "SELECT 1"}
        ran, _ = await _call(app, "Many", args)
        assert not ran

    async def test_nested_models_and_dicts_are_checked(self, app):
        args = {"pair": {"left": _obj(OWN)}, "extra": {"k": _obj(FOREIGN)}}
        ran, result = await _call(app, "Nested", args)
        assert not ran
        assert "'extra'" in _error(result)["message"]

    async def test_tools_without_dataset_arguments_are_untouched(self, app):
        ran, _ = await _call(app, "Plain", {"location": FOREIGN})
        assert ran

    async def test_invalid_arguments_pass_to_the_handler(self, app):
        """The handler reports its own validation error; the guard adds none."""
        ran, _ = await _call(app, "One", {"dataset": "ds-1"})
        assert ran

    async def test_unknown_tool_passes_through(self, app):
        ran, _ = await _call(app, "Missing", {"dataset": _obj(FOREIGN)})
        assert ran


class TestLocationGuardWithoutContext:
    async def test_dataset_without_workspace_is_refused(self, app):
        set_request_context(None)
        ran, result = await _call(app, "One", {"dataset": _obj(OWN)})
        assert not ran
        assert _error(result)["error_code"] == ErrorCode.WORKSPACE_REQUIRED

    async def test_call_without_datasets_still_runs(self, app):
        set_request_context(None)
        ran, _ = await _call(app, "Plain", {"location": "x"})
        assert ran


@pytest.mark.usefixtures("context")
class TestLocationGuardFailsClosed:
    async def test_tool_whose_arguments_cannot_be_parsed_is_refused(
        self, app, monkeypatch
    ):
        """An SDK change that drops the argument model must not open the guard."""

        def unparseable(name: str, arguments: dict | None) -> dict:
            raise RuntimeError("no argument model")

        monkeypatch.setattr(app, "parse_tool_arguments", unparseable)
        ran, result = await _call(app, "One", {"dataset": _obj(FOREIGN)})
        assert not ran
        assert _error(result)["error_code"] == ErrorCode.INVOCATION_ERROR
