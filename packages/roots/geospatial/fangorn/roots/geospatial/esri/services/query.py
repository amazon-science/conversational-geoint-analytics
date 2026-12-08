from collections.abc import AsyncIterator, Awaitable, Callable

import pyarrow as pa
import shapely.geometry
from async_lru import alru_cache
from geojson_pydantic import Feature, LineString, MultiLineString, Point, Polygon
from pyproj import CRS
from pyproj.exceptions import CRSError
from shapely import from_wkt, to_wkt
from shapely.geometry import MultiPoint, box
from shapely.geometry import Polygon as ShapelyPolygon

from fangorn.heartwood.logging import logger
from fangorn.roots.core.arrow import sanitize_null_columns
from fangorn.roots.core.geometry import (
    WEB_MERCATOR,
    WEB_MERCATOR_SRID,
    WGS84,
    geometry_bounds,
    is_web_mercator,
    run_cpu_bound,
    transform_crs,
    validate_coordinates,
)
from fangorn.roots.geospatial.esri.clients import ArcGISHTTPClient
from fangorn.roots.geospatial.esri.models.query import EsriFeatureQueryOutput
from fangorn.roots.geospatial.esri.models.server_settings import EsriMCPServerConfig

# Type for progress callback: (progress, total, message) -> None
ProgressCallback = Callable[[float, float | None, str | None], Awaitable[None]]


def _resolve_source_crs(spatial_reference: int) -> str | None:
    """Resolve an ESRI wkid to a source CRS string for transformation.

    Returns None when the geometry is already WGS84 (no transform needed).
    Any EPSG code pyproj knows is accepted — US federal ArcGIS services
    commonly return NAD83 (EPSG:4269), which is why a whitelist is wrong:
    rejecting a *response* CRS kills the query regardless of what the
    caller sent.

    Raises:
        ValueError: If the wkid is not a resolvable CRS.
    """
    if spatial_reference == 4326:
        return None
    wkid = (
        WEB_MERCATOR_SRID if is_web_mercator(spatial_reference) else spatial_reference
    )
    try:
        CRS.from_epsg(wkid)
    except CRSError:
        raise ValueError(
            f"Unsupported spatial reference: {spatial_reference}"
        ) from None
    return f"EPSG:{wkid}"


