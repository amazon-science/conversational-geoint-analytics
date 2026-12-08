"""Unit tests for MCP tool handler functions.

Tests the actual MCP tool handlers (ListWorkspaceDatasets, GetDatasetSchema,
SearchTools, ListRegisteredServers) including context extraction, error
handling, and response formatting.

These tests complement test_gateway_tools.py which tests the underlying
service layer. These tests verify the MCP-specific wrapper logic.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest
from mcp.shared.exceptions import McpError

from fangorn.heartwood.enums import DatasetStatus, DataStructure, FillPattern
from fangorn.heartwood.exceptions import ScopedStorageUnavailableError
from fangorn.heartwood.models import (
    Dimensions,
    HealthStatus,
    ServerRegistration,
    ServerToolGroup,
    SpatialInfo,
    TabularInfo,
    ToolDefinition,
    ToolSearchResult,
    TransportType,
)
from fangorn.xylem.api.mcp.server import create_mcp_app
from fangorn.xylem.domain.models import CitationLimits, WorkspaceObjectMeta
from fangorn.xylem.domain.services import GatewayService, ObjectCatalogueService
from fangorn.xylem.infrastructure.mcp import MCPConnector


class MockServerRegistry:
    """In-memory mock registry for unit testing."""

    def __init__(self) -> None:
        self._servers: dict[str, ServerRegistration] = {}
        self._tools: dict[str, list[ToolDefinition]] = {}

    async def list_servers(
        self, tool_group: str | None = None
    ) -> list[ServerRegistration]:
        servers = list(self._servers.values())
        if tool_group is not None:
            servers = [
                s for s in servers if s.tool_group is None or s.tool_group == tool_group
            ]
        return servers

    async def get_server(self, server_id: str) -> ServerRegistration | None:
        return self._servers.get(server_id)

    async def put_server(self, registration: ServerRegistration) -> None:
        self._servers[registration.id] = registration

    async def delete_server(self, server_id: str) -> bool:
        if server_id in self._servers:
            del self._servers[server_id]
            self._tools.pop(server_id, None)
            return True
        return False

    async def list_tools(
        self,
        server_id: str | None = None,
        workspace_id: str | None = None,
    ) -> list[ToolDefinition]:
        if server_id is not None:
            tools = list(self._tools.get(server_id, []))
        else:
            tools = [t for ts in self._tools.values() for t in ts]
        if workspace_id is not None:
            tools = [t for t in tools if t.workspace_id in (None, workspace_id)]
        return tools

    async def put_tools(
        self,
        server_id: str,
        tools: list[ToolDefinition],
        *,
        snapshot: int | None = None,
    ) -> bool:
        self._tools[server_id] = list(tools)
        return True

    async def claim_tools_snapshot(self, server_id: str) -> int | None:
        return None

    async def delete_tools(self, server_id: str) -> bool:
        if server_id in self._tools:
            del self._tools[server_id]
            return True
        return False

    async def search_tools(
        self,
        query: str | None = None,
        server_id: str | None = None,
        tool_group: str | None = None,
        tool_names: list[str] | None = None,
        capabilities: list[str] | None = None,
        read_only: bool | None = None,
        workspace_id: str | None = None,
        limit: int = 20,
        offset: int = 0,
        include_hidden: bool = False,
    ) -> list[ToolSearchResult]:
        if server_id is not None:
            tools = list(self._tools.get(server_id, []))
        else:
            tools = await self.list_tools()

        if tool_group is not None:
            accessible_servers = await self.list_servers(tool_group)
            accessible_ids = {s.id for s in accessible_servers}
            tools = [t for t in tools if t.server_id in accessible_ids]

        if tool_names is not None:
            tools = [t for t in tools if t.name in tool_names]

        if query:
            query_lower = query.lower()
            tools = [
                t
                for t in tools
                if query_lower in t.name.lower()
                or query_lower in (t.description or "").lower()
            ]

        if workspace_id is not None:
            tools = [t for t in tools if t.workspace_id in (None, workspace_id)]

        tools = tools[offset : offset + limit]

        results = []
        for tool in tools:
            server = self._servers.get(tool.server_id)
            if server:
                results.append(
                    ToolSearchResult(tool=tool, server=server, relevance_score=1.0)
                )
        return results


@pytest.fixture
def metadata_store() -> MagicMock:
    """Create a mock metadata store."""
    store = AsyncMock()
    store.list_datasets = AsyncMock(return_value=[])
    store.get_dataset = AsyncMock(return_value=None)
    store.put_dataset = AsyncMock()
    store.delete_dataset = AsyncMock(return_value=True)
    return store


@pytest.fixture
def object_handler() -> MagicMock:
    """Create a mock object handler."""
    handler = AsyncMock()
    handler.bucket = "bucket"
    handler.prefix = "xylem"
    handler.get = AsyncMock(return_value=None)
    handler.put = AsyncMock()
    handler.exists = AsyncMock(return_value=False)
    handler.delete = AsyncMock(return_value=True)
    handler.get_location = MagicMock(return_value="s3://bucket/key")
    return handler


@pytest.fixture
def query_service() -> MagicMock:
    """Create a mock query service."""
    service = MagicMock()
    service.pool = AsyncMock()
    return service


@pytest.fixture
def datastore(
    object_handler: MagicMock,
    metadata_store: MagicMock,
    query_service: MagicMock,
) -> ObjectCatalogueService:
    """Create a datastore with mock backends."""
    return ObjectCatalogueService(
        handler=object_handler,
        metadata_store=metadata_store,
        query_service=query_service,
    )


@pytest.fixture
def mock_connector() -> MCPConnector:
    """Create a mock MCP connector."""
    connector = MagicMock(spec=MCPConnector)
    connector.list_tools = AsyncMock(return_value=[])
    connector.invoke_tool = AsyncMock()
    connector.health_check = AsyncMock(return_value=HealthStatus.HEALTHY)
    return connector


@pytest.fixture
def server_registry() -> MockServerRegistry:
    """Create a mock server registry."""
    return MockServerRegistry()


@pytest.fixture
def gateway_service(
    server_registry: MockServerRegistry,
    mock_connector: MCPConnector,
    datastore: ObjectCatalogueService,
) -> GatewayService:
    """Create a gateway service with mocked connector."""
    return GatewayService(
        registry=server_registry,
        connector=mock_connector,
        datastore=datastore,
    )


@pytest.fixture
def mock_warden_client() -> MagicMock:
    """Create a mock Warden client that authorizes all requests."""
    client = AsyncMock()
    check_result = MagicMock()
    check_result.authorized = True
    client.check_resource_permission = AsyncMock(return_value=check_result)
    return client


@pytest.fixture
def mcp_app(
    datastore: ObjectCatalogueService,
    query_service: MagicMock,
    metadata_store: MagicMock,
    gateway_service: GatewayService,
    mock_warden_client: MagicMock,
):
    """Create an MCP app with gateway service."""
    return create_mcp_app(
        citation_limits=CitationLimits(),
        datastore=datastore,
        query_service=query_service,
        metadata_store=metadata_store,
        gateway_service=gateway_service,
        warden_client=mock_warden_client,
        server_name="test-xylem-workspace",
    )


def create_mock_context(workspace_id: str | None = None) -> MagicMock:
    """Create a mock MCP context with optional workspace_id."""
    ctx = MagicMock()
    ctx.request_context = MagicMock()
    if workspace_id:
        ctx.request_context.meta = {"workspace_id": workspace_id}
    else:
        ctx.request_context.meta = {}
    return ctx


def create_mock_request_context(workspace_id: str) -> MagicMock:
    """Create a mock RequestContext for patching require_request_context."""
    mock_ctx = MagicMock()
    mock_ctx.workspace_id = workspace_id
    mock_ctx.principal_id = "test-user"
    mock_ctx.principal_type = "user"
    return mock_ctx


class TestListWorkspaceDatasetsHandler:
    """Tests for ListWorkspaceDatasets MCP tool handler."""

    @pytest.mark.asyncio
    async def test_returns_error_without_workspace_context(self, mcp_app):
        """Test handler returns error when no workspace context available."""
        tool = mcp_app._tool_manager._tools["ListWorkspaceDatasets"]
        ctx = create_mock_context(workspace_id=None)

        from fangorn.heartwood.exceptions import AuthenticationRequiredError

        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            side_effect=AuthenticationRequiredError("No context"),
        ):
            with pytest.raises(McpError) as raised:
                await tool.fn(ctx)

        assert raised.value.error.data == {"error_code": "AUTH_REQUIRED"}
        assert "workspace" in raised.value.error.message.lower()

    @pytest.mark.asyncio
    async def test_returns_empty_message_when_no_datasets(self, mcp_app, datastore):
        """Test handler returns appropriate message when workspace has no datasets."""
        tool = mcp_app._tool_manager._tools["ListWorkspaceDatasets"]
        ctx = create_mock_context(workspace_id="ws-test-workspace")

        datastore.list = AsyncMock(return_value=[])
        datastore.count = AsyncMock(return_value=0)

        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=create_mock_request_context("ws-test-workspace"),
        ):
            result = await tool.fn(ctx)

        assert len(result) == 1
        assert "No datasets found" in result[0].text

    @pytest.mark.asyncio
    async def test_returns_compact_dataset_list_by_default(self, mcp_app, datastore):
        """Test handler returns compact JSON summaries by default."""
        tool = mcp_app._tool_manager._tools["ListWorkspaceDatasets"]
        ctx = create_mock_context(workspace_id="ws-test-workspace")

        datasets = [
            WorkspaceObjectMeta(
                id="ds-1",
                structure=DataStructure.STRUCTURED,
                workspace_id="ws-test-workspace",
                source="test",
                title="Test Dataset One",
                description="First test dataset",
                location="s3://bucket/ds-1.parquet",
                size=100,
            ),
            WorkspaceObjectMeta(
                id="ds-2",
                structure=DataStructure.STRUCTURED,
                workspace_id="ws-test-workspace",
                source="test",
                title="Spatial Dataset",
                location="s3://bucket/ds-2.parquet",
            ),
        ]
        datastore.list = AsyncMock(return_value=datasets)
        datastore.count = AsyncMock(return_value=len(datasets))

        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=create_mock_request_context("ws-test-workspace"),
        ):
            result = await tool.fn(ctx)

        assert len(result) == 1
        import json

        data = json.loads(result[0].text)
        assert data["showing"] == 2
        assert data["total"] == 2
        assert data["datasets"][0]["id"] in ("ds-1", "ds-2")
        assert data["datasets"][0]["structure"] == "structured"
        # Compact response should NOT include columns, dimensions, or annotations
        assert "columns" not in data["datasets"][0]
        assert "dimensions" not in data["datasets"][0]
        assert "annotations" not in data["datasets"][0]
        # No pagination hint when all datasets fit
        assert "pagination_hint" not in data

    @pytest.mark.asyncio
    async def test_returns_full_dataset_list_when_not_compact(self, mcp_app, datastore):
        """Test handler returns full formatted listing when compact=False."""
        tool = mcp_app._tool_manager._tools["ListWorkspaceDatasets"]
        ctx = create_mock_context(workspace_id="ws-test-workspace")

        datasets = [
            WorkspaceObjectMeta(
                id="ds-1",
                structure=DataStructure.STRUCTURED,
                workspace_id="ws-test-workspace",
                source="test",
                title="Test Dataset One",
                description="First test dataset",
                location="s3://bucket/ds-1.parquet",
            ),
            WorkspaceObjectMeta(
                id="ds-2",
                structure=DataStructure.STRUCTURED,
                workspace_id="ws-test-workspace",
                source="test",
                title="Spatial Dataset",
                location="s3://bucket/ds-2.parquet",
            ),
        ]
        datastore.list = AsyncMock(return_value=datasets)
        datastore.count = AsyncMock(return_value=len(datasets))
        datastore.get_streaming_schemas = AsyncMock(return_value={})

        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=create_mock_request_context("ws-test-workspace"),
        ):
            result = await tool.fn(ctx, compact=False)

        assert len(result) == 1
        text = result[0].text
        assert "showing 2 of 2" in text
        assert "Test Dataset One" in text
        assert "Spatial Dataset" in text
        assert "ds-1" in text
        assert "ds-2" in text

    @pytest.mark.asyncio
    async def test_shows_expired_status_for_expired_datasets(self, mcp_app, datastore):
        """Test handler shows expired indicator for datasets with expired data."""
        tool = mcp_app._tool_manager._tools["ListWorkspaceDatasets"]
        ctx = create_mock_context(workspace_id="ws-test-workspace")

        dataset = WorkspaceObjectMeta(
            id="expired-ds",
            structure=DataStructure.STRUCTURED,
            workspace_id="ws-test-workspace",
            source="test",
            title="Expired Dataset",
            location="s3://bucket/expired.parquet",
            data_expired=True,
        )
        datastore.list = AsyncMock(return_value=[dataset])
        datastore.count = AsyncMock(return_value=1)
        datastore.get_streaming_schemas = AsyncMock(return_value={})

        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=create_mock_request_context("ws-test-workspace"),
        ):
            result = await tool.fn(ctx, compact=False)

        assert "expired" in result[0].text

    @pytest.mark.asyncio
    async def test_includes_table_name_for_tabular_datasets(self, mcp_app, datastore):
        """Test handler includes table name info for tabular datasets."""
        tool = mcp_app._tool_manager._tools["ListWorkspaceDatasets"]
        ctx = create_mock_context(workspace_id="ws-test-workspace")

        dataset = WorkspaceObjectMeta(
            id="tabular-ds",
            structure=DataStructure.STRUCTURED,
            workspace_id="ws-test-workspace",
            source="test",
            title="My Tabular Data",
            location="s3://bucket/tabular.parquet",
        )
        datastore.list = AsyncMock(return_value=[dataset])
        datastore.count = AsyncMock(return_value=1)
        datastore.get_streaming_schemas = AsyncMock(return_value={})

        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=create_mock_request_context("ws-test-workspace"),
        ):
            result = await tool.fn(ctx, compact=False)

        text = result[0].text
        assert "[table:" in text
        # The internal storage location must never be shown to the agent.
        assert "location:" not in text
        assert "s3://" not in text

    @pytest.mark.asyncio
    async def test_paginates_large_dataset_lists(self, mcp_app, datastore):
        """Test handler returns paginated results with truncation hint."""
        tool = mcp_app._tool_manager._tools["ListWorkspaceDatasets"]
        ctx = create_mock_context(workspace_id="ws-test-workspace")

        datasets = [
            WorkspaceObjectMeta(
                id=f"ds-{i}",
                structure=DataStructure.STRUCTURED,
                workspace_id="ws-test-workspace",
                source="test",
                title=f"Dataset {i}",
                location=f"s3://bucket/ds-{i}.parquet",
                created_at=f"2025-01-{i + 1:02d}T00:00:00Z",
            )
            for i in range(30)
        ]

        # Simulate SQL pagination: the store returns only the requested page,
        # and count returns the true total (#576) — the handler no longer slices
        # in Python.
        async def _page(_ws, *, limit, offset):
            return datasets[offset : offset + limit]

        datastore.list = AsyncMock(side_effect=_page)
        datastore.count = AsyncMock(return_value=len(datasets))

        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=create_mock_request_context("ws-test-workspace"),
        ):
            result = await tool.fn(ctx)

        import json

        data = json.loads(result[0].text)
        assert data["showing"] == 20  # default page size
        assert data["total"] == 30
        assert "pagination_hint" in data
        assert "30" in data["pagination_hint"]
        # The store was asked for a bounded page, not the whole workspace.
        _, kwargs = datastore.list.call_args
        assert kwargs["limit"] == 20
        assert kwargs["offset"] == 0

    @pytest.mark.asyncio
    async def test_respects_limit_and_offset_params(self, mcp_app, datastore):
        """Test handler respects custom limit and offset."""
        tool = mcp_app._tool_manager._tools["ListWorkspaceDatasets"]
        ctx = create_mock_context(workspace_id="ws-test-workspace")

        datasets = [
            WorkspaceObjectMeta(
                id=f"ds-{i}",
                structure=DataStructure.STRUCTURED,
                workspace_id="ws-test-workspace",
                source="test",
                title=f"Dataset {i}",
                location=f"s3://bucket/ds-{i}.parquet",
                created_at=f"2025-01-{i + 1:02d}T00:00:00Z",
            )
            for i in range(10)
        ]

        async def _page(_ws, *, limit, offset):
            return datasets[offset : offset + limit]

        datastore.list = AsyncMock(side_effect=_page)
        datastore.count = AsyncMock(return_value=len(datasets))

        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=create_mock_request_context("ws-test-workspace"),
        ):
            result = await tool.fn(ctx, limit=3, offset=2)

        import json

        data = json.loads(result[0].text)
        assert data["showing"] == 3
        assert data["total"] == 10
        # limit/offset are pushed to the store, not applied in Python.
        _, kwargs = datastore.list.call_args
        assert kwargs["limit"] == 3
        assert kwargs["offset"] == 2
        assert data["offset"] == 2


class TestGetDatasetSchemaHandler:
    """Tests for GetDatasetSchema MCP tool handler."""

    @pytest.mark.asyncio
    async def test_returns_error_without_workspace_context(self, mcp_app):
        """Test handler returns error when no workspace context available."""
        tool = mcp_app._tool_manager._tools["GetDatasetSchema"]
        ctx = create_mock_context(workspace_id=None)

        from fangorn.heartwood.exceptions import AuthenticationRequiredError

        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            side_effect=AuthenticationRequiredError("No context"),
        ):
            with pytest.raises(McpError) as raised:
                await tool.fn(ctx, dataset_id="test-ds")

        assert raised.value.error.data == {"error_code": "AUTH_REQUIRED"}
        assert "workspace" in raised.value.error.message.lower()

    @pytest.mark.asyncio
    async def test_returns_error_for_nonexistent_dataset(self, mcp_app, datastore):
        """Test handler returns error when dataset not found."""
        tool = mcp_app._tool_manager._tools["GetDatasetSchema"]
        ctx = create_mock_context(workspace_id="ws-test-workspace")

        datastore.get_meta_hydrated = AsyncMock(return_value=None)

        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=create_mock_request_context("ws-test-workspace"),
        ):
            with pytest.raises(McpError) as raised:
                await tool.fn(ctx, dataset_id="nonexistent")

        assert raised.value.error.data == {"error_code": "DATASET_NOT_FOUND"}
        assert "not found" in raised.value.error.message

    @pytest.mark.asyncio
    async def test_returns_error_for_non_tabular_dataset(self, mcp_app, datastore):
        """Test handler returns error for non-tabular datasets."""
        tool = mcp_app._tool_manager._tools["GetDatasetSchema"]
        ctx = create_mock_context(workspace_id="ws-test-workspace")

        # Create a mock dataset that is not queryable (e.g. UNSTRUCTURED)
        dataset = MagicMock()
        dataset.is_queryable = False
        dataset.id = "non-tabular"
        dataset.structure = MagicMock()
        dataset.structure.value = "unstructured"
        datastore.get_meta_hydrated = AsyncMock(return_value=dataset)

        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=create_mock_request_context("ws-test-workspace"),
        ):
            with pytest.raises(McpError) as raised:
                await tool.fn(ctx, dataset_id="non-tabular")
            assert raised.value.error.data == {"error_code": "VALIDATION_ERROR"}
            assert "not tabular" in raised.value.error.message

    @pytest.mark.asyncio
    async def test_returns_schema_for_tabular_dataset(self, mcp_app, datastore):
        """Test handler returns schema information for tabular datasets."""
        tool = mcp_app._tool_manager._tools["GetDatasetSchema"]
        ctx = create_mock_context(workspace_id="ws-test-workspace")

        dataset = WorkspaceObjectMeta(
            id="tabular-ds",
            structure=DataStructure.STRUCTURED,
            workspace_id="ws-test-workspace",
            source="test",
            title="Test Tabular",
            location="s3://bucket/xylem/ws-test-workspace/test.parquet",
            status=DatasetStatus.COMPLETE,  # Must be COMPLETE to get schema
        )
        datastore.get_meta_hydrated = AsyncMock(return_value=dataset)

        # Mock the query result for DESCRIBE
        mock_df = pd.DataFrame({
            "column_name": ["id", "name", "value"],
            "column_type": ["INTEGER", "VARCHAR", "DOUBLE"],
        })
        datastore.query_service.pool.query = AsyncMock(return_value=mock_df)

        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=create_mock_request_context("ws-test-workspace"),
        ):
            result = await tool.fn(ctx, dataset_id="tabular-ds")

        # Returns 2 items: text for assistant + WorkspaceRef JSON for user
        assert len(result) == 2

        # First item is human-readable text for assistant
        text = result[0].text
        assert "Test Tabular" in text
        assert "tabular-ds" in text
        # The internal storage location must never be shown to the agent.
        assert "location:" not in text.lower()
        assert "s3://" not in text
        assert "Schema:" in text

        # Second item is WorkspaceRef JSON for structured consumption
        import json

        structured = json.loads(result[1].text)
        assert structured["id"] == "tabular-ds"
        assert structured["table_name"] == "TestTabular"
        assert structured["structure"] == "structured"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "location",
        [
            "s3://bucket/xylem/ws-other-workspace/test.parquet",
            "s3://other-bucket/xylem/ws-test-workspace/test.parquet",
            "s3://bucket/xylem/ws-other-workspace/year=*/*.parquet",
        ],
        ids=["ws-other-workspace", "other-bucket", "hive-other-workspace"],
    )
    async def test_stored_location_outside_workspace_is_not_read(
        self, mcp_app, datastore, location
    ):
        """A stored location escaping its workspace is refused before any read.

        Covers the hive branch too: its S3 listing for a sample file must not
        run against a foreign prefix either.
        """
        tool = mcp_app._tool_manager._tools["GetDatasetSchema"]
        ctx = create_mock_context(workspace_id="ws-test-workspace")
        dataset = WorkspaceObjectMeta(
            id="tabular-ds",
            structure=DataStructure.STRUCTURED,
            workspace_id="ws-test-workspace",
            source="test",
            title="Test Tabular",
            location=location,
            status=DatasetStatus.COMPLETE,
        )
        datastore.get_meta_hydrated = AsyncMock(return_value=dataset)
        datastore.query_service.pool.query = AsyncMock()

        with (
            patch(
                "fangorn.xylem.api.mcp.server.require_request_context",
                return_value=create_mock_request_context("ws-test-workspace"),
            ),
            patch(
                "fangorn.xylem.api.mcp.server._find_sample_file", new=AsyncMock()
            ) as find_sample,
            pytest.raises(McpError) as raised,
        ):
            await tool.fn(ctx, dataset_id="tabular-ds")

        assert raised.value.error.data == {"error_code": "PERMISSION_DENIED"}
        assert "Location denied" in raised.value.error.message
        datastore.query_service.pool.query.assert_not_called()
        find_sample.assert_not_called()

    @pytest.mark.asyncio
    async def test_schema_reads_run_as_the_datasets_workspace(self, mcp_app, datastore):
        """Schema reads sign with the dataset's workspace credentials."""
        tool = mcp_app._tool_manager._tools["GetDatasetSchema"]
        ctx = create_mock_context(workspace_id="ws-test-workspace")
        dataset = WorkspaceObjectMeta(
            id="shared-ds",
            structure=DataStructure.STRUCTURED,
            workspace_id="ws-test-workspace",
            source="test",
            title="Shared",
            location="s3://bucket/xylem/ws-test-workspace/test/year=*/*.parquet",
            status=DatasetStatus.COMPLETE,
        )
        datastore.get_meta_hydrated = AsyncMock(return_value=dataset)
        datastore.query_service.pool.query = AsyncMock(
            return_value=pd.DataFrame({
                "column_name": ["name"],
                "column_type": ["VARCHAR"],
            })
        )
        with (
            patch(
                "fangorn.xylem.api.mcp.server.require_request_context",
                return_value=create_mock_request_context("ws-test-workspace"),
            ),
            patch(
                "fangorn.xylem.api.mcp.server._find_sample_file", new=AsyncMock()
            ) as find_sample,
        ):
            await tool.fn(ctx, dataset_id="shared-ds")

        assert find_sample.await_args.kwargs["workspace_id"] == "ws-test-workspace"
        query = datastore.query_service.pool.query
        assert query.await_args.kwargs["workspace_id"] == "ws-test-workspace"

    @pytest.mark.asyncio
    async def test_unavailable_storage_credentials_fail_closed(
        self, mcp_app, datastore
    ):
        """No scoped credentials → a SERVICE_UNAVAILABLE tool error, no detail."""
        tool = mcp_app._tool_manager._tools["GetDatasetSchema"]
        ctx = create_mock_context(workspace_id="ws-test-workspace")
        dataset = WorkspaceObjectMeta(
            id="tabular-ds",
            structure=DataStructure.STRUCTURED,
            workspace_id="ws-test-workspace",
            source="test",
            title="Test Tabular",
            location="s3://bucket/xylem/ws-test-workspace/test.parquet",
            status=DatasetStatus.COMPLETE,
        )
        datastore.get_meta_hydrated = AsyncMock(return_value=dataset)
        datastore.query_service.pool.query = AsyncMock(
            side_effect=ScopedStorageUnavailableError("role arn:aws:iam::1:role/x")
        )
        with (
            patch(
                "fangorn.xylem.api.mcp.server.require_request_context",
                return_value=create_mock_request_context("ws-test-workspace"),
            ),
            pytest.raises(McpError) as raised,
        ):
            await tool.fn(ctx, dataset_id="tabular-ds")

        assert raised.value.error.data == {"error_code": "SERVICE_UNAVAILABLE"}
        assert "arn:" not in raised.value.error.message

    @pytest.mark.asyncio
    async def test_catalogue_lookup_failure_is_a_retryable_tool_error(
        self, mcp_app, datastore
    ):
        """A catalogue outage is SERVICE_UNAVAILABLE, never a text "Error" success."""
        tool = mcp_app._tool_manager._tools["GetDatasetSchema"]
        ctx = create_mock_context(workspace_id="ws-test-workspace")
        datastore.get_meta_hydrated = AsyncMock(side_effect=OSError("db down"))

        with (
            patch(
                "fangorn.xylem.api.mcp.server.require_request_context",
                return_value=create_mock_request_context("ws-test-workspace"),
            ),
            pytest.raises(McpError) as raised,
        ):
            await tool.fn(ctx, dataset_id="ds-1")

        assert raised.value.error.data == {"error_code": "SERVICE_UNAVAILABLE"}
        assert "db down" in raised.value.error.message

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("failure", "code"),
        [
            ("Permission denied on s3", "PERMISSION_DENIED"),
            ("read timeout", "TIMEOUT"),
            ("No files found that match", "DATA_UNAVAILABLE"),
            ("something else broke", "UNKNOWN"),
        ],
    )
    async def test_schema_read_failure_carries_its_class(
        self, mcp_app, datastore, failure, code
    ):
        """The structured code matches the message the presenter renders."""
        tool = mcp_app._tool_manager._tools["GetDatasetSchema"]
        ctx = create_mock_context(workspace_id="ws-test-workspace")
        dataset = WorkspaceObjectMeta(
            id="tabular-ds",
            structure=DataStructure.STRUCTURED,
            workspace_id="ws-test-workspace",
            source="test",
            title="Test Tabular",
            location="s3://bucket/xylem/ws-test-workspace/test.parquet",
            status=DatasetStatus.COMPLETE,
        )
        datastore.get_meta_hydrated = AsyncMock(return_value=dataset)
        datastore.query_service.pool.query = AsyncMock(side_effect=OSError(failure))

        with (
            patch(
                "fangorn.xylem.api.mcp.server.require_request_context",
                return_value=create_mock_request_context("ws-test-workspace"),
            ),
            pytest.raises(McpError) as raised,
        ):
            await tool.fn(ctx, dataset_id="tabular-ds")

        assert raised.value.error.data == {"error_code": code}

    async def _get_schema_ref(self, mcp_app, datastore, dataset, describe_df):
        """Run GetDatasetSchema and return the WorkspaceRef dict it emits."""
        import json  # noqa: PLC0415

        tool = mcp_app._tool_manager._tools["GetDatasetSchema"]
        ctx = create_mock_context(workspace_id="ws-test-workspace")
        datastore.get_meta_hydrated = AsyncMock(return_value=dataset)
        datastore.query_service.pool.query = AsyncMock(return_value=describe_df)
        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=create_mock_request_context("ws-test-workspace"),
        ):
            result = await tool.fn(ctx, dataset_id=dataset.id)
        return json.loads(result[1].text)

    @pytest.mark.asyncio
    async def test_declared_identity_survives_live_schema_fold(
        self, mcp_app, datastore
    ):
        """DESCRIBE columns replace the cached schema; identity is kept
        when its column exists in the live schema."""
        dataset = WorkspaceObjectMeta(
            id="with-identity",
            structure=DataStructure.STRUCTURED,
            workspace_id="ws-test-workspace",
            source="test",
            title="With Identity",
            location="s3://bucket/xylem/ws-test-workspace/test.parquet",
            status=DatasetStatus.COMPLETE,
            dimensions=Dimensions(
                tabular=TabularInfo(
                    columns=[{"name": "OBJECTID", "type": "int64"}],
                    identity_column="OBJECTID",
                ),
            ),
        )
        describe_df = pd.DataFrame({
            "column_name": ["OBJECTID", "name"],
            "column_type": ["INTEGER", "VARCHAR"],
        })
        ref = await self._get_schema_ref(mcp_app, datastore, dataset, describe_df)
        tabular = ref["dimensions"]["tabular"]
        assert tabular["identity_column"] == "OBJECTID"
        assert [c["name"] for c in tabular["columns"]] == ["OBJECTID", "name"]

    @pytest.mark.asyncio
    async def test_stale_identity_dropped_when_absent_from_live_schema(
        self, mcp_app, datastore
    ):
        """An identity naming a column the live DESCRIBE no longer has
        drops the row key but the axis re-forms with the live schema."""
        dataset = WorkspaceObjectMeta(
            id="stale-identity",
            structure=DataStructure.STRUCTURED,
            workspace_id="ws-test-workspace",
            source="test",
            title="Stale Identity",
            location="s3://bucket/xylem/ws-test-workspace/test.parquet",
            status=DatasetStatus.COMPLETE,
            dimensions=Dimensions(
                tabular=TabularInfo(
                    columns=[{"name": "gone", "type": "int64"}],
                    identity_column="gone",
                ),
            ),
        )
        describe_df = pd.DataFrame({
            "column_name": ["other"],
            "column_type": ["INTEGER"],
        })
        ref = await self._get_schema_ref(mcp_app, datastore, dataset, describe_df)
        assert ref["dimensions"]["tabular"]["identity_column"] is None
        assert ref["dimensions"]["tabular"]["columns"] == [
            {"name": "other", "type": "INTEGER"}
        ]

    @pytest.mark.asyncio
    async def test_declared_coordinate_columns_reach_the_sql_hint(
        self, mcp_app, datastore
    ):
        """The hint tells the agent to build ST_Point from these two columns."""
        dataset = WorkspaceObjectMeta(
            id="declared-latlon",
            structure=DataStructure.STRUCTURED,
            workspace_id="ws-test-workspace",
            source="test",
            title="Declared LatLon",
            location="s3://bucket/xylem/ws-test-workspace/test.parquet",
            status=DatasetStatus.COMPLETE,
            dimensions=Dimensions(
                spatial=SpatialInfo(
                    latitude_column="latitude", longitude_column="longitude"
                )
            ),
        )
        describe_df = pd.DataFrame({
            "column_name": ["mmsi", "latitude", "longitude"],
            "column_type": ["BIGINT", "DOUBLE", "DOUBLE"],
        })
        tool = mcp_app._tool_manager._tools["GetDatasetSchema"]
        ctx = create_mock_context(workspace_id="ws-test-workspace")
        datastore.get_meta_hydrated = AsyncMock(return_value=dataset)
        datastore.query_service.pool.query = AsyncMock(return_value=describe_df)
        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=create_mock_request_context("ws-test-workspace"),
        ):
            result = await tool.fn(ctx, dataset_id=dataset.id)

        assert "ST_Point(longitude, latitude)" in result[0].text

    @pytest.mark.asyncio
    async def test_undeclared_coordinate_names_get_no_hint(self, mcp_app, datastore):
        """Columns CALLED latitude/longitude that nobody declared are just columns.

        This handler used to name them off a list of likely spellings, which is
        what sent the agent building points from a projection's ``x``/``y``. The
        DESCRIBE below returns the very names that fallback matched, so a
        reintroduced guess fails here.
        """
        dataset = WorkspaceObjectMeta(
            id="undeclared-latlon",
            structure=DataStructure.STRUCTURED,
            workspace_id="ws-test-workspace",
            source="test",
            title="Undeclared LatLon",
            location="s3://bucket/xylem/ws-test-workspace/test.parquet",
            status=DatasetStatus.COMPLETE,
        )
        describe_df = pd.DataFrame({
            "column_name": ["mmsi", "latitude", "longitude"],
            "column_type": ["BIGINT", "DOUBLE", "DOUBLE"],
        })
        tool = mcp_app._tool_manager._tools["GetDatasetSchema"]
        ctx = create_mock_context(workspace_id="ws-test-workspace")
        datastore.get_meta_hydrated = AsyncMock(return_value=dataset)
        datastore.query_service.pool.query = AsyncMock(return_value=describe_df)
        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=create_mock_request_context("ws-test-workspace"),
        ):
            result = await tool.fn(ctx, dataset_id=dataset.id)

        assert "ST_Point" not in result[0].text, (
            "the handler guessed coordinates from column names again"
        )


