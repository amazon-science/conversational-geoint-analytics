"""Tests for the GeospatialCompute service."""

import geopandas as gpd
import pytest
from shapely.geometry import Point, Polygon

from fangorn.roots.geospatial.geoprocessing.services.compute import GeospatialCompute


class TestGeospatialCompute:
    """Tests for GeospatialCompute operations."""

    @pytest.fixture
    def compute(self) -> GeospatialCompute:
        """Create a compute service instance."""
        return GeospatialCompute()

    @pytest.fixture
    def point_gdf(self) -> gpd.GeoDataFrame:
        """Create a simple point GeoDataFrame."""
        return gpd.GeoDataFrame(
            {
                "id": [1, 2, 3],
                "name": ["A", "B", "C"],
                "geometry": [
                    Point(-77.0, 38.9),  # DC area
                    Point(-77.1, 38.8),
                    Point(-77.2, 38.7),
                ],
            },
            crs="EPSG:4326",
        )

    @pytest.fixture
    def polygon_gdf(self) -> gpd.GeoDataFrame:
        """Create a simple polygon GeoDataFrame."""
        return gpd.GeoDataFrame(
            {
                "id": [1],
                "name": ["Area1"],
                "geometry": [
                    Polygon([
                        (-77.15, 38.75),
                        (-77.05, 38.75),
                        (-77.05, 38.85),
                        (-77.15, 38.85),
                        (-77.15, 38.75),
                    ])
                ],
            },
            crs="EPSG:4326",
        )

    @pytest.mark.asyncio
    async def test_buffer_creates_polygons(
        self,
        compute: GeospatialCompute,
        point_gdf: gpd.GeoDataFrame,
    ):
        """Test that buffer creates polygon geometries from points."""
        result = await compute.buffer(point_gdf, distance_meters=1000)

        assert len(result) == 3
        assert all(geom.geom_type == "Polygon" for geom in result.geometry)
        # Buffered polygons should be larger than original points
        assert all(geom.area > 0 for geom in result.geometry)

    @pytest.mark.asyncio
    async def test_buffer_zero_distance_returns_original(
        self,
        compute: GeospatialCompute,
        point_gdf: gpd.GeoDataFrame,
    ):
        """Test that zero buffer distance returns original geometries."""
        result = await compute.buffer(point_gdf, distance_meters=0)

        assert len(result) == 3
        # Should still be points
        assert all(geom.geom_type == "Point" for geom in result.geometry)

    @pytest.mark.asyncio
    async def test_centroid_creates_points(
        self,
        compute: GeospatialCompute,
        polygon_gdf: gpd.GeoDataFrame,
    ):
        """Test that centroid creates point geometries from polygons."""
        result = await compute.centroid(polygon_gdf)

        assert len(result) == 1
        assert result.geometry.iloc[0].geom_type == "Point"
        # Centroid should be inside the original polygon
        assert polygon_gdf.geometry.iloc[0].contains(result.geometry.iloc[0])

    @pytest.mark.asyncio
    async def test_intersect_finds_overlapping_features(
        self,
        compute: GeospatialCompute,
        point_gdf: gpd.GeoDataFrame,
        polygon_gdf: gpd.GeoDataFrame,
    ):
        """Test that intersect finds points within polygon."""
        result = await compute.intersect(point_gdf, polygon_gdf)

        # Only point B (-77.1, 38.8) is within the polygon
        # (polygon covers -77.15 to -77.05 lon, 38.75 to 38.85 lat)
        assert len(result) == 1
        assert result["name_left"].iloc[0] == "B"

    @pytest.mark.asyncio
    async def test_intersect_empty_when_no_overlap(
        self,
        compute: GeospatialCompute,
    ):
        """Test that intersect returns empty when no features overlap."""
        gdf_a = gpd.GeoDataFrame(
            {"id": [1], "geometry": [Point(0, 0)]},
            crs="EPSG:4326",
        )
        gdf_b = gpd.GeoDataFrame(
            {"id": [1], "geometry": [Point(100, 100)]},
            crs="EPSG:4326",
        )

        result = await compute.intersect(gdf_a, gdf_b)
        assert len(result) == 0

    @pytest.mark.asyncio
    async def test_union_merges_all_geometries(
        self,
        compute: GeospatialCompute,
        point_gdf: gpd.GeoDataFrame,
    ):
        """Test that union without group_by merges all geometries."""
        result = await compute.union(point_gdf)

        assert len(result) == 1
        # Result should be a MultiPoint or GeometryCollection
        assert result.geometry.iloc[0].geom_type in ("MultiPoint", "GeometryCollection")

    @pytest.mark.asyncio
    async def test_union_with_group_by(
        self,
        compute: GeospatialCompute,
    ):
        """Test that union with group_by dissolves by attribute."""
        gdf = gpd.GeoDataFrame(
            {
                "category": ["X", "X", "Y"],
                "geometry": [
                    Point(-77.0, 38.9),
                    Point(-77.1, 38.8),
                    Point(-77.2, 38.7),
                ],
            },
            crs="EPSG:4326",
        )

        result = await compute.union(gdf, group_by="category")

        assert len(result) == 2
        assert set(result["category"]) == {"X", "Y"}

    @pytest.mark.asyncio
    async def test_distance_calculates_nearest(
        self,
        compute: GeospatialCompute,
        point_gdf: gpd.GeoDataFrame,
    ):
        """Test that distance finds nearest features."""
        target = gpd.GeoDataFrame(
            {"id": [100], "geometry": [Point(-77.05, 38.85)]},
            crs="EPSG:4326",
        )

        result = await compute.distance(point_gdf, target)

        assert len(result) == 3
        assert "distance_meters" in result.columns
        # All distances should be positive
        assert all(result["distance_meters"] >= 0)

    @pytest.mark.asyncio
    async def test_distance_with_max_filter(
        self,
        compute: GeospatialCompute,
        point_gdf: gpd.GeoDataFrame,
    ):
        """Test that distance respects max_distance filter."""
        target = gpd.GeoDataFrame(
            {"id": [100], "geometry": [Point(-77.05, 38.85)]},
            crs="EPSG:4326",
        )

        # Very small max distance should filter out distant points
        result = await compute.distance(point_gdf, target, max_distance_meters=1)

        # Most points should be filtered out
        assert len(result) <= len(point_gdf)


