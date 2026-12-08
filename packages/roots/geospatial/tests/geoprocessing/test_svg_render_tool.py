"""Tests for the RenderSVG MCP handler.

The pure renderer is covered in ``test_svg_render_service.py``; what only the
handler can get wrong is the glue around it:

* a non-WGS-84 input is reprojected before rendering, and the comparison is on
  the frame's real CRS rather than a metadata string (so alternate spellings of
  WGS 84 don't trigger a needless full-dataset transform),
* the reprojection happens inside the worker-thread hop, not on the event loop,
* a dataset with no declared CRS is rejected up front,
* a renderer ``ValueError`` (over-budget paths, bad bbox) surfaces as an MCP
  tool error rather than a 500.
"""

from __future__ import annotations

import json
import os
import threading
from unittest.mock import AsyncMock, MagicMock, patch
from xml.etree import ElementTree

import geopandas as gpd
import pytest
from mcp.shared.exceptions import McpError
from mcp.types import TextContent
from shapely.geometry import Polygon

os.environ.setdefault("ROOTS_GEOSPATIAL_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_GEOSPATIAL_WARDEN_URL", "http://warden:8010")

from fangorn.heartwood.enums import ContentLabels, DataStructure  # noqa: E402
from fangorn.heartwood.mcp import WorkerContext  # noqa: E402
from fangorn.heartwood.models import (  # noqa: E402
    Dimensions,
    ImageryRepresentation,
    SpatialInfo,
    WorkspaceObject,
)
from fangorn.heartwood.utils.context import RequestContext  # noqa: E402
from fangorn.roots.geospatial.geoprocessing.app import app  # noqa: E402
from fangorn.roots.geospatial.geoprocessing.services.compute import GeospatialCompute  # noqa: E402
from fangorn.roots.geospatial.geoprocessing.tools.svg_render import render_svg_tool  # noqa: E402

# A square whose WGS 84 form straddles a known area; expressed in Web Mercator
# so the handler has something real to reproject.
_WGS84_SQUARE = Polygon([(-1.0, 50.0), (1.0, 50.0), (1.0, 52.0), (-1.0, 52.0)])


def _dataset(crs: str | None = "EPSG:3857") -> WorkspaceObject:
    """A boundary WorkspaceObject, optionally missing its CRS metadata."""
    spatial = SpatialInfo(crs=crs) if crs else None
    return WorkspaceObject(
        id="boundaries-1",
        workspace_id="ws-test-abc",
        title="World Countries",
        structure=DataStructure.STRUCTURED,
        mime_type="application/vnd.apache.parquet",
        location="s3://test-bucket/boundaries.parquet",
        dimensions=Dimensions(spatial=spatial) if spatial else None,
    )


def _init_state(gdf: gpd.GeoDataFrame) -> AsyncMock:
    """Wire app.state the geospatial tool_scope reads; return the document spy."""
    storage = AsyncMock()
    storage.read_dataset = AsyncMock(return_value=gdf)
    app.state.storage = storage
    # A real GeospatialCompute (the CRS logic under test), wrapped so the test
    # can assert where to_wgs84 was called from.
    app.state.compute = MagicMock(wraps=GeospatialCompute())

    documents = AsyncMock()
    documents.persist_and_respond = AsyncMock(
        return_value=[
            TextContent(type="text", text="summary"),
            TextContent(type="text", text='{"id": "render-1"}'),
        ]
    )
    app.state.documents = documents
    return documents


