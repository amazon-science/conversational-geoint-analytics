import re
from urllib.parse import urlparse

from lxml import etree
from pyproj import CRS

from fangorn.heartwood.logging import logger
from fangorn.roots.geospatial.esri.models.discovery import (
    ServiceMetadata,
)


def _strip_html(text: str) -> str:
    """Strip HTML tags and collapse whitespace to plain text."""
    try:
        doc = etree.fromstring(f"<root>{text}</root>", parser=etree.HTMLParser())
        plain = etree.tostring(doc, method="text", encoding="unicode") or ""
        return re.sub(r"\s+", " ", plain).strip()
    except Exception:
        return re.sub(r"<[^>]+>", "", text).strip()


class ToolDescriptionGenerator:
    """
    Generates descriptive tool documentation based on service metadata.

    Creates helpful descriptions that explain service purpose and data types,
    including layer information and data source details in descriptions.
    """

    def __init__(self):
        pass

    def generate_tool_description(self, metadata: ServiceMetadata) -> str:
        """
        Generate comprehensive tool description from service metadata.

        Args:
            metadata: Complete service metadata

        Returns:
            Formatted tool description string
        """
        try:
            description_parts = []

            service_name = self._format_service_name(metadata.service_info.name)
            description_parts.append(
                f"Query data from the {service_name} Feature Service."
            )

            if (
                metadata.service_response
                and metadata.service_response.service_description
            ):
                service_desc = _strip_html(
                    metadata.service_response.service_description
                )
                if service_desc and service_desc != service_name:
                    description_parts.append(f"\n\nService Description: {service_desc}")

            layer_info = self._generate_layer_information(metadata)
            if layer_info:
                description_parts.append(f"\n\nAvailable Layers:\n{layer_info}")

            if metadata.spatial_reference:
                description_parts.append(
                    f"\n\nSpatial Reference: {repr(CRS(metadata.spatial_reference))}"
                )

            if metadata.capabilities:
                capabilities_info = self._format_capabilities(metadata.capabilities)
                description_parts.append(
                    f"\n\nSupported Operations: {capabilities_info}"
                )

            source_info = self._generate_source_information(metadata)
            if source_info:
                description_parts.append(f"\n\n{source_info}")

            return "".join(description_parts)

        except Exception as e:
            logger.warning(
                f"Error generating tool description for {metadata.service_info.name}: {e}"
            )
            return f"Query data from {metadata.service_info.name} Feature Service"

    def _format_service_name(self, service_name: str) -> str:
        """Format service name for display in description."""
        cleaned = service_name.replace("_", " ").replace("-", " ")
        cleaned = re.sub(r"\s+", " ", cleaned).strip()

        suffixes_to_remove = [
            "FeatureServer",
            "MapServer",
            "Feature Server",
            "Map Server",
        ]
        for suffix in suffixes_to_remove:
            if cleaned.endswith(suffix):
                cleaned = cleaned[: -len(suffix)].strip()

        return cleaned.title() if cleaned else service_name

    def _generate_layer_information(self, metadata: ServiceMetadata) -> str | None:
        """Generate formatted layer information for the description."""
        if not metadata.layers:
            return None

        layer_descriptions = []

        for layer in metadata.layers:
            layer_desc = f"- {layer.name} (ID: {layer.id})"

            if layer.geometry_type:
                geom_type = self._format_geometry_type(layer.geometry_type)
                layer_desc += f" - {geom_type} features"

            if layer.fields:
                layer_desc += f" with {len(layer.fields)} attributes"

            layer_descriptions.append(layer_desc)

        return "\n".join(layer_descriptions)

    def _format_geometry_type(self, geometry_type: str) -> str:
        """Format geometry type for display."""
        geometry_mapping = {
            "esriGeometryPoint": "Point",
            "esriGeometryMultipoint": "Multipoint",
            "esriGeometryPolyline": "Line",
            "esriGeometryPolygon": "Polygon",
        }

        return geometry_mapping.get(
            geometry_type, geometry_type.replace("esriGeometry", "")
        )

    def _format_capabilities(self, capabilities: list[str]) -> str:
        """Format service capabilities for display."""
        if not capabilities:
            return "Query"

        formatted_caps = []
        for cap in capabilities:
            cap_clean = cap.strip()
            if cap_clean:
                formatted_caps.append(cap_clean)

        return ", ".join(formatted_caps)

    def _generate_source_information(self, metadata: ServiceMetadata) -> str | None:
        """Generate data source information for the description."""
        source_parts = []

        try:
            parsed_url = urlparse(str(metadata.service_info.url))
            domain = parsed_url.netloc

            if domain:
                if "arcgis.com" in domain:
                    source_parts.append("Data Source: Esri ArcGIS Online")
                elif "arcgisonline.com" in domain:
                    source_parts.append("Data Source: Esri ArcGIS Online")
                else:
                    source_parts.append(f"Data Source: {domain}")
        except Exception:
            pass

        if (
            metadata.service_response
            and hasattr(metadata.service_response, "copyright_text")
            and metadata.service_response.copyright_text
        ):
            copyright_text = _strip_html(metadata.service_response.copyright_text)
            if copyright_text:
                source_parts.append(f"Copyright: {copyright_text}")

        return "\n".join(source_parts) if source_parts else None