class TestSearchToolsHandler:
    """Tests for SearchTools MCP tool handler."""

    @pytest.mark.asyncio
    async def test_returns_error_without_workspace_context(self, mcp_app):
        """SearchTools fails closed when no auth context is present.

        Matches the sibling handlers (ListWorkspaceDatasets, GetDatasetSchema,
        SearchDatasets): a missing context must return an auth error, NOT fall
        through to an unscoped (workspace_id=None → "admin view = all") search,
        which would leak every workspace's private capability tools — the exact
        leak this scoping exists to prevent.
        """
        tool = mcp_app._tool_manager._tools["SearchTools"]
        ctx = create_mock_context(workspace_id=None)

        from fangorn.heartwood.exceptions import AuthenticationRequiredError

        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            side_effect=AuthenticationRequiredError("No context"),
        ):
            with pytest.raises(McpError) as raised:
                await tool.fn(ctx, query="anything", limit=10)

        assert raised.value.error.data == {"error_code": "AUTH_REQUIRED"}
        assert "workspace" in raised.value.error.message.lower()

    @pytest.mark.asyncio
    async def test_returns_no_tools_message_when_empty(
        self, mcp_app, gateway_service, server_registry
    ):
        """Test handler returns appropriate message when no tools found."""
        tool = mcp_app._tool_manager._tools["SearchTools"]
        ctx = create_mock_context(workspace_id="ws-test-workspace")

        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=create_mock_request_context("ws-test-workspace"),
        ):
            result = await tool.fn(ctx, query="nonexistent", limit=10)

        assert len(result) == 1
        assert "No tools found" in result[0].text

    @pytest.mark.asyncio
    async def test_returns_formatted_tool_results(
        self, mcp_app, gateway_service, server_registry
    ):
        """Test handler returns properly formatted tool search results."""
        tool = mcp_app._tool_manager._tools["SearchTools"]
        ctx = create_mock_context(workspace_id="ws-test-workspace")

        # Setup server and tools
        server = ServerRegistration(
            id="test-server",
            name="Test Server",
            endpoint="http://test",
            transport=TransportType.SSE,
            health_status=HealthStatus.HEALTHY,
        )
        tools = [
            ToolDefinition(
                name="QueryData",
                server_id="test-server",
                description="Query data from source",
                capabilities=["query"],
            ),
        ]
        await server_registry.put_server(server)
        await server_registry.put_tools("test-server", tools)

        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=create_mock_request_context("ws-test-workspace"),
        ):
            result = await tool.fn(ctx, query="Query", limit=10)

        assert len(result) == 1
        text = result[0].text
        assert "Found 1 tool" in text
        assert "test-server_QueryData" in text
        assert "Query data from source" in text
        assert "Test Server" in text

    @pytest.mark.asyncio
    async def test_respects_limit_parameter(
        self, mcp_app, gateway_service, server_registry
    ):
        """Test handler respects the limit parameter."""
        tool = mcp_app._tool_manager._tools["SearchTools"]
        ctx = create_mock_context(workspace_id="ws-test-workspace")

        server = ServerRegistration(
            id="test-server",
            name="Test Server",
            endpoint="http://test",
            transport=TransportType.SSE,
            health_status=HealthStatus.HEALTHY,
        )
        tools = [
            ToolDefinition(
                name=f"Tool{i}",
                server_id="test-server",
                description=f"Tool number {i}",
            )
            for i in range(5)
        ]
        await server_registry.put_server(server)
        await server_registry.put_tools("test-server", tools)

        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=create_mock_request_context("ws-test-workspace"),
        ):
            result = await tool.fn(ctx, query=None, limit=2)

        text = result[0].text
        assert "Found 2 tool" in text
        # 5 match but only 2 are shown: the agent is told, not left to assume
        # that 2 is everything.
        assert "more tools match" in text

    @pytest.mark.asyncio
    async def test_no_more_note_when_everything_fits(
        self, mcp_app, gateway_service, server_registry
    ):
        tool = mcp_app._tool_manager._tools["SearchTools"]
        ctx = create_mock_context(workspace_id="ws-test-workspace")
        await server_registry.put_server(
            ServerRegistration(
                id="test-server",
                name="Test Server",
                endpoint="http://test",
                transport=TransportType.SSE,
                health_status=HealthStatus.UNREACHABLE,
            )
        )
        await server_registry.put_tools(
            "test-server",
            [ToolDefinition(name="OnlyOne", server_id="test-server", description="d")],
        )

        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=create_mock_request_context("ws-test-workspace"),
        ):
            result = await tool.fn(ctx, query=None, limit=5)

        text = result[0].text
        assert "more tools match" not in text
        # A tool of a down server is marked, not hidden.
        assert "Test Server (unreachable)" in text

    @pytest.mark.asyncio
    async def test_filters_by_server_id(
        self, mcp_app, gateway_service, server_registry
    ):
        """Test handler filters results by server_id."""
        tool = mcp_app._tool_manager._tools["SearchTools"]
        ctx = create_mock_context(workspace_id="ws-test-workspace")

        # Setup two servers with tools
        server1 = ServerRegistration(
            id="server-1",
            name="Server One",
            endpoint="http://server1",
            transport=TransportType.SSE,
            health_status=HealthStatus.HEALTHY,
        )
        server2 = ServerRegistration(
            id="server-2",
            name="Server Two",
            endpoint="http://server2",
            transport=TransportType.SSE,
            health_status=HealthStatus.HEALTHY,
        )
        await server_registry.put_server(server1)
        await server_registry.put_server(server2)
        await server_registry.put_tools(
            "server-1",
            [ToolDefinition(name="Tool1", server_id="server-1", description="Tool 1")],
        )
        await server_registry.put_tools(
            "server-2",
            [ToolDefinition(name="Tool2", server_id="server-2", description="Tool 2")],
        )

        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=create_mock_request_context("ws-test-workspace"),
        ):
            result = await tool.fn(ctx, query=None, server_id="server-1", limit=10)

        text = result[0].text
        assert "Found 1 tool" in text
        assert "server-1_Tool1" in text
        assert "server-2" not in text

    @pytest.mark.asyncio
    async def test_hides_tools_scoped_to_another_workspace(
        self, mcp_app, gateway_service, server_registry
    ):
        """A workspace-scoped tool must not leak into another workspace's search.

        Capability tools (deployed models) carry a non-NULL workspace_id. Discovery
        must scope by the caller's workspace exactly like ListTools/
        ListWorkspaceDatasets — otherwise a model registered in workspace A is
        discoverable (and its schema exposed) to every other workspace. Regresses
        if SearchTools stops forwarding the caller's workspace_id.
        """
        tool = mcp_app._tool_manager._tools["SearchTools"]
        ctx = create_mock_context(workspace_id="ws-b")

        server = ServerRegistration(
            id="roots-mlops-capabilities",
            name="Capabilities",
            endpoint="http://caps",
            transport=TransportType.STREAMABLE_HTTP,
            health_status=HealthStatus.HEALTHY,
        )
        await server_registry.put_server(server)
        await server_registry.put_tools(
            "roots-mlops-capabilities",
            [
                ToolDefinition(
                    name="asam_risk_scorer",
                    server_id="roots-mlops-capabilities",
                    description="Scores ASAM piracy risk",
                    workspace_id="ws-a",  # owned by a DIFFERENT workspace
                ),
            ],
        )

        # Caller is in ws-b; the ws-a capability must be invisible to them.
        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=create_mock_request_context("ws-b"),
        ):
            result = await tool.fn(ctx, query="asam", limit=10)

        assert "No tools found" in result[0].text
        assert "asam_risk_scorer" not in result[0].text

    @pytest.mark.asyncio
    async def test_shows_own_workspace_and_global_tools(
        self, mcp_app, gateway_service, server_registry
    ):
        """The caller sees tools scoped to their workspace plus global ones."""
        tool = mcp_app._tool_manager._tools["SearchTools"]
        ctx = create_mock_context(workspace_id="ws-a")

        server = ServerRegistration(
            id="roots-mlops-capabilities",
            name="Capabilities",
            endpoint="http://caps",
            transport=TransportType.STREAMABLE_HTTP,
            health_status=HealthStatus.HEALTHY,
        )
        await server_registry.put_server(server)
        await server_registry.put_tools(
            "roots-mlops-capabilities",
            [
                ToolDefinition(
                    name="asam_risk_scorer",
                    server_id="roots-mlops-capabilities",
                    description="Scores ASAM piracy risk",
                    workspace_id="ws-a",  # owned by the caller's workspace
                ),
                ToolDefinition(
                    name="RegisterCapability",
                    server_id="roots-mlops-capabilities",
                    description="Register a capability",
                    workspace_id=None,  # globally visible
                ),
            ],
        )

        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=create_mock_request_context("ws-a"),
        ):
            own = await tool.fn(ctx, query="asam", limit=10)
            glob = await tool.fn(ctx, query="Register", limit=10)

        assert "asam_risk_scorer" in own[0].text
        assert "RegisterCapability" in glob[0].text


