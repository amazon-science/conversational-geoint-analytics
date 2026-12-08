"""Tests for the pure SVG render service."""

from __future__ import annotations

from xml.etree import ElementTree

import geopandas as gpd
import pytest
from shapely.geometry import Polygon

from fangorn.roots.geospatial.geoprocessing.services.svg_render import (
    render_svg,
    render_svg_from_gdf,
    to_svg_document,
)


def _square(minx=0, miny=0, maxx=10, maxy=10, name="Testland"):
    return {
        "geometry": {
            "type": "Polygon",
            "coordinates": [
                [[minx, miny], [maxx, miny], [maxx, maxy], [minx, maxy], [minx, miny]]
            ],
        },
        "properties": {"name": name},
    }


class TestRenderSVG:
    def test_view_box_and_projection_metadata(self):
        bm = render_svg([_square()], width=100, height=80)
        assert bm.view_box == "0 0 100 80"
        assert bm.projection == "equirectangular"
        assert bm.width == 100 and bm.height == 80
        assert bm.bbox == [0.0, 0.0, 10.0, 10.0]

    def test_emits_one_path_per_feature_with_name(self):
        bm = render_svg([_square(name="Alpha"), _square(name="Beta")])
        assert [f.name for f in bm.features] == ["Alpha", "Beta"]
        assert all(f.d.startswith("M") and f.d.endswith("Z") for f in bm.features)

    def test_labels_from_id_when_no_name(self):
        top = {**_square(), "properties": {"id": "top-99"}}
        top["id"] = "top-99"
        prop = {**_square(), "properties": {"id": "prop-7"}}
        anon = {**_square(), "properties": {}}
        bm = render_svg([top, prop, anon], bbox=[-1, -1, 11, 11])
        assert [f.name for f in bm.features] == ["top-99", "prop-7", "region"]

    def test_y_axis_is_flipped_for_svg(self):
        bm = render_svg([_square()], width=100, height=100)
        d = bm.features[0].d
        # First vertex is (minLon, minLat) -> (x=0, y=height).
        assert d.startswith("M0.0,100.0")
        # Contains the top edge at y=0.
        assert "0.0,0.0" in d

    def test_mercator_differs_from_equirectangular_off_equator(self):
        feat = {
            "geometry": {
                "type": "Polygon",
                "coordinates": [
                    [[0, 40], [10, 40], [10, 50], [10, 60], [0, 60], [0, 40]]
                ],
            },
            "properties": {"name": "Testland"},
        }
        eq = render_svg(
            [feat],
            width=100,
            height=100,
            projection="equirectangular",
            tolerance_px=0,
        )
        me = render_svg(
            [feat],
            width=100,
            height=100,
            projection="mercator",
            tolerance_px=0,
        )
        assert eq.features[0].d != me.features[0].d
        assert me.projection_hint.kind == "mercator"
        assert "ymerc" in me.projection_hint.formula

    def test_bbox_override_clips_features(self):
        # Two squares; a bbox around only the first should drop the second.
        far = _square(minx=100, miny=100, maxx=110, maxy=110, name="Far")
        near = _square(name="Near")
        bm = render_svg([near, far], bbox=[-1, -1, 11, 11], width=100, height=100)
        assert [f.name for f in bm.features] == ["Near"]

    def test_simplify_reduces_vertex_count(self):
        # A many-vertex circle simplifies to far fewer points at coarse tol.
        import numpy as np
        from shapely.geometry import Polygon as P

        angles = np.linspace(0, 2 * np.pi, 200, endpoint=False)
        ring = [(5 + 4 * np.cos(a), 5 + 4 * np.sin(a)) for a in angles]
        feat = {"geometry": P(ring).__geo_interface__, "properties": {"name": "Circle"}}

        fine = render_svg([feat], width=100, height=100, tolerance_px=0.1)
        coarse = render_svg([feat], width=100, height=100, tolerance_px=5.0)
        assert coarse.features[0].d.count("L") < fine.features[0].d.count("L")

    def test_enforces_path_byte_limit(self):
        # With simplification disabled (tolerance_px=0 => no per-scale
        # simplification), enough high-vertex polygons overflow the path
        # budget on every pass, so the render must fail loudly rather than
        # return an over-budget payload.
        import numpy as np
        from shapely.geometry import Polygon as P

        angles = np.linspace(0, 2 * np.pi, 400, endpoint=False)
        features = []
        for k in range(60):
            cx = (k % 10) * 8.0
            cy = (k // 10) * 8.0
            ring = [(cx + 3 * np.cos(a), cy + 3 * np.sin(a)) for a in angles]
            features.append({
                "geometry": P(ring).__geo_interface__,
                "properties": {"name": f"r{k}"},
            })

        with pytest.raises(ValueError, match="exceed the .* limit"):
            render_svg(features, width=2000, height=2000, tolerance_px=0.0)

    def test_rejects_unknown_projection(self):
        with pytest.raises(ValueError, match="Unsupported projection"):
            render_svg([_square()], projection="azimuthal")

    def test_rejects_malformed_bbox(self):
        with pytest.raises(ValueError, match="bbox"):
            render_svg([_square()], bbox=[0, 0, 10])
        with pytest.raises(ValueError, match="bbox"):
            render_svg([_square()], bbox=[10, 10, 0, 0])

    def test_raises_when_no_features(self):
        with pytest.raises(ValueError, match="No boundary features"):
            render_svg([])

    def test_raises_when_nothing_intersects_view(self):
        far = _square(minx=100, miny=100, maxx=110, maxy=110)
        with pytest.raises(ValueError, match="did not intersect"):
            render_svg([far], bbox=[-1, -1, 1, 1])

    def test_holes_are_emitted_as_extra_subpaths(self):
        outer = [(0, 0), (10, 0), (10, 10), (0, 10)]
        hole = [(3, 3), (7, 3), (7, 7), (3, 7)]
        poly = Polygon(outer, [hole])
        feat = {"geometry": poly.__geo_interface__, "properties": {"name": "Ring"}}
        bm = render_svg([feat], width=100, height=100, tolerance_px=0.0)
        # Two subpaths -> two 'M' move commands.
        assert bm.features[0].d.count("M") == 2


class TestRenderSVGFromGdf:
    def test_renders_from_geodataframe(self):
        gdf = gpd.GeoDataFrame(
            {"name": ["Testland"], "pop": [123]},
            geometry=[Polygon([(0, 0), (10, 0), (10, 10), (0, 10)])],
            crs="EPSG:4326",
        )
        bm = render_svg_from_gdf(gdf, width=100, height=100)
        assert bm.features[0].name == "Testland"
        assert bm.features[0].d.startswith("M")

    def test_labels_from_id_column_when_no_name(self):
        gdf = gpd.GeoDataFrame(
            {"id": ["FR"]},
            geometry=[Polygon([(0, 0), (10, 0), (10, 10), (0, 10)])],
            crs="EPSG:4326",
        )
        bm = render_svg_from_gdf(gdf, width=100, height=100)
        assert bm.features[0].name == "FR"

    def test_labels_from_row_index_when_no_name_or_id(self):
        # Neither name nor id column: the row index becomes the feature id.
        gdf = gpd.GeoDataFrame(
            geometry=[Polygon([(0, 0), (10, 0), (10, 10), (0, 10)])],
            index=["idx-3"],
            crs="EPSG:4326",
        )
        bm = render_svg_from_gdf(gdf, width=100, height=100)
        assert bm.features[0].name == "idx-3"

    def test_skips_empty_geometries(self):
        gdf = gpd.GeoDataFrame(
            {"name": ["A", "Empty"]},
            geometry=[
                Polygon([(0, 0), (10, 0), (10, 10), (0, 10)]),
                Polygon(),
            ],
            crs="EPSG:4326",
        )
        bm = render_svg_from_gdf(gdf, width=100, height=100)
        assert [f.name for f in bm.features] == ["A"]

    def test_raises_when_all_empty(self):
        gdf = gpd.GeoDataFrame(
            {"name": ["Empty"]}, geometry=[Polygon()], crs="EPSG:4326"
        )
        with pytest.raises(ValueError, match="no non-empty geometries"):
            render_svg_from_gdf(gdf)

    def test_repairs_invalid_geometry_instead_of_raising(self):
        """Authoritative boundary data ships invalid polygons; render anyway.

        Regression for a live failure: rendering the ESRI Mediterranean
        boundaries raised ``TopologyException: unable to assign free hole to a
        shell`` from GEOS during the clip, and only succeeded after the caller
        ran ST_MakeValid by hand. The renderer must repair invalid input itself.

        The bowtie below (a self-intersecting exterior ring) is exactly the
        shape GEOS rejects on intersection — shapely reports it invalid, and the
        pre-fix code raised on ``geom.intersection`` before any clipping.
        """
        bowtie = Polygon([(0, 0), (10, 10), (10, 0), (0, 10), (0, 0)])
        assert not bowtie.is_valid, "test fixture must be an invalid polygon"
        gdf = gpd.GeoDataFrame({"name": ["Bowtie"]}, geometry=[bowtie], crs="EPSG:4326")

        bm = render_svg_from_gdf(gdf, width=100, height=100)

        assert bm.features, "invalid geometry was dropped instead of repaired"
        assert bm.features[0].d.startswith("M")


class TestToSvgDocument:
    """Serialization to a standalone SVG document.

    The encoding is deterministic rather than an agent format choice, so these
    pin the properties the rest of the platform depends on: well-formed XML the
    SVG validator accepts, outline-only boundaries so overlaid data stays
    visible, and a named group an overlay can be appended beside.
    """

    def test_is_well_formed_xml_with_the_render_viewbox(self):
        bm = render_svg([_square()], width=800, height=500)
        svg = to_svg_document(bm)

        root = ElementTree.fromstring(svg)
        assert root.tag == "{http://www.w3.org/2000/svg}svg"
        assert root.get("viewBox") == "0 0 800 500"
        assert root.get("width") == "800"

    def test_boundaries_are_outline_only_in_a_named_group(self):
        bm = render_svg([_square()], width=100, height=100)
        svg = to_svg_document(bm)

        root = ElementTree.fromstring(svg)
        group = root.find("{http://www.w3.org/2000/svg}g")
        assert group.get("id") == "boundaries"
        # A filled boundary would obscure whatever is drawn over it.
        assert group.get("fill") == "none"
        assert group.get("stroke")
        paths = group.findall("{http://www.w3.org/2000/svg}path")
        assert [p.get("d") for p in paths] == [f.d for f in bm.features]

    def test_declares_no_doctype_or_entities(self):
        """The platform's SVG validator rejects both (XXE surface)."""
        svg = to_svg_document(render_svg([_square()], width=100, height=100))
        assert "<!DOCTYPE" not in svg
        assert "<!ENTITY" not in svg

    def test_escapes_feature_names_and_attribution(self):
        """A name from source data must not be able to break out of the markup."""
        bm = render_svg(
            [_square(name='Ampersand & "quote" <tag>')],
            width=100,
            height=100,
            attribution="Boundaries: A & B",
        )
        svg = to_svg_document(bm)

        # Parses, so nothing escaped the attribute/text context.
        root = ElementTree.fromstring(svg)
        path = root.find(
            "{http://www.w3.org/2000/svg}g/{http://www.w3.org/2000/svg}path"
        )
        assert path.get("data-name") == 'Ampersand & "quote" <tag>'
        text = root.find("{http://www.w3.org/2000/svg}text")
        assert text.text == "Boundaries: A & B"

    def test_omits_the_attribution_element_when_there_is_none(self):
        svg = to_svg_document(render_svg([_square()], width=100, height=100))
        assert "<text" not in svg

    def test_labels_do_not_become_ids(self):
        """A label is not a valid, unique id — it must not be emitted as one.

        Country names contain spaces (illegal in an XML name) and repeat across
        a world dataset, so using them as `id` produced invalid, duplicated ids.
        """
        bm = render_svg(
            [
                _square(name="Test Region"),
                _square(minx=20, maxx=30, name="Test Region"),
            ],
            width=100,
            height=100,
        )
        svg = to_svg_document(bm)

        assert 'id="Test Region"' not in svg
        root = ElementTree.fromstring(svg)
        paths = root.findall(
            "{http://www.w3.org/2000/svg}g/{http://www.w3.org/2000/svg}path"
        )
        assert [p.get("data-name") for p in paths] == ["Test Region", "Test Region"]
        # The only id in the document is the group's.
        assert [p.get("id") for p in paths] == [None, None]
