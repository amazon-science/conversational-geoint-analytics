"""WFS service discovery engine.

This module provides the WFSServiceDiscoveryEngine for discovering
WFS capabilities and layers, following the ESRI pattern.
"""

import asyncio

from fangorn.heartwood.logging import logger
from fangorn.roots.geospatial.ogc.clients.http import OGCHTTPClient
from fangorn.roots.geospatial.ogc.clients.wfs.base import WFSClient
from fangorn.roots.geospatial.ogc.clients.wfs.factory import WFSClientFactory
from fangorn.roots.geospatial.ogc.models.discovery import (
    LayerInfo,
    ServiceMetadata,
    WFSLayerSchema,
)
from fangorn.roots.geospatial.ogc.models.exceptions import (
    LayerNotFoundError,
    WFSConnectionError,
    WFSDiscoveryError,
)
from fangorn.roots.geospatial.ogc.models.types import WFSVersion


class WFSServiceDiscoveryEngine:
    """Discovers WFS capabilities and layers following ESRI pattern.

    This engine handles the complete discovery workflow:
    1. Negotiate WFS version via GetCapabilities
    2. Create version-specific client
    3. Discover all layers
    4. Optionally fetch layer schemas

    Args:
        http_client: Shared HTTP client instance.
        max_concurrent_requests: Maximum concurrent schema fetch requests.
        fetch_schemas: Whether to fetch layer schemas during discovery.
        default_srs: Default spatial reference system.
        supports_cql: Whether the service supports CQL filters.

    Example:
        async with OGCHTTPClient() as http:
            engine = WFSServiceDiscoveryEngine(http)
            metadata = await engine.discover_and_analyze("http://wfs.example.com/ows")
            for layer in metadata.layers:
                print(f"Layer: {layer.typename}")
    """

    def __init__(
        self,
        http_client: OGCHTTPClient,
        max_concurrent_requests: int = 10,
        fetch_schemas: bool = True,
        default_srs: str = "EPSG:4326",
        supports_cql: bool = True,
    ):
        """Initialize the discovery engine.

        Args:
            http_client: Shared HTTP client instance.
            max_concurrent_requests: Maximum concurrent requests.
            fetch_schemas: Whether to fetch layer schemas.
            default_srs: Default spatial reference system.
            supports_cql: Whether the service supports CQL filters.
        """
        self._http_client = http_client
        self._max_concurrent_requests = max_concurrent_requests
        self._fetch_schemas = fetch_schemas
        self._default_srs = default_srs
        self._supports_cql = supports_cql
        self._semaphore = asyncio.Semaphore(max_concurrent_requests)

    async def discover_and_analyze(
        self,
        wfs_url: str,
        version: WFSVersion | str | None = None,
    ) -> ServiceMetadata:
        """Complete discovery workflow for a WFS service.

        This is the main entry point that:
        1. Negotiates WFS version (if not specified)
        2. Fetches GetCapabilities
        3. Discovers all layers
        4. Optionally fetches layer schemas

        Args:
            wfs_url: WFS service URL.
            version: Optional WFS version to use.

        Returns:
            ServiceMetadata with discovered layers and capabilities.

        Raises:
            WFSConnectionError: If unable to connect to the service.
            WFSVersionError: If version negotiation fails.
        """
        logger.info(
            "Starting WFS service discovery",
            url=wfs_url,
            version=version,
        )

        client = await WFSClientFactory.create(
            url=wfs_url,
            http_client=self._http_client,
            version=version,
            default_srs=self._default_srs,
            supports_cql=self._supports_cql,
        )

        await client.get_capabilities()
        layers = await client.get_layers()

        logger.info(
            "WFS layers discovered",
            url=wfs_url,
            version=client.version.value,
            layer_count=len(layers),
        )

        if self._fetch_schemas and layers:
            layers = await self._fetch_layer_schemas(client, layers)

        metadata = client.get_service_metadata()
        if metadata is None:
            metadata = ServiceMetadata(
                url=wfs_url,
                version=client.version,
                layers=layers,
                supports_cql=self._supports_cql,
            )
        else:
            metadata.layers = layers

        logger.info(
            "WFS discovery complete",
            url=wfs_url,
            version=metadata.version.value,
            title=metadata.title,
            layer_count=len(metadata.layers),
            supports_paging=metadata.supports_paging,
        )

        return metadata

    async def discover_and_analyze_with_retry(
        self,
        wfs_url: str,
        version: WFSVersion | str | None = None,
        *,
        max_attempts: int = 3,
        base_delay_seconds: float = 2.0,
    ) -> ServiceMetadata:
        """Discover a WFS service with retries and a data-quality gate.

        Discovery is a launch-critical dependency, so this hardens
        :meth:`discover_and_analyze`:

        1. **Retry** — transient failures (non-200, timeout, connection reset;
           all surface as ``WFSConnectionError``) are retried with exponential
           backoff.
        2. **Data-quality check** — a reachable service that advertises **zero
           layers** is treated as a failed discovery (a valid response body that
           is nonetheless unusable), not a success.
        3. **Fail loudly** — when no attempt yields a usable description, raise
           :class:`WFSDiscoveryError` so the caller can fail startup rather than
           serve an empty toolset.

        Args:
            wfs_url: WFS service URL.
            version: Optional WFS version (auto-negotiated when None).
            max_attempts: Maximum discovery attempts (>= 1).
            base_delay_seconds: Base backoff; attempt *n* waits
                ``base_delay_seconds * 2**(n-1)`` before retrying.

        Returns:
            ServiceMetadata with at least one discovered layer.

        Raises:
            WFSDiscoveryError: If every attempt fails or returns no layers.
        """
        last_error: Exception | None = None

        for attempt in range(1, max_attempts + 1):
            try:
                metadata = await self.discover_and_analyze(wfs_url, version)
            except Exception as e:  # noqa: BLE001 — any failure is retryable here
                last_error = e
                logger.warning(
                    "WFS discovery attempt failed",
                    url=wfs_url,
                    attempt=attempt,
                    max_attempts=max_attempts,
                    error=str(e),
                )
            else:
                # DQ: a 200 that advertises no layers is not a usable discovery.
                if metadata.layers:
                    logger.info(
                        "WFS discovery succeeded",
                        url=wfs_url,
                        attempt=attempt,
                        layer_count=len(metadata.layers),
                    )
                    return metadata
                last_error = WFSDiscoveryError(
                    f"WFS discovery returned zero layers: {wfs_url}"
                )
                logger.warning(
                    "WFS discovery returned zero layers",
                    url=wfs_url,
                    attempt=attempt,
                    max_attempts=max_attempts,
                )

            if attempt < max_attempts:
                await asyncio.sleep(base_delay_seconds * (2 ** (attempt - 1)))

        raise WFSDiscoveryError(
            f"WFS discovery failed after {max_attempts} attempts: {wfs_url}"
        ) from last_error

    async def negotiate_version(
        self,
        wfs_url: str,
    ) -> WFSVersion:
        """Determine the highest supported WFS version.

        Sends a GetCapabilities request to discover supported versions
        and returns the highest priority version.

        Args:
            wfs_url: WFS service URL.

        Returns:
            The negotiated WFS version.

        Raises:
            WFSConnectionError: If unable to connect.
            WFSVersionError: If no supported version found.
        """
        client = await WFSClientFactory.create(
            url=wfs_url,
            http_client=self._http_client,
            version=None,  # Force negotiation
        )
        return client.version

    async def _fetch_layer_schemas(
        self,
        client: WFSClient,
        layers: list[LayerInfo],
    ) -> list[LayerInfo]:
        """Fetch schemas for all layers concurrently.

        Args:
            client: WFS client to use for schema requests.
            layers: List of layers to fetch schemas for.

        Returns:
            Updated list of layers with schemas populated.
        """
        logger.debug(
            "Fetching layer schemas",
            layer_count=len(layers),
        )

        async def fetch_schema(layer: LayerInfo) -> LayerInfo:
            """Fetch schema for a single layer."""
            async with self._semaphore:
                try:
                    schema = await client.get_layer_schema(layer.typename)
                    layer.layer_schema = schema

                    if schema.geometry and not layer.geometry_type:
                        layer.geometry_type = schema.geometry

                    # Feature identity is declared by the schema — its derivation
                    # from gml:AbstractFeatureType, per the WFS/GML spec (see
                    # WFSClient._parse_schema). Never probed from feature data.
                    layer.identity_column = schema.identity_column
                    layer.identity_source = schema.identity_source
                    layer.identity_published = schema.identity_column is not None

                    logger.debug(
                        "Layer schema fetched",
                        typename=layer.typename,
                        properties=len(schema.properties),
                        geometry=schema.geometry,
                        identity_source=schema.identity_source,
                    )
                except LayerNotFoundError:
                    logger.warning(
                        "Layer not found for schema fetch",
                        typename=layer.typename,
                    )
                except WFSConnectionError as e:
                    logger.warning(
                        "Failed to fetch layer schema",
                        typename=layer.typename,
                        error=str(e),
                    )
                except Exception as e:
                    logger.warning(
                        "Unexpected error fetching layer schema",
                        typename=layer.typename,
                        error=str(e),
                    )
                return layer

        tasks = [fetch_schema(layer) for layer in layers]
        updated_layers = await asyncio.gather(*tasks)

        schemas_fetched = sum(
            1 for layer in updated_layers if layer.layer_schema is not None
        )
        logger.debug(
            "Layer schemas fetched",
            total=len(layers),
            successful=schemas_fetched,
        )

        return list(updated_layers)

    async def discover_layers(
        self,
        wfs_url: str,
        version: WFSVersion | str | None = None,
    ) -> list[LayerInfo]:
        """Discover available layers from a WFS service.

        Simplified method that only returns layers without full metadata.

        Args:
            wfs_url: WFS service URL.
            version: Optional WFS version to use.

        Returns:
            List of discovered layers.
        """
        client = await WFSClientFactory.create(
            url=wfs_url,
            http_client=self._http_client,
            version=version,
            default_srs=self._default_srs,
            supports_cql=self._supports_cql,
        )

        return await client.get_layers()

    async def get_layer_schema(
        self,
        wfs_url: str,
        typename: str,
        version: WFSVersion | str | None = None,
    ) -> WFSLayerSchema:
        """Get schema for a specific layer.

        Args:
            wfs_url: WFS service URL.
            typename: Layer typename.
            version: Optional WFS version to use.

        Returns:
            Layer schema.

        Raises:
            LayerNotFoundError: If layer doesn't exist.
        """
        client = await WFSClientFactory.create(
            url=wfs_url,
            http_client=self._http_client,
            version=version,
            default_srs=self._default_srs,
            supports_cql=self._supports_cql,
        )

        return await client.get_layer_schema(typename)