class TestListRegisteredServersHandler:
    """Tests for ListRegisteredServers MCP tool handler."""

    @pytest.mark.asyncio
    async def test_returns_no_servers_message_when_empty(
        self, mcp_app, gateway_service
    ):
        """Test handler returns appropriate message when no servers registered."""
        tool = mcp_app._tool_manager._tools["ListRegisteredServers"]
        ctx = create_mock_context()

        result = await tool.fn(ctx)

        assert len(result) == 1
        assert "No MCP servers registered" in result[0].text

    @pytest.mark.asyncio
    async def test_returns_formatted_server_list(
        self, mcp_app, gateway_service, server_registry
    ):
        """Test handler returns properly formatted server listing."""
        tool = mcp_app._tool_manager._tools["ListRegisteredServers"]
        ctx = create_mock_context()

        server = ServerRegistration(
            id="test-server",
            name="Test MCP Server",
            endpoint="http://localhost:8000/mcp",
            transport=TransportType.STREAMABLE_HTTP,
            health_status=HealthStatus.HEALTHY,
        )
        await server_registry.put_server(server)

        result = await tool.fn(ctx)

        assert len(result) == 1
        text = result[0].text
        assert "1)" in text or "(1)" in text or "1 server" in text.lower()
        assert "Test MCP Server" in text
        assert "test-server" in text
        assert "healthy" in text.lower()

    @pytest.mark.asyncio
    async def test_shows_tool_count_per_server(
        self, mcp_app, gateway_service, server_registry
    ):
        """Test handler shows tool count for each server."""
        tool = mcp_app._tool_manager._tools["ListRegisteredServers"]
        ctx = create_mock_context()

        server = ServerRegistration(
            id="test-server",
            name="Test Server",
            endpoint="http://test",
            transport=TransportType.SSE,
            health_status=HealthStatus.HEALTHY,
        )
        tools = [
            ToolDefinition(name="Tool1", server_id="test-server", description="T1"),
            ToolDefinition(name="Tool2", server_id="test-server", description="T2"),
        ]
        await server_registry.put_server(server)
        await server_registry.put_tools("test-server", tools)

        result = await tool.fn(ctx)

        text = result[0].text
        assert "Tools: 2" in text

    @pytest.mark.asyncio
    async def test_shows_health_status_indicators(
        self, mcp_app, gateway_service, server_registry
    ):
        """Test handler shows health status with appropriate indicators."""
        tool = mcp_app._tool_manager._tools["ListRegisteredServers"]
        ctx = create_mock_context()

        healthy_server = ServerRegistration(
            id="healthy-server",
            name="Healthy Server",
            endpoint="http://healthy",
            transport=TransportType.SSE,
            health_status=HealthStatus.HEALTHY,
        )
        degraded_server = ServerRegistration(
            id="degraded-server",
            name="Degraded Server",
            endpoint="http://degraded",
            transport=TransportType.SSE,
            health_status=HealthStatus.DEGRADED,
        )
        await server_registry.put_server(healthy_server)
        await server_registry.put_server(degraded_server)

        result = await tool.fn(ctx)

        text = result[0].text
        assert "✅" in text or "healthy" in text.lower()
        assert "⚠️" in text or "degraded" in text.lower()

    @pytest.mark.asyncio
    async def test_filters_by_tool_group(
        self, mcp_app, gateway_service, server_registry
    ):
        """Test handler filters servers by tool_group."""
        tool = mcp_app._tool_manager._tools["ListRegisteredServers"]
        ctx = create_mock_context()

        global_server = ServerRegistration(
            id="global-server",
            name="Global Server",
            endpoint="http://global",
            transport=TransportType.SSE,
            tool_group=None,
        )
        data_layers_server = ServerRegistration(
            id="data-layers-server",
            name="Data Layers Server",
            endpoint="http://data-layers",
            transport=TransportType.SSE,
            tool_group=ServerToolGroup.DATA_LAYERS,
        )
        await server_registry.put_server(global_server)
        await server_registry.put_server(data_layers_server)

        result = await tool.fn(ctx, tool_group=ServerToolGroup.DATA_LAYERS.value)

        text = result[0].text
        # Should include global (accessible to all) and data-layers
        assert "2)" in text or "(2)" in text or "2 server" in text.lower()


