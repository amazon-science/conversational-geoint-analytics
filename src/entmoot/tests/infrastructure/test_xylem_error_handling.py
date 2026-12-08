"""Unit tests for XylemClient error handling in invoke_tool.

Validates that HTTP error responses raise typed FangornError subclasses with
structured error codes, while HTTP 200 with is_error=True returns
ToolInvocationResult with error_code preserved from the gateway.

Design principle: Gateway errors raise, tool errors return.
- HTTP 4xx/5xx (gateway failures) → raises FangornError subclass
- HTTP 200 with is_error=True (tool ran but failed) → returns ToolInvocationResult
"""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from fangorn.entmoot.infrastructure.clients.xylem import XylemClient
from fangorn.heartwood.exceptions import (
    DependencyError,
    ErrorCode,
)
from fangorn.heartwood.exceptions.tools import (
    ToolExecutionError,
    ToolNotFoundError,
    ToolTimeoutError,
    ToolValidationError,
)


def _make_context(
    workspace_id: str = "test-workspace",
    principal_id: str = "test-user",
    auth_token: str = "test-token",
    execution_id: str = "test-exec-123",
):
    """Create a mock RequestContext."""
    ctx = MagicMock()
    ctx.workspace_id = workspace_id
    ctx.principal_id = principal_id
    ctx.auth_token = auth_token
    ctx.execution_id = execution_id
    ctx.to_headers.return_value = {
        "Authorization": f"Bearer {auth_token}",
        "X-Fangorn-Workspace": workspace_id,
    }
    return ctx


def _make_response(
    status_code: int,
    json_data: dict | None = None,
    text: str = "",
    error_code: str | None = None,
):
    """Create a mock httpx.Response, optionally carrying Xylem's body error_code."""
    response = MagicMock(spec=httpx.Response)
    response.status_code = status_code
    if error_code:
        json_data = {**(json_data or {}), "error_code": error_code}
    response.text = text or (str(json_data) if json_data else "")
    if json_data is not None:
        response.json.return_value = json_data
    else:
        response.json.side_effect = Exception("No JSON body")
    return response


