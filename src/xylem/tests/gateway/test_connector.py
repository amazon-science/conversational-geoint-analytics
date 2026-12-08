"""Tests for MCPConnector."""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from mcp import McpError, types
from mcp.types import ErrorData

import fangorn.xylem.infrastructure.mcp.connector as connector_module
from fangorn.heartwood.exceptions import ConfigurationError, ErrorCode, ToolTimeoutError
from fangorn.heartwood.models import (
    AuthStrategy,
    HealthStatus,
    ServerRegistration,
    TransportType,
)
from fangorn.heartwood.utils.context import RequestContext
from fangorn.xylem.domain.exceptions import InvocationError, ServerUnreachableError
from fangorn.xylem.infrastructure.mcp import MCPConnector


@pytest.fixture
def request_context() -> RequestContext:
    """Create a test request context."""
    return RequestContext(
        principal_id="test-user",
        principal_type="user",
        workspace_id="test-workspace",
        auth_token="test-jwt-token",
    )


class TestMCPConnector:
    """Tests for MCPConnector."""

    @pytest.fixture
    def connector(self) -> MCPConnector:
        """Create a connector instance."""
        return MCPConnector(timeout=5.0, invocation_timeout=10.0)

    @pytest.fixture
    def http_server(self) -> ServerRegistration:
        """Create a sample HTTP server registration."""
        return ServerRegistration(
            id="test-http",
            name="Test HTTP Server",
            endpoint="http://localhost:8000/mcp",
            transport=TransportType.STREAMABLE_HTTP,
        )

    @pytest.fixture
    def stdio_server(self) -> ServerRegistration:
        """Create a sample stdio server registration."""
        return ServerRegistration(
            id="test-stdio",
            name="Test Stdio Server",
            endpoint="python -m test_server",
            transport=TransportType.STDIO,
        )

    @pytest.fixture
    def sse_server(self) -> ServerRegistration:
        """Create a sample SSE server registration."""
        return ServerRegistration(
            id="test-sse",
            name="Test SSE Server",
            endpoint="http://localhost:8000/sse",
            transport=TransportType.SSE,
        )

    @pytest.fixture
    def server_with_auth(self) -> ServerRegistration:
        """Create a server with auth configuration."""
        return ServerRegistration(
            id="test-auth",
            name="Test Auth Server",
            endpoint="http://localhost:8000/mcp",
            transport=TransportType.STREAMABLE_HTTP,
            auth_config={
                "bearer_token": "test-token",
                "headers": {"X-Custom": "value"},
            },
        )


