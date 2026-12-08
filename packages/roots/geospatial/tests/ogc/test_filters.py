"""Tests for OGC WFS filter builders.

Tests the CQL and XML filter builders for WFS services.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from shapely import wkt

from fangorn.roots.geospatial.ogc.clients.wfs.base import _inset_extent_wkt
from fangorn.roots.geospatial.ogc.filters.cql import (
    CQLFilterBuilder,
    convert_wkt_to_lat_lon,
)
from fangorn.roots.geospatial.ogc.filters.xml import XMLFilterBuilder
from fangorn.roots.geospatial.ogc.models.exceptions import FilterError
from fangorn.roots.geospatial.ogc.models.types import (
    GMLVersion,
    SpatialFilterFunction,
    WFSVersion,
)

# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def cql_builder():
    """Create a CQL filter builder."""
    return CQLFilterBuilder()


@pytest.fixture
def cql_builder_lat_lon():
    """Create a CQL filter builder with lat/lon coordinate order."""
    return CQLFilterBuilder(use_lat_lon=True)


@pytest.fixture
def xml_builder_v200():
    """Create an XML filter builder for WFS 2.0.0."""
    return XMLFilterBuilder(wfs_version=WFSVersion.VERSION_2_0_0)


@pytest.fixture
def xml_builder_v110():
    """Create an XML filter builder for WFS 1.1.0."""
    return XMLFilterBuilder(wfs_version=WFSVersion.VERSION_1_1_0)


@pytest.fixture
def xml_builder_v100():
    """Create an XML filter builder for WFS 1.0.0."""
    return XMLFilterBuilder(wfs_version=WFSVersion.VERSION_1_0_0)


@pytest.fixture
def point_wkt():
    """Point geometry in WKT format."""
    return "POINT(-122.4194 37.7749)"


@pytest.fixture
def polygon_wkt():
    """Polygon geometry in WKT format."""
    return "POLYGON((-122.5 37.5, -122.5 38.0, -122.0 38.0, -122.0 37.5, -122.5 37.5))"


@pytest.fixture
def linestring_wkt():
    """LineString geometry in WKT format."""
    return "LINESTRING(-122.4194 37.7749, -122.4084 37.7849, -122.3974 37.7949)"


# ============================================================================
# CQL Filter Builder Tests
# ============================================================================


class TestCQLFilterBuilder:
    """Tests for CQLFilterBuilder."""

    def test_build_spatial_filter_intersects(self, cql_builder, point_wkt):
        """Test building CQL INTERSECTS filter."""
        result = cql_builder.build_spatial_filter(
            geometry_wkt=point_wkt,
            geometry_property="geom",
            function=SpatialFilterFunction.INTERSECTS,
        )
        assert "INTERSECTS" in result
        assert "geom" in result
        assert "POINT" in result
        assert "-122.4194" in result
        assert "37.7749" in result

    def test_build_spatial_filter_within(self, cql_builder, polygon_wkt):
        """Test building CQL WITHIN filter."""
        result = cql_builder.build_spatial_filter(
            geometry_wkt=polygon_wkt,
            geometry_property="the_geom",
            function=SpatialFilterFunction.WITHIN,
        )
        assert "WITHIN" in result
        assert "the_geom" in result
        assert "POLYGON" in result

    def test_build_spatial_filter_contains(self, cql_builder, polygon_wkt):
        """Test building CQL CONTAINS filter."""
        result = cql_builder.build_spatial_filter(
            geometry_wkt=polygon_wkt,
            geometry_property="geom",
            function=SpatialFilterFunction.CONTAINS,
        )
        assert "CONTAINS" in result
        assert "POLYGON" in result

    def test_build_spatial_filter_disjoint(self, cql_builder, polygon_wkt):
        """Test building CQL DISJOINT filter."""
        result = cql_builder.build_spatial_filter(
            geometry_wkt=polygon_wkt,
            geometry_property="geom",
            function=SpatialFilterFunction.DISJOINT,
        )
        assert "DISJOINT" in result
        assert "POLYGON" in result

    def test_build_method_protocol(self, cql_builder, point_wkt):
        """Test build method follows SpatialFilterBuilder protocol."""
        result = cql_builder.build(
            geometry_wkt=point_wkt,
            function=SpatialFilterFunction.INTERSECTS,
            geometry_property="geom",
        )
        assert "INTERSECTS(geom," in result

    def test_build_attribute_filter(self, cql_builder):
        """Test building attribute filter."""
        expression = "name = 'test' AND status = 1"
        result = cql_builder.build_attribute_filter(expression)
        assert result == expression

    def test_combine_filters_both(self, cql_builder, point_wkt):
        """Test combining spatial and attribute filters."""
        spatial = cql_builder.build_spatial_filter(
            geometry_wkt=point_wkt,
            geometry_property="geom",
        )
        attribute = "status = 'active'"
        result = cql_builder.combine_filters(spatial, attribute)
        assert "INTERSECTS" in result
        assert "status = 'active'" in result
        assert " AND " in result

    def test_combine_filters_spatial_only(self, cql_builder, point_wkt):
        """Test combining with only spatial filter."""
        spatial = cql_builder.build_spatial_filter(
            geometry_wkt=point_wkt,
            geometry_property="geom",
        )
        result = cql_builder.combine_filters(spatial, None)
        assert result == spatial

    def test_combine_filters_attribute_only(self, cql_builder):
        """Test combining with only attribute filter."""
        attribute = "status = 'active'"
        result = cql_builder.combine_filters(None, attribute)
        assert result == attribute

    def test_combine_filters_none(self, cql_builder):
        """Test combining with no filters."""
        result = cql_builder.combine_filters(None, None)
        assert result is None

    def test_combine_method_protocol(self, cql_builder, point_wkt):
        """Test combine method follows SpatialFilterBuilder protocol."""
        spatial = cql_builder.build_spatial_filter(
            geometry_wkt=point_wkt,
            geometry_property="geom",
        )
        result = cql_builder.combine(spatial, "name = 'test'")
        assert " AND " in result


class TestCQLFilterBuilderLatLon:
    """Tests for CQL filter builder with lat/lon coordinate order."""

    def test_coordinates_flipped(self, cql_builder_lat_lon, point_wkt):
        """Test coordinates are flipped to lat/lon order."""
        result = cql_builder_lat_lon.build_spatial_filter(
            geometry_wkt=point_wkt,
            geometry_property="geom",
        )
        # Original: -122.4194 37.7749 (lon, lat)
        # Flipped: 37.7749 -122.4194 (lat, lon)
        assert "37.77" in result
        assert "-122.41" in result


# ============================================================================
# Convert WKT to Lat/Lon Tests
# ============================================================================


class TestConvertWktToLatLon:
    """Tests for convert_wkt_to_lat_lon function."""

    def test_convert_point(self):
        """Test converting a POINT from lon,lat to lat,lon."""
        wkt_lonlat = "POINT (-122.4194 37.7749)"
        result = convert_wkt_to_lat_lon(wkt_lonlat)
        assert "POINT" in result
        # Verify lat comes before lon
        lat_pos = result.find("37.77")
        lon_pos = result.find("-122.41")
        assert lat_pos > 0 and lon_pos > 0
        assert lat_pos < lon_pos

    def test_convert_polygon(self):
        """Test converting a POLYGON from lon,lat to lat,lon."""
        wkt_lonlat = "POLYGON ((-122.5 37.5, -122.5 38.0, -122.0 38.0, -122.0 37.5, -122.5 37.5))"
        result = convert_wkt_to_lat_lon(wkt_lonlat)
        assert "POLYGON" in result
        assert "37.5" in result
        assert "-122.5" in result

    def test_convert_linestring(self):
        """Test converting a LINESTRING from lon,lat to lat,lon."""
        wkt_lonlat = "LINESTRING (-122.4194 37.7749, -122.4084 37.7849)"
        result = convert_wkt_to_lat_lon(wkt_lonlat)
        assert "LINESTRING" in result


# ============================================================================
# XML Filter Builder Tests
# ============================================================================


class TestXMLFilterBuilder:
    """Tests for XMLFilterBuilder."""

    def test_filter_namespace_v200(self, xml_builder_v200):
        """Test WFS 2.0.0 uses FES namespace."""
        assert xml_builder_v200.filter_prefix == "fes"
        assert "fes/2.0" in xml_builder_v200.filter_namespace

    def test_filter_namespace_v110(self, xml_builder_v110):
        """Test WFS 1.1.0 uses OGC namespace."""
        assert xml_builder_v110.filter_prefix == "ogc"
        assert "ogc" in xml_builder_v110.filter_namespace

    def test_filter_namespace_v100(self, xml_builder_v100):
        """Test WFS 1.0.0 uses OGC namespace."""
        assert xml_builder_v100.filter_prefix == "ogc"

    def test_build_spatial_filter_v200(self, xml_builder_v200, point_wkt):
        """Test building XML spatial filter for WFS 2.0.0."""
        result = xml_builder_v200.build_spatial_filter(
            geometry_wkt=point_wkt,
            geometry_property="geom",
            function=SpatialFilterFunction.INTERSECTS,
        )
        assert "<fes:Intersects>" in result
        assert "<fes:ValueReference>geom</fes:ValueReference>" in result
        assert "<gml:Point" in result

    def test_build_spatial_filter_v110(self, xml_builder_v110, point_wkt):
        """Test building XML spatial filter for WFS 1.1.0."""
        result = xml_builder_v110.build_spatial_filter(
            geometry_wkt=point_wkt,
            geometry_property="geom",
            function=SpatialFilterFunction.INTERSECTS,
        )
        assert "<ogc:Intersects>" in result
        assert "<ogc:PropertyName>geom</ogc:PropertyName>" in result
        assert "<gml:Point" in result

    def test_build_spatial_filter_within(self, xml_builder_v200, polygon_wkt):
        """Test building XML WITHIN filter."""
        result = xml_builder_v200.build_spatial_filter(
            geometry_wkt=polygon_wkt,
            geometry_property="geom",
            function=SpatialFilterFunction.WITHIN,
        )
        assert "<fes:Within>" in result
        assert "<gml:Polygon" in result

    def test_build_spatial_filter_contains(self, xml_builder_v200, polygon_wkt):
        """Test building XML CONTAINS filter."""
        result = xml_builder_v200.build_spatial_filter(
            geometry_wkt=polygon_wkt,
            geometry_property="geom",
            function=SpatialFilterFunction.CONTAINS,
        )
        assert "<fes:Contains>" in result

    def test_build_spatial_filter_disjoint(self, xml_builder_v200, polygon_wkt):
        """Test building XML DISJOINT filter."""
        result = xml_builder_v200.build_spatial_filter(
            geometry_wkt=polygon_wkt,
            geometry_property="geom",
            function=SpatialFilterFunction.DISJOINT,
        )
        assert "<fes:Disjoint>" in result

    def test_build_method_protocol(self, xml_builder_v200, point_wkt):
        """Test build method follows SpatialFilterBuilder protocol."""
        result = xml_builder_v200.build(
            geometry_wkt=point_wkt,
            function=SpatialFilterFunction.INTERSECTS,
            geometry_property="geom",
        )
        assert "<fes:Intersects>" in result

    def test_wrap_in_filter(self, xml_builder_v200, point_wkt):
        """Test wrapping filter content in Filter element."""
        spatial = xml_builder_v200.build_spatial_filter(
            geometry_wkt=point_wkt,
            geometry_property="geom",
        )
        result = xml_builder_v200.wrap_in_filter(spatial)
        assert "<fes:Filter" in result
        assert "</fes:Filter>" in result
        assert 'xmlns:fes="http://www.opengis.net/fes/2.0"' in result

    def test_combine_filters_both(self, xml_builder_v200, point_wkt):
        """Test combining spatial and attribute filters."""
        spatial = xml_builder_v200.build_spatial_filter(
            geometry_wkt=point_wkt,
            geometry_property="geom",
        )
        attribute = "<fes:PropertyIsEqualTo><fes:ValueReference>status</fes:ValueReference><fes:Literal>active</fes:Literal></fes:PropertyIsEqualTo>"
        result = xml_builder_v200.combine_filters(spatial, attribute)
        assert "<fes:BBOX>" in result  # BBOX is the default predicate
        assert "<fes:And>" in result

    def test_combine_filters_spatial_only(self, xml_builder_v200, point_wkt):
        """Test combining with only spatial filter."""
        spatial = xml_builder_v200.build_spatial_filter(
            geometry_wkt=point_wkt,
            geometry_property="geom",
        )
        result = xml_builder_v200.combine_filters(spatial, None)
        assert result == spatial

    def test_combine_filters_none(self, xml_builder_v200):
        """Test combining with no filters."""
        result = xml_builder_v200.combine_filters(None, None)
        assert result is None


class TestXMLFilterBuilderGMLVersions:
    """Tests for XML filter builder GML version handling."""

    def test_gml_version_auto_v200(self):
        """Test GML version auto-detection for WFS 2.0.0."""
        builder = XMLFilterBuilder(wfs_version=WFSVersion.VERSION_2_0_0)
        assert builder._gml_version == GMLVersion.VERSION_3_2_0

    def test_gml_version_auto_v110(self):
        """Test GML version auto-detection for WFS 1.1.0."""
        builder = XMLFilterBuilder(wfs_version=WFSVersion.VERSION_1_1_0)
        assert builder._gml_version == GMLVersion.VERSION_3_1_1

    def test_gml_version_auto_v100(self):
        """Test GML version auto-detection for WFS 1.0.0."""
        builder = XMLFilterBuilder(wfs_version=WFSVersion.VERSION_1_0_0)
        assert builder._gml_version == GMLVersion.VERSION_2_1_2

    def test_gml_version_override(self):
        """Test GML version can be overridden."""
        builder = XMLFilterBuilder(
            wfs_version=WFSVersion.VERSION_2_0_0,
            gml_version=GMLVersion.VERSION_2_1_2,
        )
        assert builder._gml_version == GMLVersion.VERSION_2_1_2


# ============================================================================
# Spatial Filter Function Tests
# ============================================================================


class TestSpatialFilterFunction:
    """Tests for SpatialFilterFunction enum."""

    def test_enum_values(self):
        """Test enum has expected values."""
        assert SpatialFilterFunction.INTERSECTS.value == "INTERSECTS"
        assert SpatialFilterFunction.WITHIN.value == "WITHIN"
        assert SpatialFilterFunction.DISJOINT.value == "DISJOINT"
        assert SpatialFilterFunction.CONTAINS.value == "CONTAINS"

    def test_enum_members(self):
        """Test enum has all expected members."""
        members = [member.name for member in SpatialFilterFunction]
        assert "INTERSECTS" in members
        assert "WITHIN" in members
        assert "DISJOINT" in members
        assert "CONTAINS" in members


# ============================================================================
# XML Geometry to GML Conversion Tests
# ============================================================================


class TestGeometryToGML:
    """Tests for _geometry_to_gml helper function covering GML v2 and v3 paths."""

    def test_point_gml2(self, point_wkt):
        from fangorn.roots.geospatial.ogc.filters.xml import _geometry_to_gml

        result = _geometry_to_gml(point_wkt, GMLVersion.VERSION_2_1_2)
        assert "<gml:Point" in result
        assert "<gml:coordinates>" in result
        assert "-122.4194,37.7749" in result

    def test_point_gml3(self, point_wkt):
        from fangorn.roots.geospatial.ogc.filters.xml import _geometry_to_gml

        result = _geometry_to_gml(point_wkt, GMLVersion.VERSION_3_2_0)
        assert "<gml:Point" in result
        assert "<gml:pos>" in result

    def test_point_with_srs(self, point_wkt):
        from fangorn.roots.geospatial.ogc.filters.xml import _geometry_to_gml

        result = _geometry_to_gml(point_wkt, GMLVersion.VERSION_3_2_0, "EPSG:4326")
        assert 'srsName="EPSG:4326"' in result

    def test_polygon_gml2(self, polygon_wkt):
        from fangorn.roots.geospatial.ogc.filters.xml import _geometry_to_gml

        result = _geometry_to_gml(polygon_wkt, GMLVersion.VERSION_2_1_2)
        assert "<gml:Polygon" in result
        assert "<gml:outerBoundaryIs>" in result
        assert "<gml:coordinates>" in result

    def test_polygon_gml3(self, polygon_wkt):
        from fangorn.roots.geospatial.ogc.filters.xml import _geometry_to_gml

        result = _geometry_to_gml(polygon_wkt, GMLVersion.VERSION_3_2_0)
        assert "<gml:Polygon" in result
        assert "<gml:exterior>" in result
        assert "<gml:posList>" in result

    def test_linestring_gml2(self, linestring_wkt):
        from fangorn.roots.geospatial.ogc.filters.xml import _geometry_to_gml

        result = _geometry_to_gml(linestring_wkt, GMLVersion.VERSION_2_1_2)
        assert "<gml:LineString" in result
        assert "<gml:coordinates>" in result

    def test_linestring_gml3(self, linestring_wkt):
        from fangorn.roots.geospatial.ogc.filters.xml import _geometry_to_gml

        result = _geometry_to_gml(linestring_wkt, GMLVersion.VERSION_3_2_0)
        assert "<gml:LineString" in result
        assert "<gml:posList>" in result

    def test_unsupported_geometry(self):
        from fangorn.roots.geospatial.ogc.filters.xml import _geometry_to_gml

        with pytest.raises(ValueError, match="Unsupported geometry type"):
            _geometry_to_gml("MULTIPOINT(0 0, 1 1)", GMLVersion.VERSION_3_2_0)


# ============================================================================
# XML Filter Builder Additional Coverage Tests
# ============================================================================


class TestXMLFilterBuilderAdditional:
    """Tests for uncovered XML filter builder paths."""

    def test_combine_filters_attribute_only(self, xml_builder_v200):
        attribute = "<fes:PropertyIsEqualTo>test</fes:PropertyIsEqualTo>"
        result = xml_builder_v200.combine_filters(None, attribute)
        assert result == attribute

    def test_combine_with_none_other(self, xml_builder_v200, point_wkt):
        spatial = xml_builder_v200.build_spatial_filter(
            geometry_wkt=point_wkt, geometry_property="geom"
        )
        result = xml_builder_v200.combine(spatial, None)
        assert result == spatial

    def test_combine_unwrapped_filter(self, xml_builder_v200, point_wkt):
        spatial = xml_builder_v200.build_spatial_filter(
            geometry_wkt=point_wkt, geometry_property="geom"
        )
        other = "<fes:PropertyIsEqualTo>test</fes:PropertyIsEqualTo>"
        result = xml_builder_v200.combine(spatial, other)
        assert "<fes:And>" in result
        assert "</fes:And>" in result

    def test_combine_wrapped_filter_with_closing(self, xml_builder_v200, point_wkt):
        spatial = xml_builder_v200.build_spatial_filter(
            geometry_wkt=point_wkt, geometry_property="geom"
        )
        other = (
            '<fes:Filter xmlns:fes="http://www.opengis.net/fes/2.0">'
            "<fes:PropertyIsEqualTo>test</fes:PropertyIsEqualTo>"
            "</fes:Filter>"
        )
        result = xml_builder_v200.combine(spatial, other)
        assert "<fes:And>" in result
        assert "</fes:And>" in result
        assert "</fes:Filter>" in result

    def test_combine_wrapped_filter_without_closing(self, xml_builder_v200, point_wkt):
        spatial = xml_builder_v200.build_spatial_filter(
            geometry_wkt=point_wkt, geometry_property="geom"
        )
        # A Filter element without a proper closing tag
        other = (
            '<fes:Filter xmlns:fes="http://www.opengis.net/fes/2.0">'
            "<fes:PropertyIsEqualTo>test</fes:PropertyIsEqualTo>"
        )
        result = xml_builder_v200.combine(spatial, other)
        assert "<fes:And>" in result

    def test_wrap_in_filter_gml2(self, xml_builder_v100, point_wkt):
        spatial = xml_builder_v100.build_spatial_filter(
            geometry_wkt=point_wkt, geometry_property="geom"
        )
        result = xml_builder_v100.wrap_in_filter(spatial)
        assert "<ogc:Filter" in result
        assert "xmlns:ogc" in result

    def test_linestring_spatial_filter_v200(self, xml_builder_v200, linestring_wkt):
        """Exact predicates encode the geometry; BBOX would reduce it to a box."""
        result = xml_builder_v200.build_spatial_filter(
            geometry_wkt=linestring_wkt,
            geometry_property="geom",
            function=SpatialFilterFunction.INTERSECTS,
        )
        assert "<gml:LineString" in result
        assert "<gml:posList>" in result

    def test_linestring_spatial_filter_v100(self, xml_builder_v100, linestring_wkt):
        result = xml_builder_v100.build_spatial_filter(
            geometry_wkt=linestring_wkt,
            geometry_property="geom",
            function=SpatialFilterFunction.INTERSECTS,
        )
        assert "<gml:LineString" in result
        assert "<gml:coordinates>" in result


class TestSpatialFilteringSurvivesEveryEndpoint:
    """A spatial filter must actually reach the server, on any endpoint.

    Some servers apply ``cql_filter``; others accept and silently ignore it,
    returning the whole layer with HTTP 200. The two cannot be told apart from
    the capabilities document, so support is probed — these tests cover both the
    probe outcome and the XML-filter fallback.
    """

    PNW = "POLYGON((-125 45, -116 45, -116 49, -125 49, -125 45))"

    def _service(self, version=WFSVersion.VERSION_2_0_0, **kwargs):
        from unittest.mock import MagicMock

        from fangorn.roots.geospatial.ogc.services.wfs.query import WFSQueryService

        client = MagicMock()
        client.version = version
        client.default_srs = "EPSG:4326"
        client.output_format = "application/json"
        client.url = "https://example.test/wfs"
        return WFSQueryService(client, **kwargs), client

    @pytest.mark.asyncio
    async def test_an_operator_can_ask_for_an_exact_predicate(self):
        """BBOX returns a superset of the geometry, so exactness must stay
        reachable — ROOTS_OGC_WFS_SPATIAL_PREDICATE carries this through."""
        service, client = self._service(
            spatial_predicate=SpatialFilterFunction.INTERSECTS
        )
        client.applies_cql = AsyncMock(return_value=False)
        client.uses_lat_first_filters = AsyncMock(return_value=False)
        client.get_layers = AsyncMock(return_value=[])
        params = {}

        await service._add_spatial_filter(params, self.PNW, "geom", "ns:L")

        assert "<fes:Intersects>" in params["filter"]
        assert "BBOX" not in params["filter"]

    def test_cql_geometry_is_tagged_with_an_explicit_srid(self):
        """Untagged WKT is read in the LAYER's CRS — 3857 metres, not degrees."""
        service, _ = self._service()

        built = service._cql_builder.build_spatial_filter(
            geometry_wkt=self.PNW, geometry_property="geom"
        )

        assert "SRID=4326;" in built
        assert built.startswith("INTERSECTS(geom, SRID=4326;POLYGON")

    @pytest.mark.asyncio
    async def test_an_endpoint_that_ignores_cql_gets_an_xml_filter(self):
        service, client = self._service()
        client.applies_cql = AsyncMock(return_value=False)
        client.uses_lat_first_filters = AsyncMock(return_value=False)
        client.get_layers = AsyncMock(return_value=[])
        params: dict = {}

        await service._add_spatial_filter(params, self.PNW, "Shape", "ns:Airport")

        assert "cql_filter" not in params
        assert "fes:Filter" in params["filter"]
        assert "fes:BBOX" in params["filter"]
        assert "Shape" in params["filter"]

    @pytest.mark.asyncio
    async def test_an_endpoint_that_applies_cql_keeps_using_cql(self):
        service, client = self._service()
        client.applies_cql = AsyncMock(return_value=True)
        params: dict = {}

        await service._add_spatial_filter(params, self.PNW, "geom", "ns:hazards")

        assert "filter" not in params
        assert params["cql_filter"].startswith("INTERSECTS(geom, SRID=4326;")

    @pytest.mark.asyncio
    async def test_an_attribute_filter_is_translated_not_dropped(self):
        """``where=`` is translated into the XML filter when CQL is off."""
        service, client = self._service()
        client.applies_cql = AsyncMock(return_value=False)
        client.uses_lat_first_filters = AsyncMock(return_value=False)
        client.get_layers = AsyncMock(return_value=[])
        params = {"cql_filter": "mag >= 4"}

        await service._add_spatial_filter(params, self.PNW, "geom", "ns:quakes")

        assert "cql_filter" not in params
        assert "fes:And" in params["filter"]
        assert "PropertyIsGreaterThanOrEqualTo" in params["filter"]
        assert "<fes:Literal>4</fes:Literal>" in params["filter"]

    @pytest.mark.asyncio
    async def test_an_untranslatable_attribute_filter_is_refused(self):
        """An error the caller can act on beats a superset it cannot see.

        With CQL ignored and no XML equivalent there is nowhere left to apply
        the predicate, so the query must not go out claiming to be filtered.
        """
        service, client = self._service()
        client.applies_cql = AsyncMock(return_value=False)
        client.uses_lat_first_filters = AsyncMock(return_value=False)
        client.get_layers = AsyncMock(return_value=[])
        params = {"cql_filter": "mag BETWEEN 1 AND 5"}

        with pytest.raises(FilterError) as raised:
            await service._add_spatial_filter(params, self.PNW, "geom", "ns:quakes")

        message = str(raised.value)
        assert "mag BETWEEN 1 AND 5" in message
        # The message has to tell the agent what to do instead.
        assert "AND-joined comparisons" in message
        assert "SQL" in message
        assert "filter" not in params

    @pytest.mark.asyncio
    async def test_a_translatable_attribute_filter_is_never_refused(self):
        """Only the untranslatable shape fails — the documented one must not."""
        service, client = self._service()
        client.applies_cql = AsyncMock(return_value=False)
        client.uses_lat_first_filters = AsyncMock(return_value=False)
        client.get_layers = AsyncMock(return_value=[])
        params = {"cql_filter": "mag >= 4"}

        await service._add_spatial_filter(params, self.PNW, "geom", "ns:quakes")

        assert "PropertyIsGreaterThanOrEqualTo" in params["filter"]

    @pytest.mark.asyncio
    async def test_the_bbox_envelope_is_latitude_first_regardless_of_endpoint(self):
        """A urn-CRS envelope states its own axis order, so no flip is needed.

        The measured per-endpoint order still governs EXACT predicates, which
        encode a geometry rather than two corners.
        """
        for lat_first in (True, False):
            service, client = self._service()
            client.applies_cql = AsyncMock(return_value=False)
            client.uses_lat_first_filters = AsyncMock(return_value=lat_first)
            client.get_layers = AsyncMock(return_value=[])
            params: dict = {}

            await service._add_spatial_filter(params, self.PNW, "Shape", "ns:Airport")

            assert "<gml:lowerCorner>45.0 -125.0</gml:lowerCorner>" in params["filter"]
            assert 'srsName="urn:ogc:def:crs:EPSG::4326"' in params["filter"]

    def test_an_exact_predicate_still_honours_the_measured_axis_order(self):
        lat_first = XMLFilterBuilder(
            wfs_version=WFSVersion.VERSION_2_0_0, srs_name="EPSG:4326", lat_first=True
        ).build_spatial_filter(self.PNW, "Shape", SpatialFilterFunction.INTERSECTS)
        lon_first = XMLFilterBuilder(
            wfs_version=WFSVersion.VERSION_2_0_0, srs_name="EPSG:4326"
        ).build_spatial_filter(self.PNW, "Shape", SpatialFilterFunction.INTERSECTS)

        assert "45.0 -125.0" in lat_first
        assert "-125.0 45.0" in lon_first


