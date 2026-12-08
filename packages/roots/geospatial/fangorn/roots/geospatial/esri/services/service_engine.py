"""
Unified service discovery and analysis engine for ArcGIS Feature Services.

This module combines service discovery, metadata extraction, layer parsing, and
field schema analysis into a single cohesive engine that efficiently discovers
and analyzes ArcGIS Feature Services in one pass.
"""

import asyncio
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urljoin

from pydantic import ValidationError

from fangorn.heartwood.logging import logger
from fangorn.roots.geospatial.esri.clients import ArcGISHTTPClient
from fangorn.roots.geospatial.esri.models.discovery import (
    FeatureServiceResponse,
    LayerInfo,
    LayerResponse,
    ServiceInfo,
    ServiceMetadata,
    ServiceReference,
    ServicesResponse,
)
from fangorn.roots.geospatial.esri.models.exceptions import (
    NetworkError,
    ServiceAnalysisError,
    ServiceDiscoveryError,
)
from fangorn.roots.geospatial.esri.utils.url import build_service_url

from .generators import (
    FieldSchemaGenerator,
    ToolDescriptionGenerator,
    WhereClauseParameterGenerator,
)


def _service_name_from_url(url: str) -> str:
    """Derive a service name from a FeatureServer URL.

    Examples:
        https://host/.../services/USGS_Seismic_Data_v1/FeatureServer
            → "USGS_Seismic_Data_v1"
        https://host/.../services/some_folder/MyService/FeatureServer/
            → "some_folder/MyService"

    Falls back to the trimmed URL if the structure is unexpected.
    """
    trimmed = url.rstrip("/")
    if not trimmed.endswith("/FeatureServer"):
        # Tolerate URLs with trailing /<layerId> or other suffixes by stripping
        # back to the last /FeatureServer segment if present, else use the
        # URL's tail.
        if "/FeatureServer" in trimmed:
            trimmed = trimmed[
                : trimmed.rindex("/FeatureServer") + len("/FeatureServer")
            ]
        else:
            return trimmed.rsplit("/", 1)[-1] or trimmed

    # Drop trailing /FeatureServer, then everything up to /services/.
    without_suffix = trimmed[: -len("/FeatureServer")]
    marker = "/services/"
    if marker in without_suffix:
        return without_suffix.split(marker, 1)[1]
    return without_suffix.rsplit("/", 1)[-1] or trimmed


