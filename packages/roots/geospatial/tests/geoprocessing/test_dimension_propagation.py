"""Dimension propagation through the geospatial transform tools.

Fan-out transforms (intersect, grouped union, distance) change row
cardinality: the input's identity column can survive in the output schema
while no longer being unique per row. Since the persist boundary
(``build_dimensions``/``finalize_dimensions``) judges identity survival by
column presence alone, these tools must strip the tabular axis from the
``base_dimensions`` they pass to storage. Row-preserving transforms
(buffer, centroid) are 1:1 and legitimately keep it.

These tests pin the ``base_dimensions`` each tool hands to
``persist_and_respond``, plus the persist-boundary consequence via
``build_dimensions``.
"""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock, patch

import geopandas as gpd
import pytest
from shapely.geometry import Point

from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.models import (
    Dimensions,
    SpatialInfo,
    TabularInfo,
    WorkspaceObject,
)

# Config reads env at import time.
os.environ.setdefault("ROOTS_GEOSPATIAL_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_GEOSPATIAL_WARDEN_URL", "http://localhost:8010")

from fangorn.roots.core.storage.base import build_dimensions  # noqa: E402
from fangorn.roots.geospatial.common.dimensions import without_tabular  # noqa: E402
from fangorn.roots.geospatial.geoprocessing.tools.buffer import BufferPoint, buffer_tool  # noqa: E402
from fangorn.roots.geospatial.geoprocessing.tools.centroid import centroid_tool  # noqa: E402
from fangorn.roots.geospatial.geoprocessing.tools.distance import distance_tool  # noqa: E402
from fangorn.roots.geospatial.geoprocessing.tools.intersect import intersect_tool  # noqa: E402
from fangorn.roots.geospatial.geoprocessing.tools.union import union_tool  # noqa: E402

COLUMNS = [
    {"name": "feature_id", "type": "string"},
    {"name": "value", "type": "double"},
]

DIMS_WITH_IDENTITY = Dimensions(
    tabular=TabularInfo(columns=COLUMNS, identity_column="feature_id"),
    spatial=SpatialInfo(crs="EPSG:4326", geometry_column="geometry"),
)


def _dataset(id: str = "ds-a") -> WorkspaceObject:
    return WorkspaceObject(
        id=id,
        workspace_id="ws-test",
        structure=DataStructure.STRUCTURED,
        mime_type="application/vnd.apache.parquet",
        location=f"s3://bucket/{id}.parquet",
        title=id,
        dimensions=DIMS_WITH_IDENTITY.model_copy(deep=True),
    )


def _gdf() -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(
        {"feature_id": ["a", "b"], "value": [1.0, 2.0]},
        geometry=[Point(0, 0), Point(1, 1)],
        crs="EPSG:4326",
    )


def _tc() -> tuple[AsyncMock, MagicMock]:
    """A mocked tool context and a patched tool_scope for it."""
    tc = AsyncMock()
    tc.workspace_id = "ws-test"
    tc.tool_call_id = "call-1"
    tc.require_crs = MagicMock(return_value="EPSG:4326")
    tc.storage.read_dataset = AsyncMock(return_value=_gdf())
    tc.storage.persist_and_respond = AsyncMock(return_value=[])
    tc.compute.intersect = AsyncMock(return_value=_gdf())
    tc.compute.union = AsyncMock(return_value=_gdf())
    tc.compute.distance = AsyncMock(return_value=_gdf())
    scope = MagicMock()
    scope.return_value.__aenter__ = AsyncMock(return_value=tc)
    scope.return_value.__aexit__ = AsyncMock(return_value=False)
    return tc, scope


def _passed_base_dimensions(tc: AsyncMock) -> Dimensions | None:
    tc.storage.persist_and_respond.assert_awaited_once()
    return tc.storage.persist_and_respond.await_args.kwargs["base_dimensions"]


class TestWithoutTabularHelper:
    def test_strips_only_the_tabular_axis(self):
        stripped = without_tabular(DIMS_WITH_IDENTITY)
        assert stripped is not None
        assert stripped.tabular is None
        assert stripped.spatial == DIMS_WITH_IDENTITY.spatial

    def test_none_passes_through(self):
        assert without_tabular(None) is None

    def test_input_is_not_mutated(self):
        without_tabular(DIMS_WITH_IDENTITY)
        assert DIMS_WITH_IDENTITY.tabular is not None


