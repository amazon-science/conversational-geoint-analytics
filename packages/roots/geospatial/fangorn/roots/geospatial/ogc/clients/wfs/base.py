"""WFS client abstract base class with shared implementation.

This module defines the abstract base class that all WFS version-specific
clients must inherit from, providing shared implementation for common
functionality while requiring version-specific behavior through abstract methods.
"""

import asyncio
import re
from abc import ABC, abstractmethod
from typing import Any

import httpx
from defusedxml import ElementTree as ET

from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.heartwood.logging import logger
from fangorn.roots.core.geometry import bbox_to_wkt
from fangorn.roots.geospatial.common.xml import xml_escape
from fangorn.roots.geospatial.ogc.clients.http import OGCHTTPClient
from fangorn.roots.geospatial.ogc.clients.wfs.types import XSD_NS, WFSNamespaces
from fangorn.roots.geospatial.ogc.filters import XMLFilterBuilder
from fangorn.roots.geospatial.ogc.filters.xml import FES_FILTER_NS, OGC_FILTER_NS
from fangorn.roots.geospatial.ogc.models.discovery import (
    LayerInfo,
    ServiceMetadata,
    WFSLayerSchema,
)
from fangorn.roots.geospatial.ogc.models.exceptions import (
    LayerNotFoundError,
    WFSConnectionError,
)
from fangorn.roots.geospatial.ogc.models.types import (
    PREFERRED_OUTPUT_FORMATS,
    SpatialFilterFunction,
    WFSFeatureIdentity,
    WFSVersion,
)

# Mapping from WFS version to the XML namespace prefix used for
# Filter_Capabilities.  v1.x uses the OGC filter namespace ("ogc"),
# while v2.0 uses the FES namespace ("fes").
_FILTER_NS_PREFIX: dict[str, str] = {
    "1.0.0": "ogc",
    "1.1.0": "ogc",
    "2.0.0": "fes",
}

# WFS 2.0 reports a hits count as numberMatched; 1.x as numberOfFeatures.
_HITS_PATTERN = re.compile(r'number(?:Matched|OfFeatures)="(\d+)"')

# GetFeature parameters a hits count must not carry: a page bound or offset
# would count the page, a format override can turn the count into features,
# and a sort costs the server work for nothing.
_NOT_COUNTED_PARAMS = ("startIndex", "outputFormat", "sortBy")

# Always false and names no column, so it is valid against any schema.
_CQL_PROBE = "1=0"

# Fraction of each axis trimmed off an advertised extent before probing with it.
_EXTENT_PROBE_INSET = 0.01


def _inset_extent_wkt(bbox_wgs84: list[float] | None) -> str | None:
    """A slightly shrunken ``[minx, miny, maxx, maxy]`` extent as WKT, or None.

    Servers can reject a filter that lands exactly on the poles or the
    antimeridian, and an advertised extent often sits precisely there. Returns
    None for an extent that cannot be probed with — absent, not four corners,
    or degenerate.
    """
    if not bbox_wgs84 or len(bbox_wgs84) != 4:
        return None
    minx, miny, maxx, maxy = bbox_wgs84
    if maxx <= minx or maxy <= miny:
        return None
    margin_x = (maxx - minx) * _EXTENT_PROBE_INSET
    margin_y = (maxy - miny) * _EXTENT_PROBE_INSET
    return bbox_to_wkt([
        minx + margin_x,
        miny + margin_y,
        maxx - margin_x,
        maxy - margin_y,
    ])


