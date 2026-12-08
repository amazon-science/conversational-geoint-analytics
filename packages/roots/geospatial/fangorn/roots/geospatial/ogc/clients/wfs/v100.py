"""WFS 1.0.0 client implementation.

This module provides a WFS client specifically for WFS 1.0.0 services,
handling version-specific parameters and XML structures.
"""

from typing import Any
from xml.etree.ElementTree import Element

from defusedxml import ElementTree as ET

from fangorn.roots.geospatial.ogc.clients.http import OGCHTTPClient
from fangorn.roots.geospatial.ogc.clients.wfs.base import WFSClient
from fangorn.roots.geospatial.ogc.clients.wfs.types import (
    WFS_100_NAMESPACES,
    WFSNamespaces,
)
from fangorn.roots.geospatial.ogc.models.types import (
    WFS_IDENTITY_MAP,
    WFSFeatureIdentity,
    WFSVersion,
)


class WFS100Client(WFSClient):
    """WFS 1.0.0 client implementation.

    Handles WFS 1.0.0 specific parameters and OGC filter namespace.
    WFS 1.0.0 uses simpler XML structures without OWS namespace.

    Inherits shared implementation from WFSClient ABC:
    - Common initialization of url, http_client, timeout, default_srs, supports_cql
    - Caching of capabilities and layers
    - get_capabilities() with caching
    - get_layers() converting cached dicts to LayerInfo objects
    - _parse_schema() for XSD parsing
    - get_layer_schema() fetching and parsing
    - get_service_metadata() construction

    Provides version-specific implementation for:
    - version property: Returns WFSVersion.VERSION_1_0_0
    - namespaces property: Returns WFS 1.0.0 namespace URIs
    - _parse_capabilities(): WFS 1.0.0 XML structure parsing
    - _parse_feature_type(): WFS 1.0.0 feature type extraction

    Args:
        url: WFS service URL.
        http_client: Shared HTTP client instance.
        timeout: Request timeout in seconds.
        default_srs: Default spatial reference system.
        supports_cql: Whether the service supports CQL filters.

    Example:
        async with OGCHTTPClient() as http:
            client = WFS100Client("http://wfs.example.com/ows", http)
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
        """Initialize the WFS 1.0.0 client.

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
            WFSVersion.VERSION_1_0_0
        """
        return WFSVersion.VERSION_1_0_0

    @property
    def namespaces(self) -> WFSNamespaces:
        """Return the WFS 1.0.0 namespace dictionary.

        Returns:
            Dictionary mapping namespace prefixes to WFS 1.0.0 URIs.
        """
        return WFS_100_NAMESPACES

    @property
    def feature_identity(self) -> WFSFeatureIdentity:
        """Return the WFS 1.0.0 feature identifier (the GML 2 ``fid`` attribute).

        Returns:
            The WFS 1.0.0 :class:`WFSFeatureIdentity` descriptor.
        """
        return WFS_IDENTITY_MAP[WFSVersion.VERSION_1_0_0]

    def _parse_capabilities(self, xml_content: bytes) -> dict:
        """Parse GetCapabilities XML response for WFS 1.0.0.

        WFS 1.0.0 uses simpler XML structures:
        - Service element (no OWS namespace)
        - Capability/Request structure for operations
        - FeatureTypeList for layers
        - LatLongBoundingBox for bounding boxes

        Output formats are extracted from:
        - Capability/Request/GetFeature/ResultFormat/*

        Args:
            xml_content: Raw XML response bytes.

        Returns:
            Parsed capabilities dictionary with keys:
            - version: str
            - title: str | None
            - abstract: str | None
            - operations: list[str]
            - layers: list[dict]
            - supports_paging: bool (always False for WFS 1.0.0)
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
            "supports_paging": False,  # WFS 1.0.0 doesn't support paging
            "output_formats": [],
        }

        # WFS 1.0.0 uses Service element (no OWS namespace)
        service = root.find("wfs:Service", self.namespaces)
        if service is None:
            service = root.find("Service")
        if service is not None:
            title_elem = service.find("Title")
            if title_elem is not None:
                capabilities["title"] = title_elem.text

            abstract_elem = service.find("Abstract")
            if abstract_elem is not None:
                capabilities["abstract"] = abstract_elem.text

        # WFS 1.0.0 uses Capability/Request structure
        capability = root.find("wfs:Capability", self.namespaces)
        if capability is None:
            capability = root.find("Capability")
        if capability is not None:
            request = capability.find("wfs:Request", self.namespaces)
            if request is None:
                request = capability.find("Request")
            if request is not None:
                for child in request:
                    tag = child.tag.split("}")[-1] if "}" in child.tag else child.tag
                    capabilities["operations"].append(tag)

                    if tag == "GetFeature":
                        output_formats = self._parse_output_formats(child)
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

        return capabilities

    def _parse_output_formats(self, get_feature_elem: Element) -> list[str]:
        """Parse output formats from a GetFeature element.

        WFS 1.0.0 advertises output formats in:
        - GetFeature/ResultFormat/* (element names are format names)

        Args:
            get_feature_elem: The GetFeature XML element.

        Returns:
            List of supported output format strings.
        """
        output_formats: list[str] = []

        result_format = get_feature_elem.find("ResultFormat")
        if result_format is not None:
            for child in result_format:
                # Element names are the format names (e.g., <GML2/>, <JSON/>)
                tag = child.tag.split("}")[-1] if "}" in child.tag else child.tag
                output_formats.append(tag)

        return output_formats

    def _parse_feature_type(self, feature_type: Element) -> dict | None:
        """Parse a single FeatureType element for WFS 1.0.0.

        WFS 1.0.0 uses:
        - Name, Title, Abstract elements
        - SRS element for coordinate reference system
        - LatLongBoundingBox with minx, miny, maxx, maxy attributes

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

        # SRS (WFS 1.0.0 uses SRS element)
        srs_elem = feature_type.find("wfs:SRS", self.namespaces)
        if srs_elem is None:
            srs_elem = feature_type.find("SRS")
        if srs_elem is not None:
            layer["crs"] = srs_elem.text

        # WFS 1.0.0 uses LatLongBoundingBox
        bbox = feature_type.find("wfs:LatLongBoundingBox", self.namespaces)
        if bbox is None:
            bbox = feature_type.find("LatLongBoundingBox")
        if bbox is not None:
            try:
                layer["bbox_wgs84"] = [
                    float(bbox.get("minx", 0)),
                    float(bbox.get("miny", 0)),
                    float(bbox.get("maxx", 0)),
                    float(bbox.get("maxy", 0)),
                ]
            except (ValueError, TypeError):
                pass

        return layer