class TestToolConversion:
    """Tests for converting MCP tools to ToolDefinition models."""

    @pytest.fixture
    def connector(self) -> MCPConnector:
        return MCPConnector()

    def test_convert_tools_basic(self, connector: MCPConnector):
        """Test basic tool conversion."""
        mcp_tools = [
            types.Tool(
                name="TestTool",
                description="A test tool",
                inputSchema={"type": "object", "properties": {}},
            )
        ]

        tools = connector._convert_tools("server-1", mcp_tools)

        assert len(tools) == 1
        assert tools[0].name == "TestTool"
        assert tools[0].server_id == "server-1"
        assert tools[0].description == "A test tool"
        assert tools[0].qualified_name == "server-1_TestTool"

    def test_convert_tools_with_schema(self, connector: MCPConnector):
        """Test tool conversion preserves input schema."""
        input_schema = {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer"},
            },
            "required": ["query"],
        }
        mcp_tools = [
            types.Tool(
                name="SearchTool",
                description="Search for items",
                inputSchema=input_schema,
            )
        ]

        tools = connector._convert_tools("server-1", mcp_tools)

        assert tools[0].input_schema == input_schema

    def test_convert_tools_no_description(self, connector: MCPConnector):
        """Test tool conversion with no description."""
        mcp_tools = [
            types.Tool(
                name="NoDescTool",
                description=None,
                inputSchema={"type": "object"},
            )
        ]

        tools = connector._convert_tools("server-1", mcp_tools)

        assert tools[0].description == ""

    def test_convert_tools_with_title(self, connector: MCPConnector):
        """Test tool conversion extracts title from MCP tool."""
        mcp_tools = [
            types.Tool(
                name="QueryWeatherData",
                title="Weather Data Query",
                description="Query weather data from NOAA",
                inputSchema={"type": "object"},
            )
        ]

        tools = connector._convert_tools("server-1", mcp_tools)

        assert len(tools) == 1
        assert tools[0].name == "QueryWeatherData"
        assert tools[0].title == "Weather Data Query"
        assert tools[0].description == "Query weather data from NOAA"

    def test_convert_tools_without_title(self, connector: MCPConnector):
        """Test tool conversion handles missing title."""
        mcp_tools = [
            types.Tool(
                name="NoTitleTool",
                description="A tool without title",
                inputSchema={"type": "object"},
            )
        ]

        tools = connector._convert_tools("server-1", mcp_tools)

        assert tools[0].title is None

    def test_convert_tools_with_annotations(self, connector: MCPConnector):
        """Test tool conversion extracts annotations from MCP tool."""
        mcp_tools = [
            types.Tool(
                name="ReadOnlyTool",
                description="A read-only query tool",
                inputSchema={"type": "object"},
                annotations=types.ToolAnnotations(
                    readOnlyHint=True,
                    destructiveHint=False,
                    idempotentHint=True,
                    openWorldHint=True,
                ),
            )
        ]

        tools = connector._convert_tools("server-1", mcp_tools)

        assert len(tools) == 1
        assert tools[0].annotations is not None
        assert tools[0].annotations.read_only_hint is True
        assert tools[0].annotations.destructive_hint is False
        assert tools[0].annotations.idempotent_hint is True
        assert tools[0].annotations.open_world_hint is True

    def test_convert_tools_without_annotations(self, connector: MCPConnector):
        """Test tool conversion handles missing annotations."""
        mcp_tools = [
            types.Tool(
                name="NoAnnotationsTool",
                description="A tool without annotations",
                inputSchema={"type": "object"},
            )
        ]

        tools = connector._convert_tools("server-1", mcp_tools)

        assert tools[0].annotations is None

    def test_convert_tools_with_partial_annotations(self, connector: MCPConnector):
        """Test tool conversion handles partial annotations with defaults."""
        mcp_tools = [
            types.Tool(
                name="PartialAnnotationsTool",
                description="A tool with partial annotations",
                inputSchema={"type": "object"},
                annotations=types.ToolAnnotations(
                    readOnlyHint=True,
                    # Other hints not specified - should use defaults
                ),
            )
        ]

        tools = connector._convert_tools("server-1", mcp_tools)

        assert tools[0].annotations is not None
        assert tools[0].annotations.read_only_hint is True
        # Defaults: destructive=True, idempotent=False, open_world=True
        assert tools[0].annotations.destructive_hint is True
        assert tools[0].annotations.idempotent_hint is False
        assert tools[0].annotations.open_world_hint is True

    def test_convert_tools_with_title_and_annotations(self, connector: MCPConnector):
        """Test tool conversion extracts both title and annotations."""
        mcp_tools = [
            types.Tool(
                name="QueryHurricanes",
                title="Active Hurricanes Query",
                description="Query active hurricane data",
                inputSchema={
                    "type": "object",
                    "properties": {"layer": {"type": "int"}},
                },
                annotations=types.ToolAnnotations(
                    readOnlyHint=True,
                    destructiveHint=False,
                    idempotentHint=True,
                    openWorldHint=True,
                ),
            )
        ]

        tools = connector._convert_tools("roots-geospatial-esri-1", mcp_tools)

        assert len(tools) == 1
        tool = tools[0]
        assert tool.name == "QueryHurricanes"
        assert tool.server_id == "roots-geospatial-esri-1"
        assert tool.title == "Active Hurricanes Query"
        assert tool.description == "Query active hurricane data"
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False