class TestGetStreamingSchemas:
    """Regression tests for get_streaming_schemas argument handling.

    Guards the bug where the handler passed an already-fetched dataset *list*
    into a ``workspace_id`` string parameter. The method now takes the datasets
    directly and must not re-list them.
    """

    @pytest.mark.asyncio
    async def test_uses_passed_datasets_without_refetching(self, datastore):
        """No streaming candidates → returns {} and never re-lists datasets."""
        # If the method re-fetches (the old buggy behavior), this blows up.
        datastore.list = AsyncMock(
            side_effect=AssertionError("must not re-fetch; use passed datasets")
        )
        datastore.list = AsyncMock(
            side_effect=AssertionError("must not re-fetch; use passed datasets")
        )

        datasets = [
            WorkspaceObjectMeta(
                id="ds-1",
                structure=DataStructure.STRUCTURED,
                workspace_id="ws-1",
                source="test",
                title="Non-streaming dataset",
                location="s3://bucket/ds-1.parquet",
            )
        ]

        result = await datastore.get_streaming_schemas(datasets)
        assert result == {}

    @pytest.mark.asyncio
    async def test_accepts_dataset_list_type(self, datastore):
        """A list of datasets is a valid argument (not a workspace_id string)."""
        # Empty list is trivially valid and must not touch the metadata store.
        datastore.list = AsyncMock(
            side_effect=AssertionError("must not re-fetch; use passed datasets")
        )
        result = await datastore.get_streaming_schemas([])
        assert result == {}

    @pytest.mark.asyncio
    async def test_each_preview_reads_as_its_own_workspace(self, datastore):
        """Each stream preview reads with its own workspace credentials."""
        datasets = [
            WorkspaceObjectMeta(
                id=f"stream-{ws}",
                structure=DataStructure.STRUCTURED,
                workspace_id=ws,
                source="test",
                title="Stream",
                fill_pattern=FillPattern.STREAMING,
                status=DatasetStatus.COMPLETE,
                location=f"s3://bucket/xylem/{ws}/test/stream.parquet",
            )
            for ws in ("ws-1", "ws-2")
        ]
        datastore.query_service.pool.query = AsyncMock(
            return_value=pd.DataFrame({"column_name": ["a"]})
        )

        result = await datastore.get_streaming_schemas(datasets)

        assert result == {"stream-ws-1": ["a"], "stream-ws-2": ["a"]}
        calls = datastore.query_service.pool.query.await_args_list
        assert sorted(c.kwargs["workspace_id"] for c in calls) == ["ws-1", "ws-2"]