class ProgressTracker:
    """
    Progress tracking for concurrent service processing.

    Provides real-time progress updates and statistics during service discovery
    and processing operations.
    """

    def __init__(
        self,
        total_items: int,
        update_callback: Callable[[int, int], None] | None = None,
    ):
        """
        Initialize progress tracker.

        Args:
            total_items: Total number of items to process
            update_callback: Optional callback function for progress updates
        """
        self.total_items = total_items
        self.completed_items = 0
        self.failed_items = 0
        self.start_time = time.time()
        self.update_callback = update_callback
        self._lock = asyncio.Lock()

    async def update_progress(self, success: bool = True):
        """
        Update progress counters.

        Args:
            success: Whether the operation was successful
        """
        async with self._lock:
            if success:
                self.completed_items += 1
            else:
                self.failed_items += 1

            total_processed = self.completed_items + self.failed_items

            if self.update_callback:
                self.update_callback(total_processed, self.total_items)

            if (
                total_processed % max(1, self.total_items // 10) == 0
                or total_processed == self.total_items
            ):
                elapsed_time = time.time() - self.start_time
                rate = total_processed / elapsed_time if elapsed_time > 0 else 0

                logger.info(
                    f"Progress: {total_processed}/{self.total_items} "
                    f"({total_processed / self.total_items * 100:.1f}%) - "
                    f"Success: {self.completed_items}, Failed: {self.failed_items} - "
                    f"Rate: {rate:.1f} items/sec"
                )

    def get_statistics(self) -> dict[str, Any]:
        """
        Get processing statistics.

        Returns:
            Dictionary with processing statistics
        """
        elapsed_time = time.time() - self.start_time
        total_processed = self.completed_items + self.failed_items

        return {
            "total_items": self.total_items,
            "completed_items": self.completed_items,
            "failed_items": self.failed_items,
            "total_processed": total_processed,
            "success_rate": self.completed_items / total_processed
            if total_processed > 0
            else 0,
            "elapsed_time": elapsed_time,
            "processing_rate": total_processed / elapsed_time
            if elapsed_time > 0
            else 0,
        }


class ServiceDiscoveryEngine:
    """
    Unified engine for discovering and analyzing ArcGIS Feature Services.

    This engine combines all service discovery and metadata analysis functionality
    into a single cohesive component. It efficiently discovers services from
    ArcGIS REST endpoints and analyzes their metadata in one pass.
    """

    def __init__(
        self,
        arcgis_client: ArcGISHTTPClient,
        max_concurrent_requests: int = 10,
        rate_limit_delay: float = 0.1,
        progress_callback: Callable[[int, int], None] | None = None,
        max_services_limit: int | None = None,
    ):
        """
        Initialize the service discovery engine.

        Args:
            arcgis_client: Shared HTTP client (managed externally)
            max_concurrent_requests: Maximum number of concurrent HTTP requests
            rate_limit_delay: Delay between requests for rate limiting
            progress_callback: Optional callback for progress updates
            max_services_limit: Maximum number of services to process
        """
        self.max_concurrent_requests = max_concurrent_requests
        self.rate_limit_delay = rate_limit_delay
        self.progress_callback = progress_callback
        self.max_services_limit = max_services_limit
        self._semaphore = asyncio.Semaphore(max_concurrent_requests)
        self._rate_limiter = asyncio.Semaphore(max_concurrent_requests * 2)

        # Shared HTTP client (not owned by this engine)
        self.arcgis_client: ArcGISHTTPClient = arcgis_client

        # Specialized analyzers (stateless utilities)
        self._field_analyzer = FieldSchemaGenerator()
        self._description_generator = ToolDescriptionGenerator()
        self._where_clause_generator = WhereClauseParameterGenerator()

    async def discover_and_analyze(self, services_url: str) -> list[ServiceMetadata]:
        """
        Complete workflow: discover services and analyze their metadata.

        This is the main entry point that combines service discovery and
        metadata analysis into a single efficient operation.

        Args:
            services_url: The ArcGIS Services endpoint URL

        Returns:
            List of analyzed service metadata

        Raises:
            ServiceDiscoveryError: If service discovery fails
            ServiceAnalysisError: If metadata analysis fails
        """
        logger.info(f"Starting service discovery and analysis from: {services_url}")

        services = await self.discover_services(services_url)

        logger.info(f"Discovered {len(services)} Feature Services")

        metadata_list = await self.analyze_multiple_services(services)

        successful_count = sum(1 for m in metadata_list if m.processed_successfully)
        logger.info(
            f"Analysis complete: {successful_count}/{len(services)} services analyzed successfully"
        )

        return metadata_list

    async def analyze_service_urls(
        self, service_urls: list[str]
    ) -> list[ServiceMetadata]:
        """
        Skip directory discovery and analyze a fixed set of FeatureServer URLs.

        Used when the upstream Services Directory listing is gated or
        unreliable (e.g. services9.arcgis.com/RHVPKKiFTONKtxq3/ returns
        services: [] to anonymous callers even though the individual
        FeatureServer URLs are publicly readable). Each URL is treated as a
        ServiceInfo and run through the standard analysis pipeline.

        Args:
            service_urls: List of FeatureServer URLs to analyze.

        Returns:
            List of analyzed service metadata, one per input URL. Failed
            analyses are returned with processed_successfully=False so the
            caller can register the successful ones and log the rest.
        """
        if not service_urls:
            return []

        logger.info(
            f"Skipping directory crawl — analyzing {len(service_urls)} configured "
            "FeatureServer URLs directly"
        )

        services: list[ServiceInfo] = []
        for url in service_urls:
            services.append(
                ServiceInfo(
                    name=_service_name_from_url(url),
                    url=url,
                    type="FeatureServer",
                    folder=None,
                )
            )

        metadata_list = await self.analyze_multiple_services(services)
        successful_count = sum(1 for m in metadata_list if m.processed_successfully)
        logger.info(
            f"Direct-URL analysis complete: {successful_count}/{len(services)} "
            "services analyzed successfully"
        )
        return metadata_list

    async def discover_services(self, services_url: str) -> list[ServiceInfo]:
        """
        Discover all Feature Services from an ArcGIS Services endpoint.

        Args:
            services_url: The ArcGIS Services endpoint URL

        Returns:
            List of discovered Feature Services

        Raises:
            ServiceDiscoveryError: If service discovery fails
        """
        all_services = await self._discover_services_recursive(services_url)

        logger.info(f"Found {len(all_services)} Feature Services across all folders")

        if self.max_services_limit and len(all_services) > self.max_services_limit:
            logger.info(
                f"Limiting discovery to {self.max_services_limit} services (out of {len(all_services)} found)"
            )
            all_services = all_services[: self.max_services_limit]

        validated_services = await self._validate_services_concurrently(all_services)

        logger.info(f"Validated {len(validated_services)} accessible Feature Services")

        return validated_services

    async def _discover_services_recursive(
        self,
        services_url: str,
        folder_path: str = "",
    ) -> list[ServiceInfo]:
        """
        Recursively discover services from root and all folders.

        Args:
            services_url: The base services URL
            folder_path: Current folder path (for recursive calls)

        Returns:
            List of all discovered Feature Services
        """
        all_services = []

        current_url = services_url
        if folder_path:
            current_url = urljoin(services_url.rstrip("/") + "/", folder_path)

        try:
            if not current_url.rstrip("/").endswith("/rest/services"):
                if "/rest/services" not in current_url:
                    current_url = urljoin(
                        current_url.rstrip("/") + "/", "rest/services"
                    )

            logger.info(f"Discovering services from: {current_url}")

            data = await self.arcgis_client.get_json(current_url)

            try:
                services_response = ServicesResponse.model_validate(data)
            except ValidationError as e:
                raise ServiceDiscoveryError(
                    current_url,
                    "Invalid services response format",
                    details=str(e),
                )

            feature_services = self._filter_feature_services(
                services_response.services, current_url
            )

            for service in feature_services:
                if folder_path:
                    service.folder = folder_path

            all_services.extend(feature_services)

            for folder in services_response.folders:
                folder_services = await self._discover_services_recursive(
                    services_url,
                    f"{folder_path}/{folder}" if folder_path else folder,
                )
                all_services.extend(folder_services)

        except NetworkError as e:
            raise ServiceDiscoveryError(
                current_url,
                f"Failed to query services endpoint: {e.message}",
                details=e.details,
            ) from e
        except ServiceDiscoveryError:
            logger.warning(f"Failed to discover services in folder '{folder_path}'")
        except Exception as e:
            raise ServiceDiscoveryError(
                current_url,
                f"Unexpected error during service discovery: {str(e)}",
            ) from e

        return all_services

    def _filter_feature_services(
        self, services: list[ServiceReference], base_url: str
    ) -> list[ServiceInfo]:
        """
        Filter services to identify Feature Services and build ServiceInfo objects.

        Args:
            services: List of service references from the endpoint
            base_url: Base services URL

        Returns:
            List of Feature Service information
        """
        feature_services = []

        for service in services:
            if service.type == "FeatureServer":
                service_url = build_service_url(base_url, service.name, "FeatureServer")

                folder = None
                service_name = service.name
                if "/" in service.name:
                    parts = service.name.split("/")
                    folder = "/".join(parts[:-1])
                    service_name = parts[-1]

                service_info = ServiceInfo(
                    name=service_name,
                    url=service_url,
                    type=service.type,
                    folder=folder,
                )

                feature_services.append(service_info)
                logger.debug(
                    f"Found Feature Service: {service.name} (folder: {folder})"
                )

        return feature_services

    async def _validate_services_concurrently(
        self, services: list[ServiceInfo]
    ) -> list[ServiceInfo]:
        """
        Validate service accessibility concurrently with rate limiting.

        Args:
            services: List of services to validate

        Returns:
            List of validated, accessible services
        """
        if not services:
            return []

        progress_tracker = ProgressTracker(len(services), self.progress_callback)
        logger.info(f"Starting validation of {len(services)} services")

        async def validate_single_service(
            service: ServiceInfo,
        ) -> ServiceInfo | None:
            async with self._semaphore:
                try:
                    async with self._rate_limiter:
                        await asyncio.sleep(self.rate_limit_delay)

                    is_accessible = await self._validate_service_accessibility(
                        str(service.url)
                    )

                    await progress_tracker.update_progress(success=True)

                    if is_accessible:
                        logger.debug(f"Service validated: {service.name}")
                        return service
                    else:
                        logger.debug(f"Service not accessible: {service.name}")
                        return None

                except Exception as e:
                    await progress_tracker.update_progress(success=False)
                    logger.error(f"Error validating service {service.name}: {e}")
                    return None

        validation_tasks = [validate_single_service(service) for service in services]
        results = await asyncio.gather(*validation_tasks, return_exceptions=True)

        validated_services = []
        for result in results:
            if isinstance(result, ServiceInfo):
                validated_services.append(result)
            elif isinstance(result, Exception):
                logger.error(f"Service validation error: {result}")

        stats = progress_tracker.get_statistics()
        logger.info(
            f"Validation complete: {len(validated_services)} accessible services "
            f"(success rate: {stats['success_rate']:.1%}, "
            f"processing rate: {stats['processing_rate']:.1f} services/sec)"
        )

        return validated_services

    async def _validate_service_accessibility(self, service_url: str) -> bool:
        """
        Check if a service is accessible and appears to be a valid Feature Service.

        Args:
            service_url: The service URL to validate

        Returns:
            True if service is accessible and valid
        """
        try:
            data = await self.arcgis_client.get_json(service_url)
            try:
                FeatureServiceResponse.model_validate(data)
                return True
            except ValidationError:
                return False
        except (NetworkError, Exception) as e:
            logger.debug(f"Service validation failed for {service_url}: {e}")
            return False

    async def analyze_multiple_services(
        self, services: list[ServiceInfo]
    ) -> list[ServiceMetadata]:
        """
        Analyze multiple services concurrently to extract complete metadata.

        Args:
            services: List of services to analyze

        Returns:
            List of service metadata results
        """
        if not services:
            return []

        logger.info(f"Analyzing {len(services)} services concurrently")
        progress_tracker = ProgressTracker(len(services), self.progress_callback)

        async def analyze_single_service_with_progress(
            service: ServiceInfo,
        ) -> ServiceMetadata:
            async with self._semaphore:
                try:
                    async with self._rate_limiter:
                        await asyncio.sleep(self.rate_limit_delay)

                    metadata = await self.analyze_single_service(service)

                    await progress_tracker.update_progress(success=True)
                    logger.debug(f"Successfully analyzed service: {service.name}")
                    return metadata

                except Exception as e:
                    await progress_tracker.update_progress(success=False)
                    logger.error(f"Error analyzing service {service.name}: {e}")
                    return ServiceMetadata(
                        service_info=service,
                        error=str(e),
                        processed_successfully=False,
                    )

        tasks = [analyze_single_service_with_progress(service) for service in services]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        metadata_results = []
        for result in results:
            if isinstance(result, ServiceMetadata):
                metadata_results.append(result)
            elif isinstance(result, Exception):
                logger.error(f"Service analysis error: {result}")

        stats = progress_tracker.get_statistics()
        successful_count = sum(1 for r in metadata_results if r.processed_successfully)
        logger.info(
            f"Analysis complete: {successful_count}/{len(services)} successful "
            f"(success rate: {stats['success_rate']:.1%}, "
            f"processing rate: {stats['processing_rate']:.1f} services/sec)"
        )

        return metadata_results

    async def analyze_single_service(
        self, service_info: ServiceInfo
    ) -> ServiceMetadata:
        """
        Complete analysis pipeline for a single service.

        Args:
            service_info: Basic service information

        Returns:
            Complete service metadata with layers and fields

        Raises:
            ServiceAnalysisError: If metadata analysis fails
        """
        try:
            logger.debug(f"Analyzing service: {service_info.name}")

            data = await self.arcgis_client.get_json(str(service_info.url))

            try:
                service_response = FeatureServiceResponse.model_validate(data)
            except ValidationError as e:
                raise ServiceAnalysisError(
                    service_info.name,
                    str(service_info.url),
                    "Invalid service metadata format",
                    details=str(e),
                )

            metadata = ServiceMetadata(
                service_info=service_info,
                service_response=service_response,
                processed_successfully=True,
            )

            # Extract spatial reference (prefer latest_wkid)
            if service_response.spatial_reference:
                if service_response.spatial_reference.latest_wkid:
                    metadata.spatial_reference = (
                        service_response.spatial_reference.latest_wkid
                    )
                elif service_response.spatial_reference.wkid:
                    metadata.spatial_reference = service_response.spatial_reference.wkid

            if service_response.capabilities:
                metadata.capabilities = [
                    cap.strip() for cap in service_response.capabilities.split(",")
                ]

            layers = await self._parse_layer_information(metadata)

            for layer in layers:
                layer.fields = self._field_analyzer.analyze_field_schema(layer)

            metadata.layers = layers

            logger.debug(
                f"Successfully analyzed {service_info.name}: "
                f"SRID={metadata.spatial_reference}, "
                f"Capabilities={len(metadata.capabilities)}, "
                f"Layers={len(layers)}"
            )

            return metadata

        except NetworkError as e:
            raise ServiceAnalysisError(
                service_info.name,
                str(service_info.url),
                f"Failed to get service metadata: {e.message}",
                details=e.details,
            ) from e
        except Exception as e:
            raise ServiceAnalysisError(
                service_info.name,
                str(service_info.url),
                f"Unexpected error during metadata analysis: {str(e)}",
            ) from e

    async def _parse_layer_information(
        self, service_metadata: ServiceMetadata
    ) -> list[LayerInfo]:
        """
        Parse detailed layer information from a Feature Service.

        Args:
            service_metadata: Service metadata containing basic layer references

        Returns:
            List of detailed layer information

        Raises:
            ServiceAnalysisError: If layer parsing fails
        """
        if not service_metadata.service_response:
            raise ServiceAnalysisError(
                service_metadata.service_info.name,
                str(service_metadata.service_info.url),
                "No service response available for layer parsing",
            )

        try:
            layers_info = []

            for layer_ref in service_metadata.service_response.layers:
                try:
                    layer_info = await self._get_detailed_layer_info(
                        service_metadata.service_info, layer_ref.id
                    )
                    layers_info.append(layer_info)

                except Exception as e:
                    logger.warning(
                        f"Failed to get details for layer {layer_ref.id} "
                        f"in service {service_metadata.service_info.name}: {e}"
                    )
                    basic_layer_info = LayerInfo(
                        id=layer_ref.id,
                        name=layer_ref.name,
                        type="Feature Layer",
                        fields=[],
                    )
                    layers_info.append(basic_layer_info)

            for table_ref in service_metadata.service_response.tables:
                try:
                    table_info = await self._get_detailed_layer_info(
                        service_metadata.service_info, table_ref.id
                    )
                    table_info.type = "Table"
                    layers_info.append(table_info)

                except Exception as e:
                    logger.warning(
                        f"Failed to get details for table {table_ref.id} "
                        f"in service {service_metadata.service_info.name}: {e}"
                    )
                    basic_table_info = LayerInfo(
                        id=table_ref.id,
                        name=table_ref.name,
                        type="Table",
                        fields=[],
                    )
                    layers_info.append(basic_table_info)

            logger.debug(
                f"Parsed {len(layers_info)} layers/tables for service "
                f"{service_metadata.service_info.name}"
            )

            return layers_info

        except Exception as e:
            raise ServiceAnalysisError(
                service_metadata.service_info.name,
                str(service_metadata.service_info.url),
                f"Failed to parse layer information: {str(e)}",
            ) from e

    async def _get_detailed_layer_info(
        self, service_info: ServiceInfo, layer_id: int
    ) -> LayerInfo:
        """
        Get detailed information for a specific layer.

        Args:
            service_info: Service information
            layer_id: ID of the layer to query

        Returns:
            Detailed layer information

        Raises:
            ServiceAnalysisError: If layer details cannot be retrieved
        """
        layer_url = f"{str(service_info.url).rstrip('/')}/{layer_id}"

        try:
            layer_data = await self.arcgis_client.get_json(layer_url)

            try:
                layer_response = LayerResponse.model_validate(layer_data)
            except ValidationError as e:
                raise ServiceAnalysisError(
                    service_info.name,
                    layer_url,
                    f"Invalid layer response format for layer {layer_id}",
                    details=str(e),
                )

            layer_info = LayerInfo(
                id=layer_response.id,
                name=layer_response.name,
                type=layer_response.type,
                description=layer_response.description,
                geometry_type=layer_response.geometry_type,
                min_scale=layer_response.min_scale,
                max_scale=layer_response.max_scale,
                fields=layer_response.fields,
                capabilities=layer_response.capabilities,
            )

            logger.debug(
                f"Retrieved details for layer {layer_id} ({layer_response.name}) "
                f"with {len(layer_response.fields)} fields"
            )

            return layer_info

        except NetworkError as e:
            raise ServiceAnalysisError(
                service_info.name,
                layer_url,
                f"Failed to get layer {layer_id} details: {e.message}",
                details=e.details,
            ) from e