class TestTheFilterGeometryIsMadeProjectableOnce:
    """The clamp is modeled once at the service boundary, not in each encoder.

    The SDK's default location is +-90 lat, which Web Mercator cannot project,
    so a 3857 layer rejects it. ``_add_spatial_filter`` clamps the geometry
    before it chooses CQL or XML, so both encoders stay pure — the clamp itself
    is covered in ``tests/common/test_geometry.py``.

    Which layers need it is decided by their own CRS: clamping a geographic
    layer's filter would silently drop everything above 85 degrees.
    """

    WORLD = "POLYGON((-180 -90, 180 -90, 180 90, -180 90, -180 -90))"

    def _service(self, layer_crs: str | None):
        from unittest.mock import MagicMock

        from fangorn.roots.geospatial.ogc.models.discovery import LayerInfo
        from fangorn.roots.geospatial.ogc.services.wfs.query import WFSQueryService

        client = MagicMock()
        client.version = WFSVersion.VERSION_2_0_0
        client.default_srs = "EPSG:4326"
        client.output_format = "application/json"
        client.url = "https://example.test/wfs"
        client.applies_cql = AsyncMock(return_value=True)
        client.get_layers = AsyncMock(
            return_value=[LayerInfo(typename="ns:layer", crs=layer_crs)]
        )
        return WFSQueryService(client)

    @pytest.mark.parametrize(
        "layer_crs",
        ["EPSG:3857", "urn:ogc:def:crs:EPSG::3857", "EPSG:900913"],
    )
    @pytest.mark.asyncio
    async def test_a_mercator_layer_gets_a_clamped_filter(self, layer_crs):
        """Unclamped, a 3857 layer rejects the whole-world default outright."""
        service = self._service(layer_crs)
        params: dict = {}

        await service._add_spatial_filter(params, self.WORLD, "geom", "ns:layer")

        assert "85.051" in params["cql_filter"]
        assert "-90" not in params["cql_filter"]

    @pytest.mark.parametrize(
        "layer_crs", ["EPSG:4326", "urn:ogc:def:crs:EPSG::4326", "EPSG:32632"]
    )
    @pytest.mark.asyncio
    async def test_a_layer_that_reaches_the_pole_keeps_its_filter(self, layer_crs):
        """Clamping here would drop every feature above 85 with HTTP 200."""
        service = self._service(layer_crs)
        params: dict = {}

        await service._add_spatial_filter(params, self.WORLD, "geom", "ns:layer")

        assert "-180 -90" in params["cql_filter"]
        assert "85.051" not in params["cql_filter"]

    @pytest.mark.asyncio
    async def test_an_unknown_crs_clamps(self):
        """A visible rejection on a projected layer is the worse trade."""
        service = self._service(None)
        params: dict = {}

        await service._add_spatial_filter(params, self.WORLD, "geom", "ns:layer")

        assert "85.051" in params["cql_filter"]

    @pytest.mark.asyncio
    async def test_the_boundary_clamps_before_the_encoder(self):
        from fangorn.roots.geospatial.ogc.services.wfs.query import WFSQueryService

        client = AsyncMock()
        client.version = WFSVersion.VERSION_2_0_0
        client.applies_cql = AsyncMock(return_value=True)
        service = WFSQueryService(client)

        params: dict = {}
        await service._add_spatial_filter(params, self.WORLD, "geom", "ns:layer")

        assert "SRID=4326;" in params["cql_filter"]
        assert "-90" not in params["cql_filter"]
        assert "85.051" in params["cql_filter"]


