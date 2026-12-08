"""Tests for Phase 3: Gateway split, multi-workspace reads, and lineage tracking."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.xylem.api.mcp.server import (
    create_gateway_mcp_app,
    create_mcp_app,
    create_workspace_mcp_app,
)
from fangorn.xylem.domain.models import CitationLimits
from fangorn.xylem.domain.services import GatewayService, ObjectCatalogueService
from fangorn.xylem.infrastructure.mcp import MCPConnector

# ── Fixtures ──────────────────────────────────────────────────────────


@pytest.fixture
def metadata_store():
    store = AsyncMock()
    store.list_datasets = AsyncMock(return_value=[])
    store.get_dataset = AsyncMock(return_value=None)
    store.put_dataset = AsyncMock()
    store.delete_dataset = AsyncMock(return_value=True)
    return store


@pytest.fixture
def object_handler():
    handler = AsyncMock()
    handler.get = AsyncMock(return_value=None)
    handler.put = AsyncMock()
    handler.exists = AsyncMock(return_value=False)
    handler.delete = AsyncMock(return_value=True)
    handler.get_location = MagicMock(return_value="s3://bucket/key")
    handler.get_raw = AsyncMock(return_value=None)
    return handler


@pytest.fixture
def query_service():
    service = MagicMock()
    service.pool = AsyncMock()
    return service


@pytest.fixture
def datastore(object_handler, metadata_store, query_service):
    return ObjectCatalogueService(
        handler=object_handler,
        metadata_store=metadata_store,
        query_service=query_service,
    )


class _MockRegistry:
    async def list_servers(self, tool_group=None):
        return []

    async def get_server(self, server_id):
        return None

    async def put_server(self, registration):
        pass

    async def delete_server(self, server_id):
        return False

    async def list_tools(self, server_id=None, workspace_id=None):
        return []

    async def put_tools(self, server_id, tools, *, snapshot=None):
        return True

    async def claim_tools_snapshot(self, server_id):
        return None

    async def delete_tools(self, server_id):
        return False

    async def search_tools(self, **kwargs):
        return []


@pytest.fixture
def gateway_service(datastore):
    connector = MagicMock(spec=MCPConnector)
    connector.list_tools = AsyncMock(return_value=[])
    return GatewayService(
        registry=_MockRegistry(),
        connector=connector,
        datastore=datastore,
    )


# ── 3.2: Gateway MCP Split ───────────────────────────────────────────


class TestGatewayMCPSplit:
    """Tests for the split MCP architecture."""

    def test_workspace_mcp_has_builtin_tools_only(
        self, datastore, query_service, metadata_store, gateway_service
    ):
        from unittest.mock import MagicMock

        app = create_workspace_mcp_app(
            citation_limits=CitationLimits(),
            datastore=datastore,
            query_service=query_service,
            metadata_store=metadata_store,
            gateway_service=gateway_service,
            warden_client=MagicMock(),
        )
        tool_names = set(app._tool_manager._tools.keys())
        # Should have built-in tools
        assert "ListWorkspaceDatasets" in tool_names
        assert "GetDatasetSchema" in tool_names
        assert "SearchTools" in tool_names
        assert "ListRegisteredServers" in tool_names
        # Should NOT have passthrough manager
        assert not hasattr(app.state, "passthrough_manager")

    async def test_workspace_mcp_list_never_consults_the_gateway_registry(
        self, datastore, query_service, metadata_store, gateway_service
    ):
        """The workspace app must answer ``tools/list`` from its built-ins alone.

        This app is the surface register-servers.sh INTROSPECTS to define the
        ``xylem-workspace`` server row: whatever it lists gets persisted as
        that server's tools. If a passthrough surface (manager + read-repair
        middleware) is ever wired here again, a self-introspection stores
        every OTHER server's tools under xylem-workspace — the feedback loop
        that put 103 doubly-qualified rows in the review registry and a
        duplicate SearchTools in the admin pane. The state-attr check above
        did not catch that: the manager existed but was never exposed on
        ``state`` and never refreshed, so it sat dormant until request-time
        read-repair made it live. This drives a real ListToolsRequest through
        the app's full middleware chain and pins both halves of the invariant:
        no registry read, no tool-manager growth.
        """
        import mcp.types as types

        app = create_workspace_mcp_app(
            citation_limits=CitationLimits(),
            datastore=datastore,
            query_service=query_service,
            metadata_store=metadata_store,
            gateway_service=gateway_service,
            warden_client=MagicMock(),
        )
        # If anything in the list path reconciles from the registry, this is
        # what it would call — and what would feed passthrough tools in.
        gateway_service.list_tools = AsyncMock(return_value=[])
        builtins_before = set(app._tool_manager._tools)

        sentinel = object()

        async def framework_list(request):
            return sentinel

        result = await app.middleware_stack.process_request(
            types.ListToolsRequest(method="tools/list"), framework_list
        )

        assert result is sentinel
        gateway_service.list_tools.assert_not_awaited()
        assert set(app._tool_manager._tools) == builtins_before

    def test_gateway_mcp_has_passthrough_only(self, gateway_service):
        app = create_gateway_mcp_app(gateway_service=gateway_service)
        tool_names = set(app._tool_manager._tools.keys())
        # Should NOT have built-in tools
        assert "ListWorkspaceDatasets" not in tool_names
        assert "GetDatasetSchema" not in tool_names
        # Should have passthrough manager
        assert hasattr(app.state, "passthrough_manager")

    def test_combined_mcp_has_all_tools(
        self, datastore, query_service, metadata_store, gateway_service
    ):
        app = create_mcp_app(
            citation_limits=CitationLimits(),
            datastore=datastore,
            query_service=query_service,
            metadata_store=metadata_store,
            gateway_service=gateway_service,
        )
        tool_names = set(app._tool_manager._tools.keys())
        assert "ListWorkspaceDatasets" in tool_names
        assert hasattr(app.state, "passthrough_manager")


# ── 3.4: Lineage Tracking ────────────────────────────────────────────


class TestLineageExtraction:
    """Tests for _extract_parent_dataset_ids."""

    def test_extracts_from_datasets_list(self):
        args = {"datasets": ["ds-1", "ds-2"]}
        result = GatewayService._extract_parent_dataset_ids(args)
        assert result == ["ds-1", "ds-2"]

    def test_extracts_from_datasets_string(self):
        args = {"datasets": "ds-single"}
        result = GatewayService._extract_parent_dataset_ids(args)
        assert result == ["ds-single"]

    def test_extracts_from_datasets_dict_with_id(self):
        args = {"datasets": [{"id": "ds-1", "location": "s3://..."}]}
        result = GatewayService._extract_parent_dataset_ids(args)
        assert result == ["ds-1"]

    def test_extracts_from_location_params(self):
        args = {"dataset_location": "ds-input-1", "other_param": "value"}
        result = GatewayService._extract_parent_dataset_ids(args)
        assert result == ["ds-input-1"]

    def test_skips_s3_uris_in_location_params(self):
        args = {"dataset_location": "s3://bucket/key.parquet"}
        result = GatewayService._extract_parent_dataset_ids(args)
        assert result == []

    def test_extracts_dataset_id_param(self):
        args = {"dataset_id": "ds-target"}
        result = GatewayService._extract_parent_dataset_ids(args)
        assert result == ["ds-target"]

    def test_deduplicates(self):
        args = {"datasets": ["ds-1", "ds-1"], "dataset_id": "ds-1"}
        result = GatewayService._extract_parent_dataset_ids(args)
        assert result == ["ds-1"]

    def test_empty_args(self):
        result = GatewayService._extract_parent_dataset_ids({})
        assert result == []

    def test_mixed_sources(self):
        args = {
            "datasets": ["ds-parent-1"],
            "dataset_location": "ds-parent-2",
            "dataset_id": "ds-parent-3",
        }
        result = GatewayService._extract_parent_dataset_ids(args)
        assert set(result) == {"ds-parent-1", "ds-parent-2", "ds-parent-3"}