class TestInvokeToolRaisesOnHttpErrors:
    """Tests that invoke_tool raises typed FangornError for HTTP 4xx/5xx."""

    @pytest.fixture
    def http_client(self):
        return AsyncMock(spec=httpx.AsyncClient)

    @pytest.fixture
    def xylem_client(self, http_client):
        return XylemClient(
            base_url="http://xylem:8000",
            http_client=http_client,
        )

    @pytest.mark.asyncio
    async def test_404_raises_tool_not_found(self, xylem_client, http_client):
        """HTTP 404 raises ToolNotFoundError with TOOL_NOT_FOUND code."""
        http_client.post.return_value = _make_response(
            404, json_data={"detail": "Tool not found: xylem_NonExistent"}
        )

        with (
            patch(
                "fangorn.entmoot.infrastructure.clients.xylem._require_context",
                return_value=_make_context(),
            ),
            pytest.raises(ToolNotFoundError) as exc_info,
        ):
            await xylem_client.invoke_tool(
                qualified_name="xylem_NonExistent",
                arguments={},
            )

        assert exc_info.value.error_code == ErrorCode.TOOL_NOT_FOUND
        assert "not found" in exc_info.value.message.lower()

    @pytest.mark.asyncio
    async def test_422_raises_tool_validation_error(self, xylem_client, http_client):
        """HTTP 422 raises ToolValidationError with QUERY_ERROR code."""
        error_detail = (
            "No datasets could be resolved. Requested datasets "
            "(TaiwanStraitVessels) are either not found or not accessible "
            "in workspace test-workspace"
        )
        http_client.post.return_value = _make_response(
            422, json_data={"detail": error_detail}
        )

        with (
            patch(
                "fangorn.entmoot.infrastructure.clients.xylem._require_context",
                return_value=_make_context(),
            ),
            pytest.raises(ToolValidationError) as exc_info,
        ):
            await xylem_client.invoke_tool(
                qualified_name="roots-platform-analytics_RunSQLQuery",
                arguments={"query": "SELECT * FROM TaiwanStraitVessels"},
            )

        assert exc_info.value.error_code == ErrorCode.QUERY_ERROR
        assert "TaiwanStraitVessels" in exc_info.value.message

    @pytest.mark.asyncio
    async def test_500_raises_tool_execution_error(self, xylem_client, http_client):
        """HTTP 500 raises ToolExecutionError with INVOCATION_ERROR code."""
        http_client.post.return_value = _make_response(
            500, json_data={"detail": "Internal server error: connection refused"}
        )

        with (
            patch(
                "fangorn.entmoot.infrastructure.clients.xylem._require_context",
                return_value=_make_context(),
            ),
            pytest.raises(ToolExecutionError) as exc_info,
        ):
            await xylem_client.invoke_tool(
                qualified_name="roots-platform-analytics_RunSQLQuery",
                arguments={"query": "SELECT 1"},
            )

        assert exc_info.value.error_code == ErrorCode.INVOCATION_ERROR
        assert "connection refused" in exc_info.value.message

    @pytest.mark.asyncio
    async def test_503_raises_dependency_error(self, xylem_client, http_client):
        """HTTP 503 raises DependencyError with SERVICE_UNAVAILABLE code."""
        http_client.post.return_value = _make_response(
            503, json_data={"detail": "Service temporarily unavailable"}
        )

        with (
            patch(
                "fangorn.entmoot.infrastructure.clients.xylem._require_context",
                return_value=_make_context(),
            ),
            pytest.raises(DependencyError) as exc_info,
        ):
            await xylem_client.invoke_tool(
                qualified_name="test_tool",
                arguments={},
            )

        assert exc_info.value.error_code == ErrorCode.SERVICE_UNAVAILABLE

    @pytest.mark.asyncio
    async def test_408_raises_tool_timeout_error(self, xylem_client, http_client):
        """HTTP 408 raises ToolTimeoutError with TIMEOUT code."""
        http_client.post.return_value = _make_response(
            408, json_data={"detail": "Request timeout"}
        )

        with (
            patch(
                "fangorn.entmoot.infrastructure.clients.xylem._require_context",
                return_value=_make_context(),
            ),
            pytest.raises(ToolTimeoutError) as exc_info,
        ):
            await xylem_client.invoke_tool(
                qualified_name="test_tool",
                arguments={},
            )

        assert exc_info.value.error_code == ErrorCode.TIMEOUT

    @pytest.mark.asyncio
    async def test_invalid_tool_name_raises_validation_error(
        self, xylem_client, http_client
    ):
        """Invalid qualified_name raises ToolValidationError."""
        with (
            patch(
                "fangorn.entmoot.infrastructure.clients.xylem._require_context",
                return_value=_make_context(),
            ),
            pytest.raises(ToolValidationError) as exc_info,
        ):
            await xylem_client.invoke_tool(
                qualified_name="no-underscore-separator",
                arguments={},
            )

        assert exc_info.value.error_code == ErrorCode.QUERY_ERROR
        assert "Invalid tool name" in exc_info.value.message