class TestHeaderBuilding:
    """Tests for HTTP header building from auth config."""

    @pytest.fixture
    def connector(self) -> MCPConnector:
        return MCPConnector()

    def test_build_headers_context_only(
        self, connector: MCPConnector, request_context: RequestContext
    ):
        """Test header building with context but no server auth config."""
        server = ServerRegistration(
            id="test",
            name="Test",
            endpoint="http://test",
            transport=TransportType.STREAMABLE_HTTP,
        )

        headers = connector._build_headers(server, request_context)

        assert headers is not None
        assert headers["Authorization"] == "Bearer test-jwt-token"
        assert headers["X-Fangorn-Workspace"] == "test-workspace"

    def test_build_headers_bearer_token_override(
        self, connector: MCPConnector, request_context: RequestContext
    ):
        """Test server bearer token overrides context auth."""
        server = ServerRegistration(
            id="test",
            name="Test",
            endpoint="http://test",
            transport=TransportType.STREAMABLE_HTTP,
            auth_config={"bearer_token": "server-token"},
        )

        headers = connector._build_headers(server, request_context)

        assert headers is not None
        # Server token overrides context token
        assert headers["Authorization"] == "Bearer server-token"
        # Workspace still from context
        assert headers["X-Fangorn-Workspace"] == "test-workspace"

    def test_build_headers_api_key(
        self, connector: MCPConnector, request_context: RequestContext
    ):
        """Test header building with API key."""
        server = ServerRegistration(
            id="test",
            name="Test",
            endpoint="http://test",
            transport=TransportType.STREAMABLE_HTTP,
            auth_config={"api_key": "my-api-key"},
        )

        headers = connector._build_headers(server, request_context)

        assert headers is not None
        assert headers["X-API-Key"] == "my-api-key"
        # Context headers still present
        assert headers["Authorization"] == "Bearer test-jwt-token"

    def test_build_headers_custom_api_key_header(
        self, connector: MCPConnector, request_context: RequestContext
    ):
        """Test header building with custom API key header name."""
        server = ServerRegistration(
            id="test",
            name="Test",
            endpoint="http://test",
            transport=TransportType.STREAMABLE_HTTP,
            auth_config={
                "api_key": "my-api-key",
                "api_key_header": "X-Custom-Key",
            },
        )

        headers = connector._build_headers(server, request_context)

        assert headers is not None
        assert headers["X-Custom-Key"] == "my-api-key"

    def test_build_headers_custom_headers(
        self, connector: MCPConnector, request_context: RequestContext
    ):
        """Test header building with custom headers."""
        server = ServerRegistration(
            id="test",
            name="Test",
            endpoint="http://test",
            transport=TransportType.STREAMABLE_HTTP,
            auth_config={
                "headers": {
                    "X-Custom-1": "value1",
                    "X-Custom-2": "value2",
                },
            },
        )

        headers = connector._build_headers(server, request_context)

        assert headers is not None
        assert headers["X-Custom-1"] == "value1"
        assert headers["X-Custom-2"] == "value2"
        # Context headers still present
        assert headers["Authorization"] == "Bearer test-jwt-token"

    def test_build_headers_combined(
        self, connector: MCPConnector, request_context: RequestContext
    ):
        """Test header building with multiple auth types."""
        server = ServerRegistration(
            id="test",
            name="Test",
            endpoint="http://test",
            transport=TransportType.STREAMABLE_HTTP,
            auth_config={
                "bearer_token": "server-token",
                "headers": {"X-Custom": "value"},
            },
        )

        headers = connector._build_headers(server, request_context)

        assert headers is not None
        assert headers["Authorization"] == "Bearer server-token"
        assert headers["X-Custom"] == "value"
        assert headers["X-Fangorn-Workspace"] == "test-workspace"


