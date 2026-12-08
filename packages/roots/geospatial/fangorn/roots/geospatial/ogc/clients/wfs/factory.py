"""WFS client factory for version-specific client creation.

This module provides a factory pattern for creating the appropriate
WFS client based on the negotiated or configured version.
"""

from defusedxml import ElementTree as ET

from fangorn.heartwood.logging import logger
from fangorn.roots.geospatial.ogc.clients.http import OGCHTTPClient
from fangorn.roots.geospatial.ogc.clients.wfs.base import WFSClient
from fangorn.roots.geospatial.ogc.clients.wfs.v100 import WFS100Client
from fangorn.roots.geospatial.ogc.clients.wfs.v110 import WFS110Client
from fangorn.roots.geospatial.ogc.clients.wfs.v200 import WFS200Client
from fangorn.roots.geospatial.ogc.models.exceptions import WFSConnectionError
from fangorn.roots.geospatial.ogc.models.types import WFSVersion

# Version priority for negotiation (highest to lowest)
VERSION_PRIORITY = [
    WFSVersion.VERSION_2_0_0,
    WFSVersion.VERSION_1_1_0,
    WFSVersion.VERSION_1_0_0,
]

DEFAULT_VERSION = WFSVersion.VERSION_1_1_0


class WFSClientFactory:
    """Factory for creating version-specific WFS clients.

    Handles version negotiation and creates the appropriate client
    implementation based on the server's capabilities.

    Example:
        async with OGCHTTPClient() as http:
            client = await WFSClientFactory.create(
                url="http://wfs.example.com/ows",
                http_client=http,
            )
            layers = await client.get_layers()
    """

    @staticmethod
    async def create(
        url: str,
        http_client: OGCHTTPClient,
        version: WFSVersion | str | None = None,
        timeout: int = 60,
        default_srs: str = "EPSG:4326",
        supports_cql: bool = True,
        output_format_override: str | None = None,
    ) -> WFSClient:
        """Create a WFS client for the specified URL.

        If no version is specified, negotiates the highest supported version
        with the server (2.0.0 > 1.1.0 > 1.0.0).

        Args:
            url: WFS service URL.
            http_client: Shared HTTP client instance.
            version: Optional WFS version to use. If None, auto-negotiates.
            timeout: Request timeout in seconds.
            default_srs: Default spatial reference system.
            supports_cql: Whether the service supports CQL filters.
            output_format_override: Override for output format (skips auto-detection).

        Returns:
            Version-specific WFS client (WFS200Client or WFS1Client).

        Raises:
            WFSVersionError: If version negotiation fails.
            WFSConnectionError: If unable to connect to the WFS service.
        """
        if isinstance(version, str):
            version = WFSVersion(version)

        if version is not None:
            return WFSClientFactory._create_client(
                url=url,
                http_client=http_client,
                version=version,
                timeout=timeout,
                default_srs=default_srs,
                supports_cql=supports_cql,
                output_format_override=output_format_override,
            )

        negotiated_version = await WFSClientFactory._negotiate_version(
            url=url,
            http_client=http_client,
        )

        logger.info(
            "WFS version negotiated",
            url=url,
            version=negotiated_version.value,
        )

        return WFSClientFactory._create_client(
            url=url,
            http_client=http_client,
            version=negotiated_version,
            timeout=timeout,
            default_srs=default_srs,
            supports_cql=supports_cql,
            output_format_override=output_format_override,
        )

    @staticmethod
    def _create_client(
        url: str,
        http_client: OGCHTTPClient,
        version: WFSVersion,
        timeout: int,
        default_srs: str,
        supports_cql: bool,
        output_format_override: str | None = None,
    ) -> WFSClient:
        """Create a client for the specified version.

        Args:
            url: WFS service URL.
            http_client: Shared HTTP client instance.
            version: WFS version to use.
            timeout: Request timeout in seconds.
            default_srs: Default spatial reference system.
            supports_cql: Whether the service supports CQL filters.
            output_format_override: Override for output format (skips auto-detection).

        Returns:
            Version-specific WFS client that inherits from WFSClient ABC.
        """
        if version == WFSVersion.VERSION_2_0_0:
            return WFS200Client(
                url=url,
                http_client=http_client,
                timeout=timeout,
                default_srs=default_srs,
                supports_cql=supports_cql,
                output_format_override=output_format_override,
            )
        elif version == WFSVersion.VERSION_1_1_0:
            return WFS110Client(
                url=url,
                http_client=http_client,
                timeout=timeout,
                default_srs=default_srs,
                supports_cql=supports_cql,
                output_format_override=output_format_override,
            )
        else:
            return WFS100Client(
                url=url,
                http_client=http_client,
                timeout=timeout,
                default_srs=default_srs,
                supports_cql=supports_cql,
                output_format_override=output_format_override,
            )

    @staticmethod
    async def _negotiate_version(
        url: str,
        http_client: OGCHTTPClient,
    ) -> WFSVersion:
        """Negotiate the highest supported WFS version with the server.

        Sends a GetCapabilities request without a version to discover
        supported versions, then selects the highest priority version.

        Args:
            url: WFS service URL.
            http_client: HTTP client for making requests.

        Returns:
            The negotiated WFS version.

        Raises:
            WFSVersionError: If no supported version is found.
            WFSConnectionError: If unable to connect to the service.
        """
        params = {
            "service": "WFS",
            "request": "GetCapabilities",
        }

        try:
            response = await http_client.get(url, params=params)
            xml_content = response.content
        except WFSConnectionError as e:
            logger.error(
                "Failed to get capabilities for version negotiation",
                url=url,
                error=str(e),
            )
            raise

        supported_versions = WFSClientFactory._parse_supported_versions(xml_content)

        logger.debug(
            "WFS supported versions",
            url=url,
            versions=list(supported_versions),
        )

        for version in VERSION_PRIORITY:
            if version.value in supported_versions:
                return version

        detected_version = WFSClientFactory._detect_version_from_response(xml_content)
        if detected_version:
            return detected_version

        logger.warning(
            "No supported WFS versions found, using default",
            url=url,
            default=DEFAULT_VERSION.value,
        )
        return DEFAULT_VERSION

    @staticmethod
    def _parse_supported_versions(xml_content: bytes) -> set[str]:
        """Parse supported versions from GetCapabilities response.

        Args:
            xml_content: Raw XML response bytes.

        Returns:
            Set of supported version strings.
        """
        supported_versions: set[str] = set()

        try:
            root = ET.fromstring(xml_content)
        except ET.ParseError:
            logger.warning("Failed to parse GetCapabilities XML for version detection")
            return supported_versions

        # Look for AcceptVersions parameter in GetCapabilities operation
        for operation in root.iter():
            tag = (
                operation.tag.split("}")[-1] if "}" in operation.tag else operation.tag
            )

            if tag == "Operation" and operation.get("name") == "GetCapabilities":
                for param in operation.iter():
                    param_tag = (
                        param.tag.split("}")[-1] if "}" in param.tag else param.tag
                    )

                    if (
                        param_tag == "Parameter"
                        and param.get("name") == "AcceptVersions"
                    ):
                        for value in param.iter():
                            value_tag = (
                                value.tag.split("}")[-1]
                                if "}" in value.tag
                                else value.tag
                            )
                            if value_tag == "Value" and value.text:
                                supported_versions.add(value.text)

        # Also check for ServiceTypeVersion in ServiceIdentification
        for elem in root.iter():
            tag = elem.tag.split("}")[-1] if "}" in elem.tag else elem.tag
            if tag == "ServiceTypeVersion" and elem.text:
                supported_versions.add(elem.text)

        return supported_versions

    @staticmethod
    def _detect_version_from_response(xml_content: bytes) -> WFSVersion | None:
        """Detect WFS version from the capabilities response root element.

        Args:
            xml_content: Raw XML response bytes.

        Returns:
            Detected WFS version or None.
        """
        try:
            root = ET.fromstring(xml_content)
        except ET.ParseError:
            return None

        version_attr = root.get("version")
        if version_attr:
            try:
                return WFSVersion(version_attr)
            except ValueError:
                pass

        return None

    @staticmethod
    def create_for_version(
        url: str,
        http_client: OGCHTTPClient,
        version: WFSVersion,
        timeout: int = 60,
        default_srs: str = "EPSG:4326",
        supports_cql: bool = True,
        output_format_override: str | None = None,
    ) -> WFSClient:
        """Create a WFS client for a specific version without negotiation.

        Use this method when you already know the WFS version and want
        to skip the version negotiation step.

        Args:
            url: WFS service URL.
            http_client: Shared HTTP client instance.
            version: WFS version to use.
            timeout: Request timeout in seconds.
            default_srs: Default spatial reference system.
            supports_cql: Whether the service supports CQL filters.
            output_format_override: Override for output format (skips auto-detection).

        Returns:
            Version-specific WFS client that inherits from WFSClient ABC.
        """
        return WFSClientFactory._create_client(
            url=url,
            http_client=http_client,
            version=version,
            timeout=timeout,
            default_srs=default_srs,
            supports_cql=supports_cql,
            output_format_override=output_format_override,
        )