class TestFanOutToolsStripTabular:
    @pytest.mark.asyncio
    async def test_intersect_strips_tabular(self):
        """Fan-out sjoin: no identity claim even though the column survives."""
        tc, scope = _tc()
        with patch(
            "fangorn.roots.geospatial.geoprocessing.tools.intersect.tool_scope", scope
        ):
            await intersect_tool(
                MagicMock(),
                dataset_a=_dataset("ds-a"),
                dataset_b=_dataset("ds-b"),
                output_title="out",
            )
        base = _passed_base_dimensions(tc)
        assert base is not None
        assert base.tabular is None
        assert base.spatial is not None  # other axes still propagate

    @pytest.mark.asyncio
    async def test_distance_strips_tabular(self):
        """Pairwise nearest-join: same cardinality problem as intersect."""
        tc, scope = _tc()
        with patch(
            "fangorn.roots.geospatial.geoprocessing.tools.distance.tool_scope", scope
        ):
            await distance_tool(
                MagicMock(),
                dataset_a=_dataset("ds-a"),
                dataset_b=_dataset("ds-b"),
                output_title="out",
                max_distance_meters=None,
            )
        base = _passed_base_dimensions(tc)
        assert base is not None
        assert base.tabular is None
        assert base.spatial is not None

    @pytest.mark.asyncio
    async def test_grouped_union_strips_tabular(self):
        """Dissolve keeps attributes via aggfunc='first' — identity is a lie."""
        tc, scope = _tc()
        with patch(
            "fangorn.roots.geospatial.geoprocessing.tools.union.tool_scope", scope
        ):
            await union_tool(
                MagicMock(),
                dataset=_dataset("ds-a"),
                output_title="out",
                group_by="value",
            )
        base = _passed_base_dimensions(tc)
        assert base is not None
        assert base.tabular is None
        assert base.spatial is not None

    @pytest.mark.asyncio
    async def test_ungrouped_union_passes_base_unchanged(self):
        """Ungrouped union outputs geometry only, so the identity column
        cannot survive at the persist boundary anyway — the base passes
        through raw and the axis drops naturally there."""
        tc, scope = _tc()
        with patch(
            "fangorn.roots.geospatial.geoprocessing.tools.union.tool_scope", scope
        ):
            await union_tool(
                MagicMock(),
                dataset=_dataset("ds-a"),
                output_title="out",
                group_by=None,
            )
        base = _passed_base_dimensions(tc)
        assert base is not None
        assert base.tabular is not None
        # ...and the persist boundary drops it: geometry-only output.
        dims = build_dimensions(
            columns=[],
            geometry_column="geometry",
            base=base,
        )
        assert dims is not None
        assert dims.tabular is None


class TestRowPreservingToolsKeepIdentity:
    """Buffer and centroid are 1:1 (gdf.copy + geometry replace) — the
    input identity is still per-row unique, so they pass dimensions raw."""

    @pytest.mark.asyncio
    async def test_buffer_keeps_tabular(self):
        tc, scope = _tc()
        tc.compute.buffer = AsyncMock(return_value=_gdf())
        with patch(
            "fangorn.roots.geospatial.geoprocessing.tools.buffer.tool_scope", scope
        ):
            await buffer_tool(
                MagicMock(),
                dataset=_dataset("ds-a"),
                distance_meters=100.0,
                output_title="out",
            )
        base = _passed_base_dimensions(tc)
        assert base is not None
        assert base.tabular is not None
        assert base.tabular.identity_column == "feature_id"

    @pytest.mark.asyncio
    async def test_centroid_keeps_tabular(self):
        tc, scope = _tc()
        tc.compute.centroid = AsyncMock(return_value=_gdf())
        with patch(
            "fangorn.roots.geospatial.geoprocessing.tools.centroid.tool_scope", scope
        ):
            await centroid_tool(
                MagicMock(),
                dataset=_dataset("ds-a"),
                output_title="out",
            )
        base = _passed_base_dimensions(tc)
        assert base is not None
        assert base.tabular is not None
        assert base.tabular.identity_column == "feature_id"


class TestPersistBoundaryConsequence:
    """What the strip means at build_dimensions: no tabular axis on the
    output even when the identity column survives in the written schema."""

    def test_stripped_base_yields_tabular_without_identity(self):
        """Stripping tabular means no identity propagates — schema still forms."""
        dims = build_dimensions(
            columns=COLUMNS,  # feature_id IS in the written schema
            geometry_column="geometry",
            base=without_tabular(DIMS_WITH_IDENTITY),
        )
        assert dims is not None
        assert dims.tabular is not None
        assert dims.tabular.identity_column is None

    def test_unstripped_base_would_have_claimed_identity(self):
        """The counterfactual proving the strip is load-bearing."""
        dims = build_dimensions(
            columns=COLUMNS,
            geometry_column="geometry",
            base=DIMS_WITH_IDENTITY,
        )
        assert dims is not None
        assert dims.tabular is not None
        assert dims.tabular.identity_column == "feature_id"