class TestDiscoveryToolFailuresAreToolErrors:
    """A failed lookup is an error result with a code, never "Error…" text.

    The SDK treats a text payload as a success, so ``workspace.find`` mapped a
    failed search to "no matching dataset".
    """

    @pytest.mark.asyncio
    async def test_search_datasets_failure_is_service_unavailable(
        self, mcp_app, metadata_store
    ):
        tool = mcp_app._tool_manager._tools["SearchDatasets"]
        metadata_store.search_datasets = AsyncMock(side_effect=OSError("db down"))

        with (
            patch(
                "fangorn.xylem.api.mcp.server.require_request_context",
                return_value=create_mock_request_context("ws-test-workspace"),
            ),
            pytest.raises(McpError) as raised,
        ):
            await tool.fn(
                create_mock_context("ws-test-workspace"), query="ais", limit=5
            )

        assert raised.value.error.data == {"error_code": "SERVICE_UNAVAILABLE"}
        assert "db down" in raised.value.error.message

    @pytest.mark.asyncio
    async def test_search_datasets_empty_result_is_still_a_normal_result(
        self, mcp_app, metadata_store
    ):
        """A genuine miss stays an empty result, so ``find`` still returns []."""
        tool = mcp_app._tool_manager._tools["SearchDatasets"]
        metadata_store.search_datasets = AsyncMock(return_value=[])

        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=create_mock_request_context("ws-test-workspace"),
        ):
            result = await tool.fn(
                create_mock_context("ws-test-workspace"), query="x", limit=5
            )

        assert len(result) == 1
        assert '"datasets": []' in result[0].text.replace('":[', '": [')

    @pytest.mark.asyncio
    async def test_search_datasets_without_context_is_auth_required(self, mcp_app):
        tool = mcp_app._tool_manager._tools["SearchDatasets"]

        with (
            patch(
                "fangorn.xylem.api.mcp.server.require_request_context",
                side_effect=RuntimeError("no context"),
            ),
            pytest.raises(McpError) as raised,
        ):
            await tool.fn(create_mock_context(), query="ais", limit=5)

        assert raised.value.error.data == {"error_code": "AUTH_REQUIRED"}

    @pytest.mark.asyncio
    async def test_search_tools_failure_is_a_tool_error(self, mcp_app, gateway_service):
        tool = mcp_app._tool_manager._tools["SearchTools"]
        gateway_service.search_tools = AsyncMock(side_effect=OSError("index down"))

        with (
            patch(
                "fangorn.xylem.api.mcp.server.require_request_context",
                return_value=create_mock_request_context("ws-test-workspace"),
            ),
            pytest.raises(McpError) as raised,
        ):
            await tool.fn(create_mock_context("ws-test-workspace"), query="x", limit=5)

        assert raised.value.error.data == {"error_code": "SERVICE_UNAVAILABLE"}
        assert "index down" in raised.value.error.message

    @pytest.mark.asyncio
    async def test_list_registered_servers_failure_is_a_tool_error(
        self, mcp_app, gateway_service
    ):
        tool = mcp_app._tool_manager._tools["ListRegisteredServers"]
        gateway_service.list_servers = AsyncMock(side_effect=OSError("registry down"))

        with pytest.raises(McpError) as raised:
            await tool.fn(create_mock_context())

        assert raised.value.error.data == {"error_code": "SERVICE_UNAVAILABLE"}
        assert "registry down" in raised.value.error.message

    @pytest.mark.asyncio
    async def test_formatting_failure_is_not_reported_as_retryable(
        self, mcp_app, metadata_store
    ):
        """A bug after a successful lookup is not an outage, so not SERVICE_UNAVAILABLE."""
        tool = mcp_app._tool_manager._tools["SearchDatasets"]
        metadata_store.search_datasets = AsyncMock(return_value=[object()])

        with (
            patch(
                "fangorn.xylem.api.mcp.server.require_request_context",
                return_value=create_mock_request_context("ws-test-workspace"),
            ),
            pytest.raises(McpError) as raised,
        ):
            await tool.fn(
                create_mock_context("ws-test-workspace"), query="ais", limit=5
            )

        assert raised.value.error.data == {"error_code": "INVOCATION_ERROR"}


