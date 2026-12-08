"""Tests for XylemResources lifecycle management."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fangorn.heartwood.models import DuckDBConfig, XylemConfig
from fangorn.xylem.api.resources import XylemResources
from fangorn.xylem.domain.models import CitationLimits


@pytest.fixture
def xylem_config():
    """Create test configuration with PostgreSQL."""
    return XylemConfig(
        postgres_dsn="postgresql://test:test@localhost:5432/test",
        s3_bucket="test-bucket",
        warden_url="http://localhost:8001",
    )


@pytest.fixture
def duckdb_config():
    """Create minimal DuckDB configuration for testing."""
    return DuckDBConfig(pool_size=1, memory_limit_gb=1)


class TestXylemResourcesPropertyGuards:
    """Tests for property access guards when resources not initialized."""

    @pytest.fixture
    def resources(self, xylem_config, duckdb_config):
        """Create XylemResources without entering context."""
        return XylemResources(
            xylem_config=xylem_config,
            duckdb_config=duckdb_config,
        )

    def test_duckdb_pool_raises_when_not_initialized(self, resources):
        """Test accessing duckdb_pool before initialization raises RuntimeError."""
        with pytest.raises(RuntimeError, match="Resources not initialized"):
            _ = resources.duckdb_pool

    def test_query_service_raises_when_not_initialized(self, resources):
        """Test accessing query_service before initialization raises RuntimeError."""
        with pytest.raises(RuntimeError, match="Resources not initialized"):
            _ = resources.query_service

    def test_metadata_store_raises_when_not_initialized(self, resources):
        """Test accessing metadata_store before initialization raises RuntimeError."""
        with pytest.raises(RuntimeError, match="Resources not initialized"):
            _ = resources.metadata_store

    def test_postgres_pool_raises_when_not_initialized(self, resources):
        """Test accessing postgres_pool before initialization raises RuntimeError."""
        with pytest.raises(RuntimeError, match="Resources not initialized"):
            _ = resources.postgres_pool

    def test_lineage_store_raises_when_not_initialized(self, resources):
        """Test accessing lineage_store before initialization raises RuntimeError."""
        with pytest.raises(RuntimeError, match="Resources not initialized"):
            _ = resources.lineage_store

    def test_datastore_raises_when_not_initialized(self, resources):
        """Test accessing datastore before initialization raises RuntimeError."""
        with pytest.raises(RuntimeError, match="Resources not initialized"):
            _ = resources.datastore

    def test_gateway_service_raises_when_not_initialized(self, resources):
        """Test accessing gateway_service before initialization raises RuntimeError."""
        with pytest.raises(RuntimeError, match="Resources not initialized"):
            _ = resources.gateway_service

    def test_mcp_app_raises_when_not_initialized(self, resources):
        """Test accessing mcp_app before initialization raises RuntimeError."""
        with pytest.raises(RuntimeError, match="Resources not initialized"):
            _ = resources.mcp_app

    def test_warden_client_raises_when_not_initialized(self, resources):
        """Test accessing warden_client before initialization raises RuntimeError."""
        with pytest.raises(RuntimeError, match="Resources not initialized"):
            _ = resources.warden_client


class TestXylemResourcesLifecycle:
    """Tests for XylemResources initialization and cleanup."""

    @pytest.fixture
    def mock_warden_client(self):
        """Mock WardenClient to avoid actual HTTP connections."""
        mock_client = MagicMock()
        mock_client.close = AsyncMock()

        with patch(
            "fangorn.xylem.api.resources.WardenClient",
            return_value=mock_client,
        ):
            yield mock_client

    @pytest.fixture
    def mock_postgres_pool(self):
        """Mock the shared pool factory to avoid actual database connections."""
        mock_pool = MagicMock()
        mock_pool.close = AsyncMock()

        with patch(
            "fangorn.xylem.api.resources.build_pool",
            new_callable=AsyncMock,
            return_value=mock_pool,
        ):
            yield mock_pool

    @pytest.fixture
    def mock_postgres_registry(self, mock_postgres_pool):
        """Mock PostgresServerRegistry to avoid actual database connections."""
        mock_registry = MagicMock()
        mock_registry.list_servers = AsyncMock(return_value=[])
        mock_registry.list_tools = AsyncMock(return_value=[])

        with patch(
            "fangorn.xylem.api.resources.PostgresServerRegistry",
            return_value=mock_registry,
        ):
            yield mock_registry

    @pytest.fixture
    def mock_postgres_metadata_store(self, mock_postgres_pool):
        """Mock PostgresMetadataStore to avoid actual database connections."""
        mock_store = MagicMock()
        mock_store.list_datasets = AsyncMock(return_value=[])

        with patch(
            "fangorn.xylem.api.resources.PostgresMetadataStore",
            return_value=mock_store,
        ):
            yield mock_store

    @pytest.mark.asyncio
    async def test_successful_initialization(
        self,
        xylem_config,
        duckdb_config,
        mock_warden_client,
        mock_postgres_registry,
        mock_postgres_metadata_store,
    ):
        """Test resources are properly initialized within context manager."""
        async with XylemResources(
            xylem_config=xylem_config,
            duckdb_config=duckdb_config,
        ) as resources:
            assert resources.duckdb_pool is not None
            assert resources.query_service is not None
            assert resources.metadata_store is not None
            assert resources.datastore is not None
            assert resources.gateway_service is not None
            assert resources.mcp_app is not None
            assert resources.warden_client is not None

    @pytest.mark.asyncio
    async def test_citation_caps_reach_both_mcp_apps_with_a_builtin_surface(
        self,
        duckdb_config,
        mock_warden_client,
        mock_postgres_registry,
        mock_postgres_metadata_store,
    ):
        """The deployment's caps are passed in, not left at the module default.

        The factories default to the config field's default, so a call that
        forgot to pass them would keep every test green while ignoring
        XYLEM_MAX_CITATIONS_PER_CALL / XYLEM_MAX_CITATION_TEXT_CHARS.
        """
        from fangorn.xylem.api.mcp.server import (
            create_mcp_app,
            create_workspace_mcp_app,
        )

        config = XylemConfig(
            postgres_dsn="postgresql://test:test@localhost:5432/test",
            s3_bucket="test-bucket",
            warden_url="http://localhost:8001",
            max_citations_per_call=7,
            max_citation_text_chars=123,
            max_citation_lineage_depth=2,
            max_citation_lineage_nodes=9,
        )
        pool = MagicMock()
        pool.shutdown = AsyncMock()
        with (
            patch("fangorn.xylem.api.resources.AsyncDuckDBPool", return_value=pool),
            patch(
                "fangorn.xylem.api.resources.create_workspace_mcp_app",
                wraps=create_workspace_mcp_app,
            ) as workspace_factory,
            patch(
                "fangorn.xylem.api.resources.create_mcp_app", wraps=create_mcp_app
            ) as combined_factory,
        ):
            async with XylemResources(xylem_config=config, duckdb_config=duckdb_config):
                pass

        for factory in (workspace_factory, combined_factory):
            assert factory.call_args.kwargs["citation_limits"] == CitationLimits(
                max_citations_per_call=7,
                max_citation_text_chars=123,
                max_lineage_depth=2,
                max_lineage_nodes=9,
            )

    @pytest.mark.asyncio
    async def test_cleanup_after_context_exit(
        self,
        xylem_config,
        duckdb_config,
        mock_warden_client,
        mock_postgres_registry,
        mock_postgres_metadata_store,
    ):
        """Test resources are cleaned up after exiting context manager."""
        resources = XylemResources(
            xylem_config=xylem_config,
            duckdb_config=duckdb_config,
        )

        async with resources:
            assert resources._duckdb_pool is not None

        assert resources._stack is not None

    @pytest.mark.asyncio
    async def test_resources_accessible_within_context(
        self,
        xylem_config,
        duckdb_config,
        mock_warden_client,
        mock_postgres_registry,
        mock_postgres_metadata_store,
    ):
        """Test all resource properties are accessible within context."""
        async with XylemResources(
            xylem_config=xylem_config,
            duckdb_config=duckdb_config,
        ) as resources:
            from fangorn.heartwood.duckdb import AsyncDuckDBPool, CTEQueryService
            from fangorn.heartwood.mcp import FangornMCP
            from fangorn.xylem.domain.services import (
                GatewayService,
                ObjectCatalogueService,
            )

            assert isinstance(resources.duckdb_pool, AsyncDuckDBPool)
            assert isinstance(resources.query_service, CTEQueryService)
            assert resources.metadata_store is not None
            assert isinstance(resources.datastore, ObjectCatalogueService)
            assert isinstance(resources.gateway_service, GatewayService)
            assert isinstance(resources.mcp_app, FangornMCP)
            assert resources.warden_client is not None

    @pytest.mark.asyncio
    async def test_missing_postgres_dsn_raises_error(self, duckdb_config):
        """Test that missing postgres_dsn raises RuntimeError on init."""
        config = XylemConfig(
            postgres_dsn=None,
            s3_bucket="test-bucket",
            warden_url="http://localhost:8001",
        )

        with pytest.raises(RuntimeError, match="XYLEM_POSTGRES_DSN"):
            async with XylemResources(
                xylem_config=config,
                duckdb_config=duckdb_config,
            ):
                pass
