"""XML/FES filter builder implementation.

This module provides XML filter builders for WFS services,
supporting both OGC (v1.x) and FES (v2.0) namespaces.
"""

import re

from shapely import wkt

from fangorn.roots.core.geometry import WGS84, WGS84_SRID
from fangorn.roots.geospatial.common.xml import xml_escape
from fangorn.roots.geospatial.ogc.filters.cql import convert_wkt_to_lat_lon
from fangorn.roots.geospatial.ogc.models.types import (
    WFS_GML_MAP,
    GMLVersion,
    SpatialFilterFunction,
    WFSVersion,
)

OGC_FILTER_NS = "http://www.opengis.net/ogc"
FES_FILTER_NS = "http://www.opengis.net/fes/2.0"

# GML 2.1 and GML 3.1 share one namespace; only GML 3.2 moved to its own, and a
# document in the wrong one is rejected.
GML_NS = "http://www.opengis.net/gml"
GML32_NS = "http://www.opengis.net/gml/3.2"
_GML_NAMESPACES: dict[GMLVersion, str] = {
    GMLVersion.VERSION_2_1_2: GML_NS,
    GMLVersion.VERSION_3_1_1: GML_NS,
    GMLVersion.VERSION_3_2_0: GML32_NS,
}

# The short CRS form, whose axis order is lon/lat and so matches internal WKT
# with no flipping. A urn-form CRS would mandate latitude first.
FILTER_SRS_NAME = WGS84

# Longest first, so ">=" is matched before ">".
_CQL_COMPARISONS: tuple[tuple[str, str], ...] = (
    ("<>", "PropertyIsNotEqualTo"),
    ("!=", "PropertyIsNotEqualTo"),
    (">=", "PropertyIsGreaterThanOrEqualTo"),
    ("<=", "PropertyIsLessThanOrEqualTo"),
    ("=", "PropertyIsEqualTo"),
    (">", "PropertyIsGreaterThan"),
    ("<", "PropertyIsLessThan"),
)

# Splits on AND at the top level only; a quoted literal containing "AND"
# would need a real parser, so such an expression is rejected instead.
_AND_SPLIT = re.compile(r"\s+AND\s+", re.IGNORECASE)

_QUOTED = re.compile(r"^'(.*)'$|^\"(.*)\"$", re.DOTALL)


def _unquote_cql_literal(value: str) -> str | None:
    """Strip CQL quoting from a literal, or None if it is not safely quoted.

    CQL escapes a quote by doubling it, so ``'O''Hare'`` is ``O'Hare``. A value
    that carries a quote without being wrapped in one is half-quoted — most
    often an AND-split through a quoted literal — and is not guessed at.
    """
    if not value:
        return None
    quoted = _QUOTED.match(value)
    if quoted is None:
        return None if "'" in value or '"' in value else value
    if quoted.group(1) is not None:
        return quoted.group(1).replace("''", "'")
    return quoted.group(2).replace('""', '"')


# The urn CRS form mandates the CRS's own axis order, latitude first for 4326,
# so an envelope states its order instead of depending on the endpoint's reading
# of the short form. GML 2 predates the urn form, so it is not used there.
_ENVELOPE_CRS = f"urn:ogc:def:crs:EPSG::{WGS84_SRID}"


def _bounds_to_gml_box(geometry_wkt: str, gml_version: GMLVersion) -> str:
    """Render a geometry's bounding box as the box element its GML version has.

    GML 3 has ``gml:Envelope`` with corner elements, and a urn-form CRS mandates
    the CRS's own axis order, so EPSG:4326 corners are written ``lat lon``
    whatever the endpoint believes. GML 2 (Filter 1.0, WFS 1.0.0) has no
    Envelope at all — ``ogc:BBOX`` takes a ``gml:Box`` of comma-separated
    ``x,y`` pairs — and no urn form to state an order with. WFS 1.0.0 is also
    the one version the axis probe cannot measure (see ``WFSClient._can_probe``),
    so its corners are the spec-compliant lon/lat.

    Raises on unparseable input so a malformed geometry surfaces as an error
    rather than an empty filter that quietly matches everything.
    """
    minx, miny, maxx, maxy = wkt.loads(geometry_wkt).bounds
    gml_ns = _GML_NAMESPACES[gml_version]

    if gml_version is GMLVersion.VERSION_2_1_2:
        return (
            f'<gml:Box xmlns:gml="{gml_ns}" srsName="{FILTER_SRS_NAME}">'
            f"<gml:coordinates>{minx},{miny} {maxx},{maxy}</gml:coordinates>"
            "</gml:Box>"
        )

    return (
        f'<gml:Envelope xmlns:gml="{gml_ns}" srsName="{_ENVELOPE_CRS}">'
        f"<gml:lowerCorner>{miny} {minx}</gml:lowerCorner>"
        f"<gml:upperCorner>{maxy} {maxx}</gml:upperCorner>"
        "</gml:Envelope>"
    )


