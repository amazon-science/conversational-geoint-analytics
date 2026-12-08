"""
Tool Registration Manager for dynamically registering MCP tools from discovered services.

This module handles the dynamic registration of tools based on discovered ArcGIS
Feature Services, generating tool metadata from service metadata.
"""

import re
from typing import Any

from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import ToolAnnotations
from fangorn.roots.geospatial.common.tool_names import fit_tool_name
from fangorn.roots.geospatial.esri.models.discovery import FieldType, ServiceMetadata
from fangorn.roots.geospatial.esri.models.server_settings import EsriMCPServerConfig

from .service_engine import (
    ToolDescriptionGenerator,
    WhereClauseParameterGenerator,
)


class ToolRegistrationManager:
    """
    Manages dynamic registration of MCP tools from discovered Feature Services.

    Creates tools with rich descriptions and parameter schemas derived from
    service metadata including layers, fields, and domains.
    """

    def __init__(
        self,
        max_output: int = EsriMCPServerConfig.model_fields["max_output"].default,
        default_spatial_reference: int = 4326,
        server_id: str | None = None,
    ):
        """
        Initialize the tool registration manager.

        Args:
            max_output: Maximum number of output records per query
            default_spatial_reference: Default spatial reference WKID
            server_id: Gateway server id the tool names are qualified with;
                generated names are fitted so the qualified name stays within
                ``MAX_TOOL_NAME_LENGTH``.
        """
        self.max_output = max_output
        self.default_spatial_reference = default_spatial_reference
        self.server_id = server_id
        self.description_generator = ToolDescriptionGenerator()
        self.where_clause_generator = WhereClauseParameterGenerator()
        self.registered_tools: dict[str, ServiceMetadata] = {}

    def generate_tool_name(self, service_metadata: ServiceMetadata) -> str:
        """Generate a valid tool name from service metadata.

        Tool names must start with a letter and contain only alphanumeric
        characters (A-Za-z0-9) for the new naming convention. No underscores,
        hyphens, or other special characters are allowed.

        Note: No "Query" prefix is added since read_only_hint=True already
        indicates these are retrieval-only tools. The clean service name
        is more searchable and less redundant.

        Args:
            service_metadata: Service metadata

        Returns:
            Valid tool name (alphanumeric only), fitted to the qualified-name
            limit for ``server_id``. Not deduplicated against other services.
        """
        service_name = service_metadata.service_info.name

        cleaned = re.sub(r"[^a-zA-Z0-9]", "", service_name)

        if cleaned and not cleaned[0].isalpha():
            cleaned = f"Service{cleaned}"

        if not cleaned:
            cleaned = "ArcGISService"

        return fit_tool_name(cleaned, server_id=self.server_id)

    def generate_tool_title(self, service_metadata: ServiceMetadata) -> str:
        """Generate a human-readable title from service metadata.

        The title is the clean service name without the "Query" prefix,
        suitable for UI display.

        Args:
            service_metadata: Service metadata

        Returns:
            Human-readable title
        """
        return service_metadata.service_info.name

    def generate_tool_metadata(
        self, service_metadata: ServiceMetadata
    ) -> dict[str, Any]:
        """
        Generate complete tool metadata from service metadata.

        Every parameter is optional with a default (the first queryable layer,
        the whole world, no filter), so a bare "fetch this source" call
        validates.

        Args:
            service_metadata: Service metadata from discovery

        Returns:
            Dictionary with tool name, title, description, annotations, and parameters
        """
        # Dedupe against other services' tools: two services whose names clean
        # (or truncate) to the same string would otherwise overwrite each other.
        taken = {
            name
            for name, meta in self.registered_tools.items()
            if meta is not service_metadata
        }
        tool_name = fit_tool_name(
            self.generate_tool_name(service_metadata),
            server_id=self.server_id,
            existing=taken,
        )
        tool_title = self.generate_tool_title(service_metadata)

        description = self.description_generator.generate_tool_description(
            service_metadata
        )

        layer_description = self._generate_layer_parameter_description(service_metadata)

        where_clause_params = (
            self.where_clause_generator.generate_where_clause_parameters(
                service_metadata
            )
        )

        annotations = ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        )

        # Derive capabilities from annotations for searchability
        capabilities = annotations.to_capabilities()

        tool_metadata = {
            "name": tool_name,
            "title": tool_title,
            "description": description,
            "annotations": annotations,
            "capabilities": capabilities,
            "parameters": {
                "layer": {
                    "description": layer_description,
                    "type": "integer",
                    "required": False,
                    "default": self._default_layer(service_metadata),
                },
                "location": {
                    "description": 'The location in a WKT string (Well-Known Text format). Example: "POLYGON((-122.5 37.5, -122.5 38.5, -121.5 38.5, -121.5 37.5, -122.5 37.5))". Defaults to the whole world when omitted.',
                    "type": "string",
                    "required": False,
                    "default": "POLYGON((-180 -90, 180 -90, 180 90, -180 90, -180 -90))",
                },
                "where_clause": {
                    "description": where_clause_params["where_clause"]["description"],
                    "type": "string",
                    "required": False,
                    "default": "1=1",
                },
            },
        }

        self.registered_tools[tool_name] = service_metadata

        return tool_metadata

    @staticmethod
    def _default_layer(service_metadata: ServiceMetadata) -> int:
        """The first layer a query can target.

        Layer ids are the service's own and a Group Layer cannot be queried, so
        the default is not simply 0: NWS Watches & Warnings has no layer 0.
        """
        return next(
            (
                layer.id
                for layer in service_metadata.layers
                if layer.type != "Group Layer"
            ),
            0,
        )

    def _generate_layer_parameter_description(
        self, service_metadata: ServiceMetadata
    ) -> str:
        """
        Generate description for the layer parameter.

        Args:
            service_metadata: Service metadata

        Returns:
            Layer parameter description
        """
        if not service_metadata.layers:
            return "The layer ID of the feature server."

        layer_list = []
        for layer in service_metadata.layers:
            layer_desc = f"ID {layer.id}: {layer.name}"
            if layer.geometry_type:
                geom_type = self._format_geometry_type(layer.geometry_type)
                layer_desc += f" ({geom_type})"
            layer_list.append(layer_desc)

        layers_text = "\n".join([f"  - {layer}" for layer in layer_list])

        return f"The layer ID of the feature server. Available layers:\n{layers_text}"

    def _format_geometry_type(self, geometry_type: str) -> str:
        """
        Format geometry type for display.

        Args:
            geometry_type: Raw geometry type from ArcGIS

        Returns:
            Formatted geometry type
        """
        geometry_mapping = {
            "esriGeometryPoint": "Point",
            "esriGeometryMultipoint": "Multipoint",
            "esriGeometryPolyline": "Line",
            "esriGeometryPolygon": "Polygon",
        }

        return geometry_mapping.get(
            geometry_type, geometry_type.replace("esriGeometry", "")
        )

    def get_service_metadata(self, tool_name: str) -> ServiceMetadata | None:
        """
        Get service metadata for a registered tool.

        Args:
            tool_name: Name of the tool

        Returns:
            Service metadata if tool is registered, None otherwise
        """
        return self.registered_tools.get(tool_name)

    def get_object_id_field(self, tool_name: str, layer: int) -> str | None:
        """Resolve the layer's identity column from discovery metadata.

        ArcGIS declares one field per layer as ``esriFieldTypeOID`` — the
        server-assigned object identity.  A ``GlobalID`` field is preferred
        when present since it is stable across services.  This is a lookup
        on already-fetched discovery metadata: a declaration, not a sniff.

        Args:
            tool_name: Name of the registered tool.
            layer: Layer ID within the service.

        Returns:
            The identity field name, or None when the layer is unknown
            or declares no identity field.
        """
        metadata = self.get_service_metadata(tool_name)
        if metadata is None:
            return None
        layer_info = next((li for li in metadata.layers if li.id == layer), None)
        if layer_info is None:
            return None
        for preferred in (FieldType.GLOBAL_ID, FieldType.OID):
            for field in layer_info.fields:
                if field.type == preferred:
                    return field.name
        return None

    def get_service_url(self, tool_name: str) -> str | None:
        """
        Get service URL for a registered tool.

        Args:
            tool_name: Name of the tool

        Returns:
            Service URL if tool is registered, None otherwise
        """
        metadata = self.get_service_metadata(tool_name)
        return str(metadata.service_info.url) if metadata else None

    def get_spatial_reference(self, tool_name: str) -> int:
        """
        Get spatial reference for a registered tool.

        Args:
            tool_name: Name of the tool

        Returns:
            Spatial reference WKID (or default if not found)
        """
        metadata = self.get_service_metadata(tool_name)
        if metadata and metadata.spatial_reference:
            return metadata.spatial_reference
        return self.default_spatial_reference

    def create_tool_registration_list(
        self, service_metadata_list: list[ServiceMetadata]
    ) -> list[dict[str, Any]]:
        """
        Create a list of tool registrations from multiple services.

        Args:
            service_metadata_list: List of service metadata from discovery

        Returns:
            List of tool metadata dictionaries ready for registration
        """
        tool_registrations = []

        for service_metadata in service_metadata_list:
            try:
                if not service_metadata.processed_successfully:
                    logger.warning(
                        f"Skipping service {service_metadata.service_info.name} "
                        f"due to processing error: {service_metadata.error}"
                    )
                    continue

                tool_metadata = self.generate_tool_metadata(service_metadata)
                tool_registrations.append(tool_metadata)

                logger.debug(
                    f"Generated tool metadata for {tool_metadata['name']} "
                    f"(service: {service_metadata.service_info.name})"
                )

            except Exception as e:
                logger.error(
                    f"Failed to generate tool metadata for service "
                    f"{service_metadata.service_info.name}: {e}"
                )
                continue

        logger.info(f"Generated {len(tool_registrations)} tool registrations")
        return tool_registrations

    def get_registration_summary(self) -> dict[str, Any]:
        """
        Get summary of registered tools.

        Returns:
            Dictionary with registration statistics
        """
        return {
            "total_tools": len(self.registered_tools),
            "tool_names": sorted(list(self.registered_tools.keys())),
            "services": [
                {
                    "tool_name": tool_name,
                    "service_name": metadata.service_info.name,
                    "service_url": str(metadata.service_info.url),
                    "layer_count": len(metadata.layers) if metadata.layers else 0,
                }
                for tool_name, metadata in self.registered_tools.items()
            ],
        }
