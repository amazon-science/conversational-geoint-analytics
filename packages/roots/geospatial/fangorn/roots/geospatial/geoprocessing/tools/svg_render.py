"""RenderSVG tool — ground map artifacts in authoritative boundary geometry.

Reads a boundary dataset (country/region polygons) from workspace storage and
returns a projected, self-contained SVG the agent embeds directly in a
map artifact, instead of inventing boundary coordinates from parametric memory.
"""

from __future__ import annotations

import json
from textwrap import dedent
from uuid import uuid4

import anyio
from mcp.server.fastmcp import Context
from mcp.types import Annotations, TextContent
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.enums import ContentLabels
from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import raise_tool_error
from fangorn.heartwood.models import (
    Dimensions,
    ImageryInfo,
    ImageryRepresentation,
    SpatialInfo,
    WorkspaceObject,
)
from fangorn.roots.core.geometry import WGS84
from fangorn.roots.geospatial.geoprocessing.app import app, tool_scope
from fangorn.roots.geospatial.geoprocessing.services.svg_render import (
    render_svg_from_gdf,
    to_svg_document,
)

_READONLY = MCPToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
)


@app.tool(
    name="RenderSVG",
    description=dedent(
        """\
        Render authoritative boundary polygons into a projected, self-contained
        SVG for embedding in a map artifact.
        """,
    ),
    annotations=_READONLY,
)
async def render_svg_tool(
    ctx: Context,
    dataset: WorkspaceObject = Field(
        description="Boundary dataset (country/region polygons) to render."
    ),
    bbox: list[float] | None = Field(
        default=None,
        description=(
            "Optional [minLon, minLat, maxLon, maxLat] to fit the map to. "
            "Defaults to the dataset's total bounds."
        ),
    ),
    projection: str = Field(
        default="equirectangular",
        description="Map projection: 'equirectangular' (default) or 'mercator'.",
    ),
    width: int = Field(default=800, description="Output SVG width in pixels."),
    height: int = Field(default=500, description="Output SVG height in pixels."),
    tolerance_px: float = Field(
        default=0.5,
        description="Boundary simplification tolerance in output pixels.",
    ),
) -> list[TextContent]:
    """Render a boundary dataset into an inline SVG render."""
    async with tool_scope(ctx) as tc:
        # Precondition only: a dataset with no declared CRS can't be projected.
        # The reprojection itself compares gdf.crs, not this metadata string.
        tc.require_crs(dataset)

        logger.info(
            f"RenderSVG on {dataset.location} "
            f"(projection={projection}, {width}x{height})"
        )

        gdf = await tc.storage.read_dataset(
            dataset.location, workspace_id=tc.workspace_id
        )

        attribution = ""
        source_title = getattr(dataset, "title", None)
        if source_title:
            attribution = f"Boundaries: {source_title}"

        # One worker-thread hop covers every CPU-bound step: the WGS 84
        # reprojection (pyproj/GEOS) and the clip/simplify/project render.
        try:
            render = await anyio.to_thread.run_sync(
                lambda: render_svg_from_gdf(
                    tc.compute.to_wgs84(gdf),
                    bbox=bbox,
                    projection=projection,
                    width=width,
                    height=height,
                    tolerance_px=tolerance_px,
                    attribution=attribution,
                )
            )
        except ValueError as e:
            raise_tool_error(str(e), ErrorCode.VALIDATION_ERROR)

        # The rendered map is a first-class workspace object, not a transient
        # payload: catalogued, authorized, and lineage-linked to the boundary
        # dataset it came from, so an artifact can cite trusted imagery.
        render_id = str(uuid4())
        min_lon, min_lat, max_lon, max_lat = render.bbox
        response = await tc.documents.persist_and_respond(
            workspace_id=tc.workspace_id,
            artifact_id=render_id,
            title=f"{dataset.title} — rendered boundaries",
            content=to_svg_document(render),
            description=(
                f"Boundary imagery rendered from '{dataset.title}' in "
                f"{render.projection} projection at {render.width}x"
                f"{render.height} px."
            ),
            # persist_and_respond labels this summary PREVIEW, which is the one
            # part of the output the gateway keeps in the model's context. So it
            # states the transform the agent needs to place its own overlay,
            # and stays small — the cap is 4 KB and the paths are up to 60 KB.
            summary=(
                f"Rendered {len(render.features)} boundary features to a "
                f"{render.width}x{render.height} SVG render. "
                f'viewBox="{render.view_box}", projection={render.projection}, '
                f"bbox={render.bbox}. Place your own [lon, lat] points with: "
                f"{render.projection_hint.formula} "
                f"(W={render.width}, H={render.height}). "
                "The SVG paths are on the returned handle, not in this summary."
            ),
            mime_type="image/svg+xml",
            language="svg",
            parent_ids=[dataset.id],
            # Two composed axes, each owning what it should: imagery describes
            # the picture (vector geometry, its pixel frame and user-space box),
            # spatial describes where on Earth it covers. mime_type above owns
            # the encoding, so neither axis repeats it.
            #
            # No image_to_spatial: this renderer fits geometry to a requested
            # bbox rather than resampling to a georeferenced grid, so there is
            # no affine pixel->CRS transform to declare. The projection formula
            # in the summary is the equivalent for a fitted vector render.
            dimensions=Dimensions(
                imagery=ImageryInfo(
                    representation=ImageryRepresentation.VECTOR,
                    width_px=render.width,
                    height_px=render.height,
                    view_box=[0.0, 0.0, float(render.width), float(render.height)],
                    color_space="sRGB",
                ),
                spatial=SpatialInfo(
                    crs=WGS84,
                    extent=[min_lon, min_lat, max_lon, max_lat],
                ),
            ),
        )

        # The paths ride a DATA block: machine-facing bulk that the gateway
        # carries on the tool response, so it reaches the sandbox variable but
        # never the model's context. An unlabeled block would be stripped
        # outright, and a PREVIEW one dropped by the 4 KB cap — DATA is the only
        # seam that carries a full payload to the SDK.
        #
        # A single record holding the whole SvgRender, not one record per feature:
        # the view box and projection hint have to travel with the paths they
        # describe, or the SDK hands back geometry with no transform.
        return [
            *response,
            TextContent(
                type="text",
                text=json.dumps([render.model_dump()], separators=(",", ":")),
                annotations=Annotations(
                    audience=["user"],
                    label=ContentLabels.DATA.value,
                ),
            ),
        ]