class TestInvokeToolReturnsOnToolErrors:
    """Tests that HTTP 200 with is_error=True returns ToolInvocationResult."""

    @pytest.fixture
    def http_client(self):
        return AsyncMock(spec=httpx.AsyncClient)

    @pytest.fixture
    def xylem_client(self, http_client):
        return XylemClient(
            base_url="http://xylem:8000",
            http_client=http_client,
        )

    @pytest.mark.asyncio
    async def test_200_with_error_returns_result_with_error_code(
        self, xylem_client, http_client
    ):
        """HTTP 200 with is_error=True preserves error_code from gateway."""
        http_client.post.return_value = _make_response(
            200,
            json_data={
                "content": [{"type": "text", "text": "Dataset not found"}],
                "is_error": True,
                "error_message": "Dataset TaiwanStraitVessels not found",
                "error_code": "DATASET_NOT_FOUND",
            },
        )

        with patch(
            "fangorn.entmoot.infrastructure.clients.xylem._require_context",
            return_value=_make_context(),
        ):
            result = await xylem_client.invoke_tool(
                qualified_name="roots-platform-analytics_RunSQLQuery",
                arguments={"query": "SELECT * FROM TaiwanStraitVessels"},
            )

        assert result.is_error is True
        assert result.error_code == "DATASET_NOT_FOUND"
        assert "TaiwanStraitVessels" in result.error_message

    @pytest.mark.asyncio
    async def test_200_success_does_not_raise(self, xylem_client, http_client):
        """A successful 200 response returns parsed ToolInvocationResult."""
        http_client.post.return_value = _make_response(
            200,
            json_data={
                "content": [{"type": "text", "text": "Query returned 42 rows"}],
                "is_error": False,
            },
        )

        with patch(
            "fangorn.entmoot.infrastructure.clients.xylem._require_context",
            return_value=_make_context(),
        ):
            result = await xylem_client.invoke_tool(
                qualified_name="roots-platform-analytics_RunSQLQuery",
                arguments={"query": "SELECT count(*) FROM data"},
            )

        assert result.is_error is False
        assert len(result.content) == 1
        assert "42 rows" in result.content[0].text

    @pytest.mark.asyncio
    async def test_error_result_is_consumable_by_graft_executor(
        self, xylem_client, http_client
    ):
        """Error result has fields GRAFT executor checks: is_error, error_message, error_code."""
        http_client.post.return_value = _make_response(
            200,
            json_data={
                "content": [{"type": "text", "text": "Dataset not found in workspace"}],
                "is_error": True,
                "error_message": "Dataset TaiwanStraitVessels not found in workspace",
                "error_code": "DATASET_NOT_FOUND",
            },
        )

        with patch(
            "fangorn.entmoot.infrastructure.clients.xylem._require_context",
            return_value=_make_context(),
        ):
            result = await xylem_client.invoke_tool(
                qualified_name="roots-platform-analytics_RunSQLQuery",
                arguments={"query": "SELECT * FROM TaiwanStraitVessels"},
            )

        assert result.is_error is True
        assert result.error_message is not None
        assert len(result.error_message) > 0
        assert "TaiwanStraitVessels" in result.error_message
        assert result.error_code == "DATASET_NOT_FOUND"


class TestListServersErrorHandling:
    """Tests that list_servers uses typed error mapping instead of raise_for_status."""

    @pytest.fixture
    def http_client(self):
        return AsyncMock(spec=httpx.AsyncClient)

    @pytest.fixture
    def xylem_client(self, http_client):
        return XylemClient(
            base_url="http://xylem:8000",
            http_client=http_client,
        )

    @pytest.mark.asyncio
    async def test_401_raises_auth_required(self, xylem_client, http_client):
        """HTTP 401 raises AuthenticationRequiredError."""
        from fangorn.heartwood.exceptions import AuthenticationRequiredError

        http_client.get.return_value = _make_response(
            401, json_data={"detail": "Not authenticated"}
        )

        with (
            patch(
                "fangorn.entmoot.infrastructure.clients.xylem._require_context",
                return_value=_make_context(),
            ),
            pytest.raises(AuthenticationRequiredError),
        ):
            await xylem_client.list_servers()

    @pytest.mark.asyncio
    async def test_500_raises_tool_execution_error(self, xylem_client, http_client):
        """HTTP 500 raises ToolExecutionError."""
        http_client.get.return_value = _make_response(
            500, json_data={"detail": "Internal server error"}
        )

        with (
            patch(
                "fangorn.entmoot.infrastructure.clients.xylem._require_context",
                return_value=_make_context(),
            ),
            pytest.raises(ToolExecutionError) as exc_info,
        ):
            await xylem_client.list_servers()

        assert exc_info.value.error_code == ErrorCode.INVOCATION_ERROR

    @pytest.mark.asyncio
    async def test_503_raises_dependency_error(self, xylem_client, http_client):
        """HTTP 503 raises DependencyError."""
        http_client.get.return_value = _make_response(
            503, json_data={"detail": "Service unavailable"}
        )

        with (
            patch(
                "fangorn.entmoot.infrastructure.clients.xylem._require_context",
                return_value=_make_context(),
            ),
            pytest.raises(DependencyError) as exc_info,
        ):
            await xylem_client.list_servers()

        assert exc_info.value.error_code == ErrorCode.SERVICE_UNAVAILABLE

    @pytest.mark.asyncio
    async def test_200_returns_servers(self, xylem_client, http_client):
        """Successful response returns list of ServerRegistration."""
        http_client.get.return_value = _make_response(
            200,
            json_data={
                "items": [
                    {
                        "id": "server-1",
                        "name": "test-server",
                        "endpoint": "http://test:8000",
                        "transport": "sse",
                        "health_status": "healthy",
                    }
                ]
            },
        )

        with patch(
            "fangorn.entmoot.infrastructure.clients.xylem._require_context",
            return_value=_make_context(),
        ):
            servers = await xylem_client.list_servers()

        assert len(servers) == 1
        assert servers[0].name == "test-server"


