"""Centralized resource container for Xylem service.

This module provides the XylemResources class that manages lifecycle of all
shared resources using AsyncExitStack for guaranteed cleanup.
"""

from contextlib import AsyncExitStack
from functools import partial

import asyncpg

from fangorn.heartwood.db import build_pool
from fangorn.heartwood.duckdb import AsyncDuckDBPool, CTEQueryService
from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import FangornMCP
from fangorn.heartwood.models import DuckDBConfig, XylemConfig
from fangorn.heartwood.utils import DEFAULT_DATA_PREFIX
from fangorn.warden.client import WardenClient
from fangorn.xylem.api.mcp.server import (
    create_gateway_mcp_app,
    create_mcp_app,
    create_workspace_mcp_app,
)
from fangorn.xylem.api.rest.dataset_grants import check_dataset_grant
from fangorn.xylem.domain.interfaces import WorkspaceMetadataStore
from fangorn.xylem.domain.models import CitationLimits
from fangorn.xylem.domain.services import (
    DownloadUrlService,
    GatewayService,
    ObjectCatalogueService,
    UploadService,
)
from fangorn.xylem.domain.services.catalog_hydration import CatalogHydrationService
from fangorn.xylem.infrastructure.iceberg import IcebergCatalogReader
from fangorn.xylem.infrastructure.mcp import MCPConnector
from fangorn.xylem.infrastructure.persistence import (
    PostgresLineageStore,
    PostgresMetadataStore,
    PostgresServerRegistry,
    S3ObjectHandler,
)


