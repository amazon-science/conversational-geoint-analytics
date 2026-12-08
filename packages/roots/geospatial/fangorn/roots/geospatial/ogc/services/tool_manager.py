"""Tool registration manager for OGC MCP server.

This module provides the ToolRegistrationManager for dynamically
registering MCP tools from discovered WFS layers, following the ESRI pattern.
"""

import json
import re
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any, Literal, NoReturn

from mcp.server.fastmcp import Context
from mcp.shared.exceptions import McpError
from mcp.types import Annotations, ErrorData, TextContent
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import FangornMCP, read_client_ctx, require_request_context
from fangorn.heartwood.models import IngestCursor, InvalidCursorError, ToolAnnotations
from fangorn.roots.core.arrow import (
    classify_external_error,
    describe_external_error,
    geojson_features_to_arrow,
    stream_pages_to_storage,
)
from fangorn.roots.core.paging import PagingStats
from fangorn.roots.geospatial.common.tool_names import fit_tool_name, stable_digest
from fangorn.roots.geospatial.ogc.ingest import (
    IngestLimits,
    IngestPlan,
    IngestQuery,
    IngestRefusedError,
    WriteOutcome,
    run_bounded_ingest,
)
from fangorn.roots.geospatial.ogc.models.config import OGCMCPServerConfig
from fangorn.roots.geospatial.ogc.models.discovery import LayerInfo, ServiceMetadata
from fangorn.roots.geospatial.ogc.models.exceptions import FilterError
from fangorn.roots.geospatial.ogc.services.wfs.query import WFSQueryService

if TYPE_CHECKING:
    from fangorn.roots.core import BaseStorage
    from fangorn.roots.core.storage.continuation import ContinuationState


# Shared description for the `max_features` parameter on every WFS query tool.
# It says nothing about raising the cap, because the schema bounds this
# parameter by the server's own cap: continuing with the cursor, or narrowing
# the query, is what a caller can do about a partial result.
_MAX_FEATURES_DESCRIPTION = (
    "Maximum features this call fetches. The result's 'Ingest status' line says "
    "whether it is complete; a partial result carries a cursor to fetch more. "
    "Narrow the query (a tighter location or filter) for a smaller answer."
)
_CURSOR_DESCRIPTION = (
    "Continue a partial result: pass the 'cursor' from the previous result's "
    "Ingest status, unchanged, and no location or filter_expression. The next "
    "features are appended to the same dataset."
)


def _resolve_typename(typename: str | None, cursor: str | None) -> str:
    """The layer a ``GetFeatures`` call queries: as passed, or the cursor's.

    A continuation is passed only its cursor, which names its own layer; a
    typename passed with it must match (``open_cursor`` checks).

    Args:
        typename: The ``typename`` argument, if any.
        cursor: The ``ingest_cursor`` argument, if any.

    Returns:
        The layer typename.

    Raises:
        IngestRefusedError: If neither is given, or the cursor is malformed.
    """
    if typename:
        return typename
    if not cursor:
        raise IngestRefusedError(
            "typename is required unless continuing with an ingest_cursor."
        )
    try:
        return IngestCursor.decode(cursor).layer
    except InvalidCursorError as e:
        raise IngestRefusedError(str(e)) from e


def _raise_tool_error(
    message: str,
    error_code: ErrorCode,
) -> NoReturn:
    """Raise an MCP error with structured error code.

    This raises McpError which sets isError=True on the MCP response,
    allowing downstream consumers (gateway, entmoot) to properly identify
    and classify errors.

    The error_code is included in the ErrorData.data field as JSON,
    which the gateway extracts and propagates to ToolInvocationResult.

    Args:
        message: Human-readable error message
        error_code: Structured error code for classification

    Raises:
        McpError: Always raises with structured error data
    """
    error_payload = json.dumps({
        "error_code": error_code.value,
        "message": message,
    })
    raise McpError(
        ErrorData(
            code=-1,  # Custom error code (not a standard JSON-RPC error)
            message=error_payload,
            data={"error_code": error_code.value},
        )
    )