class TestAuthStrategy:
    """Tests for auth_strategy-driven header building."""

    @pytest.fixture
    def connector(self) -> MCPConnector:
        return MCPConnector()

    @pytest.fixture
    def context(self) -> RequestContext:
        return RequestContext(
            principal_id="user-42",
            principal_type="user",
            workspace_id="ws-1",
            auth_token="user-jwt-abc",
            execution_id="exec-99",
        )

    @pytest.fixture
    def delegated_context(self) -> RequestContext:
        return RequestContext(
            principal_id="user-42",
            principal_type="execution",
            workspace_id="ws-1",
            auth_token="execution-token",
            is_delegated=True,
        )

    def test_passthrough_forwards_caller_token(
        self, connector: MCPConnector, context: RequestContext
    ):
        server = ServerRegistration(
            id="ext",
            name="External",
            endpoint="https://customer.example.com/mcp",
            transport=TransportType.STREAMABLE_HTTP,
            auth_strategy="on_behalf_of_forwarded",
        )

        headers = connector._build_headers(server, context)

        assert headers["Authorization"] == "Bearer user-jwt-abc"
        assert headers["X-Fangorn-Workspace"] == "ws-1"
        assert headers["X-Fangorn-Execution"] == "exec-99"

    def test_passthrough_does_not_use_auth_config(
        self, connector: MCPConnector, context: RequestContext
    ):
        server = ServerRegistration(
            id="ext",
            name="External",
            endpoint="https://customer.example.com/mcp",
            transport=TransportType.STREAMABLE_HTTP,
            auth_strategy="on_behalf_of_forwarded",
            auth_config={"bearer_token": "should-not-appear"},
        )

        headers = connector._build_headers(server, context)

        assert headers["Authorization"] == "Bearer user-jwt-abc"

    def test_service_uses_shared_credential(
        self, connector: MCPConnector, context: RequestContext
    ):
        server = ServerRegistration(
            id="svc",
            name="Service",
            endpoint="http://internal:8000/mcp",
            transport=TransportType.STREAMABLE_HTTP,
            auth_strategy="service",
            auth_config={"bearer_token": "shared-token"},
        )

        headers = connector._build_headers(server, context)

        assert headers["Authorization"] == "Bearer shared-token"

    def test_service_default_preserves_context_auth(
        self, connector: MCPConnector, context: RequestContext
    ):
        server = ServerRegistration(
            id="platform",
            name="Platform",
            endpoint="http://roots-geospatial-esri:8000/mcp",
            transport=TransportType.STREAMABLE_HTTP,
        )

        headers = connector._build_headers(server, context)

        assert headers["Authorization"] == "Bearer user-jwt-abc"

    def test_mtls_passthrough_puts_token_in_custom_header(
        self, connector: MCPConnector, context: RequestContext
    ):
        server = ServerRegistration(
            id="mtls-ext",
            name="mTLS External",
            endpoint="https://partner.example.com/mcp",
            transport=TransportType.STREAMABLE_HTTP,
            auth_strategy="mtls_on_behalf_of_forwarded",
            auth_config={"client_cert": "/certs/client.pem"},
            user_identity_header="X-Partner-User-Identity",
        )

        headers = connector._build_headers(server, context)

        assert "Authorization" not in headers
        assert headers["X-Partner-User-Identity"] == "user-jwt-abc"
        assert headers["X-Fangorn-Workspace"] == "ws-1"

    def test_mtls_service_sends_no_identity(
        self, connector: MCPConnector, context: RequestContext
    ):
        server = ServerRegistration(
            id="mtls-svc",
            name="mTLS Service",
            endpoint="https://api.example.com/mcp",
            transport=TransportType.STREAMABLE_HTTP,
            auth_strategy="mtls_service",
            auth_config={"client_cert": "/certs/client.pem"},
        )

        headers = connector._build_headers(server, context)

        assert "Authorization" not in headers
        assert "X-Fangorn-User-Identity" not in headers
        assert headers["X-Fangorn-Workspace"] == "ws-1"

    def test_httpx_client_factory_returns_none_for_service(
        self, connector: MCPConnector
    ):
        server = ServerRegistration(
            id="svc",
            name="Service",
            endpoint="http://x",
            transport=TransportType.STREAMABLE_HTTP,
        )

        assert connector._httpx_client_factory(server) is None

    def test_httpx_client_factory_returns_factory_for_mtls(
        self, connector: MCPConnector
    ):
        server = ServerRegistration(
            id="mtls",
            name="mTLS",
            endpoint="https://x",
            transport=TransportType.STREAMABLE_HTTP,
            auth_strategy="mtls_service",
            auth_config={
                "client_cert": "/certs/client.pem",
                "client_key": "/certs/client-key.pem",
            },
        )

        factory = connector._httpx_client_factory(server)

        assert factory is not None
        assert callable(factory)

    @pytest.mark.parametrize(
        "auth_strategy",
        ["on_behalf_of_forwarded", "mtls_on_behalf_of_forwarded"],
    )
    def test_user_forwarding_rejects_delegated_execution(
        self,
        connector: MCPConnector,
        delegated_context: RequestContext,
        auth_strategy: str,
    ):
        server = ServerRegistration(
            id="ext",
            name="External",
            endpoint="https://customer.example.com/mcp",
            transport=TransportType.STREAMABLE_HTTP,
            auth_strategy=auth_strategy,
            auth_config={"client_cert": "/certs/client.pem"},
        )

        with pytest.raises(ValueError, match="ON_BEHALF_OF_FORWARDED.*delegated"):
            connector._build_headers(server, delegated_context)

    @pytest.mark.parametrize(
        ("auth_strategy", "auth_config", "authorization"),
        [
            ("service", None, "Bearer execution-token"),
            ("mtls_service", {"client_cert": "/certs/client.pem"}, None),
        ],
    )
    def test_platform_identity_serves_delegated_execution(
        self,
        connector: MCPConnector,
        delegated_context: RequestContext,
        auth_strategy: str,
        auth_config: dict | None,
        authorization: str | None,
    ):
        server = ServerRegistration(
            id="ext",
            name="External",
            endpoint="https://customer.example.com/mcp",
            transport=TransportType.STREAMABLE_HTTP,
            auth_strategy=auth_strategy,
            auth_config=auth_config,
        )

        headers = connector._build_headers(server, delegated_context)

        assert headers["X-Fangorn-Workspace"] == "ws-1"
        assert headers.get("Authorization") == authorization
        assert "X-Fangorn-User-Identity" not in headers