def _spy_to_wgs84() -> list[gpd.GeoDataFrame]:
    """Wrap app.state.compute.to_wgs84; return the list it appends outputs to."""
    real = GeospatialCompute()
    seen: list[gpd.GeoDataFrame] = []

    def _spy(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
        out = real.to_wgs84(gdf)
        seen.append(out)
        return out

    app.state.compute.to_wgs84 = _spy
    return seen


def _patch_ctx():
    worker = WorkerContext(
        workspace_id="ws-test-abc",
        tool_call_id="tc-test",
        execution_id="exec-000",
        request_context=RequestContext(
            principal_id="user-123",
            principal_type="user",
            workspace_id="ws-test-abc",
            scopes=["read", "write", "execute"],
            auth_token="test-jwt-token",
            execution_id="exec-000",
        ),
    )
    return patch("fangorn.heartwood.mcp.tool.get_worker_context", return_value=worker)


async def _render(dataset: WorkspaceObject, **kwargs) -> dict:
    """Invoke the handler directly and parse its JSON payload.

    Every tunable is passed explicitly: calling the function outside FastMCP
    skips schema resolution, so an omitted argument would arrive as the
    ``FieldInfo`` object rather than its default.
    """
    arguments = {
        "bbox": None,
        "projection": "equirectangular",
        "width": 800,
        "height": 500,
        "tolerance_px": 0.5,
        **kwargs,
    }
    result = await render_svg_tool(ctx=MagicMock(), dataset=dataset, **arguments)
    # [0] PREVIEW summary, [1] the DATASET object, [2] the DATA render payload,
    # which the gateway carries on the response as a single-record list.
    return json.loads(result[-1].text)[0]


class TestRenderSVGHandler:
    @pytest.mark.asyncio
    async def test_reprojects_non_wgs84_input_before_rendering(self):
        """A Web Mercator frame must reach the renderer as lon/lat degrees.

        Without the reproject, the projected metre coordinates fall outside the
        resolved degree bbox and the paths would be geometrically meaningless.
        """
        mercator = gpd.GeoDataFrame(
            {"name": ["Testland"]}, geometry=[_WGS84_SQUARE], crs="EPSG:4326"
        ).to_crs("EPSG:3857")
        _init_state(mercator)

        with _patch_ctx():
            payload = await _render(_dataset("EPSG:3857"))

        # bbox comes back in degrees, matching the original WGS 84 square.
        min_lon, min_lat, max_lon, max_lat = payload["bbox"]
        assert min_lon == pytest.approx(-1.0, abs=1e-6)
        assert max_lon == pytest.approx(1.0, abs=1e-6)
        assert min_lat == pytest.approx(50.0, abs=1e-6)
        assert max_lat == pytest.approx(52.0, abs=1e-6)
        assert payload["features"][0]["name"] == "Testland"
        assert payload["features"][0]["d"].startswith("M")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("frame_crs", ["epsg:4326", "WGS84"])
    @pytest.mark.asyncio
    async def test_equivalent_wgs84_spelling_skips_the_transform(self, frame_crs: str):
        """Comparison is on the frame's parsed CRS, not a string.

        ``SpatialInfo.crs`` is validated to ``EPSG:<code>``/``urn:ogc:def:crs:``,
        but the *frame's* CRS is unconstrained. A string match against a fixed
        ("EPSG:4326", "4326") tuple would miss these spellings and pay for a
        full-dataset transform that changes nothing.
        """
        gdf = gpd.GeoDataFrame(
            {"name": ["Testland"]}, geometry=[_WGS84_SQUARE], crs=frame_crs
        )
        _init_state(gdf)
        rendered = _spy_to_wgs84()

        with _patch_ctx():
            payload = await _render(_dataset("EPSG:4326"))

        # The very same frame object came back — no reprojection occurred.
        assert rendered[0] is gdf
        assert payload["bbox"][0] == pytest.approx(-1.0, abs=1e-6)

    @pytest.mark.parametrize(
        "frame_crs", ["OGC:CRS84", "urn:ogc:def:crs:OGC:1.3:CRS84"]
    )
    @pytest.mark.asyncio
    async def test_crs84_spelling_renders_unchanged_coordinates(self, frame_crs: str):
        """CRS84 is WGS 84 with lon/lat axis order, so pyproj calls it distinct.

        A transform therefore does run (unlike the EPSG:4326 spellings above) —
        what matters is that it's numerically an identity, so the rendered
        extent is the input extent. Pinned because the string-tuple guard this
        replaced fell through here to an unguarded ``to_crs`` on the event loop.
        """
        gdf = gpd.GeoDataFrame(
            {"name": ["Testland"]}, geometry=[_WGS84_SQUARE], crs=frame_crs
        )
        _init_state(gdf)

        with _patch_ctx():
            payload = await _render(_dataset("urn:ogc:def:crs:OGC:1.3:CRS84"))

        min_lon, min_lat, max_lon, max_lat = payload["bbox"]
        assert (min_lon, min_lat, max_lon, max_lat) == pytest.approx(
            (-1.0, 50.0, 1.0, 52.0), abs=1e-6
        )

    @pytest.mark.asyncio
    async def test_reprojection_runs_off_the_event_loop(self):
        """to_wgs84 is CPU-bound pyproj/GEOS work — it must not block the loop.

        Asserted by observing that it was called from a worker thread, not the
        thread running the handler's async frame.
        """
        mercator = gpd.GeoDataFrame(
            {"name": ["Testland"]}, geometry=[_WGS84_SQUARE], crs="EPSG:4326"
        ).to_crs("EPSG:3857")
        _init_state(mercator)
        loop_thread = threading.get_ident()
        call_threads: list[int] = []

        real = GeospatialCompute()

        def _spy(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
            call_threads.append(threading.get_ident())
            return real.to_wgs84(gdf)

        app.state.compute.to_wgs84 = _spy

        with _patch_ctx():
            await _render(_dataset("EPSG:3857"))

        assert call_threads and loop_thread not in call_threads

    @pytest.mark.asyncio
    async def test_persists_the_render_as_a_spatial_svg_workspace_object(self):
        """The render is a catalogued object, not a transient payload.

        Imagery must flow through the normal workspace-object path so an
        artifact can cite trusted geometry with real lineage, rather than
        embedding JSON that was never persisted or authorized.
        """
        gdf = gpd.GeoDataFrame(
            {"name": ["Testland"]}, geometry=[_WGS84_SQUARE], crs="EPSG:4326"
        )
        documents = _init_state(gdf)

        with _patch_ctx():
            await _render(_dataset("EPSG:4326"))

        kwargs = documents.persist_and_respond.call_args.kwargs
        assert kwargs["mime_type"] == "image/svg+xml"
        assert kwargs["workspace_id"] == "ws-test-abc"
        # Lineage back to the boundary dataset the geometry actually came from.
        assert kwargs["parent_ids"] == ["boundaries-1"]
        # Two composed axes, each owning its own concern: spatial says WHERE on
        # Earth, imagery says what KIND of picture and its frame. mime_type owns
        # the encoding, so neither axis repeats it.
        dims = kwargs["dimensions"]
        spatial = dims.spatial
        assert spatial.crs == "EPSG:4326"
        assert spatial.extent == pytest.approx([-1.0, 50.0, 1.0, 52.0], abs=1e-6)

        imagery = dims.imagery
        assert imagery is not None, "the render must declare an imagery axis"
        assert imagery.representation is ImageryRepresentation.VECTOR
        assert (imagery.width_px, imagery.height_px) == (800, 500)
        assert imagery.view_box == [0.0, 0.0, 800.0, 500.0]
        assert imagery.color_space == "sRGB"
        # A fitted vector render has no affine pixel->CRS grid to declare;
        # asserting it stays unset keeps the field honest for real rasters.
        assert imagery.image_to_spatial is None
        # Raster-only fields must not appear on vector imagery.
        assert imagery.band_count is None
        assert imagery.resolution_m is None
        # A standalone, well-formed SVG document — not bare path data.
        content = kwargs["content"]
        assert content.startswith("<svg xmlns=")
        assert 'viewBox="0 0 800 500"' in content
        assert "<!DOCTYPE" not in content
        ElementTree.fromstring(content)

    @pytest.mark.asyncio
    async def test_paths_ride_a_data_block_and_never_the_model_context(self):
        """Content labels decide what survives the gateway, so they are the contract.

        `_apply_persistence` REPLACES a persisted result's content with
        `[*preview, *result_summary]`, so an unlabeled block is dropped outright
        and a PREVIEW one is dropped by the 4 KB cap while paths run to 60 KB.
        DATA is the only seam that reaches the sandbox with a full payload —
        this test exists because an earlier revision returned the paths
        unlabeled and they were silently discarded on the live gateway path.
        """
        gdf = gpd.GeoDataFrame(
            {"name": ["Testland"]}, geometry=[_WGS84_SQUARE], crs="EPSG:4326"
        )
        _init_state(gdf)

        with _patch_ctx():
            result = await render_svg_tool(
                ctx=MagicMock(),
                dataset=_dataset("EPSG:4326"),
                bbox=None,
                projection="mercator",
                width=800,
                height=500,
                tolerance_px=0.5,
            )

        assert len(result) == 3
        data_block = result[-1]
        assert data_block.annotations.label == ContentLabels.DATA.value

        # One record carrying the whole SvgRender: the transform must travel with
        # the paths it describes, or the SDK gets geometry it cannot place.
        records = json.loads(data_block.text)
        assert isinstance(records, list) and len(records) == 1
        payload = records[0]
        assert payload["projection_hint"]["kind"] == "mercator"
        assert payload["projection_hint"]["formula"]
        assert payload["features"][0]["d"].startswith("M")

    @pytest.mark.asyncio
    async def test_preview_summary_carries_the_transform_and_stays_under_the_cap(self):
        """The PREVIEW summary is all the model sees, and 4 KB is the ceiling.

        It must name the transform (the model has to know how to place points)
        without carrying the path data (which would be dropped for being large).
        """
        gdf = gpd.GeoDataFrame(
            {"name": ["Testland"]}, geometry=[_WGS84_SQUARE], crs="EPSG:4326"
        )
        documents = _init_state(gdf)

        with _patch_ctx():
            await _render(_dataset("EPSG:4326"))

        summary = documents.persist_and_respond.call_args.kwargs["summary"]
        assert len(summary) < 4000
        assert 'viewBox="0 0 800 500"' in summary
        assert "x=(lon-minLon)" in summary
        # The paths are emphatically not in here.
        assert " L" not in summary

    @pytest.mark.asyncio
    async def test_missing_crs_metadata_is_rejected(self):
        gdf = gpd.GeoDataFrame(
            {"name": ["Testland"]}, geometry=[_WGS84_SQUARE], crs="EPSG:4326"
        )
        _init_state(gdf)

        # tool_scope translates the handler's ValueError into an MCP tool error.
        with _patch_ctx(), pytest.raises(McpError, match="no CRS metadata"):
            await _render(_dataset(crs=None))

    @pytest.mark.asyncio
    async def test_renderer_value_error_becomes_a_tool_error(self):
        gdf = gpd.GeoDataFrame(
            {"name": ["Testland"]}, geometry=[_WGS84_SQUARE], crs="EPSG:4326"
        )
        _init_state(gdf)

        with _patch_ctx(), pytest.raises(McpError):
            # minLon >= maxLon — the renderer raises, the handler must translate.
            await _render(_dataset("EPSG:4326"), bbox=[10.0, 50.0, 5.0, 52.0])