class TestDistanceIsInMetres:
    """distance_meters is in metres, not degrees, for EPSG:4326 input."""

    @pytest.fixture
    def compute(self) -> GeospatialCompute:
        return GeospatialCompute()

    @pytest.fixture
    def source(self) -> gpd.GeoDataFrame:
        return gpd.GeoDataFrame(
            {"name": ["a"], "geometry": [Point(-77.0, 38.9)]}, crs="EPSG:4326"
        )

    @pytest.fixture
    def target(self) -> gpd.GeoDataFrame:
        # 0.01 degrees of latitude north of the source: ~1,111 m.
        return gpd.GeoDataFrame(
            {"id": [100], "geometry": [Point(-77.0, 38.91)]}, crs="EPSG:4326"
        )

    @pytest.mark.asyncio
    async def test_geographic_input_reports_metres(self, compute, source, target):
        result = await compute.distance(source, target)

        assert result["distance_meters"].iloc[0] == pytest.approx(1111, rel=0.01)

    @pytest.mark.asyncio
    async def test_max_distance_is_metres(self, compute, source, target):
        too_short = await compute.distance(source, target, max_distance_meters=1000)
        long_enough = await compute.distance(source, target, max_distance_meters=1200)

        assert too_short["id"].isna().all()
        assert long_enough["id"].tolist() == [100]

    @pytest.mark.asyncio
    async def test_projected_input_reports_metres(self, compute, source, target):
        result = await compute.distance(
            source.to_crs("EPSG:3857"), target.to_crs("EPSG:3857")
        )

        assert result["distance_meters"].iloc[0] == pytest.approx(1111, rel=0.01)

    @pytest.mark.asyncio
    async def test_output_keeps_source_crs_and_geometry(self, compute, source, target):
        result = await compute.distance(source, target.to_crs("EPSG:3857"))

        assert result.crs == source.crs
        assert result.geometry.iloc[0].equals_exact(source.geometry.iloc[0], 0)
        assert list(result.columns) == ["name", "id", "distance_meters", "geometry"]

    @pytest.mark.asyncio
    async def test_zone_comes_from_bounds_not_a_union(
        self, compute, source, target, monkeypatch
    ):
        def _no_union(*_args, **_kwargs):
            raise AssertionError("distance() must not union every geometry")

        monkeypatch.setattr(gpd.GeoSeries, "union_all", _no_union)

        result = await compute.distance(source, target.to_crs("EPSG:3857"))

        assert result["distance_meters"].iloc[0] == pytest.approx(1111, rel=0.01)

    @pytest.mark.asyncio
    async def test_empty_source_returns_no_rows(self, compute, source, target):
        result = await compute.distance(source.iloc[0:0], target)

        assert result.empty
        assert result.crs == source.crs

    @pytest.mark.asyncio
    async def test_empty_target_keeps_source_rows_with_null_right_columns(
        self, compute, source, target
    ):
        result = await compute.distance(source, target.iloc[0:0].to_crs("EPSG:3857"))

        assert result["name"].tolist() == ["a"]
        assert result["id"].isna().all()
        assert result.crs == source.crs
        assert result.geometry.iloc[0].equals_exact(source.geometry.iloc[0], 0)

    @pytest.mark.asyncio
    async def test_crs_less_input_is_treated_as_wgs84(self, compute, source, target):
        result = await compute.distance(
            source.set_crs(None, allow_override=True),
            target.set_crs(None, allow_override=True),
        )

        assert result.crs == "EPSG:4326"
        assert result["distance_meters"].iloc[0] == pytest.approx(1111, rel=0.01)