class TestGetServerErrorHandling:
    """Tests that get_server uses typed error mapping instead of raise_for_status."""

    @pytest.fixture
    def http_client(self):
        return AsyncMock(spec=httpx.AsyncClient)

    @pytest.fixture
    def xylem_client(self, http_client):
        return XylemClient(
            base_url="http://xylem:8000",
            http_client=http_client,
        )

    @pytest.mark.asyncio
    async def test_404_returns_none(self, xylem_client, http_client):
        """HTTP 404 returns None (not an error)."""
        http_client.get.return_value = _make_response(
            404, json_data={"detail": "Server not found"}
        )

        with patch(
            "fangorn.entmoot.infrastructure.clients.xylem._require_context",
            return_value=_make_context(),
        ):
            result = await xylem_client.get_server("nonexistent")

        assert result is None

    @pytest.mark.asyncio
    async def test_401_raises_auth_required(self, xylem_client, http_client):
        """HTTP 401 raises AuthenticationRequiredError."""
        from fangorn.heartwood.exceptions import AuthenticationRequiredError

        http_client.get.return_value = _make_response(
            401, json_data={"detail": "Not authenticated"}
        )

        with (
            patch(
                "fangorn.entmoot.infrastructure.clients.xylem._require_context",
                return_value=_make_context(),
            ),
            pytest.raises(AuthenticationRequiredError),
        ):
            await xylem_client.get_server("some-server")

    @pytest.mark.asyncio
    async def test_500_raises_tool_execution_error(self, xylem_client, http_client):
        """HTTP 500 raises ToolExecutionError."""
        http_client.get.return_value = _make_response(
            500, json_data={"detail": "Internal error"}
        )

        with (
            patch(
                "fangorn.entmoot.infrastructure.clients.xylem._require_context",
                return_value=_make_context(),
            ),
            pytest.raises(ToolExecutionError) as exc_info,
        ):
            await xylem_client.get_server("some-server")

        assert exc_info.value.error_code == ErrorCode.INVOCATION_ERROR

    @pytest.mark.asyncio
    async def test_200_returns_server(self, xylem_client, http_client):
        """Successful response returns ServerRegistration."""
        http_client.get.return_value = _make_response(
            200,
            json_data={
                "id": "server-1",
                "name": "test-server",
                "endpoint": "http://test:8000",
                "transport": "sse",
                "health_status": "healthy",
            },
        )

        with patch(
            "fangorn.entmoot.infrastructure.clients.xylem._require_context",
            return_value=_make_context(),
        ):
            server = await xylem_client.get_server("server-1")

        assert server is not None
        assert server.name == "test-server"