class TestBboxIsTheDefaultSpatialPredicate:
    """BBOX is the default spatial predicate, and its encoding is exact.

    An exact Intersects walks every geometry and can time out the gateway on a
    large layer, while BBOX is answered from the bounding-box index. Two encoding
    details are load-bearing: BBOX needs a gml:Envelope, not a gml:Polygon, and
    the envelope must use the urn CRS with latitude-first corners — the short
    lon/lat form silently returns zero rows on some endpoints.
    """

    PNW = "POLYGON((-125 42, -116 42, -116 49, -125 49, -125 42))"

    def _builder(self, version=WFSVersion.VERSION_2_0_0):
        return XMLFilterBuilder(wfs_version=version, srs_name="EPSG:4326")

    def test_bbox_is_the_default(self):
        built = self._builder().build_spatial_filter(self.PNW, "Shape")

        assert "<fes:BBOX>" in built
        assert "Intersects" not in built

    def test_bbox_carries_an_envelope_not_a_polygon(self):
        """A gml:Polygon inside fes:BBOX is rejected; it must be an Envelope."""
        built = self._builder().build_spatial_filter(self.PNW, "Shape")

        assert "gml:Envelope" in built
        assert "gml:Polygon" not in built
        assert "posList" not in built

    def test_the_envelope_is_latitude_first_with_a_urn_crs(self):
        """The envelope uses the urn CRS with latitude-first corners."""
        built = self._builder().build_spatial_filter(self.PNW, "Shape")

        assert 'srsName="urn:ogc:def:crs:EPSG::4326"' in built
        assert "<gml:lowerCorner>42.0 -125.0</gml:lowerCorner>" in built
        assert "<gml:upperCorner>49.0 -116.0</gml:upperCorner>" in built

    def test_a_non_rectangular_geometry_reduces_to_its_extent(self):
        triangle = "POLYGON((-125 42, -116 42, -120 49, -125 42))"

        built = self._builder().build_spatial_filter(triangle, "Shape")

        assert "<gml:lowerCorner>42.0 -125.0</gml:lowerCorner>" in built
        assert "<gml:upperCorner>49.0 -116.0</gml:upperCorner>" in built

    def test_exact_intersects_is_still_available_on_request(self):
        built = self._builder().build_spatial_filter(
            self.PNW, "Shape", SpatialFilterFunction.INTERSECTS
        )

        assert "<fes:Intersects>" in built
        assert "gml:Polygon" in built  # exact geometry, not a box

    def test_bbox_is_not_axis_flipped_twice(self):
        """The envelope sets its own order, so a lat-first client must not flip."""
        flipped = XMLFilterBuilder(
            wfs_version=WFSVersion.VERSION_2_0_0,
            srs_name="EPSG:4326",
            lat_first=True,
        ).build_spatial_filter(self.PNW, "Shape")

        assert "<gml:lowerCorner>42.0 -125.0</gml:lowerCorner>" in flipped

    def test_wfs1_keeps_the_ogc_prefix(self):
        built = self._builder(WFSVersion.VERSION_1_1_0).build_spatial_filter(
            self.PNW, "Shape"
        )

        assert "<ogc:BBOX>" in built
        assert "ogc:PropertyName" in built

    def test_wfs110_envelope_uses_the_gml31_namespace(self):
        """GML 3.1 shares the plain gml namespace; only 3.2 moved to its own."""
        built = self._builder(WFSVersion.VERSION_1_1_0).build_spatial_filter(
            self.PNW, "Shape"
        )

        assert 'xmlns:gml="http://www.opengis.net/gml"' in built
        assert "gml/3.2" not in built
        assert "<gml:Envelope" in built

    def test_wfs100_emits_a_gml2_box_not_an_envelope(self):
        """Filter 1.0 has no gml:Envelope — a BBOX takes a gml:Box, and GML 2
        has no urn CRS form to state an axis order with."""
        built = self._builder(WFSVersion.VERSION_1_0_0).build_spatial_filter(
            self.PNW, "Shape"
        )

        assert "<gml:Box" in built
        assert "Envelope" not in built
        assert 'xmlns:gml="http://www.opengis.net/gml"' in built
        assert 'srsName="EPSG:4326"' in built
        assert "urn:ogc:def:crs" not in built
        # GML 2 corners are comma-separated x,y pairs, lon first.
        assert "<gml:coordinates>-125.0,42.0 -116.0,49.0</gml:coordinates>" in built