class TestInvokeToolRetry:
    """invoke_tool retries a transient ServerUnreachableError (pod draining
    during consolidation), then surfaces it if the server stays unreachable.

    Scoped to connection failure only: a ServerUnreachableError means the tool
    never ran, so retrying can't double-execute a side effect.
    """

    @pytest.fixture
    def request_context(self) -> RequestContext:
        return RequestContext(
            principal_id="u",
            principal_type="user",
            workspace_id="ws",
            auth_token="jwt",
        )

    @pytest.fixture
    def server(self) -> ServerRegistration:
        return ServerRegistration(
            id="roots-platform-analytics",
            name="Analytics",
            endpoint="http://localhost:8000/mcp",
            transport=TransportType.STREAMABLE_HTTP,
        )

    def _connector(self) -> MCPConnector:
        # base_delay=0 so retries are instant in the test.
        return MCPConnector(
            timeout=1.0,
            invocation_timeout=1.0,
            connect_retry_attempts=3,
            connect_retry_base_delay=0.0,
        )

    def _fake_connect(self, script: list):
        """Build a replacement for _connect: an async-CM factory that, on each
        call, either raises (if the scripted entry is an Exception) or yields a
        mock session returning a successful CallToolResult."""
        from contextlib import asynccontextmanager
        from unittest.mock import AsyncMock

        calls = {"n": 0}

        @asynccontextmanager
        async def fake(*_args, **_kwargs):
            entry = script[calls["n"]]
            calls["n"] += 1
            if isinstance(entry, Exception):
                raise entry
            session = AsyncMock()
            session.call_tool = AsyncMock(
                return_value=types.CallToolResult(
                    content=[types.TextContent(type="text", text="ok")],
                    isError=False,
                )
            )
            yield session

        fake.calls = calls  # type: ignore[attr-defined]
        return fake

    @pytest.mark.asyncio
    async def test_transient_unreachable_then_success(
        self, request_context: RequestContext, server: ServerRegistration
    ):
        from fangorn.xylem.domain.exceptions import ServerUnreachableError

        connector = self._connector()
        fake = self._fake_connect([
            ServerUnreachableError("roots-platform-analytics", "drain"),
            "ok",
        ])
        connector._connect = fake  # type: ignore[assignment]

        result = await connector.invoke_tool(
            server, "RunSQLQuery", {"q": "x"}, request_context
        )

        assert result.isError is False
        assert fake.calls["n"] == 2  # one retry, then success

    @pytest.mark.asyncio
    async def test_persistent_unreachable_raises_after_max_attempts(
        self, request_context: RequestContext, server: ServerRegistration
    ):
        from fangorn.xylem.domain.exceptions import ServerUnreachableError

        connector = self._connector()  # 3 attempts
        fake = self._fake_connect(
            [ServerUnreachableError("roots-platform-analytics")] * 3
        )
        connector._connect = fake  # type: ignore[assignment]

        with pytest.raises(ServerUnreachableError):
            await connector.invoke_tool(
                server, "RunSQLQuery", {"q": "x"}, request_context
            )

        assert fake.calls["n"] == 3  # exactly max_attempts, no more


