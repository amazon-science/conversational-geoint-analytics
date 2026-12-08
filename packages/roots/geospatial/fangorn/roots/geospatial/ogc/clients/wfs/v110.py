"""WFS 1.1.0 client implementation.

This module provides a WFS client specifically for WFS 1.1.0 services,
handling version-specific parameters and OWS namespace structures.
"""

from typing import Any
from xml.etree.ElementTree import Element

from defusedxml import ElementTree as ET

from fangorn.roots.geospatial.ogc.clients.http import OGCHTTPClient
from fangorn.roots.geospatial.ogc.clients.wfs.base import WFSClient
from fangorn.roots.geospatial.ogc.clients.wfs.types import (
    WFS_110_NAMESPACES,
    WFSNamespaces,
)
from fangorn.roots.geospatial.ogc.models.types import (
    WFS_IDENTITY_MAP,
    WFSFeatureIdentity,
    WFSVersion,
)


class WFS110Client(WFSClient):
    """WFS 1.1.0 client implementation.

    Handles WFS 1.1.0 specific parameters and OGC filter namespace.
    WFS 1.1.0 introduces OWS namespace for service metadata.

    Inherits shared implementation from WFSClient ABC:
    - Common initialization of url, http_client, timeout, default_srs, supports_cql
    - Caching of capabilities and layers
    - get_capabilities() with caching
    - get_layers() converting cached dicts to LayerInfo objects
    - _parse_schema() for XSD parsing
    - get_layer_schema() fetching and parsing
    - get_service_metadata() construction

    Provides version-specific implementation for:
    - version property: Returns WFSVersion.VERSION_1_1_0
    - namespaces property: Returns WFS 1.1.0 namespace URIs
    - _parse_capabilities(): WFS 1.1.0 XML structure parsing with OWS namespace
    - _parse_feature_type(): WFS 1.1.0 feature type extraction

    Args:
        url: WFS service URL.
        http_client: Shared HTTP client instance.
        timeout: Request timeout in seconds.
        default_srs: Default spatial reference system.
        supports_cql: Whether the service supports CQL filters.

    Example:
        async with OGCHTTPClient() as http:
            client = WFS110Client("http://wfs.example.com/ows", http)
            layers = await client.get_layers()
    """

    def __init__(
        self,
        url: str,
        http_client: OGCHTTPClient,
        timeout: int = 60,
        default_srs: str = "EPSG:4326",
        supports_cql: bool = True,
        output_format_override: str | None = None,
    ):
        """Initialize the WFS 1.1.0 client.

        Args:
            url: WFS service URL.
            http_client: Shared HTTP client instance.
            timeout: Request timeout in seconds.
            default_srs: Default spatial reference system.
            supports_cql: Whether the service supports CQL filters.
            output_format_override: Override for output format (skips auto-detection).
        """
        super().__init__(
            url=url,
            http_client=http_client,
            timeout=timeout,
            default_srs=default_srs,
            supports_cql=supports_cql,
            output_format_override=output_format_override,
        )

    @property
    def version(self) -> WFSVersion:
        """Return the WFS version this client supports.

        Returns:
            WFSVersion.VERSION_1_1_0
        """
        return WFSVersion.VERSION_1_1_0

    @property
    def namespaces(self) -> WFSNamespaces:
        """Return the WFS 1.1.0 namespace dictionary.

        Returns:
            Dictionary mapping namespace prefixes to WFS 1.1.0 URIs.
        """
        return WFS_110_NAMESPACES

    @property
    def feature_identity(self) -> WFSFeatureIdentity:
        """Return the WFS 1.1.0 feature identifier (GML 3.1 ``gml:id``).

        Returns:
            The WFS 1.1.0 :class:`WFSFeatureIdentity` descriptor.
        """
        return WFS_IDENTITY_MAP[WFSVersion.VERSION_1_1_0]

    def _parse_capabilities(self, xml_content: bytes) -> dict:
        """Parse GetCapabilities XML response for WFS 1.1.0.

        WFS 1.1.0 uses OWS namespace for service metadata:
        - ows:ServiceIdentification for title/abstract
        - ows:OperationsMetadata for operations
        - wfs:FeatureTypeList for layers
        - ows:WGS84BoundingBox for bounding boxes

        Output formats are extracted from:
        - ows:OperationsMetadata/ows:Operation[@name='GetFeature']/ows:Parameter[@name='outputFormat']

        Args:
            xml_content: Raw XML response bytes.

        Returns:
            Parsed capabilities dictionary with keys:
            - version: str
            - title: str | None
            - abstract: str | None
            - operations: list[str]
            - layers: list[dict]
            - supports_paging: bool (limited support in WFS 1.1.0)
            - output_formats: list[str]
        """
        root = ET.fromstring(xml_content)

        version = root.get("version")

        capabilities: dict[str, Any] = {
            "version": version,
            "title": None,
            "abstract": None,
            "operations": [],
            "layers": [],
            "supports_paging": False,  # WFS 1.1.0 has limited paging support
            "output_formats": [],
        }

        # WFS 1.1.0 uses OWS ServiceIdentification
        service_id = root.find("ows:ServiceIdentification", self.namespaces)
        if service_id is not None:
            title_elem = service_id.find("ows:Title", self.namespaces)
            if title_elem is not None:
                capabilities["title"] = title_elem.text

            abstract_elem = service_id.find("ows:Abstract", self.namespaces)
            if abstract_elem is not None:
                capabilities["abstract"] = abstract_elem.text

        ops_metadata = root.find("ows:OperationsMetadata", self.namespaces)
        if ops_metadata is not None:
            for operation in ops_metadata.findall("ows:Operation", self.namespaces):
                op_name = operation.get("name")
                if op_name:
                    capabilities["operations"].append(op_name)

                if op_name == "GetFeature":
                    output_formats = self._parse_output_formats(operation)
                    capabilities["output_formats"] = output_formats

        feature_type_list = root.find("wfs:FeatureTypeList", self.namespaces)
        if feature_type_list is None:
            feature_type_list = root.find("FeatureTypeList")

        if feature_type_list is not None:
            for feature_type in feature_type_list.findall(
                "wfs:FeatureType", self.namespaces
            ):
                layer_info = self._parse_feature_type(feature_type)
                if layer_info:
                    capabilities["layers"].append(layer_info)

            # Try without namespace prefix
            if not capabilities["layers"]:
                for feature_type in feature_type_list.findall("FeatureType"):
                    layer_info = self._parse_feature_type(feature_type)
                    if layer_info:
                        capabilities["layers"].append(layer_info)

        capabilities["spatial_operators"] = self._parse_spatial_operators(root)

        return capabilities

    def _parse_output_formats(self, operation: Element) -> list[str]:
        """Parse output formats from a GetFeature operation element.

        WFS 1.1.0 advertises output formats in:
        - ows:Parameter[@name='outputFormat']/ows:Value

        Args:
            operation: The GetFeature operation XML element.

        Returns:
            List of supported output format strings.
        """
        output_formats: list[str] = []

        for param in operation.findall("ows:Parameter", self.namespaces):
            if param.get("name") == "outputFormat":
                for value in param.findall("ows:Value", self.namespaces):
                    if value.text:
                        output_formats.append(value.text)

        return output_formats

    def _parse_feature_type(self, feature_type: Element) -> dict | None:
        """Parse a single FeatureType element for WFS 1.1.0.

        WFS 1.1.0 uses:
        - wfs:Name, wfs:Title, wfs:Abstract elements
        - wfs:DefaultSRS for coordinate reference system
        - wfs:OtherSRS for additional CRS options
        - ows:WGS84BoundingBox with LowerCorner/UpperCorner

        Args:
            feature_type: XML element for the feature type.

        Returns:
            Dictionary with layer information or None if invalid.
        """
        name_elem = feature_type.find("wfs:Name", self.namespaces)
        if name_elem is None:
            name_elem = feature_type.find("Name")

        if name_elem is None or not name_elem.text:
            return None

        layer: dict[str, Any] = {
            "typename": name_elem.text,
            "title": None,
            "abstract": None,
            "crs": None,
            "crs_options": [],
            "bbox_wgs84": None,
        }

        title_elem = feature_type.find("wfs:Title", self.namespaces)
        if title_elem is None:
            title_elem = feature_type.find("Title")
        if title_elem is not None:
            layer["title"] = title_elem.text

        abstract_elem = feature_type.find("wfs:Abstract", self.namespaces)
        if abstract_elem is None:
            abstract_elem = feature_type.find("Abstract")
        if abstract_elem is not None:
            layer["abstract"] = abstract_elem.text

        # DefaultSRS (WFS 1.1.0 uses DefaultSRS)
        default_srs = feature_type.find("wfs:DefaultSRS", self.namespaces)
        if default_srs is None:
            default_srs = feature_type.find("DefaultSRS")
        if default_srs is not None:
            layer["crs"] = default_srs.text

        # OtherSRS options
        for other_srs in feature_type.findall("wfs:OtherSRS", self.namespaces):
            if other_srs.text:
                layer["crs_options"].append(other_srs.text)

        # WGS84BoundingBox (OWS namespace)
        bbox = feature_type.find("ows:WGS84BoundingBox", self.namespaces)
        if bbox is not None:
            lower = bbox.find("ows:LowerCorner", self.namespaces)
            upper = bbox.find("ows:UpperCorner", self.namespaces)
            if lower is not None and upper is not None and lower.text and upper.text:
                try:
                    lower_coords = [float(x) for x in lower.text.split()]
                    upper_coords = [float(x) for x in upper.text.split()]
                    layer["bbox_wgs84"] = [
                        lower_coords[0],
                        lower_coords[1],
                        upper_coords[0],
                        upper_coords[1],
                    ]
                except (ValueError, IndexError):
                    pass

        return layer