class TestCqlIsProbedNotAssumed:
    """Whether an endpoint APPLIES cql_filter is measured, never read from XML.

    Servers do not advertise CQL support, and some accept ``cql_filter`` then
    discard it, so text-sniffing the capabilities document cannot work. ``1=0``
    names no column, so it is valid against any schema: an engine that parses it
    must match nothing, and one that returns the full layer never looked at it.
    """

    def _client(self, supports_cql=True, client_cls=None):
        from unittest.mock import MagicMock

        from fangorn.roots.geospatial.ogc.clients.wfs.v200 import WFS200Client

        return (client_cls or WFS200Client)(
            url="https://example.test/wfs",
            http_client=MagicMock(),
            supports_cql=supports_cql,
        )

    @staticmethod
    def _hits(*counts, attribute="numberMatched"):
        """An HTTP client whose successive replies report these hit counts."""
        client = MagicMock()
        client.get = AsyncMock(
            side_effect=[
                MagicMock(text=f'<wfs:FeatureCollection {attribute}="{n}"/>')
                for n in counts
            ]
        )
        return client

    @pytest.mark.asyncio
    async def test_wfs110_counts_are_read_from_numberOfFeatures(self):
        """1.x reports the count under a different attribute than 2.0 does."""
        from fangorn.roots.geospatial.ogc.clients.wfs.v110 import WFS110Client

        client = self._client(client_cls=WFS110Client)
        client._http_client = self._hits(18701, 18701, attribute="numberOfFeatures")

        assert await client.applies_cql("ns:Airport") is False

    @pytest.mark.asyncio
    async def test_wfs100_is_not_probed_at_all(self):
        """1.0.0 has no resultType=hits, so probing it would download the whole
        layer twice to learn nothing. It keeps its configured value."""
        from fangorn.roots.geospatial.ogc.clients.wfs.v100 import WFS100Client

        client = self._client(client_cls=WFS100Client)
        client._http_client = self._hits(18701, 18701)

        assert await client.applies_cql("ns:Airport") is True
        client._http_client.get.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_filter_that_changes_nothing_means_cql_is_ignored(self):
        """An unchanged count across an always-false filter means CQL is ignored."""
        client = self._client()
        client._http_client = self._hits(18701, 18701)

        assert await client.applies_cql("ns:Airport") is False

    @pytest.mark.asyncio
    async def test_a_filter_that_matches_nothing_means_cql_is_applied(self):
        """An always-false filter matching zero features means CQL is applied."""
        client = self._client()
        client._http_client = self._hits(64840, 0)

        assert await client.applies_cql("ns:hazards") is True

    @pytest.mark.asyncio
    async def test_the_probe_result_is_cached(self):
        client = self._client()
        client._http_client = self._hits(18701, 18701)

        await client.applies_cql("ns:Airport")
        await client.applies_cql("ns:Airport")

        assert client._http_client.get.await_count == 2  # not four

    @pytest.mark.asyncio
    async def test_an_explicit_opt_out_is_never_overridden(self):
        """Probing only turns support OFF — an operator's choice stands."""
        client = self._client(supports_cql=False)
        client._http_client = self._hits(0, 0)

        assert await client.applies_cql("ns:hazards") is False
        client._http_client.get.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_inconclusive_probe_leaves_a_working_endpoint_alone(self):
        """Never degrade an endpoint because a probe was unreadable."""
        client = self._client()
        client._http_client = MagicMock()
        client._http_client.get = AsyncMock(side_effect=RuntimeError("boom"))

        assert await client.applies_cql("ns:hazards") is True

    @pytest.mark.asyncio
    async def test_a_partial_reduction_is_not_treated_as_ignored(self):
        """Only an EXACTLY unchanged count proves the filter did nothing."""
        client = self._client()
        client._http_client = self._hits(18701, 900)

        assert await client.applies_cql("ns:Airport") is True

    @pytest.mark.asyncio
    async def test_an_empty_layer_proves_nothing_and_is_not_cached(self):
        """A layer that is empty either way measures the layer, not the server.

        The cache is per client while the probe is per layer, so caching a
        zero/zero result would let one empty layer declare CQL working for every
        other layer on the service — the unfiltered whole-layer answer this
        probe exists to prevent.
        """
        client = self._client()
        client._http_client = self._hits(0, 0)

        assert await client.applies_cql("ns:EmptyLayer") is True
        assert client._cql_applied is None

    @pytest.mark.asyncio
    async def test_the_next_layer_re_probes_after_an_empty_one(self):
        client = self._client()
        client._http_client = self._hits(0, 0, 18701, 18701)

        await client.applies_cql("ns:EmptyLayer")

        assert await client.applies_cql("ns:Airport") is False
        assert client._http_client.get.await_count == 4

    @pytest.mark.asyncio
    async def test_concurrent_first_queries_probe_once(self):
        """One client serves every tool call, so the probe must not multiply.

        Without a lock the check, the two awaits and the cache write interleave:
        ten concurrent first queries each probe, and the last to finish decides
        for the client's lifetime.
        """
        client = self._client()
        client._http_client = self._hits(18701, 18701)

        decided = await asyncio.gather(
            *(client.applies_cql("ns:Airport") for _ in range(10))
        )

        assert decided == [False] * 10
        assert client._http_client.get.await_count == 2


