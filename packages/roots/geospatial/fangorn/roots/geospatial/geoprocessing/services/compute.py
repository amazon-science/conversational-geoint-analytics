"""Geospatial compute service using GeoPandas.

This module provides spatial operations on GeoDataFrames, using UTM projections
for accurate meter-based calculations. All operations maintain [longitude, latitude]
coordinate order as per the project coordinate convention.
"""

import geopandas as gpd
from pyproj import CRS
from shapely.geometry import box

from fangorn.heartwood.logging import logger
from fangorn.roots.core.geometry import WGS84, get_utm_crs


class GeospatialCompute:
    """Executes geospatial operations using DuckDB and Shapely.

    All operations maintain [longitude, latitude] coordinate order
    as per the project coordinate convention.
    """

    def __init__(self, memory_limit: str = "4GB"):
        """Initialize the compute service.

        Args:
            memory_limit: DuckDB memory limit (e.g., "4GB")
        """
        self.memory_limit = memory_limit

    def _get_utm_crs(self, gdf: gpd.GeoDataFrame) -> str:
        """Determine appropriate UTM CRS for meter-based operations.

        Args:
            gdf: GeoDataFrame to analyze

        Returns:
            UTM CRS string (e.g., "EPSG:32618")
        """
        # Get centroid of all geometries to determine UTM zone
        centroid = gdf.geometry.union_all().centroid
        return get_utm_crs(centroid.x, centroid.y)

    def _transform_crs(
        self,
        gdf: gpd.GeoDataFrame,
        target_crs: str,
    ) -> gpd.GeoDataFrame:
        """Transform GeoDataFrame to target CRS.

        Args:
            gdf: Input GeoDataFrame
            target_crs: Target CRS string

        Returns:
            GeoDataFrame in target CRS
        """
        if gdf.crs is None:
            gdf = gdf.set_crs(WGS84)

        source_crs = CRS.from_user_input(gdf.crs)
        target = CRS.from_string(target_crs)

        if source_crs == target:
            return gdf

        # Use geopandas to_crs for proper transformation
        return gdf.to_crs(target_crs)

    def to_wgs84(self, gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
        """Return ``gdf`` in WGS 84, reprojecting only when it isn't already.

        Comparison is on the parsed :class:`pyproj.CRS`, so every spelling of
        WGS 84 ("epsg:4326", "OGC:CRS84", a CRS repr) is recognised as a no-op
        rather than triggering a needless full-dataset transform.

        Synchronous and CPU-bound (pyproj/GEOS) — call it from a worker thread,
        not directly in an async handler.

        Args:
            gdf: Input GeoDataFrame, in any CRS (or none, assumed WGS 84).

        Returns:
            The same frame when already WGS 84, otherwise a reprojected copy.
        """
        return self._transform_crs(gdf, WGS84)

    async def buffer(
        self,
        gdf: gpd.GeoDataFrame,
        distance_meters: float,
        source_crs: str = WGS84,
    ) -> gpd.GeoDataFrame:
        """Buffer geometries by a distance in meters.

        Projects to UTM for accurate meter-based buffering,
        then projects back to the original CRS.

        Args:
            gdf: Input GeoDataFrame
            distance_meters: Buffer distance in meters
            source_crs: Source CRS of the data

        Returns:
            GeoDataFrame with buffered geometries
        """
        logger.debug(f"Buffering {len(gdf)} features by {distance_meters}m")

        if distance_meters <= 0:
            return gdf.copy()

        # Set CRS if not set
        if gdf.crs is None:
            gdf = gdf.set_crs(source_crs)

        # Project to UTM for meter-based operations
        utm_crs = self._get_utm_crs(gdf)
        projected = self._transform_crs(gdf, utm_crs)

        result = projected.copy()
        result["geometry"] = projected["geometry"].buffer(distance_meters)

        # Project back to original CRS
        result = self._transform_crs(result, source_crs)

        logger.debug(f"Buffer complete, {len(result)} features")
        return result

    async def centroid(
        self,
        gdf: gpd.GeoDataFrame,
    ) -> gpd.GeoDataFrame:
        """Calculate centroids of geometries.

        Args:
            gdf: Input GeoDataFrame

        Returns:
            GeoDataFrame with centroid point geometries
        """
        logger.debug(f"Calculating centroids for {len(gdf)} features")

        result = gdf.copy()
        result["geometry"] = gdf["geometry"].centroid

        logger.debug(f"Centroid complete, {len(result)} features")
        return result

    async def intersect(
        self,
        gdf_a: gpd.GeoDataFrame,
        gdf_b: gpd.GeoDataFrame,
    ) -> gpd.GeoDataFrame:
        """Find intersecting features between two datasets.

        Performs a spatial join to find all features in gdf_a that
        intersect with features in gdf_b.

        Args:
            gdf_a: First GeoDataFrame
            gdf_b: Second GeoDataFrame

        Returns:
            GeoDataFrame with intersecting features from gdf_a,
            joined with attributes from gdf_b
        """
        logger.debug(
            f"Finding intersections between {len(gdf_a)} and {len(gdf_b)} features"
        )

        # Ensure same CRS
        if gdf_a.crs is not None and gdf_b.crs is not None and gdf_a.crs != gdf_b.crs:
            gdf_b = gdf_b.to_crs(gdf_a.crs)

        result = gpd.sjoin(gdf_a, gdf_b, how="inner", predicate="intersects")

        if "index_right" in result.columns:
            result = result.drop(columns=["index_right"])

        logger.debug(f"Intersect complete, {len(result)} features")
        return gpd.GeoDataFrame(result)

    async def union(
        self,
        gdf: gpd.GeoDataFrame,
        group_by: str | None = None,
    ) -> gpd.GeoDataFrame:
        """Merge geometries, optionally grouped by an attribute.

        Args:
            gdf: Input GeoDataFrame
            group_by: Optional column name to group by before union

        Returns:
            GeoDataFrame with merged geometries
        """
        logger.debug(f"Union of {len(gdf)} features, group_by={group_by}")

        if group_by and group_by in gdf.columns:
            result = gdf.dissolve(by=group_by, as_index=False)
        else:
            unified = gdf.geometry.union_all()
            result = gpd.GeoDataFrame(
                {"geometry": [unified]},
                crs=gdf.crs,
            )

        logger.debug(f"Union complete, {len(result)} features")
        return result

    async def distance(
        self,
        gdf_a: gpd.GeoDataFrame,
        gdf_b: gpd.GeoDataFrame,
        max_distance_meters: float | None = None,
    ) -> gpd.GeoDataFrame:
        """Calculate distances between features in two datasets.

        Both inputs are projected to the UTM zone at the centre of their
        combined bounding box, so ``distance_meters`` and
        ``max_distance_meters`` are in metres whatever the input CRS. The zone
        comes from the bounds, not a union of the geometries, so choosing it
        stays cheap on large inputs. One zone is accurate for a regional
        extent; across a continent, distances far from the central meridian
        carry a scale error of a few to tens of percent. Output geometry stays
        in ``gdf_a``'s original CRS.

        Args:
            gdf_a: First GeoDataFrame (source)
            gdf_b: Second GeoDataFrame (target)
            max_distance_meters: Optional maximum distance in metres; rows of
                ``gdf_a`` with no feature within it keep null right columns.

        Returns:
            GeoDataFrame with features from gdf_a, joined with nearest
            feature from gdf_b and distance in meters
        """
        logger.debug(
            f"Calculating distances between {len(gdf_a)} and {len(gdf_b)} features"
        )

        if gdf_a.crs is None:
            gdf_a = gdf_a.set_crs(WGS84)
        if gdf_b.crs is None:
            gdf_b = gdf_b.set_crs(WGS84)

        projected_a, projected_b = gdf_a, gdf_b
        if not gdf_a.empty and not gdf_b.empty:
            min_x_a, min_y_a, max_x_a, max_y_a = _wgs84_bounds(gdf_a)
            min_x_b, min_y_b, max_x_b, max_y_b = _wgs84_bounds(gdf_b)
            utm_crs = get_utm_crs(
                (min(min_x_a, min_x_b) + max(max_x_a, max_x_b)) / 2,
                (min(min_y_a, min_y_b) + max(max_y_a, max_y_b)) / 2,
            )
            projected_a = self._transform_crs(gdf_a, utm_crs)
            projected_b = self._transform_crs(gdf_b, utm_crs)
        elif gdf_a.crs != gdf_b.crs:
            projected_b = gdf_b.to_crs(gdf_a.crs)

        row = "__distance_source_row__"
        projected_a = projected_a.assign(**{row: range(len(projected_a))})
        result = gpd.sjoin_nearest(
            projected_a,
            projected_b,
            how="left",
            max_distance=max_distance_meters,
            distance_col="distance_meters",
        )

        if "index_right" in result.columns:
            result = result.drop(columns=["index_right"])

        # Restore gdf_a's original geometry rather than round-tripping it
        # through UTM, so coordinates come back bit-identical.
        geometry = gdf_a.geometry.iloc[result[row].to_numpy()].to_numpy()
        result = gpd.GeoDataFrame(
            result.drop(columns=[row, result.geometry.name]),
            geometry=geometry,
            crs=gdf_a.crs,
        )
        if result.geometry.name != gdf_a.geometry.name:
            result = result.rename_geometry(gdf_a.geometry.name)

        logger.debug(f"Distance complete, {len(result)} features")
        return result


def _wgs84_bounds(gdf: gpd.GeoDataFrame) -> tuple[float, float, float, float]:
    """Return the WGS 84 envelope of a frame's bounding box.

    Only the bounding box is reprojected, never the geometries, so the cost
    does not grow with the number of features.

    Args:
        gdf: GeoDataFrame with a CRS set.

    Returns:
        ``(min_lon, min_lat, max_lon, max_lat)``.
    """
    envelope = gpd.GeoSeries([box(*gdf.total_bounds)], crs=gdf.crs)
    return tuple(envelope.to_crs(WGS84).total_bounds)