class XylemResources:
    """Centralized resource container for Xylem service.

    Manages lifecycle of all shared resources using AsyncExitStack
    for guaranteed cleanup. Use as an async context manager.

    Example:
        async with XylemResources() as resources:
            # Access resources
            pool = resources.duckdb_pool
            datastore = resources.datastore
    """

    def __init__(
        self,
        xylem_config: XylemConfig | None = None,
        duckdb_config: DuckDBConfig | None = None,
        warden_url: str | None = None,
    ):
        """Initialize resource container.

        Args:
            xylem_config: Xylem configuration (loads from env if None)
            duckdb_config: DuckDB configuration (loads from env if None)
            warden_url: Warden service URL (loads from XYLEM_WARDEN_URL if None)
        """
        self.xylem_config = xylem_config or XylemConfig()
        self.duckdb_config = duckdb_config or DuckDBConfig()
        self._warden_url = warden_url or self.xylem_config.warden_url

        self._stack: AsyncExitStack | None = None
        self._duckdb_pool: AsyncDuckDBPool | None = None
        self._query_service: CTEQueryService | None = None
        self._postgres_pool: asyncpg.Pool | None = None
        self._metadata_store: WorkspaceMetadataStore | None = None
        self._lineage_store: PostgresLineageStore | None = None
        self._datastore: ObjectCatalogueService | None = None
        self._download_service: DownloadUrlService | None = None
        self._upload_service: UploadService | None = None
        self._gateway_service: GatewayService | None = None
        self._mcp_app: FangornMCP | None = None
        self._workspace_mcp_app: FangornMCP | None = None
        self._gateway_mcp_app: FangornMCP | None = None
        self._warden_client: WardenClient | None = None

    @property
    def duckdb_pool(self) -> AsyncDuckDBPool:
        """Get the DuckDB connection pool."""
        if self._duckdb_pool is None:
            raise RuntimeError("Resources not initialized. Use 'async with' context.")
        return self._duckdb_pool

    @property
    def query_service(self) -> CTEQueryService:
        """Get the query service."""
        if self._query_service is None:
            raise RuntimeError("Resources not initialized. Use 'async with' context.")
        return self._query_service

    @property
    def postgres_pool(self) -> asyncpg.Pool:
        """Get the xylem-schema PostgreSQL pool shared by every store."""
        if self._postgres_pool is None:
            raise RuntimeError("Resources not initialized. Use 'async with' context.")
        return self._postgres_pool

    @property
    def lineage_store(self) -> PostgresLineageStore:
        """Get the lineage store (on the shared PostgreSQL pool)."""
        if self._lineage_store is None:
            raise RuntimeError("Resources not initialized. Use 'async with' context.")
        return self._lineage_store

    @property
    def metadata_store(self) -> WorkspaceMetadataStore:
        """Get the workspace metadata store."""
        if self._metadata_store is None:
            raise RuntimeError("Resources not initialized. Use 'async with' context.")
        return self._metadata_store

    @property
    def datastore(self) -> ObjectCatalogueService:
        """Get the agent datastore."""
        if self._datastore is None:
            raise RuntimeError("Resources not initialized. Use 'async with' context.")
        return self._datastore

    @property
    def download_service(self) -> DownloadUrlService:
        """Get the presigned-download service."""
        if self._download_service is None:
            raise RuntimeError("Resources not initialized. Use 'async with' context.")
        return self._download_service

    @property
    def upload_service(self) -> UploadService:
        """Get the presigned-upload service."""
        if self._upload_service is None:
            raise RuntimeError("Resources not initialized. Use 'async with' context.")
        return self._upload_service

    @property
    def gateway_service(self) -> GatewayService:
        """Get the gateway service."""
        if self._gateway_service is None:
            raise RuntimeError("Resources not initialized. Use 'async with' context.")
        return self._gateway_service

    @property
    def mcp_app(self) -> FangornMCP:
        """Get the combined MCP application (backwards-compatible)."""
        if self._mcp_app is None:
            raise RuntimeError("Resources not initialized. Use 'async with' context.")
        return self._mcp_app

    @property
    def workspace_mcp_app(self) -> FangornMCP:
        """Get the workspace MCP app (built-in tools only)."""
        if self._workspace_mcp_app is None:
            raise RuntimeError("Resources not initialized. Use 'async with' context.")
        return self._workspace_mcp_app

    @property
    def gateway_mcp_app(self) -> FangornMCP:
        """Get the gateway MCP app (passthrough tools only)."""
        if self._gateway_mcp_app is None:
            raise RuntimeError("Resources not initialized. Use 'async with' context.")
        return self._gateway_mcp_app

    @property
    def warden_client(self) -> WardenClient:
        """Get the Warden client."""
        if self._warden_client is None:
            raise RuntimeError("Resources not initialized. Use 'async with' context.")
        return self._warden_client

    async def __aenter__(self) -> "XylemResources":
        """Initialize all resources in dependency order."""
        self._stack = AsyncExitStack()
        await self._stack.__aenter__()

        try:
            await self._initialize_resources()
            return self
        except Exception:
            await self._stack.__aexit__(None, None, None)
            raise

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> bool:
        """Cleanup all resources via AsyncExitStack."""
        if self._stack:
            return await self._stack.__aexit__(exc_type, exc_val, exc_tb)
        return False

    async def _create_postgres_pool(self) -> asyncpg.Pool:
        """Build the one xylem-schema pool every PostgreSQL store shares.

        Metadata, lineage and the gateway registry all use the ``xylem`` schema
        on the same DSN, so they share one pool from the heartwood factory and
        inherit its connect/command timeouts and jsonb codec. The
        command-timeout audit (``docs/investigations/db-command-timeout-audit.md``,
        "#18 (xylem): one shared pool") found no ``max_size`` or timeout
        difference between hot metadata and cold registry traffic that would
        justify a second pool. ``min_size=2`` is the higher of the two former
        floors (the registry's). ``postgres_pool_size`` defaults to 10, the
        combined ceiling of the two former 5-connection pools, so capacity is
        unchanged. The registry's isolation from slow lineage traversals is
        kept by a cap instead of a second pool: ``PostgresLineageStore`` lets
        at most ``lineage_max_concurrent_traversals`` traversals hold a
        connection at once (audit doc, "#18 (xylem): one shared pool").

        Returns:
            The created pool; the caller registers its close.

        Raises:
            RuntimeError: If ``XYLEM_POSTGRES_DSN`` is unset, or the pool cannot
                connect.
        """
        if not self.xylem_config.postgres_dsn:
            raise RuntimeError(
                "XYLEM_POSTGRES_DSN environment variable is required. "
                "Please set it to a valid PostgreSQL connection string."
            )
        logger.info(
            "Creating xylem PostgreSQL pool: "
            f"max_size={self.xylem_config.postgres_pool_size}"
        )
        try:
            return await build_pool(
                self.xylem_config.postgres_dsn,
                search_path="xylem",
                min_size=2,
                max_size=self.xylem_config.postgres_pool_size,
                iam_auth=self.xylem_config.postgres_iam_auth,
                region=self.xylem_config.postgres_region,
                application_name="xylem",
            )
        except OSError as e:
            raise RuntimeError(
                f"Failed to connect to PostgreSQL: {e}. Please ensure the "
                "database is running and XYLEM_POSTGRES_DSN is correct."
            ) from e

    async def _initialize_resources(self) -> None:
        """Initialize resources in dependency order."""
        logger.info("Initializing Xylem resources...")

        logger.info(f"Creating Warden client: {self._warden_url}")
        self._warden_client = WardenClient(base_url=self._warden_url)
        self._stack.push_async_callback(self._warden_client.close)

        logger.info(
            f"Creating DuckDB pool: {self.duckdb_config.pool_size} connections, "
            f"{self.duckdb_config.memory_limit_gb}GB memory"
        )
        self._duckdb_pool = AsyncDuckDBPool(
            pool_size=self.duckdb_config.pool_size,
            extensions=self.duckdb_config.extensions,
            memory_limit_gb=self.duckdb_config.memory_limit_gb,
            thread_limit=self.duckdb_config.thread_limit,
            temp_dir_limit_gb=self.duckdb_config.temp_dir_limit_gb,
            query_timeout=self.duckdb_config.query_timeout,
            s3_region=self.duckdb_config.s3_region,
            s3_endpoint=self.duckdb_config.s3_endpoint,
            s3_use_ssl=self.duckdb_config.s3_use_ssl,
            s3_ca_cert_file=self.duckdb_config.s3_ca_cert_file,
            home_dir=self.xylem_config.home_dir,
        )
        self._stack.push_async_callback(self._duckdb_pool.shutdown)

        logger.info("Creating query service")
        self._query_service = CTEQueryService(pool=self._duckdb_pool)

        self._postgres_pool = await self._create_postgres_pool()
        self._stack.push_async_callback(self._postgres_pool.close)

        self._metadata_store = PostgresMetadataStore(pool=self._postgres_pool)
        self._lineage_store = PostgresLineageStore(
            pool=self._postgres_pool,
            max_concurrent_traversals=(
                self.xylem_config.lineage_max_concurrent_traversals
            ),
        )

        # Catalog hydration is a no-op when Iceberg is not configured.
        catalog_reader = None
        iceberg_config = self.xylem_config.iceberg_config()
        if iceberg_config:
            logger.info("Creating Iceberg catalog reader for hydration")
            catalog_reader = IcebergCatalogReader(config=iceberg_config)
        catalog_hydration = CatalogHydrationService(catalog_reader)

        s3_bucket = self.xylem_config.s3_bucket or "fangorn-datastore"
        logger.info(f"Creating S3 object handler: bucket={s3_bucket}")
        object_handler = S3ObjectHandler(
            bucket=s3_bucket,
            prefix=self.xylem_config.s3_prefix or DEFAULT_DATA_PREFIX,
            meta_prefix=self.xylem_config.s3_meta_prefix,
        )

        logger.info("Creating ObjectCatalogueService")
        self._datastore = ObjectCatalogueService(
            handler=object_handler,
            metadata_store=self._metadata_store,
            query_service=self._query_service,
            catalog_hydration=catalog_hydration,
            catalog_reader=catalog_reader,
        )

        self._download_service = DownloadUrlService(
            handler=object_handler,
            ttl_seconds=self.xylem_config.download_url_ttl_seconds,
        )

        self._upload_service = UploadService(
            handler=object_handler,
            catalogue=self._datastore,
            ttl_seconds=self.xylem_config.upload_url_ttl_seconds,
            grace_seconds=self.xylem_config.upload_complete_grace_seconds,
        )

        logger.info("Creating gateway service")
        embeddings_client = None
        if self.xylem_config.tool_search_embeddings_enabled:
            from fangorn.xylem.infrastructure.clients import (  # noqa: PLC0415
                BedrockEmbeddingsClient,
            )

            logger.info(
                "Semantic tool search enabled "
                f"(model={self.xylem_config.tool_search_embeddings_model}, "
                f"region={self.xylem_config.tool_search_embeddings_region}, "
                f"dims={self.xylem_config.tool_search_embeddings_dims}, "
                f"max_attempts={self.xylem_config.tool_search_embeddings_max_attempts})"
            )
            embeddings_client = BedrockEmbeddingsClient(
                model_id=self.xylem_config.tool_search_embeddings_model,
                region_name=self.xylem_config.tool_search_embeddings_region,
                expected_dims=self.xylem_config.tool_search_embeddings_dims,
                max_attempts=self.xylem_config.tool_search_embeddings_max_attempts,
                connect_timeout=self.xylem_config.tool_search_embeddings_connect_timeout,
                read_timeout=self.xylem_config.tool_search_embeddings_read_timeout,
            )
        server_registry = PostgresServerRegistry(
            pool=self._postgres_pool,
            embeddings_client=embeddings_client,
        )

        gateway_connector = MCPConnector(
            timeout=self.xylem_config.mcp_connection_timeout,
            invocation_timeout=self.xylem_config.mcp_invocation_timeout,
        )
        self._gateway_service = GatewayService(
            registry=server_registry,
            connector=gateway_connector,
            datastore=self._datastore,
            max_preview_chars=self.xylem_config.max_preview_chars,
            # A tool output that reuses an existing id replaces that object,
            # which needs the caller's write grant like any other update.
            dataset_grant_check=partial(check_dataset_grant, self._warden_client),
        )

        logger.info("Creating workspace MCP app")
        self._workspace_mcp_app = create_workspace_mcp_app(
            datastore=self._datastore,
            query_service=self._query_service,
            metadata_store=self._metadata_store,
            gateway_service=self._gateway_service,
            warden_client=self._warden_client,
            citation_limits=CitationLimits.from_config(self.xylem_config),
        )

        logger.info("Creating gateway MCP app")
        self._gateway_mcp_app = create_gateway_mcp_app(
            gateway_service=self._gateway_service,
            warden_client=self._warden_client,
        )

        logger.info("Creating combined MCP app")
        self._mcp_app = create_mcp_app(
            datastore=self._datastore,
            query_service=self._query_service,
            metadata_store=self._metadata_store,
            gateway_service=self._gateway_service,
            warden_client=self._warden_client,
            citation_limits=CitationLimits.from_config(self.xylem_config),
        )

        # Only the gateway and combined apps carry a passthrough surface; the
        # workspace app deliberately has none (see create_workspace_mcp_app).
        logger.info("Loading passthrough tools from registered servers")
        await self._gateway_mcp_app.state.passthrough_manager.refresh_tools()
        await self._mcp_app.state.passthrough_manager.refresh_tools()

        # Start periodic refresh so all replicas converge on the same tool set
        self._gateway_mcp_app.state.passthrough_manager.start_periodic_refresh()
        self._stack.push_async_callback(
            self._gateway_mcp_app.state.passthrough_manager.stop_periodic_refresh
        )
        self._mcp_app.state.passthrough_manager.start_periodic_refresh()
        self._stack.push_async_callback(
            self._mcp_app.state.passthrough_manager.stop_periodic_refresh
        )

        logger.info("Xylem resources initialized successfully")