class WFSClient(ABC):
    """Abstract base class for WFS version-specific clients.

    Provides shared implementation for common WFS operations while requiring
    subclasses to implement version-specific behavior through abstract methods.

    The ABC handles:
    - Common initialization of url, http_client, timeout, default_srs, supports_cql
    - Caching of capabilities and layers
    - Shared get_capabilities() with caching and delegation to abstract parsing
    - Shared get_layers() converting cached dicts to LayerInfo objects
    - Shared _parse_schema() for XSD parsing
    - Shared get_layer_schema() fetching and parsing
    - Shared get_service_metadata() construction

    Subclasses must implement:
    - version property: Returns WFSVersion enum
    - namespaces property: Returns version-specific namespace dict
    - _parse_capabilities(): Version-specific XML parsing
    - _parse_feature_type(): Version-specific feature type extraction

    Args:
        url: WFS service URL.
        http_client: Shared HTTP client instance.
        timeout: Request timeout in seconds.
        default_srs: Default spatial reference system.
        supports_cql: Whether the service supports CQL filters.

    Example:
        class WFS200Client(WFSClient):
            @property
            def version(self) -> WFSVersion:
                return WFSVersion.VERSION_2_0_0
            ...
    """

    def __init__(
        self,
        url: str,
        http_client: OGCHTTPClient,
        timeout: int = int(TIMEOUTS.external_operation),
        default_srs: str = "EPSG:4326",
        supports_cql: bool = True,
        output_format_override: str | None = None,
    ):
        """Initialize the WFS client with common attributes.

        Args:
            url: WFS service URL.
            http_client: Shared HTTP client instance.
            timeout: Request timeout in seconds.
            default_srs: Default spatial reference system.
            supports_cql: Whether the service supports CQL filters.
            output_format_override: Override for output format (skips auto-detection).
        """
        self._url = url
        self._http_client = http_client
        self._timeout = timeout
        self._default_srs = default_srs
        self._supports_cql = supports_cql
        self._output_format_override = output_format_override
        self._detected_output_format: str | None = None
        self._capabilities_cache: dict | None = None
        self._layers_cache: list[LayerInfo] | None = None
        self._spatial_operators: list[str] = []
        # None until measured — see applies_cql / uses_lat_first_filters. One
        # client is shared across every tool call, so each measurement is taken
        # under its own lock: without one, N concurrent first queries each run
        # the probes, and whichever finishes last decides for the rest.
        self._cql_applied: bool | None = None
        self._cql_probe_lock = asyncio.Lock()
        self._filter_axis_lat_first: bool | None = None
        self._filter_axis_probe_lock = asyncio.Lock()

    @property
    def url(self) -> str:
        """Return the WFS service URL.

        Returns:
            The base URL of the WFS service.
        """
        return self._url

    @property
    def default_srs(self) -> str:
        """Return the default spatial reference system."""
        return self._default_srs

    @property
    def supports_cql(self) -> bool:
        """Whether the service supports CQL filters."""
        return self._supports_cql

    @property
    def typename_param(self) -> str:
        """The GetFeature parameter naming the layer, which WFS 2.0 pluralised."""
        return "typenames" if self.version == WFSVersion.VERSION_2_0_0 else "typename"

    @property
    def count_param(self) -> str:
        """The GetFeature parameter capping the row count, renamed in WFS 2.0."""
        return "count" if self.version == WFSVersion.VERSION_2_0_0 else "maxFeatures"

    @property
    def _wfs_namespace(self) -> str:
        """The WFS XML namespace, read from this version's own namespace map."""
        return self.namespaces["wfs"]

    @property
    def _query_typename_attribute(self) -> str:
        """``wfs:Query``'s layer attribute — also pluralised in 2.0."""
        return "typeNames" if self.version == WFSVersion.VERSION_2_0_0 else "typeName"

    @property
    def output_format(self) -> str:
        """Return the output format to use for GetFeature requests.

        Priority:
        1. Override from config (if set)
        2. Auto-detected from GetCapabilities
        3. Default fallback (application/json)

        Returns:
            Output format string for GetFeature requests.
        """
        if self._output_format_override:
            return self._output_format_override
        if self._detected_output_format:
            return self._detected_output_format
        return "application/json"

    def _select_best_output_format(self, available_formats: list[str]) -> str | None:
        """Select the best output format from available options.

        Matches against PREFERRED_OUTPUT_FORMATS in order of preference.
        Matching is case-insensitive.

        Args:
            available_formats: List of output formats from GetCapabilities.

        Returns:
            Best matching format or None if no match found.
        """
        if not available_formats:
            return None

        normalized_available = {fmt.upper(): fmt for fmt in available_formats}

        for preferred in PREFERRED_OUTPUT_FORMATS:
            if preferred.upper() in normalized_available:
                # Return the original case from the server
                return normalized_available[preferred.upper()]

        return None

    @property
    @abstractmethod
    def version(self) -> WFSVersion:
        """Return the WFS version this client supports.

        Returns:
            The WFS version enum value (1.0.0, 1.1.0, or 2.0.0).
        """
        ...

    @property
    @abstractmethod
    def namespaces(self) -> WFSNamespaces:
        """Return the version-specific namespace dictionary.

        Returns:
            Dictionary mapping namespace prefixes to URIs.
        """
        ...

    @property
    @abstractmethod
    def feature_identity(self) -> WFSFeatureIdentity:
        """Return the feature identifier this WFS version publishes.

        Version-specific per the WFS/GML spec: the ``fid`` attribute for
        WFS 1.0.0 (GML 2), ``gml:id`` for WFS 1.1.0/2.0.0 (GML 3.1/3.2).

        Returns:
            The :class:`WFSFeatureIdentity` descriptor for this version.
        """
        ...

    async def applies_cql(self, typename: str) -> bool:
        """Whether this server actually APPLIES cql_filter, measured not assumed.

        ``CQL_FILTER`` is a vendor extension that servers do not advertise, so
        the capabilities document cannot distinguish a server that honours it
        from one that accepts and silently ignores it — returning the whole
        layer with HTTP 200 while the caller believes it holds a filtered
        result. So the server is asked instead: an always-false predicate that
        names no column must match nothing on any engine that parses it, and
        matches everything on one that never looked.

        Measurement only ever turns support OFF, so an operator who disabled CQL
        keeps that choice, and an inconclusive probe leaves the configured value
        alone rather than degrading a working endpoint. An outcome the probe
        could reach is cached for the client's lifetime, so an unhealthy
        endpoint is probed once; the one case left uncached is a layer that is
        empty either way, which measures nothing about the server.

        Not probed at all on WFS 1.0.0 — see :meth:`_can_probe`.
        """
        if not self._supports_cql:
            return False
        if not self._can_probe("CQL_FILTER"):
            return True
        if self._cql_applied is not None:
            return self._cql_applied

        async with self._cql_probe_lock:
            if self._cql_applied is not None:
                return self._cql_applied
            return await self._measure_cql_applied(typename)

    async def _measure_cql_applied(self, typename: str) -> bool:
        """Run the CQL probe pair and record what it proves, if anything."""
        base = {self.typename_param: typename}
        try:
            unfiltered = await self._probe_hits(base)
            filtered = await self._probe_hits({**base, "cql_filter": _CQL_PROBE})
        except Exception as exc:  # noqa: BLE001 — a probe quirk must not fail the query
            logger.warning(
                "WFS CQL_FILTER probe failed; assuming the endpoint applies CQL",
                url=self._url,
                error=str(exc),
            )
            self._cql_applied = True
            return True

        if unfiltered == 0:
            # An empty layer matches nothing with or without the filter, so a
            # zero result proves only that the layer is empty. Caching it would
            # let one empty layer declare CQL working for every other layer on
            # the service, which is the wrong answer this probe exists to stop,
            # so the outcome is left unmeasured and the next layer probes again.
            logger.info(
                "WFS CQL_FILTER probe was inconclusive: the probed layer is "
                "empty, so an always-false filter changes nothing either way. "
                "Leaving CQL support unmeasured; the next layer re-probes",
                url=self._url,
                typename=typename,
            )
            return True
        if filtered == 0:
            self._cql_applied = True
            return True
        if unfiltered is None or filtered is None or filtered != unfiltered:
            logger.warning(
                "WFS CQL_FILTER probe was inconclusive; assuming the endpoint "
                "applies CQL",
                url=self._url,
                unfiltered=unfiltered,
                filtered=filtered,
            )
            self._cql_applied = True
            return True

        logger.info(
            "WFS endpoint accepts CQL_FILTER but does not apply it (an "
            "always-false filter still matched every feature); filtering "
            "will use the standard XML filter instead",
            url=self._url,
            layer_total=unfiltered,
        )
        self._cql_applied = False
        return False

    def _can_probe(self, what: str) -> bool:
        """Whether this version can be probed cheaply, measured by a hits count.

        Both probes ask for ``resultType=hits``, which WFS 1.1.0 introduced
        along with the ``numberOfFeatures`` attribute they read. A 1.0.0 server
        has neither: it ignores the unknown parameter and answers with the whole
        layer, so each probe would download the layer in full, report nothing
        readable, and conclude only "inconclusive" — paying a request that can
        exceed the gateway timeout to learn nothing. So 1.0.0 is left on its
        configured default, which an operator can still turn off explicitly.
        """
        if self.version != WFSVersion.VERSION_1_0_0:
            return True
        logger.debug(
            "WFS 1.0.0 has no resultType=hits, so the probe cannot run without "
            "downloading the whole layer; leaving the configured default",
            url=self._url,
            probe=what,
        )
        return False

    async def _probe_hits(self, params: dict) -> int | None:
        """The match count for a hits-only GetFeature, or None if unreported.

        ``resultType=hits`` returns counts and no features, so a probe costs a
        few hundred bytes.
        """
        response = await self._get_feature_response({
            "service": "WFS",
            "version": self.version.value,
            "request": "GetFeature",
            "resulttype": "hits",
            **params,
        })
        match = _HITS_PATTERN.search(response.text)
        return int(match.group(1)) if match else None

    async def uses_lat_first_filters(
        self, typename: str, geometry_property: str, bbox_wgs84: list[float] | None
    ) -> bool:
        """Whether this server reads filter coordinates latitude-first.

        WFS 2.0 says a URN-form CRS uses the CRS's own axis order — latitude
        first for EPSG:4326 — while the short ``EPSG:4326`` form is lon/lat.
        Servers implement this inconsistently, and a wrong guess can fail loudly
        (HTTP 400) or silently (zero features, HTTP 200), so the order is
        measured per endpoint rather than assumed.

        The capabilities document publishes each layer's own WGS84 extent, and a
        filter covering that extent has to match something. Send that box both
        ways once and keep the order that finds features. Cached for the
        client's lifetime; where the probe cannot decide — no advertised extent,
        a failed request, a WFS 1.0.0 endpoint (see :meth:`_can_probe`), or
        neither order matching — the spec-compliant lon/lat default stands.
        """
        if not self._can_probe("filter-axis"):
            return False
        if self._filter_axis_lat_first is not None:
            return self._filter_axis_lat_first

        async with self._filter_axis_probe_lock:
            if self._filter_axis_lat_first is not None:
                return self._filter_axis_lat_first
            return await self._measure_filter_axis(
                typename, geometry_property, bbox_wgs84
            )

    async def _measure_filter_axis(
        self, typename: str, geometry_property: str, bbox_wgs84: list[float] | None
    ) -> bool:
        """Run the axis-order probe pair and record which order found features."""
        extent_wkt = _inset_extent_wkt(bbox_wgs84)
        if extent_wkt is None:
            return False

        try:
            if await self._probe_axis_hits(
                typename, geometry_property, extent_wkt, False
            ):
                self._filter_axis_lat_first = False
                return False
            if await self._probe_axis_hits(
                typename, geometry_property, extent_wkt, True
            ):
                logger.info(
                    "WFS endpoint reads filter geometry latitude-first; filter "
                    "coordinates will be flipped for this endpoint",
                    url=self._url,
                )
                self._filter_axis_lat_first = True
                return True
        except Exception as exc:  # noqa: BLE001 — a probe quirk must not fail the query
            logger.warning(
                "WFS filter-axis probe failed; assuming lon/lat order",
                url=self._url,
                error=str(exc),
            )
            self._filter_axis_lat_first = False
            return False

        logger.warning(
            "WFS filter-axis probe was inconclusive (neither order matched "
            "features); assuming lon/lat order",
            url=self._url,
        )
        self._filter_axis_lat_first = False
        return False

    async def _probe_axis_hits(
        self,
        typename: str,
        geometry_property: str,
        extent_wkt: str,
        lat_first: bool,
    ) -> bool:
        """Whether an extent-sized filter in this axis order matches anything.

        Encodes through the same :class:`XMLFilterBuilder` a real query uses, so
        what the probe measures is what the query will send.
        """
        builder = XMLFilterBuilder(wfs_version=self.version, lat_first=lat_first)
        spatial = builder.build_spatial_filter(
            geometry_wkt=extent_wkt,
            geometry_property=geometry_property,
            function=SpatialFilterFunction.INTERSECTS,
        )
        hits = await self._probe_hits({
            self.typename_param: typename,
            "filter": builder.wrap_in_filter(spatial),
        })
        return hits is not None and hits > 0

    async def get_capabilities(self) -> dict:
        """Fetch and parse GetCapabilities response.

        Retrieves the service capabilities document from the WFS server,
        which describes supported operations, versions, and available layers.
        Results are cached for subsequent calls.

        Also auto-detects the best output format from supported formats
        advertised in the capabilities document.

        Returns:
            Parsed capabilities as a dictionary containing service metadata,
            supported operations, and feature type information.

        Raises:
            WFSConnectionError: If the request to the WFS service fails.
        """
        if self._capabilities_cache is not None:
            return self._capabilities_cache

        params = {
            "service": "WFS",
            "version": self.version.value,
            "request": "GetCapabilities",
        }

        response = await self._http_client.get(self._url, params=params)
        xml_content = response.content

        capabilities = self._parse_capabilities(xml_content)
        self._capabilities_cache = capabilities

        output_formats = capabilities.get("output_formats", [])
        if output_formats and not self._output_format_override:
            detected = self._select_best_output_format(output_formats)
            if detected:
                self._detected_output_format = detected
                logger.info(
                    "Auto-detected output format",
                    url=self._url,
                    format=detected,
                    available=output_formats[:5],  # Log first 5 for brevity
                )
            else:
                logger.warning(
                    "No preferred output format found, using default",
                    url=self._url,
                    available=output_formats[:5],
                )

        # Filter_Capabilities covers the standard operators only, so it must not
        # drive supports_cql — CQL_FILTER is an unadvertised vendor extension.
        self._spatial_operators = capabilities.get("spatial_operators", [])
        if self._spatial_operators:
            logger.debug(
                "Detected spatial operators from Filter_Capabilities",
                url=self._url,
                operators=self._spatial_operators,
            )

        logger.info(
            f"WFS {self.version.value} GetCapabilities",
            url=self._url,
            title=capabilities.get("title"),
            layer_count=len(capabilities.get("layers", [])),
            output_format=self.output_format,
            supports_cql=self._supports_cql,
        )

        return capabilities

    @abstractmethod
    def _parse_capabilities(self, xml_content: bytes) -> dict:
        """Parse GetCapabilities XML response.

        Version-specific implementation to parse the capabilities document.

        Args:
            xml_content: Raw XML response bytes.

        Returns:
            Parsed capabilities dictionary with keys:
            - version: str
            - title: str | None
            - abstract: str | None
            - operations: list[str]
            - layers: list[dict]
            - supports_paging: bool
            - output_formats: list[str] (supported output formats for GetFeature)
        """
        ...

    @abstractmethod
    def _parse_feature_type(self, feature_type: Any) -> dict | None:
        """Parse a single FeatureType element.

        Version-specific implementation to extract layer information.

        Args:
            feature_type: XML element for the feature type.

        Returns:
            Dictionary with layer information or None if invalid.
        """
        ...

    async def get_layers(self) -> list[LayerInfo]:
        """Discover available layers from the WFS service.

        Parses the GetCapabilities response to extract information about
        all available feature types (layers) on the service.
        Results are cached for subsequent calls.

        Returns:
            List of LayerInfo objects containing metadata for each layer,
            including typename, title, abstract, CRS, and bounding box.

        Raises:
            WFSConnectionError: If the request to the WFS service fails.
        """
        if self._layers_cache is not None:
            return self._layers_cache

        capabilities = await self.get_capabilities()
        layers = []

        for layer_dict in capabilities.get("layers", []):
            layer = LayerInfo(
                typename=layer_dict["typename"],
                title=layer_dict.get("title"),
                abstract=layer_dict.get("abstract"),
                crs=layer_dict.get("crs"),
                crs_options=layer_dict.get("crs_options", []),
                bbox_wgs84=layer_dict.get("bbox_wgs84"),
            )
            layers.append(layer)

        self._layers_cache = layers
        return layers

    def _parse_schema(self, xml_content: bytes) -> WFSLayerSchema:
        """Parse DescribeFeatureType XML response.

        Shared implementation to parse XSD schema into WFSLayerSchema.
        Uses defusedxml for secure XML parsing.

        Args:
            xml_content: Raw XML response bytes.

        Returns:
            WFSLayerSchema with properties, required fields,
            geometry type, and geometry column.
        """
        root = ET.fromstring(xml_content)

        properties: dict[str, str] = {}
        required: list[str] = []
        geometry_type: str | None = None
        geometry_column: str | None = None

        # Find all element definitions using XSD namespace
        for element in root.findall(f".//{{{XSD_NS}}}element"):
            name = element.get("name")
            elem_type = element.get("type", "")

            if not name:
                continue

            # Check if it's a geometry type
            if "gml:" in elem_type or "Geometry" in elem_type:
                geometry_column = name
                geometry_type = elem_type.split(":")[-1].replace("PropertyType", "")
            else:
                # Map XSD types to simple type names
                simple_type = (
                    elem_type.split(":")[-1] if ":" in elem_type else elem_type
                )
                properties[name] = simple_type

            # Check if required (minOccurs > 0 or not specified)
            min_occurs = element.get("minOccurs", "1")
            if min_occurs != "0":
                required.append(name)

        # Feature identity is a spec-defined, version-determined property, read
        # from the schema — never probed from feature data. A feature type that
        # derives from gml:AbstractFeatureType carries this version's feature
        # identifier (gml:id for 1.1.0/2.0.0, fid for 1.0.0), which the server
        # emits as GeoJSON feature["id"] and we materialize into `feature_id`.
        identity_column: str | None = None
        identity_source: str | None = None
        if self._derives_from_abstract_feature(root):
            identity = self.feature_identity
            identity_column = identity.column
            identity_source = identity.label

        return WFSLayerSchema(
            properties=properties,
            required=required,
            geometry=geometry_type,
            geometry_column=geometry_column,
            identity_column=identity_column,
            identity_source=identity_source,
        )

    def _derives_from_abstract_feature(self, root: Any) -> bool:
        """Whether the XSD declares a feature type deriving from AbstractFeatureType.

        Per the WFS/GML spec every feature type extends
        ``gml:AbstractFeatureType`` (directly or transitively), which carries the
        mandatory feature identifier — ``gml:id`` (GML 3+, WFS 1.1.0/2.0.0) or
        the ``fid`` attribute (GML 2, WFS 1.0.0). Detection is prefix-agnostic on
        the extension base's local name so it holds across GML namespace versions.

        Args:
            root: Parsed DescribeFeatureType XSD root element.

        Returns:
            True if any complex type extends *AbstractFeatureType.
        """
        for extension in root.findall(f".//{{{XSD_NS}}}extension"):
            base = extension.get("base", "")
            if base.split(":")[-1] == "AbstractFeatureType":
                return True
        return False

    def _parse_spatial_operators(self, root: Any) -> list[str]:
        """Parse supported spatial operators from Filter_Capabilities.

        Handles both WFS 1.x (``ogc:`` namespace) and WFS 2.0
        (``fes:`` namespace) by looking up the correct prefix from
        :data:`_FILTER_NS_PREFIX`.

        XML path (with version-appropriate prefix *p*):
        ``{p}:Filter_Capabilities/{p}:Spatial_Capabilities/{p}:SpatialOperators/{p}:SpatialOperator[@name]``

        Args:
            root: Parsed XML root element.

        Returns:
            List of spatial operator names (e.g. ``["BBOX", "Intersects"]``).
        """
        prefix = _FILTER_NS_PREFIX.get(self.version.value)
        if prefix is None:
            return []

        ns = self.namespaces
        filter_caps = root.find(f"{prefix}:Filter_Capabilities", ns)
        if filter_caps is None:
            return []

        spatial_caps = filter_caps.find(f"{prefix}:Spatial_Capabilities", ns)
        if spatial_caps is None:
            return []

        spatial_ops = spatial_caps.find(f"{prefix}:SpatialOperators", ns)
        if spatial_ops is None:
            return []

        operators: list[str] = []
        for op in spatial_ops.findall(f"{prefix}:SpatialOperator", ns):
            name = op.get("name")
            if name:
                operators.append(name)
        return operators

    async def count_features(
        self, params: dict, max_bytes: int | None = None
    ) -> int | None:
        """How many features a GetFeature query matches, fetching at most one.

        Servers disagree on how to count, and each wrong answer errs low, so the
        query is counted two ways and the larger answer kept:

        - a one-feature results request, read for its ``numberMatched``
          (``totalFeatures`` on GeoServer's GeoJSON). A page size of zero would
          be cheaper, but GeoServer 2.26 answers ``count=0`` with
          ``numberMatched: 0`` on a GeoPackage store;
        - ``resultType=hits``, which GeoServer caps at its maximum-features
          setting (NOAA hazards: 2000 hits for ~43,000 matches).

        A capped or zeroed count would mark a truncated result complete, which
        is why neither is trusted alone.

        Args:
            params: GetFeature parameters as built for the page fetch, filter
                included; page bounds, offset, format and sort are dropped.
            max_bytes: Byte cap on the one-feature request (the page cap); a
                single feature over it leaves the count to ``hits``.

        Returns:
            The matched count, or None when the server cannot count (WFS 1.0.0)
            or reported none either way (``numberMatched="unknown"``).
        """
        if not self._can_probe("count"):
            return None
        counted = {
            k: v
            for k, v in params.items()
            if k not in _NOT_COUNTED_PARAMS and k != self.count_param
        }
        answers: list[int] = []
        try:
            response = await self._get_feature_response(
                {**counted, self.count_param: "1", "outputFormat": self.output_format},
                max_bytes=max_bytes,
            )
            body = response.json()
            matched = body.get("numberMatched", body.get("totalFeatures"))
            if isinstance(matched, int) and matched >= 0:
                answers.append(matched)
        except Exception as e:
            logger.debug("One-feature count failed", error=str(e))
        try:
            hits = await self._probe_hits(counted)
            if hits is not None:
                answers.append(hits)
        except Exception as e:
            logger.debug("Hits count failed", error=str(e))
        return max(answers) if answers else None

    @property
    def _descending_token(self) -> str:
        """The ``sortBy`` suffix for a descending sort: ``DESC`` in WFS 2.0."""
        return "DESC" if self.version == WFSVersion.VERSION_2_0_0 else "D"

    async def sorted_values(
        self,
        typename: str,
        prop: str,
        limit: int,
        max_bytes: int | None = None,
        descending: bool = False,
    ) -> list | None:
        """The first ``limit`` values of ``prop``, with features sorted by it.

        Fetches only that property (``propertyName``, no geometry), so the probe
        costs a few kilobytes. Whether the order is usable for continuation is
        the caller's decision.

        Args:
            typename: Layer to probe.
            prop: Property to sort by and read.
            limit: Features to read.
            max_bytes: Byte cap on the response.
            descending: Sort high to low, which reads the end of the order:
                where a PostgreSQL-backed server puts nulls on an ascending
                sort.

        Returns:
            The values in the server's sorted order, or None if the server
            refused the sort or the request failed.
        """
        params = {
            "service": "WFS",
            "version": self.version.value,
            "request": "GetFeature",
            self.typename_param: typename,
            self.count_param: str(limit),
            "outputFormat": self.output_format,
            "propertyName": prop,
            "sortBy": f"{prop} {self._descending_token}" if descending else prop,
        }
        try:
            response = await self._get_feature_response(params, max_bytes=max_bytes)
            features = response.json().get("features") or []
        except Exception as e:
            logger.debug(
                "Sorted probe failed", typename=typename, prop=prop, error=str(e)
            )
            return None
        return [(f.get("properties") or {}).get(prop) for f in features]

    async def fetch_json(self, params: dict, max_bytes: int | None = None) -> dict:
        """Execute a raw GetFeature against the service URL and return JSON.

        This is the public entry point for callers that need raw JSON
        responses (e.g. the query service's streaming path that bypasses
        Pydantic feature validation).

        Args:
            params: GetFeature parameters.
            max_bytes: Abandon the response past this many body bytes, before
                parsing (``ResponseTooLargeError``). None reads it whole.

        Returns:
            Parsed JSON response as a dict.
        """
        response = await self._get_feature_response(params, max_bytes=max_bytes)
        response.raise_for_status()
        return response.json()

    async def _get_feature_response(
        self, params: dict, max_bytes: int | None = None
    ) -> httpx.Response:
        """Send a GetFeature request, by GET or as a POSTed XML document.

        An XML ``filter`` goes by POST: a filter document can be too long for a
        query string and is rejected there by some gateways, whereas a POSTed
        document is accepted. Everything else goes by GET, sent ``fresh``: a
        CDN can hold each page for minutes, so a cursor resumed against a
        reloaded layer would read a different snapshot from the first page and
        stop with ``source_changed`` (NOAA, behind Akamai). POSTs are not cached.
        """
        if params.get("filter"):
            return await self._http_client.post(
                self._url,
                data=self._build_getfeature_document(params),
                headers={"Content-Type": "text/xml"},
                max_bytes=max_bytes,
            )
        return await self._http_client.get(
            self._url, params=params, max_bytes=max_bytes, fresh=True
        )

    def _build_getfeature_document(self, params: dict) -> str:
        """Render KVP GetFeature params as an XML GetFeature document.

        Only the parameters that have an XML equivalent move onto the request or
        query element; the rest are already inside the filter itself. Values are
        escaped like the filter literals are: a typename or CRS carrying a bare
        ``&`` would otherwise emit a document the server cannot parse.
        """
        version = self.version.value
        attributes = [
            'service="WFS"',
            f'version="{version}"',
        ]
        for kvp_name, xml_name in (
            (self.count_param, self.count_param),
            ("startIndex", "startIndex"),
            ("outputFormat", "outputFormat"),
            ("resulttype", "resultType"),
        ):
            value = params.get(kvp_name)
            if value is not None:
                attributes.append(f'{xml_name}="{xml_escape(str(value))}"')

        typename = xml_escape(str(params.get(self.typename_param, "")))
        query_attributes = [f'{self._query_typename_attribute}="{typename}"']
        srs = params.get("srsname")
        if srs:
            query_attributes.append(f'srsName="{xml_escape(str(srs))}"')

        return (
            '<?xml version="1.0" encoding="UTF-8"?>'
            f"<wfs:GetFeature {' '.join(attributes)} "
            f'xmlns:wfs="{self._wfs_namespace}">'
            f"<wfs:Query {' '.join(query_attributes)}>"
            f"{params['filter']}"
            f"{self._sort_by_element(params.get('sortBy'))}"
            "</wfs:Query></wfs:GetFeature>"
        )

    def _sort_by_element(self, prop: object) -> str:
        """Render a ``sortBy`` KVP value as the query's ``SortBy`` element.

        WFS 2.0 names the property with ``fes:ValueReference``; 1.x with
        ``ogc:PropertyName``. Ascending is both versions' default.

        Args:
            prop: The ``sortBy`` parameter, or None.

        Returns:
            The element, or ``""`` when the query is unsorted.
        """
        if not prop:
            return ""
        if self.version == WFSVersion.VERSION_2_0_0:
            prefix, ns, ref = "fes", FES_FILTER_NS, "ValueReference"
        else:
            prefix, ns, ref = "ogc", OGC_FILTER_NS, "PropertyName"
        return (
            f'<{prefix}:SortBy xmlns:{prefix}="{ns}"><{prefix}:SortProperty>'
            f"<{prefix}:{ref}>{xml_escape(str(prop))}</{prefix}:{ref}>"
            f"</{prefix}:SortProperty></{prefix}:SortBy>"
        )

    async def fetch_url_json(self, url: str, max_bytes: int | None = None) -> dict:
        """Execute a raw GET to an arbitrary URL and return JSON.

        Used for link-based pagination where the server provides a
        full ``next`` URL. Sent ``fresh``, like every other feature page.

        Args:
            url: Fully-qualified URL to fetch.
            max_bytes: Abandon the response past this many body bytes.

        Returns:
            Parsed JSON response as a dict.
        """
        response = await self._http_client.get(url, max_bytes=max_bytes, fresh=True)
        return response.json()

    async def get_layer_schema(self, typename: str) -> WFSLayerSchema:
        """Get the schema for a specific layer via DescribeFeatureType.

        Retrieves the feature type schema, which describes the properties
        and geometry type of features in the specified layer.

        Args:
            typename: The layer typename (namespace:name format).

        Returns:
            WFSLayerSchema containing property definitions, required fields,
            geometry type, and geometry column name.

        Raises:
            LayerNotFoundError: If the specified layer doesn't exist.
            WFSConnectionError: If the request to the WFS service fails.
        """
        params = {
            "service": "WFS",
            "version": self.version.value,
            "request": "DescribeFeatureType",
            "typename": typename,
        }

        try:
            response = await self._http_client.get(self._url, params=params)
        except WFSConnectionError as e:
            raise LayerNotFoundError(f"Layer {typename} not found: {e}") from e

        return self._parse_schema(response.content)

    def get_service_metadata(self) -> ServiceMetadata | None:
        """Get cached service metadata.

        Constructs ServiceMetadata from cached capabilities data.

        Returns:
            ServiceMetadata if capabilities have been fetched, None otherwise.
        """
        if self._capabilities_cache is None:
            return None

        return ServiceMetadata(
            url=self._url,
            version=self.version,
            title=self._capabilities_cache.get("title"),
            abstract=self._capabilities_cache.get("abstract"),
            layers=self._layers_cache or [],
            capabilities=self._capabilities_cache.get("operations", []),
            supports_paging=self._capabilities_cache.get("supports_paging", False),
            supports_paging_with_start_index=self._capabilities_cache.get(
                "supports_paging_with_start_index", False
            ),
            supports_cql=self._supports_cql,
            spatial_operators=self._spatial_operators,
        )