class TestGetDatasetColumnsErrorHandling:
    """A missing dataset is an answer, not an error; a refusal raises."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("status_code", "body", "expected"),
        [
            (
                200,
                {"columns": [{"name": "temperature"}, {"name": "weather"}]},
                ["temperature", "weather"],
            ),
            (404, {"detail": "no"}, None),
        ],
        ids=["found", "missing"],
    )
    async def test_returns_the_column_names_or_none(self, status_code, body, expected):
        http_client = AsyncMock(spec=httpx.AsyncClient)
        http_client.get.return_value = _make_response(status_code, json_data=body)
        client = XylemClient(base_url="http://xylem:8000", http_client=http_client)

        with patch(
            "fangorn.entmoot.infrastructure.clients.xylem._require_context",
            return_value=_make_context(),
        ):
            assert await client.get_dataset_columns("ds-1") == expected
        assert http_client.get.await_args.args[0].endswith("/datasets/ds-1/schema")

    @pytest.mark.asyncio
    async def test_a_refused_lookup_raises(self):
        from fangorn.heartwood.exceptions import AuthenticationRequiredError

        http_client = AsyncMock(spec=httpx.AsyncClient)
        http_client.get.return_value = _make_response(
            401, json_data={"detail": "Not authenticated"}
        )
        client = XylemClient(base_url="http://xylem:8000", http_client=http_client)

        with (
            patch(
                "fangorn.entmoot.infrastructure.clients.xylem._require_context",
                return_value=_make_context(),
            ),
            pytest.raises(AuthenticationRequiredError),
        ):
            await client.get_dataset_columns("ds-1")


class TestStructuredErrorCodeBeatsStatusInference:
    """The code Xylem names decides the class; the HTTP status is only a fallback."""

    @pytest.fixture
    def http_client(self):
        return AsyncMock(spec=httpx.AsyncClient)

    @pytest.fixture
    def xylem_client(self, http_client):
        return XylemClient(base_url="http://xylem:8000", http_client=http_client)

    async def _raised(self, xylem_client, http_client, status, code):
        http_client.post.return_value = _make_response(
            status, json_data={"detail": "nope"}, error_code=code
        )
        with (
            patch(
                "fangorn.entmoot.infrastructure.clients.xylem._require_context",
                return_value=_make_context(),
            ),
            pytest.raises(Exception) as exc_info,  # noqa: PT011
        ):
            await xylem_client.invoke_tool(qualified_name="xylem_Tool", arguments={})
        return exc_info.value

    @pytest.mark.asyncio
    async def test_data_unavailable_422_is_not_a_validation_error(
        self, xylem_client, http_client
    ):
        error = await self._raised(xylem_client, http_client, 422, "DATA_UNAVAILABLE")

        assert not isinstance(error, ToolValidationError)
        assert error.error_code == ErrorCode.DATA_UNAVAILABLE

    @pytest.mark.asyncio
    async def test_validation_error_422_stays_a_validation_error(
        self, xylem_client, http_client
    ):
        error = await self._raised(xylem_client, http_client, 422, "VALIDATION_ERROR")

        assert isinstance(error, ToolValidationError)
        assert error.error_code == ErrorCode.VALIDATION_ERROR

    @pytest.mark.asyncio
    async def test_access_denied_500_keeps_its_own_code(
        self, xylem_client, http_client
    ):
        error = await self._raised(
            xylem_client, http_client, 500, "WORKSPACE_ACCESS_DENIED"
        )

        assert not isinstance(error, ToolExecutionError)
        assert error.error_code == ErrorCode.WORKSPACE_ACCESS_DENIED

    @pytest.mark.asyncio
    async def test_service_unavailable_500_is_a_dependency_error(
        self, xylem_client, http_client
    ):
        error = await self._raised(
            xylem_client, http_client, 500, "SERVICE_UNAVAILABLE"
        )

        assert isinstance(error, DependencyError)
        assert error.error_code == ErrorCode.SERVICE_UNAVAILABLE

    @pytest.mark.asyncio
    async def test_unknown_code_falls_back_to_status(self, xylem_client, http_client):
        error = await self._raised(xylem_client, http_client, 500, "NOT_A_REAL_CODE")

        assert isinstance(error, ToolExecutionError)

    @pytest.mark.asyncio
    async def test_unknown_code_does_not_override_status_inference(
        self, xylem_client, http_client
    ):
        """The route's catch-all sends UNKNOWN; a 500 stays a ToolExecutionError."""
        error = await self._raised(xylem_client, http_client, 500, "UNKNOWN")

        assert isinstance(error, ToolExecutionError)

    @pytest.mark.asyncio
    async def test_no_body_code_falls_back_to_status(self, xylem_client, http_client):
        error = await self._raised(xylem_client, http_client, 422, None)

        assert isinstance(error, ToolValidationError)