class ToolRegistrationManager:
    """Manages dynamic registration of MCP tools from discovered WFS layers.

    Creates tools with rich descriptions and parameter schemas derived from
    layer metadata including typenames, fields, and geometry types.

    Args:
        max_output: Maximum number of output features per query.
        default_srs: Default spatial reference system.

    Example:
        manager = ToolRegistrationManager()
        tool_metadata = manager.generate_tool_metadata(service_metadata)
        # Register tool with MCP server
    """

    def __init__(
        self,
        max_output: int = OGCMCPServerConfig.model_fields["max_output"].default,
        default_srs: str = "EPSG:4326",
        server_id: str | None = None,
        ingest_limits: IngestLimits | None = None,
    ):
        """Initialize the tool registration manager.

        Args:
            max_output: Default maximum features per query, mirroring
                ROOTS_OGC_MAX_OUTPUT so a code default cannot drift from it.
            default_srs: Default spatial reference system.
            server_id: Gateway server id the tool names are qualified with;
                generated names are fitted so the qualified name stays within
                ``MAX_TOOL_NAME_LENGTH``.
            ingest_limits: Per-dataset hard limits; read from
                ``ROOTS_INGEST_*`` when omitted.
        """
        self._max_output = max_output
        self._ingest_limits = ingest_limits or IngestLimits()
        self._server_id = server_id
        self._default_srs = default_srs
        self._registered_tools: dict[str, ServiceMetadata] = {}
        self._layer_tools: dict[str, LayerInfo] = {}
        self._registered_tool_names: set[str] = set()

    def generate_tool_name(self, service_metadata: ServiceMetadata) -> str:
        """Generate a valid tool name from service metadata.

        Tool names must start with a letter and contain only alphanumeric
        characters (A-Za-z0-9) for the new naming convention.

        Note: No "Query" prefix is added since read_only_hint=True already
        indicates these are retrieval-only tools.

        Args:
            service_metadata: Service metadata.

        Returns:
            Valid tool name (alphanumeric only).
        """
        if service_metadata.title:
            base_name = service_metadata.title
        else:
            url_parts = service_metadata.url.rstrip("/").split("/")
            base_name = url_parts[-1] if url_parts else "WFS"

        cleaned = re.sub(r"[^a-zA-Z0-9]", "", base_name)

        if cleaned and not cleaned[0].isalpha():
            cleaned = f"WFS{cleaned}"

        if not cleaned:
            cleaned = "WFSService"

        return fit_tool_name(cleaned, server_id=self._server_id)

    def generate_layer_tool_name(self, layer: LayerInfo) -> str:
        """Generate a valid tool name for a specific layer.

        Tool names must contain only alphanumeric characters (A-Za-z0-9).

        Note: No "Query" prefix is added since read_only_hint=True already
        indicates these are retrieval-only tools.

        Args:
            layer: Layer information.

        Returns:
            Valid tool name for the layer (alphanumeric only).
        """
        # Use typename, removing namespace prefix
        typename = layer.typename
        if ":" in typename:
            typename = typename.split(":")[-1]

        cleaned = re.sub(r"[^a-zA-Z0-9]", "", typename)

        if cleaned and not cleaned[0].isalpha():
            cleaned = f"Layer{cleaned}"

        if not cleaned:
            cleaned = "WFSLayer"

        return fit_tool_name(cleaned, server_id=self._server_id)

    def _generate_unique_tool_name(
        self,
        layer: LayerInfo,
        existing_names: set[str],
    ) -> str:
        """Generate a unique, valid tool name for a layer with deduplication.

        Algorithm:
            1. Extract typename, remove namespace prefix (e.g., "druid:parks" -> "parks")
            2. Remove non-alphanumeric characters
            3. Ensure starts with letter
            4. Fallback to a stable digest-based name if empty after cleaning
            5. Fit to the qualified-name limit (truncate + digest) and handle
               duplicates by appending a numeric suffix

        Note: No "Query" prefix is added since read_only_hint=True already
        indicates these are retrieval-only tools.

        Args:
            layer: Layer information.
            existing_names: Set of already-used tool names for deduplication.

        Returns:
            Valid, unique tool name.
        """
        # Remove namespace prefix
        typename = layer.typename
        if ":" in typename:
            typename = typename.split(":")[-1]

        cleaned = re.sub(r"[^a-zA-Z0-9]", "", typename)

        if not cleaned or not cleaned[0].isalpha():
            if cleaned:
                cleaned = f"Layer{cleaned}"
            else:
                # Digest, not hash(): hash() is salted per process, so the name
                # would change on every restart and differ between replicas.
                cleaned = f"Layer{stable_digest(layer.typename)}"

        return fit_tool_name(
            cleaned, server_id=self._server_id, existing=existing_names
        )

    def generate_tool_metadata(
        self,
        service_metadata: ServiceMetadata,
    ) -> dict[str, Any]:
        """Generate complete tool metadata from service metadata.

        Creates a single tool for querying the entire WFS service.

        Args:
            service_metadata: Service metadata from discovery.

        Returns:
            Dictionary with tool name, description, and parameters.
        """
        tool_name = self.generate_tool_name(service_metadata)

        description = self._generate_tool_description(service_metadata)

        layer_description = self._generate_layer_parameter_description(
            service_metadata.layers
        )

        tool_metadata = {
            "name": tool_name,
            "description": description,
            "parameters": {
                "typename": {
                    "description": layer_description,
                    "type": "string",
                    "required": True,
                },
                "location": {
                    "description": (
                        "Spatial filter as WKT (Well-Known Text) geometry. "
                        'Example: "POLYGON((-122.5 37.5, -122.5 38.5, -121.5 38.5, '
                        '-121.5 37.5, -122.5 37.5))"'
                    ),
                    "type": "string",
                    "required": False,
                },
                "filter_expression": {
                    "description": (
                        "CQL filter expression for attribute filtering. "
                        "Example: \"name = 'test' AND status = 1\""
                    ),
                    "type": "string",
                    "required": False,
                },
                "max_features": {
                    "description": f"Maximum number of features to return (default: {self._max_output}).",
                    "type": "integer",
                    "required": False,
                    "default": self._max_output,
                },
            },
        }

        self._registered_tools[tool_name] = service_metadata

        logger.debug(
            "Generated tool metadata",
            tool_name=tool_name,
            layer_count=len(service_metadata.layers),
        )

        return tool_metadata

    def generate_layer_tool_metadata(
        self,
        layer: LayerInfo,
        service_url: str,
    ) -> dict[str, Any]:
        """Generate tool metadata for a specific layer.

        Creates a dedicated tool for querying a single layer.

        Args:
            layer: Layer information.
            service_url: WFS service URL.

        Returns:
            Dictionary with tool name, description, and parameters.
        """
        tool_name = self.generate_layer_tool_name(layer)

        description = self._generate_layer_tool_description(layer)

        filter_description = self._generate_filter_description(layer)

        tool_metadata = {
            "name": tool_name,
            "description": description,
            "parameters": {
                "location": {
                    "description": (
                        "Spatial filter as WKT (Well-Known Text) geometry. "
                        'Example: "POLYGON((-122.5 37.5, -122.5 38.5, -121.5 38.5, '
                        '-121.5 37.5, -122.5 37.5))"'
                    ),
                    "type": "string",
                    "required": False,
                },
                "filter_expression": {
                    "description": filter_description,
                    "type": "string",
                    "required": False,
                },
                "max_features": {
                    "description": f"Maximum number of features to return (default: {self._max_output}).",
                    "type": "integer",
                    "required": False,
                    "default": self._max_output,
                },
            },
            # Store layer info for execution
            "_layer_typename": layer.typename,
            "_service_url": service_url,
        }

        self._layer_tools[tool_name] = layer

        return tool_metadata

    def _generate_tool_description(self, service_metadata: ServiceMetadata) -> str:
        """Generate tool description from service metadata.

        Args:
            service_metadata: Service metadata.

        Returns:
            Tool description string.
        """
        parts = []

        if service_metadata.title:
            parts.append(f"Query features from {service_metadata.title}.")
        else:
            parts.append("Query features from WFS service.")

        if service_metadata.abstract:
            parts.append(service_metadata.abstract)

        parts.append(f"WFS Version: {service_metadata.version.value}")
        parts.append(f"Available layers: {len(service_metadata.layers)}")

        if service_metadata.supports_cql:
            # Says what the caller gets, not which wire encoding carries it:
            # whether this endpoint APPLIES cql_filter is measured per query,
            # so the configured flag cannot promise CQL specifically.
            parts.append("Supports attribute filtering.")

        if service_metadata.supports_paging:
            parts.append("Supports pagination.")

        return " ".join(parts)

    def _generate_layer_tool_description(self, layer: LayerInfo) -> str:
        """Generate LLM-optimized description for a layer tool.

        Description starts with human-readable title (from WFS <Title>)
        to help LLM tool selection. Boilerplate comes after.

        Includes:
        - Layer title as primary identifier (or cleaned typename as fallback)
        - Abstract/description (truncated to 200 chars if available)
        - Geometry type
        - WGS84 bounding box formatted as coordinates
        - First 5 queryable fields with types from schema

        Args:
            layer: Layer information.

        Returns:
            Tool description string.
        """
        parts = []

        if layer.title:
            parts.append(f"{layer.title}.")
        else:
            typename = (
                layer.typename.split(":")[-1]
                if ":" in layer.typename
                else layer.typename
            )
            parts.append(f"{typename}.")

        if layer.abstract:
            abstract = layer.abstract
            if len(abstract) > 200:
                abstract = abstract[:200] + "..."
            parts.append(abstract)

        # Technical details come after human-readable content
        if layer.geometry_type:
            parts.append(f"Geometry: {layer.geometry_type}.")

        # WGS84 bounding box formatted as coordinates
        if layer.bbox_wgs84:
            bbox = layer.bbox_wgs84
            parts.append(
                f"Coverage: [{bbox[0]:.2f}, {bbox[1]:.2f}] to "
                f"[{bbox[2]:.2f}, {bbox[3]:.2f}]."
            )

        if layer.layer_schema and layer.layer_schema.properties:
            fields = list(layer.layer_schema.properties.items())[:5]
            field_list = ", ".join(f"{name} ({ftype})" for name, ftype in fields)
            parts.append(f"Fields: {field_list}.")
            remaining = len(layer.layer_schema.properties) - 5
            if remaining > 0:
                parts.append(f"({remaining} more fields)")

        return " ".join(parts)

    def _generate_layer_parameter_description(
        self,
        layers: list[LayerInfo],
    ) -> str:
        """Generate description for the typename parameter.

        Args:
            layers: List of available layers.

        Returns:
            Parameter description string.
        """
        if not layers:
            return "The layer typename to query."

        layer_list = []
        for layer in layers:
            layer_desc = f"- {layer.typename}"
            if layer.title:
                layer_desc += f": {layer.title}"
            if layer.geometry_type:
                layer_desc += f" ({layer.geometry_type})"
            layer_list.append(layer_desc)

        layers_text = "\n".join(layer_list)

        return f"The layer typename to query. Available layers:\n{layers_text}"

    def _generate_filter_description(self, layer: LayerInfo) -> str:
        """Generate filter parameter description with field info.

        Args:
            layer: Layer information.

        Returns:
            Filter parameter description.
        """
        base_desc = (
            "CQL filter expression for attribute filtering. "
            "Example: \"name = 'test' AND status = 1\""
        )

        if not layer.layer_schema or not layer.layer_schema.properties:
            return base_desc

        fields = []
        for name, field_type in layer.layer_schema.properties.items():
            fields.append(f"  - {name} ({field_type})")

        if fields:
            fields_text = "\n".join(fields[:10])  # Limit to 10 fields
            if len(layer.layer_schema.properties) > 10:
                fields_text += (
                    f"\n  ... and {len(layer.layer_schema.properties) - 10} more fields"
                )

            return f"{base_desc}\n\nAvailable fields:\n{fields_text}"

        return base_desc

    def get_service_metadata(self, tool_name: str) -> ServiceMetadata | None:
        """Get service metadata for a registered tool.

        Args:
            tool_name: Name of the tool.

        Returns:
            Service metadata if tool is registered, None otherwise.
        """
        return self._registered_tools.get(tool_name)

    def get_layer_info(self, tool_name: str) -> LayerInfo | None:
        """Get layer info for a registered layer tool.

        Args:
            tool_name: Name of the tool.

        Returns:
            Layer info if tool is registered, None otherwise.
        """
        return self._layer_tools.get(tool_name)

    def create_tool_registration_list(
        self,
        service_metadata: ServiceMetadata,
        per_layer: bool = False,
    ) -> list[dict[str, Any]]:
        """Create a list of tool registrations from service metadata.

        Args:
            service_metadata: Service metadata from discovery.
            per_layer: If True, create a tool per layer instead of one service tool.

        Returns:
            List of tool metadata dictionaries ready for registration.
        """
        tool_registrations = []

        if per_layer and service_metadata.layers:
            for layer in service_metadata.layers:
                try:
                    tool_metadata = self.generate_layer_tool_metadata(
                        layer=layer,
                        service_url=service_metadata.url,
                    )
                    tool_registrations.append(tool_metadata)

                    logger.debug(
                        "Generated layer tool",
                        tool_name=tool_metadata["name"],
                        typename=layer.typename,
                    )
                except Exception as e:
                    logger.warning(
                        "Failed to generate tool for layer",
                        typename=layer.typename,
                        error=str(e),
                    )
        else:
            try:
                tool_metadata = self.generate_tool_metadata(service_metadata)
                tool_registrations.append(tool_metadata)
            except Exception as e:
                logger.error(
                    "Failed to generate service tool",
                    url=service_metadata.url,
                    error=str(e),
                )

        logger.info(
            "Generated tool registrations",
            count=len(tool_registrations),
            per_layer=per_layer,
        )

        return tool_registrations

    def register_tools(
        self,
        app: "FangornMCP",
        service_metadata: ServiceMetadata,
        query_service: "WFSQueryService",
        storage: "BaseStorage",
        mode: Literal["per-layer", "search"] = "per-layer",
    ) -> int:
        """Register MCP tools based on the specified mode.

        This is the main entry point for tool registration. It handles both
        per-layer and search modes, keeping the server lifespan simple.

        Dataset lifecycle is managed by the gateway - workers just write to S3
        and return WorkspaceObject. The gateway creates PENDING before invoking
        and updates to COMPLETE when it receives the WorkspaceObject response.

        Args:
            app: FangornMCP application instance.
            service_metadata: Discovered service metadata with layers.
            query_service: WFS query service for executing queries.
            storage: Dataset storage service for S3 writes.
            mode: Tool registration mode.

        Returns:
            Number of tools successfully registered.
        """
        layer_count = len(service_metadata.layers)
        logger.info(f"Registering tools in '{mode}' mode for {layer_count} layers")

        if mode == "per-layer":
            registered = self._register_per_layer_tools(
                app, service_metadata, query_service, storage
            )
        else:
            registered = self._register_search_mode_tools(
                app, service_metadata, query_service, storage
            )

        # Always register GetLayerInfo
        self._register_get_layer_info_tool(app, service_metadata, mode)
        registered += 1

        logger.info(f"Tool registration complete: {registered} tools registered")
        return registered

    def _register_layer_query_tool(
        self,
        app: "FangornMCP",
        tool_name: str,
        title: str | None,
        description: str,
        typename: str,
        query_service: "WFSQueryService",
        storage: "BaseStorage",
        geometry_column: str | None = None,
        identity_published: bool = False,
        properties: dict[str, str] | None = None,
    ) -> None:
        """Register a single layer query tool with the MCP app.

        Creates a tool function with closure capturing the typename,
        registers it with FangornMCP, and uses WFSQueryService for execution.

        Dataset lifecycle is managed by the gateway - workers just write to S3
        and return WorkspaceObject.

        Args:
            app: FangornMCP application instance.
            tool_name: Name for the tool.
            title: Human-readable title from WFS layer <Title> element.
            description: Tool description.
            typename: Layer typename to query.
            query_service: WFS query service for executing queries.
            storage: Dataset storage service for S3 writes.
            geometry_column: Geometry column name from layer schema (pre-negotiated).
            identity_published: Whether discovery verified this layer publishes
                a feature-level id (gml:id/fid).
            properties: The layer's property → XSD type map, searched for a
                property to order continuations by.
        """

        captured_typename = typename
        captured_properties = properties or {}
        captured_title = title or typename
        captured_geometry_column = geometry_column or "geometry"
        captured_identity = identity_published
        default_max_features = self._max_output

        heartwood_annotations = ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        )
        # Convert to MCP format using aliases (snake_case -> camelCase)
        mcp_annotations = MCPToolAnnotations(
            **heartwood_annotations.model_dump(by_alias=True)
        )

        @app.tool(
            name=tool_name,
            title=title,
            description=description,
            annotations=mcp_annotations,
        )
        async def layer_query_tool(
            ctx: Context,
            location: str | None = Field(
                default=None,
                description=(
                    "Spatial filter as WKT geometry. "
                    "Example: 'POLYGON((-122.5 37.5, -122.5 38.5, -121.5 38.5, "
                    "-121.5 37.5, -122.5 37.5))'"
                ),
            ),
            filter_expression: str | None = Field(
                default=None,
                description=(
                    "CQL filter expression for attribute filtering. "
                    "Example: \"name = 'test' AND status = 1\""
                ),
            ),
            max_features: int = Field(
                default=default_max_features,
                ge=1,
                le=default_max_features,
                description=_MAX_FEATURES_DESCRIPTION,
            ),
            ingest_cursor: str | None = Field(
                default=None, description=_CURSOR_DESCRIPTION
            ),
        ) -> list[TextContent]:
            """Query features from this layer."""
            try:
                request_context = require_request_context()
                workspace_id = request_context.workspace_id
            except Exception:
                _raise_tool_error(
                    "No workspace context. Authentication required.",
                    ErrorCode.AUTH_REQUIRED,
                )

            client_meta = read_client_ctx(ctx)
            tool_call = client_meta.get("tool_call", {})
            tool_call_id = tool_call.get("tool_call_id")
            if not tool_call_id:
                _raise_tool_error(
                    "Missing tool_call_id in request metadata. "
                    "Callers must provide _meta.client.tool_call.tool_call_id.",
                    ErrorCode.INVOCATION_ERROR,
                )

            with logger.contextualize(**client_meta):
                logger.info(
                    f"{tool_name}: "
                    f"location={location[:50] + '...' if location and len(location) > 50 else location}, "
                    f"filter={filter_expression}"
                )

                try:
                    return await self._run_bounded_query(
                        ctx=ctx,
                        storage=storage,
                        query_service=query_service,
                        workspace_id=workspace_id,
                        tool_call_id=tool_call_id,
                        typename=captured_typename,
                        title=captured_title,
                        location=location,
                        filter_expression=filter_expression,
                        max_features=max_features,
                        cursor=ingest_cursor,
                        geometry_property=captured_geometry_column,
                        identity_declared=captured_identity,
                        properties=captured_properties,
                    )

                except IngestRefusedError as e:
                    _raise_tool_error(e.message, e.error_code)
                except FilterError as e:
                    _raise_tool_error(str(e), ErrorCode.QUERY_ERROR)
                except Exception as e:
                    logger.error(f"Error executing {tool_name}: {e}")
                    _raise_tool_error(
                        describe_external_error(e), classify_external_error(e)
                    )

        self._registered_tool_names.add(tool_name)

    def _register_per_layer_tools(
        self,
        app: "FangornMCP",
        service_metadata: ServiceMetadata,
        query_service: "WFSQueryService",
        storage: "BaseStorage",
    ) -> int:
        """Register one MCP tool per discovered layer.

        Iterates through all layers in service_metadata, generates unique
        tool names, registers tools with rich descriptions, and logs progress.

        Args:
            app: FangornMCP application instance.
            service_metadata: Discovered service metadata with layers.
            query_service: WFS query service for executing queries.
            storage: Dataset storage service for S3 writes.

        Returns:
            Number of tools successfully registered.
        """
        registered = 0
        existing_names: set[str] = set()
        total_layers = len(service_metadata.layers)

        for i, layer in enumerate(service_metadata.layers):
            try:
                tool_name = self._generate_unique_tool_name(layer, existing_names)
                existing_names.add(tool_name)

                description = self._generate_layer_tool_description(layer)
                geom_col = (
                    layer.layer_schema.geometry_column if layer.layer_schema else None
                )
                self._register_layer_query_tool(
                    app,
                    tool_name,
                    layer.title,
                    description,
                    layer.typename,
                    query_service,
                    storage,
                    geometry_column=geom_col,
                    identity_published=layer.identity_published,
                    properties=(
                        layer.layer_schema.properties if layer.layer_schema else None
                    ),
                )

                self._layer_tools[tool_name] = layer
                registered += 1

                # Log progress every 1000 layers
                if (i + 1) % 1000 == 0:
                    logger.info(f"Registered {i + 1}/{total_layers} layer tools")

            except Exception as e:
                logger.warning(
                    f"Failed to register tool for layer {layer.typename}: {e}"
                )

        return registered

    def _register_search_mode_tools(
        self,
        app: "FangornMCP",
        service_metadata: ServiceMetadata,
        query_service: "WFSQueryService",
        storage: "BaseStorage",
    ) -> int:
        """Register GetFeatures and ListLayers tools for search mode.

        This is the legacy behavior with a single GetFeatures tool that
        accepts typename as a parameter, plus ListLayers for discovery.

        Args:
            app: FangornMCP application instance.
            service_metadata: Discovered service metadata with layers.
            query_service: WFS query service for executing queries.
            storage: Dataset storage service for S3 writes.

        Returns:
            Number of tools registered (2: GetFeatures + ListLayers).
        """
        self._register_get_features_tool(app, service_metadata, query_service, storage)
        self._register_list_layers_tool(app, service_metadata)
        return 2

    def _register_get_features_tool(
        self,
        app: "FangornMCP",
        service_metadata: ServiceMetadata,
        query_service: "WFSQueryService",
        storage: "BaseStorage",
    ) -> None:
        """Register the GetFeatures tool for WFS queries.

        Args:
            app: FangornMCP application instance.
            service_metadata: Discovered service metadata.
            query_service: WFS query service for executing queries.
            storage: Dataset storage service for S3 writes.
        """

        layers = service_metadata.layers
        max_display = 5

        if len(layers) <= max_display:
            layer_list = "\n".join(
                f"  - {layer.typename}: {layer.title or 'No title'}" for layer in layers
            )
            layer_desc = f"Available layers:\n{layer_list}"
        else:
            sample_layers = "\n".join(
                f"  - {layer.typename}: {layer.title or 'No title'}"
                for layer in layers[:max_display]
            )
            layer_desc = (
                f"Sample layers (use ListLayers tool for full list):\n{sample_layers}\n"
                f"  ... and {len(layers) - max_display} more layers"
            )

        tool_description = (
            f"Query features from WFS service: {service_metadata.title or service_metadata.url}. "
            f"WFS Version: {service_metadata.version.value}. "
            f"{layer_desc}"
        )

        # Per-layer identity, verified at discovery: only layers the probe
        # confirmed publish a feature-level id declare one at persist time.
        identity_by_typename = {
            layer.typename: layer.identity_published for layer in layers
        }
        properties_by_typename = {
            layer.typename: layer.layer_schema.properties
            for layer in layers
            if layer.layer_schema
        }
        default_max_features = self._max_output

        @app.tool(name="GetFeatures", description=tool_description)
        async def get_features(
            ctx: Context,
            typename: str | None = Field(
                default=None,
                description=(
                    "The layer typename to query (e.g., 'namespace:layername'). "
                    "Required, except when continuing with ingest_cursor: the "
                    "cursor names its own layer."
                ),
            ),
            location: str | None = Field(
                default=None,
                description=(
                    "Spatial filter as WKT geometry. "
                    "Example: 'POLYGON((-122.5 37.5, -122.5 38.5, -121.5 38.5, "
                    "-121.5 37.5, -122.5 37.5))'"
                ),
            ),
            filter_expression: str | None = Field(
                default=None,
                description=(
                    "CQL filter expression for attribute filtering. "
                    "Example: \"name = 'test' AND status = 1\""
                ),
            ),
            max_features: int = Field(
                default=default_max_features,
                ge=1,
                le=default_max_features,
                description=_MAX_FEATURES_DESCRIPTION,
            ),
            ingest_cursor: str | None = Field(
                default=None, description=_CURSOR_DESCRIPTION
            ),
        ) -> list[TextContent]:
            """Query features from a WFS layer."""
            try:
                request_context = require_request_context()
                workspace_id = request_context.workspace_id
            except Exception:
                _raise_tool_error(
                    "No workspace context. Authentication required.",
                    ErrorCode.AUTH_REQUIRED,
                )

            client_meta = read_client_ctx(ctx)
            tool_call = client_meta.get("tool_call", {})
            tool_call_id = tool_call.get("tool_call_id")
            if not tool_call_id:
                _raise_tool_error(
                    "Missing tool_call_id in request metadata. "
                    "Callers must provide _meta.client.tool_call.tool_call_id.",
                    ErrorCode.INVOCATION_ERROR,
                )

            with logger.contextualize(**client_meta):
                logger.info(
                    f"GetFeatures: typename={typename}, "
                    f"location={location[:50] + '...' if location and len(location) > 50 else location}, "
                    f"filter={filter_expression}"
                )

                try:
                    typename = _resolve_typename(typename, ingest_cursor)
                    layer_has_identity = identity_by_typename.get(typename, False)
                    return await self._run_bounded_query(
                        ctx=ctx,
                        storage=storage,
                        query_service=query_service,
                        workspace_id=workspace_id,
                        tool_call_id=tool_call_id,
                        typename=typename,
                        title=typename,
                        location=location,
                        filter_expression=filter_expression,
                        max_features=max_features,
                        cursor=ingest_cursor,
                        geometry_property="geometry",
                        identity_declared=layer_has_identity,
                        properties=properties_by_typename.get(typename, {}),
                    )

                except IngestRefusedError as e:
                    _raise_tool_error(e.message, e.error_code)
                except FilterError as e:
                    _raise_tool_error(str(e), ErrorCode.QUERY_ERROR)
                except Exception as e:
                    logger.error(f"Error executing GetFeatures: {e}")
                    _raise_tool_error(
                        describe_external_error(e), classify_external_error(e)
                    )

        self._registered_tool_names.add("GetFeatures")
        logger.debug("Registered GetFeatures tool")

    def _register_list_layers_tool(
        self,
        app: "FangornMCP",
        service_metadata: ServiceMetadata,
        page_size: int = 10,
    ) -> None:
        """Register the ListLayers tool for paginated layer listing.

        Args:
            app: FangornMCP application instance.
            service_metadata: Discovered service metadata.
            page_size: Number of layers per page.
        """

        total_layers = len(service_metadata.layers)

        @app.tool(
            name="ListLayers",
            description=(
                f"List available WFS layers with pagination. "
                f"Total layers: {total_layers}. "
                f"Use page parameter to navigate (page_size={page_size})."
            ),
        )
        async def list_layers(
            ctx: Context,
            page: int = Field(
                default=1,
                description="Page number (1-indexed).",
            ),
            search: str | None = Field(
                default=None,
                description="Optional search term to filter layers by typename or title.",
            ),
        ) -> list[TextContent]:
            """List available WFS layers with pagination."""
            with logger.contextualize(**read_client_ctx(ctx)):
                logger.info(f"ListLayers: page={page}, search={search}")

                layers = service_metadata.layers

                if search:
                    search_lower = search.lower()
                    layers = [
                        layer
                        for layer in layers
                        if search_lower in layer.typename.lower()
                        or (layer.title and search_lower in layer.title.lower())
                    ]

                total = len(layers)
                total_pages = (total + page_size - 1) // page_size
                start_idx = (page - 1) * page_size
                end_idx = min(start_idx + page_size, total)

                if page < 1 or start_idx >= total:
                    return [
                        TextContent(
                            type="text",
                            text=f"Invalid page number. Total pages: {total_pages}",
                            annotations=Annotations(audience=["assistant"]),
                        )
                    ]

                page_layers = layers[start_idx:end_idx]
                layer_lines = []
                for layer in page_layers:
                    line = f"- {layer.typename}"
                    if layer.title:
                        line += f": {layer.title}"
                    if layer.geometry_type:
                        line += f" ({layer.geometry_type})"
                    layer_lines.append(line)

                header = f"Layers (page {page}/{total_pages}, showing {len(page_layers)} of {total}):"
                if search:
                    header = f"Search results for '{search}' - " + header

                return [
                    TextContent(
                        type="text",
                        text=header + "\n" + "\n".join(layer_lines),
                        annotations=Annotations(audience=["assistant"]),
                    )
                ]

        self._registered_tool_names.add("ListLayers")
        logger.debug("Registered ListLayers tool")

    @staticmethod
    def _identity_callout(layer: LayerInfo, version: str) -> str:
        """Build the GetLayerInfo line naming the layer's feature-identity column.

        Names the materialized identity column (``feature_id``) and the WFS/GML
        identifier it derives from (``gml:id`` for WFS 1.1.0/2.0.0, ``fid`` for
        1.0.0), or states that the layer publishes none.

        Args:
            layer: The layer whose identity to describe.
            version: WFS version string (e.g. ``"2.0.0"``) for the callout.

        Returns:
            A single human-readable identity line.
        """
        if layer.identity_column:
            return (
                f"Identity column: {layer.identity_column} "
                f"(WFS {version} {layer.identity_source})"
            )
        return "Identity column: none published"

    async def _run_bounded_query(
        self,
        *,
        ctx: Context,
        storage: "BaseStorage",
        query_service: "WFSQueryService",
        workspace_id: str,
        tool_call_id: str,
        typename: str,
        title: str,
        location: str | None,
        filter_expression: str | None,
        max_features: int,
        cursor: str | None,
        geometry_property: str,
        identity_declared: bool,
        properties: dict[str, str],
    ) -> list[TextContent]:
        """Run a WFS query, or continue one, through the shared ingest driver.

        The cursor checks, limits and status line are connector-agnostic
        (``fangorn.roots.geospatial.ogc.ingest.run_bounded_ingest``); this supplies the WFS
        count, sort resolution and page writer.

        Raises:
            IngestRefusedError: For an unusable cursor.
        """

        async def count(query: IngestQuery) -> int | None:
            return await query_service.count_matches(
                query.layer,
                query.location,
                query.filter_expression,
                geometry_property,
            )

        async def resolve_sort(layer: str) -> str | None:
            return await query_service.resolve_sort_property(layer, properties)

        async def write(plan: IngestPlan) -> WriteOutcome:
            stats = PagingStats()
            response = await self._stream_with_identity(
                storage=storage,
                raw_pages=query_service.retrieve_pages(
                    typename=plan.query.layer,
                    location=plan.query.location,
                    filter_expression=plan.query.filter_expression,
                    max_features=plan.budget,
                    geometry_property=geometry_property,
                    stats=stats,
                    start_offset=plan.offset,
                    sort_by=plan.sort_by,
                    anchor_id=plan.anchor,
                ),
                ctx=ctx,
                workspace_id=workspace_id,
                dataset_id=plan.dataset_id,
                title=f"WFS Query: {title}",
                description=f"Query from {typename}",
                summary_template=f"Dataset holds {{total_rows}} features from {typename}",
                query_extent=plan.query.location,
                typename=typename,
                identity_declared=identity_declared,
                continuation=plan.continuation,
            )
            return WriteOutcome(
                response=response,
                added=stats.features,
                last_id=stats.last_id,
                source_changed=stats.source_changed,
            )

        return await run_bounded_ingest(
            server=storage.source_name,
            query=IngestQuery(
                layer=typename,
                location=location,
                filter_expression=filter_expression,
            ),
            cursor=cursor,
            max_features=max_features,
            workspace_id=workspace_id,
            tool_call_id=tool_call_id,
            storage=storage,
            limits=self._ingest_limits,
            can_resume=(
                storage.supports_continuation and await query_service.supports_offset()
            ),
            count=count,
            resolve_sort=resolve_sort,
            write=write,
        )

    async def _stream_with_identity(
        self,
        *,
        storage: "BaseStorage",
        raw_pages: AsyncIterator[list[dict]],
        ctx: Context,
        workspace_id: str,
        dataset_id: str,
        title: str,
        description: str,
        summary_template: str,
        typename: str,
        identity_declared: bool,
        query_extent: str | None = None,
        row_cap: int | None = None,
        continuation: "ContinuationState | None" = None,
    ) -> list[TextContent]:
        """Persist WFS pages to storage with server-agnostic feature identity.

        Owns the identity scaffolding shared by the per-layer and search-mode
        query handlers so it lives in one place: resolves the generic feature id
        (with the Esri ``GmlID`` fallback), materializes it into ``feature_id``
        when the layer declares an identity, and appends a declared-but-absent
        note to the response when the returned data lacked the id.

        Args:
            storage: Dataset storage backend.
            raw_pages: Async iterator of raw GeoJSON feature-dict pages from
                ``WFSQueryService.retrieve_pages``. The handlers build it because
                the query params differ per mode (e.g. per-layer passes
                ``geometry_property``); everything downstream is identical.
            ctx: MCP request context.
            workspace_id: Workspace isolation boundary.
            dataset_id: Dataset id (tool_call_id).
            title: Dataset title.
            description: Dataset description.
            summary_template: Summary with a ``{total_rows}`` placeholder.
            typename: Layer typename, for the declared-but-absent note.
            identity_declared: Whether discovery declared an identity for the layer.
            query_extent: Original query extent (WKT), if any.
            row_cap: Requested max feature count; a page total equal to it marks
                the result as a truncated slice rather than the whole layer.
            continuation: The existing dataset to append to, for a cursor call.

        Returns:
            The MCP response, with an identity note appended when applicable.
        """
        saw_features = False
        saw_identity = False

        async def _arrow_pages():
            nonlocal saw_features, saw_identity
            async for raw_features in raw_pages:
                self._apply_esri_id_fallback(raw_features)
                if raw_features:
                    saw_features = True
                    if identity_declared and not saw_identity:
                        saw_identity = any(
                            f.get("id") is not None for f in raw_features
                        )
                yield geojson_features_to_arrow(
                    raw_features,
                    materialize_feature_id=identity_declared,
                )

        response = await stream_pages_to_storage(
            storage=storage,
            pages=_arrow_pages(),
            ctx=ctx,
            workspace_id=workspace_id,
            dataset_id=dataset_id,
            title=title,
            description=description,
            summary_template=summary_template,
            query_extent=query_extent,
            row_cap=row_cap,
            continuation=continuation,
            # Declared only when discovery verified the layer publishes a
            # feature id (gml:id/fid); materialized to a feature_id column by
            # the arrow converter. Anonymous layers declare nothing.
            identity_column=("feature_id" if identity_declared else None),
        )
        return self._append_identity_note(
            response,
            typename,
            identity_declared=identity_declared,
            saw_features=saw_features,
            saw_identity=saw_identity,
        )

    @staticmethod
    def _apply_esri_id_fallback(raw_features: list[dict]) -> None:
        """Populate the generic GeoJSON feature id from Esri WFS paths when absent.

        ``feature_id`` carries the *generic* WFS/GML feature identifier. Pure /
        standard OGC WFS servers (e.g. GeoServer) expose it as the top-level
        GeoJSON ``id``. Esri ArcGIS WFS leaves the top-level ``id`` empty and
        instead emits the gml:id as a ``GmlID`` property — so fall back to that
        when the generic id is missing. Mutates ``raw_features`` in place;
        standard servers (top-level id already set) are untouched.

        Args:
            raw_features: Raw GeoJSON feature dicts from the WFS response.
        """
        for feature in raw_features:
            if feature.get("id") is None:
                gml_id = (feature.get("properties") or {}).get("GmlID")
                if gml_id is not None:
                    feature["id"] = gml_id

    @staticmethod
    def _append_identity_note(
        response: list[TextContent],
        typename: str,
        *,
        identity_declared: bool,
        saw_features: bool,
        saw_identity: bool,
    ) -> list[TextContent]:
        """Append a note when a declared feature identity was absent from the data.

        Discovery declares a layer's feature identifier from its schema (its
        derivation from gml:AbstractFeatureType — a spec guarantee that the id
        *can* be present). A non-conformant server may still return features
        without it, leaving the materialized ``feature_id`` column empty. Rather
        than persist a silently-null identity, we surface the mismatch to the
        caller. Only emitted when features were actually returned (an empty
        result is not a mismatch).

        Args:
            response: The tool response to append to (mutated and returned).
            typename: The queried layer typename, for the note text.
            identity_declared: Whether discovery declared an identity for the layer.
            saw_features: Whether any features were returned.
            saw_identity: Whether any returned feature carried a populated id.

        Returns:
            The (possibly extended) response list.
        """
        if identity_declared and saw_features and not saw_identity:
            response.append(
                TextContent(
                    type="text",
                    text=(
                        f"Note: layer '{typename}' declares a feature identifier "
                        f"in its schema, but the returned features did not carry "
                        f"one — the 'feature_id' column is empty for this result."
                    ),
                    annotations=Annotations(audience=["assistant"]),
                )
            )
        return response

    def _register_get_layer_info_tool(
        self,
        app: "FangornMCP",
        service_metadata: ServiceMetadata,
        mode: Literal["per-layer", "search"] = "per-layer",
    ) -> None:
        """Register the GetLayerInfo tool for layer schema retrieval.

        Args:
            app: FangornMCP application instance.
            service_metadata: Discovered service metadata.
            mode: Tool registration mode (affects description).
        """

        layer_names = [layer.typename for layer in service_metadata.layers]

        if mode == "per-layer":
            mode_hint = "Use this to get schema details before querying with layer-specific tools. "
        else:
            mode_hint = ""

        @app.tool(
            name="GetLayerInfo",
            description=(
                f"Get detailed information about a WFS layer including schema, "
                f"geometry type, and available fields. {mode_hint}"
                f"Available layers: {', '.join(layer_names[:10])}"
                + (
                    f" and {len(layer_names) - 10} more"
                    if len(layer_names) > 10
                    else ""
                )
            ),
        )
        async def get_layer_info(
            ctx: Context,
            typename: str = Field(
                description="The layer typename to get info for (e.g., 'namespace:layername')."
            ),
        ) -> list[TextContent]:
            """Get detailed information about a WFS layer."""
            with logger.contextualize(**read_client_ctx(ctx)):
                logger.info(f"GetLayerInfo: typename={typename}")

                layer = None
                for lyr in service_metadata.layers:
                    if lyr.typename == typename:
                        layer = lyr
                        break

                if layer is None:
                    if mode == "per-layer":
                        hint = "Discover the available layer tools via the gateway."
                    else:
                        hint = "Use ListLayers to see available layers."
                    return [
                        TextContent(
                            type="text",
                            text=f"Layer '{typename}' not found. {hint}",
                            annotations=Annotations(audience=["assistant"]),
                        )
                    ]

                info_parts = [
                    f"Layer: {layer.typename}",
                    f"Title: {layer.title or 'N/A'}",
                    f"Abstract: {layer.abstract or 'N/A'}",
                    f"CRS: {layer.crs or 'N/A'}",
                    f"Geometry Type: {layer.geometry_type or 'N/A'}",
                    self._identity_callout(layer, service_metadata.version.value),
                ]

                if layer.bbox_wgs84:
                    bbox = layer.bbox_wgs84
                    info_parts.append(
                        f"Bounding Box (WGS84): [{bbox[0]:.4f}, {bbox[1]:.4f}, "
                        f"{bbox[2]:.4f}, {bbox[3]:.4f}]"
                    )

                if layer.crs_options:
                    info_parts.append(
                        f"Available CRS: {', '.join(layer.crs_options[:5])}"
                    )

                if layer.layer_schema:
                    schema = layer.layer_schema
                    info_parts.append(
                        f"\nSchema ({len(schema.properties)} properties):"
                    )
                    for prop_name, prop_type in list(schema.properties.items())[:20]:
                        required = " (required)" if prop_name in schema.required else ""
                        info_parts.append(f"  - {prop_name}: {prop_type}{required}")
                    if len(schema.properties) > 20:
                        info_parts.append(
                            f"  ... and {len(schema.properties) - 20} more properties"
                        )

                return [
                    TextContent(
                        type="text",
                        text="\n".join(info_parts),
                        annotations=Annotations(audience=["assistant"]),
                    )
                ]

        self._registered_tool_names.add("GetLayerInfo")
        logger.debug("Registered GetLayerInfo tool")

    def get_registration_summary(self) -> dict[str, Any]:
        """Get summary of registered tools.

        Returns:
            Dictionary with registration statistics.
        """
        return {
            "total_service_tools": len(self._registered_tools),
            "total_layer_tools": len(self._layer_tools),
            "registered_tool_names": sorted(list(self._registered_tool_names)),
            "service_tools": sorted(list(self._registered_tools.keys())),
            "layer_tools": sorted(list(self._layer_tools.keys())),
        }