class TestAxisOrderIsProbedNotAssumed:
    """Filter axis order is measured per endpoint, because servers disagree.

    A urn-form CRS uses CRS-native (latitude-first) order while the short
    ``EPSG:4326`` form is lon/lat; servers implement this inconsistently, and a
    wrong guess fails either loudly (HTTP 400) or silently (zero features), so
    the order is probed rather than assumed.
    """

    def _client(self):
        from unittest.mock import MagicMock

        from fangorn.roots.geospatial.ogc.clients.wfs.v200 import WFS200Client

        return WFS200Client(
            url="https://example.test/wfs",
            http_client=MagicMock(),
        )

    @staticmethod
    def _post_hits(*counts):
        client = MagicMock()
        client.post = AsyncMock(
            side_effect=[
                MagicMock(text=f'<wfs:FeatureCollection numberMatched="{n}"/>')
                for n in counts
            ]
        )
        return client

    BBOX = [-125.0, 45.0, -116.0, 49.0]

    @pytest.mark.asyncio
    async def test_lon_first_wins_when_it_finds_features(self):
        client = self._client()
        client._http_client = self._post_hits(2000)

        assert await client.uses_lat_first_filters("l", "geom", self.BBOX) is False
        assert client._http_client.post.await_count == 1  # no second probe needed

    @pytest.mark.asyncio
    async def test_lat_first_is_adopted_when_lon_first_finds_nothing(self):
        client = self._client()
        client._http_client = self._post_hits(0, 18665)

        assert await client.uses_lat_first_filters("l", "Shape", self.BBOX) is True

    @pytest.mark.asyncio
    async def test_the_spec_default_stands_when_neither_order_matches(self):
        client = self._client()
        client._http_client = self._post_hits(0, 0)

        assert await client.uses_lat_first_filters("l", "geom", self.BBOX) is False

    @pytest.mark.asyncio
    async def test_no_advertised_extent_means_no_probe(self):
        client = self._client()
        client._http_client = self._post_hits(0, 0)

        assert await client.uses_lat_first_filters("l", "geom", None) is False
        client._http_client.post.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_the_result_is_cached(self):
        client = self._client()
        client._http_client = self._post_hits(0, 18665)

        await client.uses_lat_first_filters("l", "Shape", self.BBOX)
        await client.uses_lat_first_filters("l", "Shape", self.BBOX)

        assert client._http_client.post.await_count == 2  # not four

    @pytest.mark.asyncio
    async def test_the_probe_sends_what_a_real_query_would_send(self):
        """The probe encodes through the query's builder, so it measures the
        order the query will actually use."""
        client = self._client()
        client._http_client = self._post_hits(2000)

        await client.uses_lat_first_filters("ns:L", "geom", self.BBOX)

        body = client._http_client.post.await_args.kwargs["data"]
        expected = XMLFilterBuilder(
            wfs_version=WFSVersion.VERSION_2_0_0
        ).build_spatial_filter(
            geometry_wkt=_inset_extent_wkt(self.BBOX),
            geometry_property="geom",
            function=SpatialFilterFunction.INTERSECTS,
        )
        assert 'resultType="hits"' in body
        assert expected in body

    @pytest.mark.asyncio
    async def test_a_failed_probe_degrades_to_the_default_and_caches_it(self):
        """A flaky endpoint must cost accuracy, not the query.

        Re-raising here would fail every spatial query on it; not caching would
        re-probe it twice per query, which is two more requests it cannot serve.
        """
        client = self._client()
        client._http_client = MagicMock()
        client._http_client.post = AsyncMock(side_effect=RuntimeError("boom"))
        extent = [-125, 42, -116, 49]

        assert await client.uses_lat_first_filters("ns:L", "Shape", extent) is False
        assert client._filter_axis_lat_first is False

        await client.uses_lat_first_filters("ns:L", "Shape", extent)

        assert client._http_client.post.await_count == 1

    @pytest.mark.asyncio
    async def test_wfs100_is_not_probed_at_all(self):
        """1.0.0 cannot answer a hits request, so the axis order is not measured
        there; the spec-compliant lon/lat default stands."""
        from unittest.mock import MagicMock

        from fangorn.roots.geospatial.ogc.clients.wfs.v100 import WFS100Client

        client = WFS100Client(url="https://example.test/wfs", http_client=MagicMock())
        client._http_client = self._post_hits(0, 18665)

        assert (
            await client.uses_lat_first_filters("ns:L", "Shape", [-125, 42, -116, 49])
            is False
        )
        client._http_client.post.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_concurrent_first_queries_probe_once(self):
        """Same shared-client race as the CQL probe, same lock."""
        client = self._client()
        client._http_client = self._post_hits(0, 18665)

        decided = await asyncio.gather(
            *(
                client.uses_lat_first_filters("ns:L", "Shape", [-125, 42, -116, 49])
                for _ in range(10)
            )
        )

        assert decided == [True] * 10
        assert client._http_client.post.await_count == 2

    def test_the_probe_box_stays_inside_the_advertised_extent(self):
        """A filter touching the poles or antimeridian can be rejected."""
        extent = _inset_extent_wkt([-180.0, -90.0, 180.0, 90.0])

        assert extent is not None
        minx, miny, maxx, maxy = wkt.loads(extent).bounds
        assert -180.0 < minx and maxx < 180.0
        assert -90.0 < miny and maxy < 90.0

    def test_an_unusable_extent_is_rejected(self):
        assert _inset_extent_wkt([1.0, 2.0, 1.0, 2.0]) is None
        assert _inset_extent_wkt([1.0, 2.0]) is None
        assert _inset_extent_wkt(None) is None