class TestSearchDatasetsHandlerReportsHasMore:
    """SearchDatasets caps at ``limit``; the reply says whether it was capped."""

    @staticmethod
    def _rows(n: int) -> list:
        from fangorn.heartwood.enums import TableFormat

        return [
            (
                WorkspaceObjectMeta(
                    id=f"ds-{i}",
                    workspace_id="ws-test-workspace",
                    source="test",
                    structure=DataStructure.STRUCTURED,
                    table_format=TableFormat.PARQUET,
                    status=DatasetStatus.COMPLETE,
                    location=f"s3://b/{i}.parquet",
                    title=f"D{i}",
                ),
                1.0,
            )
            for i in range(n)
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("available,expected_has_more", [(3, True), (2, False)])
    async def test_has_more_only_when_extra_rows_exist(
        self, mcp_app, metadata_store, available, expected_has_more
    ):
        import json

        metadata_store.search_datasets = AsyncMock(return_value=self._rows(available))
        tool = mcp_app._tool_manager._tools["SearchDatasets"]
        ctx = create_mock_context(workspace_id="ws-test-workspace")

        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=create_mock_request_context("ws-test-workspace"),
        ):
            result = await tool.fn(ctx, query="x", limit=2, compact=True)

        data = json.loads(result[0].text)
        assert data["count"] == 2
        assert data["has_more"] is expected_has_more
        # One extra row is requested to learn this; no second count query.
        assert metadata_store.search_datasets.await_args.kwargs["limit"] == 3
