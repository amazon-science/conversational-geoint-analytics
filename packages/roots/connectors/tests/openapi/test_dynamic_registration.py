"""End-to-end registration + invocation tests.

Runs the lifespan against a local YAML fixture, asserts that one MCP
tool is installed per operation into FastMCP's runtime registry, and
invokes one dynamically-built handler with a stubbed request-context +
mocked ``OpenAPIClient`` — no HTTP goes on the wire.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from mcp.shared.exceptions import McpError

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.mcp import set_mcp_request_context
from fangorn.heartwood.utils.context import RequestContext

# NOTE on import placement: heartwood/mcp/stdlib imports live at module top.
# Only ``fangorn.roots.connectors.openapi.*`` imports are kept inside test bodies — the openapi_app
# fixture purges ``fangorn.roots.connectors.openapi*`` from sys.modules and re-imports it fresh, so
# a class imported here at top (e.g. OpenAPINetworkError) would be a DIFFERENT
# object than the one the freshly-imported handler catches, and ``except`` /
# ``isinstance`` would silently miss. PLC0415 is already off for tests
# (pyproject per-file-ignores), so those late imports carry no noqa.

FIXTURE = Path(__file__).parent / "fixtures" / "tic_tac_toe.yaml"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    # `OpenAPIConfig` is instantiated at module import time, so the env
    # vars must exist before `fangorn.roots.connectors.openapi.app` is loaded. autouse +
    # setenv fires before the import inside each test.
    monkeypatch.setenv("ROOTS_OPENAPI_WARDEN_URL", "http://warden:8010")
    monkeypatch.setenv("ROOTS_OPENAPI_SPEC_URL", f"file://{FIXTURE}")
    monkeypatch.setenv("ROOTS_OPENAPI_SERVER_NAME", "roots-openapi-test")


@pytest.fixture
def openapi_app():
    """Import the module fresh per test so lifespan state is isolated."""
    # Discard any cached copy — otherwise a prior test's registrations
    # bleed through.
    import sys

    for mod in list(sys.modules):
        if mod.startswith("fangorn.roots.connectors.openapi"):
            sys.modules.pop(mod, None)

    from fangorn.roots.connectors.openapi import app as app_module

    return app_module


class TestDynamicRegistration:
    async def test_one_tool_per_operation(self, openapi_app):
        app = openapi_app.app
        async with openapi_app.lifespan(app):
            tools = app._tool_manager._tools
            names = set(tools) - {"ListOperations"}
            assert names == {"get_board", "get_square", "put_square", "reset_game"}

    async def test_tool_carries_merged_input_schema(self, openapi_app):
        app = openapi_app.app
        async with openapi_app.lifespan(app):
            put_square = app._tool_manager._tools["put_square"]
            props = put_square.parameters["properties"]
            # Two path params + non-object body surfaced as `body`.
            assert set(props) == {"row", "column", "body"}
            assert set(put_square.parameters["required"]) == {"row", "column", "body"}

    async def test_tool_annotations_reflect_method(self, openapi_app):
        app = openapi_app.app
        async with openapi_app.lifespan(app):
            # FastMCP re-parses the annotations dict back into a
            # ``ToolAnnotations`` object on the ``Tool``, so access is
            # by attribute.
            get_board = app._tool_manager._tools["get_board"]
            assert get_board.annotations.readOnlyHint is True
            put_square = app._tool_manager._tools["put_square"]
            assert put_square.annotations.readOnlyHint is False
            assert put_square.annotations.idempotentHint is True

    async def test_base_url_from_spec_servers(self, openapi_app):
        app = openapi_app.app
        async with openapi_app.lifespan(app):
            assert app.state.spec_base_url == "https://tictactoe.example.com/v1"

    async def test_invocation_splits_kwargs_by_location(self, openapi_app):
        """The dynamic handler must route path/query/body kwargs correctly."""
        app = openapi_app.app
        async with openapi_app.lifespan(app):
            put_square = app._tool_manager._tools["put_square"]

            # Replace the closure's client with a mock; the handler
            # already closed over the real one at build time, so we
            # monkeypatch the ``request`` method on that instance.
            app.state.client.request = AsyncMock(
                return_value=(200, {"content-type": "application/json"}, {"ok": True})
            )

            # Bypass auth — the handler calls ``require_request_context``
            # which errors without a live MCP request. Patch it to return
            # a stub context (the handler reads workspace_id/execution_id
            # off it for the audit log).
            fake_ctx = SimpleNamespace(workspace_id="ws-A", execution_id="exec-1")
            with patch(
                "fangorn.roots.connectors.openapi._dynamic.require_request_context",
                return_value=fake_ctx,
            ):
                result = await put_square.fn(ctx=None, row=2, column=3, body="X")

            call = app.state.client.request.await_args.kwargs
            assert call["method"] == "put"
            assert call["path"] == "/board/{row}/{column}"
            assert call["path_params"] == {"row": 2, "column": 3}
            assert call["query_params"] == {}
            # Content-type is application/json (even though the schema is
            # a bare string enum), so the payload rides on ``json_body``,
            # not ``raw_body``. A JSON string ("X") is a valid JSON value.
            assert call["json_body"] == "X"
            assert call["raw_body"] is None

            # Handler returns a single TextContent whose text is a
            # JSON blob {status, content_type, body}.
            assert len(result) == 1
            payload = json.loads(result[0].text)
            assert payload["status"] == 200
            assert payload["body"] == {"ok": True}


class TestInvocationErrorMapping:
    """The dynamic handler maps each failure to a specific MCP ErrorCode.

    A regression (wrong code, or a dropped ``except``) would surface to the
    LLM as an opaque error instead of a clean AUTH/INVOCATION signal, so each
    branch in ``build_operation_tool``'s handler gets a case here.
    """

    async def test_missing_request_context_maps_to_auth_required(self, openapi_app):
        app = openapi_app.app
        async with openapi_app.lifespan(app):
            get_board = app._tool_manager._tools["get_board"]
            # No request context in the contextvar → require_request_context
            # raises → handler translates to AUTH_REQUIRED.
            with (
                patch(
                    "fangorn.roots.connectors.openapi._dynamic.require_request_context",
                    side_effect=Exception("no auth"),
                ),
                pytest.raises(McpError) as exc,
            ):
                await get_board.fn(ctx=None)
            assert exc.value.error.data["error_code"] == ErrorCode.AUTH_REQUIRED.value

    async def test_client_auth_error_maps_to_auth_required(self, openapi_app):
        from fangorn.roots.connectors.openapi.models.exceptions import OpenAPIAuthError

        app = openapi_app.app
        async with openapi_app.lifespan(app):
            get_board = app._tool_manager._tools["get_board"]
            app.state.client.request = AsyncMock(
                side_effect=OpenAPIAuthError("401 from upstream")
            )
            fake_ctx = SimpleNamespace(workspace_id="ws-A", execution_id="exec-1")
            with (
                patch(
                    "fangorn.roots.connectors.openapi._dynamic.require_request_context",
                    return_value=fake_ctx,
                ),
                pytest.raises(McpError) as exc,
            ):
                await get_board.fn(ctx=None)
            assert exc.value.error.data["error_code"] == ErrorCode.AUTH_REQUIRED.value

    async def test_network_error_maps_to_transient_service_unavailable(
        self, openapi_app
    ):
        # The upstream ANSWERED with a 5xx (after retries) — an availability
        # problem, not a connector bug — so it's the transient SERVICE_UNAVAILABLE
        # and the integration suite's assert_tool_success skips rather than
        # hard-fails.
        from fangorn.roots.connectors.openapi.models.exceptions import (
            OpenAPINetworkError,
        )

        app = openapi_app.app
        async with openapi_app.lifespan(app):
            get_board = app._tool_manager._tools["get_board"]
            app.state.client.request = AsyncMock(
                side_effect=OpenAPINetworkError("HTTP 500: boom", status_code=500)
            )
            fake_ctx = SimpleNamespace(workspace_id="ws-A", execution_id="exec-1")
            with (
                patch(
                    "fangorn.roots.connectors.openapi._dynamic.require_request_context",
                    return_value=fake_ctx,
                ),
                pytest.raises(McpError) as exc,
            ):
                await get_board.fn(ctx=None)
            assert (
                exc.value.error.data["error_code"]
                == ErrorCode.SERVICE_UNAVAILABLE.value
            )

    async def test_transport_error_no_status_maps_to_hard_invocation_error(
        self, openapi_app
    ):
        # A transport failure with NO upstream status (bad/host-less base URL,
        # unresolvable host) never reached the API — as likely our own misconfig
        # as upstream flakiness — so it must stay a HARD INVOCATION_ERROR and
        # NOT be classified transient (else assert_tool_success would skip a
        # real connector bug green).
        from fangorn.roots.connectors.openapi.models.exceptions import (
            OpenAPINetworkError,
        )

        app = openapi_app.app
        async with openapi_app.lifespan(app):
            get_board = app._tool_manager._tools["get_board"]
            app.state.client.request = AsyncMock(
                side_effect=OpenAPINetworkError("Transport error: no host")
            )
            fake_ctx = SimpleNamespace(workspace_id="ws-A", execution_id="exec-1")
            with (
                patch(
                    "fangorn.roots.connectors.openapi._dynamic.require_request_context",
                    return_value=fake_ctx,
                ),
                pytest.raises(McpError) as exc,
            ):
                await get_board.fn(ctx=None)
            assert (
                exc.value.error.data["error_code"] == ErrorCode.INVOCATION_ERROR.value
            )

    async def test_timeout_maps_to_transient_timeout(self, openapi_app):
        # A timeout is transient even though it carries no status code — its own
        # exception subclass pins ErrorCode.TIMEOUT.
        from fangorn.roots.connectors.openapi.models.exceptions import (
            OpenAPITimeoutError,
        )

        app = openapi_app.app
        async with openapi_app.lifespan(app):
            get_board = app._tool_manager._tools["get_board"]
            app.state.client.request = AsyncMock(
                side_effect=OpenAPITimeoutError("Request timed out after 30s")
            )
            fake_ctx = SimpleNamespace(workspace_id="ws-A", execution_id="exec-1")
            with (
                patch(
                    "fangorn.roots.connectors.openapi._dynamic.require_request_context",
                    return_value=fake_ctx,
                ),
                pytest.raises(McpError) as exc,
            ):
                await get_board.fn(ctx=None)
            assert exc.value.error.data["error_code"] == ErrorCode.TIMEOUT.value

    async def test_rate_limited_maps_to_transient_rate_limited(self, openapi_app):
        from fangorn.roots.connectors.openapi.models.exceptions import (
            OpenAPINetworkError,
        )

        app = openapi_app.app
        async with openapi_app.lifespan(app):
            get_board = app._tool_manager._tools["get_board"]
            app.state.client.request = AsyncMock(
                side_effect=OpenAPINetworkError("Rate limited", status_code=429)
            )
            fake_ctx = SimpleNamespace(workspace_id="ws-A", execution_id="exec-1")
            with (
                patch(
                    "fangorn.roots.connectors.openapi._dynamic.require_request_context",
                    return_value=fake_ctx,
                ),
                pytest.raises(McpError) as exc,
            ):
                await get_board.fn(ctx=None)
            assert exc.value.error.data["error_code"] == ErrorCode.RATE_LIMITED.value


class TestResolveBaseUrl:
    def test_override_wins(self, openapi_app):
        from fangorn.roots.connectors.openapi.config import OpenAPIConfig

        cfg = OpenAPIConfig(
            spec_url="https://spec.example.com/openapi.json",
            warden_url="http://warden:8010",
            base_url_override="https://override.example.com/api/",
        )
        spec = {"servers": [{"url": "https://from-spec.example.com"}]}
        # Override beats the spec's servers[] and trailing slash is trimmed.
        assert openapi_app._resolve_base_url(spec, cfg) == (
            "https://override.example.com/api"
        )

    def test_servers_entry_used(self, openapi_app):
        from fangorn.roots.connectors.openapi.config import OpenAPIConfig

        cfg = OpenAPIConfig(
            spec_url="https://spec.example.com/openapi.json",
            warden_url="http://warden:8010",
        )
        spec = {"servers": [{"url": "https://from-spec.example.com/v2/"}]}
        assert openapi_app._resolve_base_url(spec, cfg) == (
            "https://from-spec.example.com/v2"
        )

    def test_relative_servers_url_resolved_against_spec_origin(self, openapi_app):
        from fangorn.roots.connectors.openapi.config import OpenAPIConfig

        cfg = OpenAPIConfig(
            spec_url="https://petstore3.swagger.io/api/v3/openapi.json",
            warden_url="http://warden:8010",
        )
        # OpenAPI 3.x allows a relative server url (canonical Petstore). It must
        # resolve against the spec URL's origin so httpx gets an absolute URL —
        # otherwise every tool call fails on a host-less "/api/v3/...".
        spec = {"servers": [{"url": "/api/v3"}]}
        assert openapi_app._resolve_base_url(spec, cfg) == (
            "https://petstore3.swagger.io/api/v3"
        )

    def test_relative_servers_url_without_origin_raises(self, openapi_app):
        from fangorn.roots.connectors.openapi.config import OpenAPIConfig

        cfg = OpenAPIConfig(
            spec_url="file:///tmp/local-spec.yaml",
            warden_url="http://warden:8010",
        )
        # Relative servers url + a filesystem spec (no HTTP origin) is
        # unresolvable — fail loudly rather than emit a host-less base URL.
        with pytest.raises(ValueError, match="relative"):
            openapi_app._resolve_base_url({"servers": [{"url": "/api/v3"}]}, cfg)

    def test_falls_back_to_spec_url_origin(self, openapi_app):
        from fangorn.roots.connectors.openapi.config import OpenAPIConfig

        cfg = OpenAPIConfig(
            spec_url="https://api.example.com/docs/openapi.json",
            warden_url="http://warden:8010",
        )
        # No servers[] → origin of the spec URL.
        assert openapi_app._resolve_base_url({}, cfg) == "https://api.example.com"

    def test_raises_when_unresolvable(self, openapi_app):
        from fangorn.roots.connectors.openapi.config import OpenAPIConfig

        cfg = OpenAPIConfig(
            spec_url="file:///tmp/local-spec.yaml",
            warden_url="http://warden:8010",
        )
        # Filesystem spec with no servers[] and no override → cannot resolve.
        with pytest.raises(ValueError, match="Cannot resolve base URL"):
            openapi_app._resolve_base_url({}, cfg)


class TestListOperations:
    async def test_lists_loaded_operations(self, openapi_app):

        # Side-effect import: registers the static ListOperations @app.tool.
        # importlib.import_module (not a bare ``import``) so ruff's F401
        # autofix can't silently strip it and un-register the tool.
        importlib.import_module("fangorn.roots.connectors.openapi.tools")

        app = openapi_app.app
        async with openapi_app.lifespan(app):
            list_ops = app._tool_manager._tools["ListOperations"]
            # ListOperations goes through tool_scope → require_request_context,
            # which reads the MCP-layer contextvar.
            set_mcp_request_context(
                RequestContext(
                    principal_id="u-1",
                    workspace_id="ws-A",
                    auth_token="jwt",
                )
            )
            try:
                result = await list_ops.fn(ctx=None)
            finally:
                set_mcp_request_context(None)

            payload = json.loads(result[0].text)
            assert payload["base_url"] == "https://tictactoe.example.com/v1"
            assert payload["count"] == 4
            tools = {op["tool"] for op in payload["operations"]}
            assert tools == {"get_board", "get_square", "put_square", "reset_game"}
            # Each entry carries method/path/summary/tags.
            get_board = next(
                op for op in payload["operations"] if op["tool"] == "get_board"
            )
            assert get_board["method"] == "GET"
            assert get_board["path"] == "/board"
            assert get_board["tags"] == ["Gameplay"]