def _geometry_to_gml(
    geometry_wkt: str, gml_version: GMLVersion, srs_name: str | None = None
) -> str:
    """Convert WKT geometry to GML format.

    Args:
        geometry_wkt: WKT representation of the geometry.
        gml_version: GML version to use for output.
        srs_name: Optional SRS name to include in the GML.

    Returns:
        GML representation of the geometry.
    """
    geom = wkt.loads(geometry_wkt)
    geom_type = geom.geom_type
    gml_ns = _GML_NAMESPACES[gml_version]

    srs_attr = f' srsName="{srs_name}"' if srs_name else ""

    if geom_type == "Point":
        coords = f"{geom.x} {geom.y}"
        if gml_version == GMLVersion.VERSION_2_1_2:
            return f'<gml:Point xmlns:gml="{gml_ns}"{srs_attr}><gml:coordinates>{geom.x},{geom.y}</gml:coordinates></gml:Point>'
        else:
            return f'<gml:Point xmlns:gml="{gml_ns}"{srs_attr}><gml:pos>{coords}</gml:pos></gml:Point>'

    elif geom_type == "Polygon":
        exterior_coords = geom.exterior.coords
        if gml_version == GMLVersion.VERSION_2_1_2:
            coord_str = " ".join(f"{x},{y}" for x, y in exterior_coords)
            return f'<gml:Polygon xmlns:gml="{gml_ns}"{srs_attr}><gml:outerBoundaryIs><gml:LinearRing><gml:coordinates>{coord_str}</gml:coordinates></gml:LinearRing></gml:outerBoundaryIs></gml:Polygon>'
        else:
            coord_str = " ".join(f"{x} {y}" for x, y in exterior_coords)
            return f'<gml:Polygon xmlns:gml="{gml_ns}"{srs_attr}><gml:exterior><gml:LinearRing><gml:posList>{coord_str}</gml:posList></gml:LinearRing></gml:exterior></gml:Polygon>'

    elif geom_type == "LineString":
        coords = geom.coords
        if gml_version == GMLVersion.VERSION_2_1_2:
            coord_str = " ".join(f"{x},{y}" for x, y in coords)
            return f'<gml:LineString xmlns:gml="{gml_ns}"{srs_attr}><gml:coordinates>{coord_str}</gml:coordinates></gml:LineString>'
        else:
            coord_str = " ".join(f"{x} {y}" for x, y in coords)
            return f'<gml:LineString xmlns:gml="{gml_ns}"{srs_attr}><gml:posList>{coord_str}</gml:posList></gml:LineString>'

    elif geom_type == "Envelope" or (
        hasattr(geom, "bounds") and geom_type == "Polygon"
    ):
        # Handle bounding box as envelope
        bounds = geom.bounds  # (minx, miny, maxx, maxy)
        if gml_version == GMLVersion.VERSION_2_1_2:
            return f'<gml:Box xmlns:gml="{gml_ns}"{srs_attr}><gml:coordinates>{bounds[0]},{bounds[1]} {bounds[2]},{bounds[3]}</gml:coordinates></gml:Box>'
        else:
            return f'<gml:Envelope xmlns:gml="{gml_ns}"{srs_attr}><gml:lowerCorner>{bounds[0]} {bounds[1]}</gml:lowerCorner><gml:upperCorner>{bounds[2]} {bounds[3]}</gml:upperCorner></gml:Envelope>'

    else:
        raise ValueError(f"Unsupported geometry type: {geom_type}")