class TestWhereClauseTranslation:
    """``where=`` is documented as "a server-side row filter on a source
    column", so that shape must survive when CQL is ignored — and anything
    outside it must be refused rather than mistranslated."""

    V = WFSVersion.VERSION_2_0_0

    @pytest.mark.parametrize(
        ("expression", "element", "literal"),
        [
            ("mag >= 4", "PropertyIsGreaterThanOrEqualTo", "4"),
            ("mag > 4", "PropertyIsGreaterThan", "4"),
            ("mag <= 4", "PropertyIsLessThanOrEqualTo", "4"),
            ("mag < 4", "PropertyIsLessThan", "4"),
            ("sig <> 'Y'", "PropertyIsNotEqualTo", "Y"),
            ("sig != 'Y'", "PropertyIsNotEqualTo", "Y"),
            ("prod_type = 'Heat Advisory'", "PropertyIsEqualTo", "Heat Advisory"),
        ],
    )
    def test_comparison_operators_round_trip(self, expression, element, literal):
        built = XMLFilterBuilder(wfs_version=self.V).build_attribute_filter(expression)

        assert built is not None
        assert element in built
        assert f"<fes:Literal>{literal}</fes:Literal>" in built

    def test_and_joined_clauses_become_a_single_and(self):
        built = XMLFilterBuilder(wfs_version=self.V).build_attribute_filter(
            "a = 1 AND b <= 2"
        )

        assert built is not None
        assert built.startswith("<fes:And>")
        assert built.count("<fes:ValueReference>") == 2

    def test_a_doubled_quote_unescapes(self):
        built = XMLFilterBuilder(wfs_version=self.V).build_attribute_filter(
            "name = 'O''Hare'"
        )

        assert built is not None
        assert "<fes:Literal>O'Hare</fes:Literal>" in built

    def test_xml_special_characters_are_escaped(self):
        built = XMLFilterBuilder(wfs_version=self.V).build_attribute_filter(
            "name = 'Smith & Sons'"
        )

        assert built is not None
        assert "Smith &amp; Sons" in built

    def test_wfs1_uses_the_ogc_namespace_and_property_name(self):
        built = XMLFilterBuilder(
            wfs_version=WFSVersion.VERSION_1_1_0
        ).build_attribute_filter("mag >= 4")

        assert built is not None
        assert "ogc:PropertyName" in built
        assert "fes:" not in built

    @pytest.mark.parametrize(
        "expression",
        [
            "mag BETWEEN 1 AND 5",
            "a = 1 OR b = 2",
            "upper(name) = 'X'",
            "NAME LIKE '%x%'",
            "mag >=",
            "= 4",
            "",
            "   ",
            "mag 4",
            "name = 'unclosed",
        ],
    )
    def test_anything_it_cannot_express_is_refused(self, expression):
        """Returning None lets the caller warn; a guess would silently mislead."""
        builder = XMLFilterBuilder(wfs_version=self.V)

        assert builder.build_attribute_filter(expression) is None