class EsriQueryService:
    """Service for querying ESRI Feature Servers with pagination support.

    Provides methods for single-page and paginated feature retrieval from
    ESRI ArcGIS Feature Services.

    Args:
        arcgis_client: HTTP client for ArcGIS API requests.
        default_max_features: Default max features per query. Defaults to the
            configured ESRI max_output (ROOTS_ESRI_MAX_OUTPUT).
        default_page_size: Default page size for pagination (default: 100).
    """

    def __init__(
        self,
        arcgis_client: ArcGISHTTPClient,
        default_max_features: int = EsriMCPServerConfig.model_fields[
            "max_output"
        ].default,
        default_page_size: int = 100,
    ):
        self.arcgis_client = arcgis_client
        self._default_max_features = default_max_features
        self._default_page_size = default_page_size
        self._cached_retrieve = alru_cache(maxsize=30)(self._cached_retrieve)

    def _transform_bbox(self, bbox: list, spatial_reference: int) -> str:
        """
        Transform bounding box coordinates based on spatial reference.

        Follows coordinate convention in .kiro/steering/coordinates.md:
        Input bbox is [minLon, minLat, maxLon, maxLat] in WGS84.

        Args:
            bbox: Bounding box as [minLon, minLat, maxLon, maxLat] in WGS84.
            spatial_reference: EPSG code for the target coordinate system.

        Returns:
            String representation of transformed bbox.
        """
        target_crs = _resolve_source_crs(spatial_reference)
        if target_crs is None:
            return f"{bbox[0]},{bbox[1]},{bbox[2]},{bbox[3]}"

        # Create bounding box polygon for transformation
        bbox_polygon = box(bbox[0], bbox[1], bbox[2], bbox[3])

        # Transform to target CRS
        transformed_polygon = transform_crs(bbox_polygon, target_crs, WGS84)

        # Extract bounds from transformed polygon
        minX, minY, maxX, maxY = geometry_bounds(transformed_polygon)

        return f"{minX},{minY},{maxX},{maxY}"

    def _convert_coordinates(
        self, coords: list[tuple[float, float]]
    ) -> list[tuple[float, float]]:
        """
        Transforms coordinates from Web Mercator (EPSG:3857) to WGS84 (EPSG:4326).

        Follows coordinate convention in .kiro/steering/coordinates.md:
        Returns coordinates in [longitude, latitude] order.

        Args:
            coords: List of coordinate pairs [x, y] in Web Mercator projection.

        Returns:
            List of transformed coordinate pairs [longitude, latitude] in WGS84.

        Raises:
            ValueError: If any transformed coordinates fall outside valid ranges.
        """
        # Create MultiPoint geometry for batch transformation
        points = MultiPoint(coords)

        # Transform from Web Mercator to WGS84
        transformed_points = transform_crs(points, WGS84, WEB_MERCATOR)

        # Extract coordinates and validate
        validated_coords = []
        for geom in transformed_points.geoms:
            lon, lat = geom.x, geom.y
            if validate_coordinates(lon, lat):
                validated_coords.append([lon, lat])
            else:
                raise ValueError(
                    f"Invalid coordinates after transformation: lon={lon}, lat={lat}"
                )
        return validated_coords

    def _convert_polygon(
        self, esri_geometry: dict, spatial_reference: int = 3857
    ) -> Polygon:
        """
        Converts ESRI polygon geometry to GeoJSON Polygon.

        Follows coordinate convention in .kiro/steering/coordinates.md:
        Returns polygon with coordinates in [longitude, latitude] order.

        Args:
            esri_geometry: ESRI geometry dictionary containing 'rings' key.
            spatial_reference: EPSG code for the input geometry's coordinate system.

        Returns:
            GeoJSON Polygon object with coordinates in WGS84.

        Raises:
            ValueError: If spatial reference is not supported.
        """
        source_crs = _resolve_source_crs(spatial_reference)

        # Create Shapely polygon from rings
        rings = esri_geometry["rings"]
        exterior = rings[0]
        holes = rings[1:] if len(rings) > 1 else None

        shapely_polygon = ShapelyPolygon(exterior, holes)

        # Transform to WGS84 (no-op when the source is already WGS84)
        transformed_polygon = (
            transform_crs(shapely_polygon, WGS84, source_crs)
            if source_crs is not None
            else shapely_polygon
        )

        # Extract coordinates in [lon, lat] order
        exterior_coords = list(transformed_polygon.exterior.coords)
        hole_coords = [list(hole.coords) for hole in transformed_polygon.interiors]

        # Validate coordinates
        for lon, lat in exterior_coords:
            if not validate_coordinates(lon, lat):
                raise ValueError(f"Invalid exterior coordinates: lon={lon}, lat={lat}")

        for hole in hole_coords:
            for lon, lat in hole:
                if not validate_coordinates(lon, lat):
                    raise ValueError(f"Invalid hole coordinates: lon={lon}, lat={lat}")

        # Create GeoJSON Polygon
        if hole_coords:
            coordinates = [exterior_coords] + hole_coords
        else:
            coordinates = [exterior_coords]

        return Polygon(type="Polygon", coordinates=coordinates)

    def _generate_geometry(self, geometry: dict, spatial_reference: int):
        """
        Converts ESRI Feature Server geometry to GeoJSON geometry objects.

        Follows coordinate convention in .kiro/steering/coordinates.md:
        Returns geometry with coordinates in [longitude, latitude] order.

        Args:
            geometry: ESRI geometry dictionary
            spatial_reference: EPSG code for the input geometry's coordinate system

        Returns:
            GeoJSON geometry object in WGS84

        Raises:
            ValueError: If geometry type is unknown or coordinates are invalid
        """
        source_crs = _resolve_source_crs(spatial_reference)

        if "x" in geometry and "y" in geometry:
            x, y = geometry["x"], geometry["y"]
            if source_crs is not None:
                pt = transform_crs(shapely.geometry.Point(x, y), WGS84, source_crs)
                lon, lat = pt.x, pt.y
            else:
                lon, lat = x, y
            if not validate_coordinates(lon, lat):
                raise ValueError(f"Invalid coordinates: lon={lon}, lat={lat}")
            return Point(type="Point", coordinates=[lon, lat])
        elif "paths" in geometry:
            if source_crs is not None:
                all_paths = []
                for path in geometry["paths"]:
                    line = transform_crs(
                        shapely.geometry.LineString(path), WGS84, source_crs
                    )
                    all_paths.append([list(c) for c in line.coords])
            else:
                all_paths = geometry["paths"]
            if len(all_paths) > 1:
                return MultiLineString(type="MultiLineString", coordinates=all_paths)
            else:
                return LineString(type="LineString", coordinates=all_paths[0])
        elif "rings" in geometry:
            if source_crs is None:
                return Polygon(type="Polygon", coordinates=geometry["rings"])
            else:
                return self._convert_polygon(geometry, spatial_reference)
        else:
            raise ValueError("Unknown geometry type")

    def _generate_geometry_wkt(
        self, geometry: dict, spatial_reference: int
    ) -> tuple[str, tuple[float, float, float, float]]:
        """Convert ESRI geometry to WKT string in WGS84 with bounds.

        Delegates CRS transformation to ``_generate_geometry()`` (single
        source of truth), then converts the GeoJSON result to a Shapely
        object for WKT serialisation and bounds extraction.

        Args:
            geometry: ESRI geometry dictionary.
            spatial_reference: EPSG code for the input coordinate system.

        Returns:
            (wkt, bounds) — WKT string in WGS84 and (minx, miny, maxx, maxy).

        Raises:
            ValueError: If geometry type is unknown or coordinates are invalid.
        """
        geojson_geom = self._generate_geometry(geometry, spatial_reference)
        shapely_geom = shapely.geometry.shape(geojson_geom.model_dump())
        return to_wkt(shapely_geom), shapely_geom.bounds

    async def _retrieve_as_arrow(
        self,
        url: str,
        spatial_reference: int,
        max_output: int,
        layer: int,
        location: str | None,
        where_clause: str,
        result_offset: int = 0,
    ) -> tuple[pa.Table, bool, list[float] | None]:
        """Retrieve one page as an Arrow table with WKT geometry and bounds.

        Bypasses GeoJSON Feature models and GeoDataFrame entirely.
        Goes straight from the HTTP response to columnar Arrow with WKT.
        Bounds are computed during the single pass over features (from the
        Shapely objects created for CRS transform), avoiding any WKT re-parse.

        Args:
            url: The URL of the feature server.
            spatial_reference: EPSG code for the coordinate system.
            max_output: Maximum features for this page.
            layer: The layer ID to query.
            location: Optional WKT string for spatial filtering.
            where_clause: SQL WHERE clause.
            result_offset: Starting offset for pagination.

        Returns:
            (arrow_table, exceeded_transfer_limit, page_bounds) tuple.
            page_bounds is [minLon, minLat, maxLon, maxLat] or None.
        """
        query_url = f"{url}/{layer}/query"
        params: dict = {
            "where": where_clause,
            "outFields": "*",
            "returnGeometry": "true",
            "f": "json",
            "resultRecordCount": max_output,
        }

        if result_offset > 0:
            params["resultOffset"] = result_offset

        if location:
            bbox = from_wkt(location).bounds
            if bbox:
                params["geometry"] = self._transform_bbox(bbox, spatial_reference)
                params["geometryType"] = "esriGeometryEnvelope"
                params["spatialRel"] = "esriSpatialRelIntersects"

        features, exceeded_transfer_limit = await self.arcgis_client.query_features(
            query_url, params
        )

        if not features:
            return (
                pa.table({"geometry": pa.array([], type=pa.string())}),
                False,
                None,
            )

        # Offload CPU-bound geometry transforms + Arrow table construction
        # to a thread so the event loop stays responsive to other MCP sessions.
        def _build_page() -> tuple[pa.Table, list[float] | None]:
            rows: list[dict] = []
            min_x = float("inf")
            min_y = float("inf")
            max_x = float("-inf")
            max_y = float("-inf")
            has_bounds = False

            for feature in features:
                row: dict = {}
                geom = feature.get("geometry")
                if geom:
                    wkt, bounds = self._generate_geometry_wkt(geom, spatial_reference)
                    row["geometry"] = wkt
                    min_x = min(min_x, bounds[0])
                    min_y = min(min_y, bounds[1])
                    max_x = max(max_x, bounds[2])
                    max_y = max(max_y, bounds[3])
                    has_bounds = True
                else:
                    row["geometry"] = None

                row.update(feature.get("attributes") or {})
                rows.append(row)

            table = sanitize_null_columns(pa.Table.from_pylist(rows))
            bounds = [min_x, min_y, max_x, max_y] if has_bounds else None
            return table, bounds

        arrow_table, page_bounds = await run_cpu_bound(_build_page)
        return arrow_table, exceeded_transfer_limit, page_bounds

    async def _cached_retrieve(
        self, key: tuple[str, int, int, int, str | None, str, int]
    ) -> EsriFeatureQueryOutput:
        """Retrieve features from a layer of an ESRI Feature Server.

        Args:
            key: Tuple of (url, spatial_reference, max_output, layer,
                 location, where_clause, result_offset).

        Returns:
            EsriFeatureQueryOutput: FeatureCollection with query results.

        Raises:
            Exception: If the query fails.
        """
        try:
            (
                url,
                spatial_reference,
                max_output,
                layer,
                location,
                where_clause,
                result_offset,
            ) = key

            query_url = f"{url}/{layer}/query"
            params = {
                "where": where_clause,
                "outFields": "*",
                "returnGeometry": "true",
                "f": "json",
                "resultRecordCount": max_output,
            }

            if result_offset > 0:
                params["resultOffset"] = result_offset

            if location:
                bbox = from_wkt(location).bounds
                if bbox:
                    params["geometry"] = self._transform_bbox(bbox, spatial_reference)
                    params["geometryType"] = "esriGeometryEnvelope"
                    params["spatialRel"] = "esriSpatialRelIntersects"

            features, exceeded_transfer_limit = await self.arcgis_client.query_features(
                query_url, params
            )
            esri_features = []
            for feature in features:
                geometry = self._generate_geometry(
                    feature["geometry"], spatial_reference
                )
                feature = Feature(
                    type="Feature",
                    geometry=geometry,
                    properties=feature.get("attributes", {}),
                )
                esri_features.append(feature)
            output = EsriFeatureQueryOutput(
                type="FeatureCollection",
                features=esri_features,
                exceeded_transfer_limit=exceeded_transfer_limit,
            )
            return output
        except Exception as e:
            logger.exception(f"Error retrieving features: {e}")
            raise

    async def retrieve(
        self,
        url: str,
        spatial_reference: int,
        max_output: int,
        layer: int,
        location: str | None,
        where_clause: str,
        result_offset: int = 0,
    ) -> EsriFeatureQueryOutput:
        """Retrieve a single page of features from an ESRI Feature Server.

        Args:
            url: The URL of the feature server.
            spatial_reference: EPSG code for the coordinate system.
            max_output: Maximum number of features to return.
            layer: The layer ID to query.
            location: Optional WKT string for spatial filtering.
            where_clause: SQL WHERE clause for attribute filtering.
            result_offset: Starting offset for pagination (default: 0).

        Returns:
            EsriFeatureQueryOutput with features and pagination metadata.
        """
        key = (
            url,
            spatial_reference,
            max_output,
            layer,
            location,
            where_clause,
            result_offset,
        )
        return await self._cached_retrieve(key)

    async def retrieve_paginated(
        self,
        url: str,
        spatial_reference: int,
        layer: int,
        location: str | None,
        where_clause: str,
        max_features: int | None = None,
        page_size: int | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> EsriFeatureQueryOutput:
        """Retrieve all matching features using pagination.

        Fetches features in pages until max_features is reached or no more
        results are available (exceededTransferLimit is False).

        Args:
            url: The URL of the feature server.
            spatial_reference: EPSG code for the coordinate system.
            layer: The layer ID to query.
            location: Optional WKT string for spatial filtering.
            where_clause: SQL WHERE clause for attribute filtering.
            max_features: Maximum total features to return.
            page_size: Number of features per page.
            progress_callback: Optional async callback for progress reporting.
                Called with (features_collected, max_features, message) after
                each page. Keeps MCP connection alive during slow pagination.

        Returns:
            EsriFeatureQueryOutput with accumulated features.
        """
        max_features = max_features or self._default_max_features
        page_size = page_size or self._default_page_size

        all_features: list[Feature] = []
        result_offset = 0
        pages_fetched = 0

        while len(all_features) < max_features:
            remaining = max_features - len(all_features)
            current_page_size = min(page_size, remaining)

            result = await self.retrieve(
                url=url,
                spatial_reference=spatial_reference,
                max_output=current_page_size,
                layer=layer,
                location=location,
                where_clause=where_clause,
                result_offset=result_offset,
            )

            all_features.extend(result.features)
            pages_fetched += 1

            logger.debug(
                "ESRI pagination page fetched",
                page=pages_fetched,
                features_this_page=len(result.features),
                total_collected=len(all_features),
                exceeded_transfer_limit=result.exceeded_transfer_limit,
            )

            # Report progress to keep MCP connection alive
            if progress_callback:
                try:
                    await progress_callback(
                        float(len(all_features)),
                        float(max_features),
                        f"Page {pages_fetched}: {len(all_features)} features collected",
                    )
                except Exception as e:
                    logger.warning(f"Progress callback failed: {e}")

            # Stop if no more results available
            if not result.exceeded_transfer_limit:
                break

            # Stop if we got fewer features than requested (end of results)
            if len(result.features) < current_page_size:
                break

            result_offset += len(result.features)

        all_features = all_features[:max_features]

        logger.info(
            "ESRI paginated query complete",
            url=url,
            layer=layer,
            total_features=len(all_features),
            pages_fetched=pages_fetched,
        )

        return EsriFeatureQueryOutput(
            type="FeatureCollection",
            features=all_features,
            exceeded_transfer_limit=False,
        )

    async def retrieve_pages(
        self,
        url: str,
        spatial_reference: int,
        layer: int,
        location: str | None,
        where_clause: str,
        max_features: int | None = None,
        page_size: int | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> AsyncIterator[tuple[pa.Table, list[float] | None]]:
        """Yield pages as (Arrow table, bounds) for direct Iceberg append.

        Bypasses GeoJSON Feature models and GeoDataFrame entirely.
        Each page goes: HTTP JSON → CRS transform → WKT → Arrow table.
        Bounds are computed during geometry creation — zero WKT re-parsing.

        Args:
            url: The URL of the feature server.
            spatial_reference: EPSG code for the coordinate system.
            layer: The layer ID to query.
            location: Optional WKT string for spatial filtering.
            where_clause: SQL WHERE clause for attribute filtering.
            max_features: Maximum total features to return.
            page_size: Number of features per page.
            progress_callback: Optional async callback for progress reporting.

        Yields:
            (arrow_table, page_bounds) per page. page_bounds is
            [minLon, minLat, maxLon, maxLat] or None.
        """
        max_features = max_features or self._default_max_features
        page_size = page_size or self._default_page_size

        total_collected = 0
        result_offset = 0
        pages_fetched = 0

        while total_collected < max_features:
            remaining = max_features - total_collected
            current_page_size = min(page_size, remaining)

            (
                arrow_table,
                exceeded_transfer_limit,
                page_bounds,
            ) = await self._retrieve_as_arrow(
                url=url,
                spatial_reference=spatial_reference,
                max_output=current_page_size,
                layer=layer,
                location=location,
                where_clause=where_clause,
                result_offset=result_offset,
            )

            num_rows = arrow_table.num_rows
            if num_rows == 0:
                break

            if total_collected + num_rows > max_features:
                keep = max_features - total_collected
                arrow_table = arrow_table.slice(0, keep)
                num_rows = keep
                exceeded_transfer_limit = False

            total_collected += num_rows
            pages_fetched += 1

            logger.debug(
                "ESRI pagination page yielded (arrow)",
                page=pages_fetched,
                rows_this_page=num_rows,
                total_collected=total_collected,
                exceeded_transfer_limit=exceeded_transfer_limit,
            )

            if progress_callback:
                try:
                    await progress_callback(
                        float(total_collected),
                        float(max_features),
                        f"Page {pages_fetched}: {total_collected} features collected",
                    )
                except Exception as e:
                    logger.warning(f"Progress callback failed: {e}")

            yield arrow_table, page_bounds

            if not exceeded_transfer_limit:
                break

            if num_rows < current_page_size:
                break

            result_offset += num_rows

        logger.info(
            "ESRI paginated query complete (incremental)",
            url=url,
            layer=layer,
            total_features=total_collected,
            pages_fetched=pages_fetched,
        )