class TestBufferAroundABareCoordinate:
    """ "Buffer 10km around these coordinates" must not require a dataset.

    Buffer needs CRS metadata, and the only way to persist a notebook lat/lon
    frame (``workspace.save``) yields a TABULAR dataset — no geometry column, so
    no CRS — which ``require_crs`` then rejects. Without a point path there is no
    route from a bare coordinate to a buffer at all.
    """

    @pytest.mark.asyncio
    async def test_a_point_is_buffered_without_any_dataset(self):
        tc, scope = _tc()
        tc.compute.buffer = AsyncMock(return_value=_gdf())
        with patch(
            "fangorn.roots.geospatial.geoprocessing.tools.buffer.tool_scope", scope
        ):
            await buffer_tool(
                MagicMock(),
                distance_meters=10_000.0,
                output_title="Barcelona 10km",
                point=BufferPoint(lon=2.1734, lat=41.3851),
            )

        # The geometry handed to compute is the requested point, in 4326.
        gdf_arg = tc.compute.buffer.await_args.args[0]
        assert gdf_arg.crs.to_string() == "EPSG:4326"
        assert gdf_arg.geometry.iloc[0].x == pytest.approx(2.1734)
        assert gdf_arg.geometry.iloc[0].y == pytest.approx(41.3851)
        # require_crs is never consulted — there is no dataset to read it from.
        tc.require_crs.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_point_path_carries_no_base_dimensions(self):
        """A coordinate has no source dataset, so there is nothing to inherit."""
        tc, scope = _tc()
        tc.compute.buffer = AsyncMock(return_value=_gdf())
        with patch(
            "fangorn.roots.geospatial.geoprocessing.tools.buffer.tool_scope", scope
        ):
            await buffer_tool(
                MagicMock(),
                distance_meters=10_000.0,
                output_title="out",
                point=BufferPoint(lon=2.0, lat=41.0),
            )

        assert _passed_base_dimensions(tc) is None

    @pytest.mark.asyncio
    async def test_the_dataset_path_is_unchanged(self):
        """Regression: adding the point path must not alter dataset buffering."""
        tc, scope = _tc()
        tc.compute.buffer = AsyncMock(return_value=_gdf())
        with patch(
            "fangorn.roots.geospatial.geoprocessing.tools.buffer.tool_scope", scope
        ):
            await buffer_tool(
                MagicMock(),
                dataset=_dataset("ds-a"),
                distance_meters=100.0,
                output_title="out",
            )

        tc.require_crs.assert_called_once()
        base = _passed_base_dimensions(tc)
        assert base is not None and base.tabular is not None

    @pytest.mark.asyncio
    async def test_neither_argument_is_a_clear_error(self):
        tc, scope = _tc()
        tc.raise_error = MagicMock(side_effect=ValueError("stop"))
        with (
            patch(
                "fangorn.roots.geospatial.geoprocessing.tools.buffer.tool_scope", scope
            ),
            pytest.raises(ValueError),
        ):
            await buffer_tool(MagicMock(), distance_meters=1000.0, output_title="out")

        message, code = tc.raise_error.call_args.args
        assert "`dataset`" in message and "`point`" in message
        assert code is ErrorCode.INVOCATION_ERROR

    @pytest.mark.asyncio
    async def test_both_dataset_and_point_is_refused(self):
        """The point wins below, so accepting both would buffer a point while the
        caller asked for their dataset. Enforced at the tool because tools.call
        and any other MCP client reach this boundary directly."""
        tc, scope = _tc()
        tc.compute.buffer = AsyncMock(return_value=_gdf())
        tc.raise_error = MagicMock(side_effect=ValueError("stop"))
        with (
            patch(
                "fangorn.roots.geospatial.geoprocessing.tools.buffer.tool_scope", scope
            ),
            pytest.raises(ValueError),
        ):
            await buffer_tool(
                MagicMock(),
                dataset=_dataset("ds-a"),
                point=BufferPoint(lon=2.0, lat=41.0),
                distance_meters=1000.0,
                output_title="out",
            )

        message, code = tc.raise_error.call_args.args
        assert "both" in message
        assert code is ErrorCode.INVOCATION_ERROR
        tc.compute.buffer.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("distance", [0.0, -5.0])
    async def test_a_non_positive_distance_is_refused(self, distance):
        """``ComputeService.buffer`` returns the input unchanged below 1m, so
        accepting this would persist a dataset titled as a buffer that isn't one
        and report success — a wrong answer rather than an error."""
        tc, scope = _tc()
        tc.compute.buffer = AsyncMock(return_value=_gdf())
        tc.raise_error = MagicMock(side_effect=ValueError("stop"))
        with (
            patch(
                "fangorn.roots.geospatial.geoprocessing.tools.buffer.tool_scope", scope
            ),
            pytest.raises(ValueError),
        ):
            await buffer_tool(
                MagicMock(),
                dataset=_dataset("ds-a"),
                distance_meters=distance,
                output_title="out",
            )

        message, code = tc.raise_error.call_args.args
        assert "positive" in message
        assert code is ErrorCode.INVOCATION_ERROR
        tc.compute.buffer.assert_not_awaited()
        tc.storage.persist_and_respond.assert_not_awaited()
