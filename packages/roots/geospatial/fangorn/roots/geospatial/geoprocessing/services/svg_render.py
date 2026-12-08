"""Pure-Python boundary renderer: polygons in WGS 84 to SVG path data.

Clips features to a view bbox, simplifies at output-pixel tolerance, and
projects each vertex to pixel space, returning a :class:`SvgRender` that carries
the exact transform (:class:`ProjectionHint`) alongside the paths so the same
coordinate space can be reproduced.

No I/O and no MCP concerns — input is GeoJSON-like feature dicts (or a
GeoDataFrame via :func:`render_svg_from_gdf`), input geometry is assumed to
be WGS 84 [longitude, latitude], and every function here is synchronous and
CPU-bound.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field
from shapely.geometry import (
    GeometryCollection,
    MultiPolygon,
    Polygon,
    box,
    mapping,
    shape,
)
from shapely.geometry.base import BaseGeometry
from shapely.validation import make_valid

from fangorn.roots.core.geometry import MERCATOR_MAX_LATITUDE, resolve_feature_id
from fangorn.roots.geospatial.common.xml import xml_escape

if TYPE_CHECKING:
    import geopandas as gpd


# Budget for SVG path data only — the sum of len(feature.d). Feature names,
# the projection formula, and JSON envelope overhead are NOT counted, so the
# serialized payload can exceed this modestly. It caps geometry detail (the
# term that actually grows with feature count and extent), not wire size.
_MAX_PATH_BYTES = 60_000
_COORD_DECIMALS = 1
_SUPPORTED_PROJECTIONS = ("equirectangular", "mercator")


class SvgFeature(BaseModel):
    """One boundary feature rendered as an SVG path."""

    name: str = Field(description="Feature label (e.g. country name).")
    d: str = Field(description="SVG path 'd' attribute for this feature.")


class ProjectionHint(BaseModel):
    """The exact transform used, so the agent can overlay its own data."""

    kind: str = Field(description="Projection name: equirectangular | mercator.")
    bbox: list[float] = Field(
        description="[minLon, minLat, maxLon, maxLat] the view is fit to."
    )
    width: int
    height: int
    formula: str = Field(
        description="How to map a [lon, lat] to [x, y] under this projection."
    )


class SvgRender(BaseModel):
    """A finished, projected set of SVG paths ready to embed in an artifact."""

    view_box: str = Field(description="SVG viewBox: '0 0 <width> <height>'.")
    width: int
    height: int
    projection: str
    bbox: list[float] = Field(description="[minLon, minLat, maxLon, maxLat].")
    features: list[SvgFeature]
    projection_hint: ProjectionHint
    attribution: str = Field(
        default="",
        description="Provider attribution to display with the map.",
    )


def _mercator_y(lat: float) -> float:
    """Web-Mercator y (unscaled) for a latitude in degrees."""
    lat = max(min(lat, MERCATOR_MAX_LATITUDE), -MERCATOR_MAX_LATITUDE)
    return math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))


def _make_projector(
    bbox: tuple[float, float, float, float],
    width: int,
    height: int,
    projection: str,
):
    """Build a [lon, lat] -> [x, y] pixel projector for the given view.

    Returns a closure so the same transform is applied to every vertex.
    """
    min_lon, min_lat, max_lon, max_lat = bbox
    lon_span = max_lon - min_lon or 1e-9

    if projection == "mercator":
        y_min = _mercator_y(min_lat)
        y_max = _mercator_y(max_lat)
        y_span = (y_max - y_min) or 1e-9

        def project(lon: float, lat: float) -> tuple[float, float]:
            x = (lon - min_lon) / lon_span * width
            # y grows downward in SVG, so the top (max_lat) maps to y=0.
            y = (y_max - _mercator_y(lat)) / y_span * height
            return x, y

    else:  # equirectangular (default)
        lat_span = (max_lat - min_lat) or 1e-9

        def project(lon: float, lat: float) -> tuple[float, float]:
            x = (lon - min_lon) / lon_span * width
            y = (max_lat - lat) / lat_span * height
            return x, y

    return project


def _formula(projection: str) -> str:
    """A short, exact description of the projection for the ProjectionHint."""
    if projection == "mercator":
        return (
            "ymerc(l)=ln(tan(pi/4 + radians(l)/2)); "
            "x=(lon-minLon)/(maxLon-minLon)*W; "
            "y=(ymerc(maxLat)-ymerc(lat))/(ymerc(maxLat)-ymerc(minLat))*H"
        )
    return "x=(lon-minLon)/(maxLon-minLon)*W; y=(maxLat-lat)/(maxLat-minLat)*H"


def _ring_to_path(ring_coords, project) -> str:
    """Convert one polygon ring to an SVG subpath."""
    pts = []
    for lon, lat in ring_coords:
        x, y = project(lon, lat)
        pts.append(f"{round(x, _COORD_DECIMALS)},{round(y, _COORD_DECIMALS)}")
    if not pts:
        return ""
    # M first point, L the rest, Z close.
    return "M" + " L".join(pts) + "Z"


def _polygon_to_path(poly: Polygon, project) -> str:
    """Convert a polygon (with holes) to an SVG path 'd' string."""
    parts = [_ring_to_path(poly.exterior.coords, project)]
    for interior in poly.interiors:
        parts.append(_ring_to_path(interior.coords, project))
    return "".join(p for p in parts if p)


def _geometry_to_path(geom: BaseGeometry, project) -> str:
    """Convert a MultiPolygon geometry to a single SVG path 'd' string."""
    if geom.is_empty:
        return ""
    if isinstance(geom, Polygon):
        return _polygon_to_path(geom, project)
    if isinstance(geom, (MultiPolygon, GeometryCollection)):
        parts = []
        for part in geom.geoms:
            if isinstance(part, Polygon):
                parts.append(_polygon_to_path(part, project))
        return "".join(parts)
    return ""


def _resolve_bbox(
    features: list[dict[str, Any]],
    bbox: list[float] | None,
) -> tuple[float, float, float, float] | None:
    """Pick the view bbox: the caller's if given, else the features' bounds."""
    if bbox is not None:
        if len(bbox) != 4:
            raise ValueError(
                "bbox must be [minLon, minLat, maxLon, maxLat] (4 numbers)."
            )
        min_lon, min_lat, max_lon, max_lat = bbox
        if min_lon >= max_lon or min_lat >= max_lat:
            raise ValueError(
                f"bbox must have minLon<maxLon and minLat<maxLat (got {bbox})."
            )
        return (min_lon, min_lat, max_lon, max_lat)

    geoms = [shape(f["geometry"]) for f in features if f.get("geometry")]
    geoms = [g for g in geoms if not g.is_empty]
    if not geoms:
        return None
    minx = min(g.bounds[0] for g in geoms)
    miny = min(g.bounds[1] for g in geoms)
    maxx = max(g.bounds[2] for g in geoms)
    maxy = max(g.bounds[3] for g in geoms)
    if minx >= maxx or miny >= maxy:
        # Degenerate (single point / zero-area) — pad slightly so projection
        # math has a non-zero span.
        minx, maxx = minx - 0.5, maxx + 0.5
        miny, maxy = miny - 0.5, maxy + 0.5
    return (minx, miny, maxx, maxy)


def _degrees_per_pixel(
    bbox: tuple[float, float, float, float], width: int, height: int
) -> float:
    """Approx degrees represented by one output pixel"""
    min_lon, min_lat, max_lon, max_lat = bbox
    dx = (max_lon - min_lon) / max(width, 1)
    dy = (max_lat - min_lat) / max(height, 1)
    return max(dx, dy)


def render_svg(
    features: list[dict[str, Any]],
    *,
    bbox: list[float] | None = None,
    projection: str = "equirectangular",
    width: int = 800,
    height: int = 500,
    tolerance_px: float = 0.5,
    attribution: str = "",
) -> SvgRender:
    """Render authoritative boundary features into projected SVG paths."""
    if projection not in _SUPPORTED_PROJECTIONS:
        raise ValueError(
            f"Unsupported projection '{projection}'. "
            f"Supported: {', '.join(_SUPPORTED_PROJECTIONS)}."
        )
    if not features:
        raise ValueError("No boundary features to render.")

    resolved = _resolve_bbox(features, bbox)
    if resolved is None:
        raise ValueError("No non-empty geometry in the provided features.")

    clip_region = box(*resolved)
    project = _make_projector(resolved, width, height, projection)
    deg_per_px = _degrees_per_pixel(resolved, width, height)

    def _render_at(simplify_scale: float) -> list[SvgFeature]:
        rendered: list[SvgFeature] = []
        tol_deg = tolerance_px * simplify_scale * deg_per_px
        for feat in features:
            geom_dict = feat.get("geometry")
            if not geom_dict:
                continue
            try:
                geom = shape(geom_dict)
            except (TypeError, ValueError, KeyError):
                continue
            if geom.is_empty:
                continue
            # Authoritative boundary data (e.g. ESRI World Countries) routinely
            # ships invalid polygons — self-intersections, mis-nested holes — on
            # which GEOS raises TopologyException during intersection. Repair
            # before clipping so the renderer is robust to real source data
            # rather than depending on the caller to have run ST_MakeValid.
            if not geom.is_valid:
                geom = make_valid(geom)
                if geom.is_empty:
                    continue
            clipped = geom.intersection(clip_region)
            if clipped.is_empty:
                continue
            if tol_deg > 0:
                clipped = clipped.simplify(tol_deg, preserve_topology=True)
            d = _geometry_to_path(clipped, project)
            if not d:
                continue
            rendered.append(SvgFeature(name=_feature_label(feat), d=d))
        return rendered

    rendered: list[SvgFeature] = []
    total_bytes = 0
    for scale in (1.0, 2.0, 4.0, 8.0):
        rendered = _render_at(scale)
        total_bytes = sum(len(f.d) for f in rendered)
        if total_bytes <= _MAX_PATH_BYTES:
            break

    if not rendered:
        raise ValueError(
            "Boundary features did not intersect the requested view; nothing to render."
        )

    if total_bytes > _MAX_PATH_BYTES:
        raise ValueError(
            f"Rendered SVG paths ({total_bytes} bytes) exceed the "
            f"{_MAX_PATH_BYTES}-byte limit even after simplification. "
            "Reduce the view extent (bbox) or the number of boundary features."
        )

    hint = ProjectionHint(
        kind=projection,
        bbox=list(resolved),
        width=width,
        height=height,
        formula=_formula(projection),
    )
    return SvgRender(
        view_box=f"0 0 {width} {height}",
        width=width,
        height=height,
        projection=projection,
        bbox=list(resolved),
        features=rendered,
        projection_hint=hint,
        attribution=attribution,
    )


def to_svg_document(render: SvgRender) -> str:
    """Serialize a render as a standalone, well-formed SVG document.

    Outline-only by design (``fill="none"``), matching the UI's "boundaries"
    layer style: a boundary map is a backdrop, so filled polygons would obscure
    whatever analytical data is drawn over it. The encoding is deterministic
    rather than an agent format choice.

    Emits no DOCTYPE or entity declarations — the platform's SVG validator
    rejects both, and an overlay author embedding this needs neither.

    Args:
        render: A completed render from :func:`render_svg`.

    Returns:
        An ``<svg>`` document whose boundary paths live in a ``#boundaries``
        group, so an overlay can be appended as a sibling group.
    """
    # data-name, not id: a feature label is neither a valid XML name (country
    # names contain spaces) nor unique (a world dataset can carry two regions
    # with the same name), so using it as an id emits invalid, duplicated ids.
    paths = "\n".join(
        f'    <path data-name="{xml_escape(f.name)}" d="{f.d}" />'
        for f in render.features
    )
    attribution = ""
    if render.attribution:
        # Baseline sits just inside the bottom edge, out of the map body.
        attribution = (
            f'\n  <text x="6" y="{render.height - 6}" font-size="10" '
            f'fill="#666">{xml_escape(render.attribution)}</text>'
        )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{render.view_box}" '
        f'width="{render.width}" height="{render.height}">\n'
        f'  <g id="boundaries" fill="none" stroke="#888" stroke-width="1" '
        f'stroke-linejoin="round">\n{paths}\n  </g>{attribution}\n</svg>'
    )


def _feature_label(feature: dict[str, Any]) -> str:
    """Label a boundary feature"""
    props = feature.get("properties") or {}
    name = props.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    return resolve_feature_id(feature) or "region"


def render_svg_from_gdf(
    gdf: "gpd.GeoDataFrame",
    *,
    bbox: list[float] | None = None,
    projection: str = "equirectangular",
    width: int = 800,
    height: int = 500,
    tolerance_px: float = 0.5,
    attribution: str = "",
) -> SvgRender:
    """Render a boundary GeoDataFrame into projected SVG paths."""
    geom_col = gdf.geometry.name if hasattr(gdf, "geometry") else "geometry"
    features: list[dict[str, Any]] = []
    for idx, row in gdf.iterrows():
        geom = row.get(geom_col)
        if geom is None or getattr(geom, "is_empty", True):
            continue
        properties = {k: v for k, v in row.items() if k != geom_col and _is_scalar(v)}
        feature_id = properties["id"] if "id" in properties else idx
        features.append({
            "id": feature_id,
            "geometry": mapping(geom),
            "properties": properties,
        })

    if not features:
        raise ValueError("Boundary dataset has no non-empty geometries to render.")

    return render_svg(
        features,
        bbox=bbox,
        projection=projection,
        width=width,
        height=height,
        tolerance_px=tolerance_px,
        attribution=attribution,
    )


def _is_scalar(value: Any) -> bool:
    """True for JSON-friendly scalar property values."""
    if value is None:
        return False
    if isinstance(value, (str, int, bool)):
        return True
    if isinstance(value, float):
        return not math.isnan(value)
    return False