class TestInvokeToolFailureCauses:
    """A failure after the request may have been sent is never "unreachable".

    ServerUnreachableError means the tool never ran, so only that is retried
    and only that downgrades health. Everything else names its leaf cause.
    """

    @pytest.fixture
    def request_context(self) -> RequestContext:
        return RequestContext(
            principal_id="u",
            principal_type="user",
            workspace_id="ws",
            auth_token="jwt",
        )

    @pytest.fixture
    def server(self) -> ServerRegistration:
        return ServerRegistration(
            id="roots-platform-analytics",
            name="Analytics",
            endpoint="http://localhost:8000/mcp",
            transport=TransportType.STREAMABLE_HTTP,
        )

    @pytest.fixture
    def connector(self) -> MCPConnector:
        return MCPConnector(
            timeout=1.0,
            invocation_timeout=1.0,
            connect_retry_attempts=3,
            connect_retry_base_delay=0.0,
        )

    def _patch_session(
        self, connector: MCPConnector, session, monkeypatch: pytest.MonkeyPatch
    ) -> dict:
        """Real _connect over a fake transport and a fake ClientSession."""
        calls = {"connects": 0}

        @asynccontextmanager
        async def transport(*_a, **_k):
            calls["connects"] += 1
            yield (None, None, None)

        class FakeClientSession:
            def __init__(self, *_a, **_k):
                pass

            async def __aenter__(self):
                return session

            async def __aexit__(self, *_exc):
                return False

        connector._create_transport = transport  # type: ignore[assignment]
        monkeypatch.setattr(connector_module, "ClientSession", FakeClientSession)
        return calls

    @staticmethod
    def _session(call_tool):
        session = AsyncMock()
        session.initialize = AsyncMock()
        session.call_tool = call_tool
        return session

    @staticmethod
    def _http_error(status: int, body: str) -> Exception:
        request = httpx.Request("POST", "http://x/mcp")
        response = httpx.Response(status, text=body, request=request)
        return httpx.HTTPStatusError("err", request=request, response=response)

    @pytest.mark.asyncio
    async def test_read_timeout_is_not_retried_and_is_a_timeout(
        self, connector, request_context, server, monkeypatch
    ):
        call_tool = AsyncMock(
            side_effect=McpError(
                ErrorData(code=408, message="Timed out while waiting. Waited 1.0.")
            )
        )
        calls = self._patch_session(connector, self._session(call_tool), monkeypatch)

        with pytest.raises(ToolTimeoutError) as exc_info:
            await connector.invoke_tool(server, "Slow", {}, request_context)

        assert call_tool.await_count == 1
        assert calls["connects"] == 1
        assert exc_info.value.error_code == ErrorCode.TIMEOUT
        assert "may still complete" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_upstream_403_in_task_group_names_status_and_body(
        self, connector, request_context, server, monkeypatch
    ):
        group = ExceptionGroup(
            "unhandled errors in a TaskGroup",
            [self._http_error(403, "Workspace access denied")],
        )
        call_tool = AsyncMock(side_effect=group)
        self._patch_session(connector, self._session(call_tool), monkeypatch)

        with pytest.raises(InvocationError) as exc_info:
            await connector.invoke_tool(server, "Q", {}, request_context)

        assert not isinstance(exc_info.value, ServerUnreachableError)
        assert call_tool.await_count == 1
        message = str(exc_info.value)
        assert "HTTP 403" in message
        assert "Workspace access denied" in message
        assert "TaskGroup" not in message

    @pytest.mark.asyncio
    async def test_connect_refused_is_unreachable_and_retried(
        self, connector, request_context, server, monkeypatch
    ):
        attempts = {"n": 0}

        @asynccontextmanager
        async def refusing(*_a, **_k):
            attempts["n"] += 1
            raise ExceptionGroup(
                "unhandled errors in a TaskGroup", [ConnectionRefusedError("nope")]
            )
            yield  # pragma: no cover

        connector._create_transport = refusing  # type: ignore[assignment]

        with pytest.raises(ServerUnreachableError) as exc_info:
            await connector.invoke_tool(server, "Q", {}, request_context)

        assert attempts["n"] == 3
        assert "connection refused" in str(exc_info.value)
        assert "TaskGroup" not in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_header_value_error_is_config_error_not_retried(
        self, connector, request_context, server, monkeypatch
    ):
        server.auth_strategy = AuthStrategy.ON_BEHALF_OF_FORWARDED
        delegated = request_context.model_copy(update={"is_delegated": True})
        with patch.object(
            MCPConnector,
            "_build_headers",
            side_effect=ValueError("cannot forward"),
        ) as build:
            with pytest.raises(ConfigurationError) as exc_info:
                await connector.invoke_tool(server, "Q", {}, delegated)

        assert not isinstance(exc_info.value, ServerUnreachableError)
        assert build.call_count == 1
        assert "cannot forward" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_connect_phase_group_message_names_leaf(
        self, connector, request_context, server, monkeypatch
    ):
        session = self._session(AsyncMock())
        session.initialize = AsyncMock(
            side_effect=ExceptionGroup(
                "unhandled errors in a TaskGroup",
                [self._http_error(502, "bad gateway upstream")],
            )
        )
        self._patch_session(connector, session, monkeypatch)

        with pytest.raises(ServerUnreachableError) as exc_info:
            await connector.invoke_tool(server, "Q", {}, request_context)

        assert "HTTP 502: bad gateway upstream" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_list_tools_failure_after_initialize_is_unreachable(
        self, connector, request_context, server, monkeypatch
    ):
        """Introspection keeps its contract: any failure is "unreachable"."""
        session = self._session(AsyncMock())
        session.list_tools = AsyncMock(
            side_effect=ExceptionGroup(
                "unhandled errors in a TaskGroup",
                [self._http_error(503, "overloaded")],
            )
        )
        self._patch_session(connector, session, monkeypatch)

        with pytest.raises(ServerUnreachableError) as exc_info:
            await connector.list_tools(server, request_context)

        assert "HTTP 503: overloaded" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_health_check_both_probes_failing_is_unreachable(
        self, connector, request_context, server, monkeypatch
    ):
        session = self._session(AsyncMock())
        group = ExceptionGroup(
            "unhandled errors in a TaskGroup", [self._http_error(503, "down")]
        )
        session.send_ping = AsyncMock(side_effect=group)
        session.list_tools = AsyncMock(side_effect=group)
        self._patch_session(connector, session, monkeypatch)

        with pytest.raises(ServerUnreachableError, match="HTTP 503: down"):
            await connector.health_check(server, request_context)

    @pytest.mark.asyncio
    async def test_health_check_ping_fails_list_tools_answers_is_healthy(
        self, connector, request_context, server, monkeypatch
    ):
        session = self._session(AsyncMock())
        session.send_ping = AsyncMock(side_effect=RuntimeError("no ping"))
        session.list_tools = AsyncMock()
        self._patch_session(connector, session, monkeypatch)

        status = await connector.health_check(server, request_context)

        assert status == HealthStatus.HEALTHY