class XMLFilterBuilder:
    """XML filter builder for WFS services.

    Builds XML filter expressions supporting both OGC (v1.x) and FES (v2.0)
    namespaces based on the WFS version.

    Args:
        wfs_version: WFS version to determine namespace (ogc vs fes).
        gml_version: GML version for geometry encoding.
        srs_name: Optional default SRS name for geometries.

    Example:
        builder = XMLFilterBuilder(WFSVersion.VERSION_2_0_0)
        spatial = builder.build_spatial_filter(
            "POLYGON((-122 37, -122 38, -121 38, -121 37, -122 37))",
            geometry_property="the_geom",
        )
    """

    def __init__(
        self,
        wfs_version: WFSVersion = WFSVersion.VERSION_2_0_0,
        gml_version: GMLVersion | None = None,
        srs_name: str | None = FILTER_SRS_NAME,
        lat_first: bool = False,
    ):
        """Initialize the XML filter builder.

        Args:
            wfs_version: WFS version to use.
            gml_version: GML version (auto-detected from WFS version if None).
            srs_name: SRS name tagged onto emitted geometry. Without one the
                server reads the coordinates in the layer's own CRS, so a
                native-3857 layer takes degrees for metres; tagging it makes
                the server reproject the filter geometry instead.
            lat_first: Emit GML coordinates latitude-first. Off by default (the
                spec order for a short-form CRS); set only when an endpoint has
                been measured to need it, since a wrong guess is silent.
        """
        self._wfs_version = wfs_version
        self._srs_name = srs_name
        self._lat_first = lat_first

        # Determine filter namespace based on WFS version
        if wfs_version == WFSVersion.VERSION_2_0_0:
            self._filter_ns = FES_FILTER_NS
            self._filter_prefix = "fes"
            self._property_element = "ValueReference"
        else:
            self._filter_ns = OGC_FILTER_NS
            self._filter_prefix = "ogc"
            self._property_element = "PropertyName"

        self._gml_version = gml_version or WFS_GML_MAP[wfs_version]

    @property
    def filter_namespace(self) -> str:
        """Return the filter namespace URI."""
        return self._filter_ns

    @property
    def filter_prefix(self) -> str:
        """Return the filter namespace prefix (ogc or fes)."""
        return self._filter_prefix

    def build_spatial_filter(
        self,
        geometry_wkt: str,
        geometry_property: str = "geometry",
        function: SpatialFilterFunction = SpatialFilterFunction.BBOX,
    ) -> str:
        """Build an XML spatial filter expression.

        Defaults to ``BBOX``, not exact ``Intersects``: a server answers BBOX
        from its bounding-box index, while an exact intersection walks every
        geometry and can exceed the gateway timeout on a large layer. BBOX
        matches the geometry's extent, so a non-rectangular geometry returns a
        superset of itself — pass ``INTERSECTS`` where exactness is worth the
        cost (``ROOTS_OGC_WFS_SPATIAL_PREDICATE`` chooses the default).

        Args:
            geometry_wkt: WKT representation of the filter geometry.
            geometry_property: Name of the geometry property to filter on.
            function: Spatial function to apply (BBOX, INTERSECTS, WITHIN, ...).

        Returns:
            XML spatial filter expression.
        """
        if function is SpatialFilterFunction.BBOX:
            # BBOX takes a box element, not a geometry.
            gml = _bounds_to_gml_box(geometry_wkt, self._gml_version)
            function_name = "BBOX"
        else:
            if self._lat_first:
                geometry_wkt = convert_wkt_to_lat_lon(geometry_wkt)
            gml = _geometry_to_gml(geometry_wkt, self._gml_version, self._srs_name)
            function_name = function.value.capitalize()

        prefix = self._filter_prefix
        prop_elem = self._property_element

        return f"""<{prefix}:{function_name}>
    <{prefix}:{prop_elem}>{geometry_property}</{prefix}:{prop_elem}>
    {gml}
</{prefix}:{function_name}>"""

    def build(
        self,
        geometry_wkt: str,
        function: SpatialFilterFunction,
        geometry_property: str = "geometry",
    ) -> str:
        """Build an XML spatial filter (SpatialFilterBuilder protocol).

        Args:
            geometry_wkt: WKT representation of the filter geometry.
            function: Spatial function to apply.
            geometry_property: Name of the geometry property.

        Returns:
            XML spatial filter expression.
        """
        return self.build_spatial_filter(
            geometry_wkt=geometry_wkt,
            geometry_property=geometry_property,
            function=function,
        )

    def build_attribute_filter(self, expression: str) -> str | None:
        """Translate a simple CQL comparison expression into filter XML.

        Covers the contract the SDK documents to the agent — ``where=`` is "a
        server-side row filter on a source column", e.g. ``mag >= 4`` or
        ``prod_type = 'Heat Advisory'``, optionally AND-joined. That is what has
        to survive when an endpoint accepts ``cql_filter`` and silently ignores
        it.

        Args:
            expression: CQL attribute filter expression.

        Returns:
            Filter XML, or None for anything outside that shape (OR, BETWEEN,
            LIKE, functions, quoted values containing AND) so the caller can
            report the filter as not applied rather than fabricate one that
            means something else.
        """
        if not expression or not expression.strip():
            return None

        clauses = []
        for raw_clause in _AND_SPLIT.split(expression.strip()):
            clause = self._cql_clause_to_xml(raw_clause.strip())
            if clause is None:
                return None
            clauses.append(clause)

        if len(clauses) == 1:
            return clauses[0]
        prefix = self._filter_prefix
        return f"<{prefix}:And>{''.join(clauses)}</{prefix}:And>"

    def _cql_clause_to_xml(self, clause: str) -> str | None:
        """Translate one CQL comparison into a filter element, or None."""
        # Anything needing a real parser is out of scope: say so, don't guess.
        if not clause or "(" in clause or ")" in clause or " OR " in clause.upper():
            return None

        for token, element in _CQL_COMPARISONS:
            column, separator, value = clause.partition(token)
            if not separator:
                continue
            column = column.strip()
            value = _unquote_cql_literal(value.strip())
            if not column or value is None:
                return None
            prefix = self._filter_prefix
            prop_elem = self._property_element
            return (
                f"<{prefix}:{element}>"
                f"<{prefix}:{prop_elem}>{xml_escape(column)}</{prefix}:{prop_elem}>"
                f"<{prefix}:Literal>{xml_escape(value)}</{prefix}:Literal>"
                f"</{prefix}:{element}>"
            )
        return None

    def wrap_in_filter(self, filter_content: str) -> str:
        """Wrap filter content in a Filter element with namespaces.

        Args:
            filter_content: The filter content to wrap.

        Returns:
            Complete Filter XML element.
        """
        prefix = self._filter_prefix
        gml_ns = _GML_NAMESPACES[self._gml_version]

        return f"""<{prefix}:Filter xmlns:{prefix}="{self._filter_ns}" xmlns:gml="{gml_ns}">
{filter_content}
</{prefix}:Filter>"""

    def combine_filters(
        self,
        spatial_filter: str | None,
        attribute_filter: str | None,
    ) -> str | None:
        """Combine spatial and attribute XML filters.

        Args:
            spatial_filter: XML spatial filter expression or None.
            attribute_filter: XML attribute filter expression or None.

        Returns:
            Combined XML filter expression, or None if both inputs are None.
        """
        if spatial_filter and attribute_filter:
            return self.combine(spatial_filter, attribute_filter)
        elif spatial_filter:
            return spatial_filter
        elif attribute_filter:
            return attribute_filter
        return None

    def combine(
        self,
        spatial_filter: str,
        other_filter: str | None,
    ) -> str:
        """Combine a spatial filter with another XML filter.

        Args:
            spatial_filter: The spatial filter expression.
            other_filter: Another filter to combine with, or None.

        Returns:
            Combined filter expression.
        """
        if not other_filter:
            return spatial_filter

        prefix = self._filter_prefix

        # Check if other_filter is wrapped in a Filter element
        filter_tag_match = re.match(r"<(fes|ogc):Filter.*?>", other_filter)
        if not filter_tag_match:
            # Not wrapped, just combine with And
            return f"""<{prefix}:And>
{spatial_filter}
{other_filter}
</{prefix}:And>"""

        # Extract content from the Filter wrapper
        and_tag = f"<{prefix}:And>"
        closing_and_tag = f"</{prefix}:And>"
        filter_tag = other_filter[: filter_tag_match.end(0)]
        filter_rest = other_filter[filter_tag_match.end(0) :]

        closing_filter_match = re.search(r"</(fes|ogc):Filter>", filter_rest)
        if closing_filter_match:
            filter_content = filter_rest[: closing_filter_match.start()]
            closing_filter_tag = filter_rest[closing_filter_match.start() :]
            return (
                filter_tag
                + "\n"
                + and_tag
                + "\n"
                + spatial_filter
                + "\n"
                + filter_content
                + "\n"
                + closing_and_tag
                + "\n"
                + closing_filter_tag
            )
        else:
            return (
                filter_tag
                + "\n"
                + and_tag
                + "\n"
                + spatial_filter
                + "\n"
                + filter_rest
                + "\n"
                + closing_and_tag
            )
