"""Tests for the shared inline-rows producer.

``build_data_block`` is the one place that decides what a tool hands back on the
call that persists it, and two tools already share it. Its contract has three
load-bearing halves: the caller's frame survives untouched (it is what gets
persisted), geometry is rendered or dropped per the flag, and an oversized
result yields no block at all so the caller falls back to a handle.

The no-geometry :class:`~geopandas.GeoDataFrame` case is production, not an
edge: ``run_sql_query`` coerces every result to a ``GeoDataFrame`` before
calling here, so most blocks are built from a frame whose
``_geometry_column_name`` is ``None``.
"""

from __future__ import annotations

import json
import tracemalloc

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import shapely

from fangorn.heartwood.enums import ContentLabels
from fangorn.roots.core import inline_data
from fangorn.roots.core.inline_data import build_data_block

FUSE = 4 * 1024 * 1024


def records(block) -> list[dict]:
    return json.loads(block.text)


@pytest.fixture
def point_frame():
    return gpd.GeoDataFrame(
        {"id": [1, 2]},
        geometry=[shapely.Point(1, 2), shapely.Point(3, 4)],
        crs="EPSG:4326",
    )


class TestBlockShape:
    def test_labels_the_block_data_for_the_gateway_fold(self, point_frame):
        block = build_data_block(point_frame, max_bytes=FUSE)

        assert block.annotations.label == ContentLabels.DATA.value
        assert block.annotations.audience == ["user"]

    def test_rows_are_record_shaped(self, point_frame):
        assert records(build_data_block(point_frame, max_bytes=FUSE)) == [
            {"id": 1, "geometry": "POINT (1 2)"},
            {"id": 2, "geometry": "POINT (3 4)"},
        ]

    def test_non_json_scalars_are_serialized_safely(self):
        """pandas emits types json.dumps cannot; the block must stay valid JSON."""
        frame = pd.DataFrame({"ts": [pd.Timestamp("2024-01-01T12:00:00")], "n": [1]})

        rows = records(build_data_block(frame, max_bytes=FUSE))

        assert rows[0]["ts"].startswith("2024-01-01")
        assert rows[0]["n"] == 1

    def test_a_plain_dataframe_needs_no_geometry_handling(self):
        frame = pd.DataFrame({"a": [1], "b": ["x"]})

        assert records(build_data_block(frame, max_bytes=FUSE)) == [{"a": 1, "b": "x"}]


class TestGeometryHandling:
    def test_geometry_renders_to_wkt_by_default(self, point_frame):
        assert (
            records(build_data_block(point_frame, max_bytes=FUSE))[0]["geometry"]
            == "POINT (1 2)"
        )

    def test_drop_geometry_omits_the_column(self, point_frame):
        assert records(
            build_data_block(point_frame, max_bytes=FUSE, drop_geometry=True)
        ) == [
            {"id": 1},
            {"id": 2},
        ]

    def test_a_renamed_geometry_column_is_handled_by_name(self):
        """The column is found via the frame's own geometry name, not "geometry"."""
        frame = gpd.GeoDataFrame(
            {"id": [1]}, geometry=[shapely.Point(5, 6)], crs="EPSG:4326"
        ).rename_geometry("shape")

        assert (
            records(build_data_block(frame, max_bytes=FUSE))[0]["shape"]
            == "POINT (5 6)"
        )
        assert records(build_data_block(frame, max_bytes=FUSE, drop_geometry=True)) == [
            {"id": 1}
        ]

    def test_a_geodataframe_with_no_geometry_set_is_inlined_plainly(self):
        """``run_sql_query``'s non-spatial path: a GeoDataFrame, geometry None."""
        frame = gpd.GeoDataFrame(pd.DataFrame({"a": [1, 2], "b": ["x", "y"]}))
        assert frame._geometry_column_name is None

        assert records(build_data_block(frame, max_bytes=FUSE)) == [
            {"a": 1, "b": "x"},
            {"a": 2, "b": "y"},
        ]

    def test_null_geometry_is_sized_and_rendered_without_raising(self):
        """A query can return NULL geometry, and sizing is itself a render.

        So ``to_wkt()`` and ``to_json`` both have to carry the missing geometry —
        if either raised, the size check would fail closed and silently withhold
        the rows.
        """
        frame = gpd.GeoDataFrame(
            {"id": [1, 2]},
            geometry=[shapely.Point(1, 2), None],
            crs="EPSG:4326",
        )

        assert records(build_data_block(frame, max_bytes=FUSE)) == [
            {"id": 1, "geometry": "POINT (1 2)"},
            {"id": 2, "geometry": None},
        ]

    def test_the_callers_frame_is_not_mutated(self, point_frame):
        """The caller persists this same frame, so its geometry dtype must hold."""
        build_data_block(point_frame, max_bytes=FUSE)

        assert point_frame.geometry.dtype == "geometry"
        assert point_frame.geometry.iloc[0] == shapely.Point(1, 2)


@pytest.fixture
def polygon_frame():
    """Small attributes, heavy geometry — the shape that defeats a naive sizing.

    ``memory_usage(deep=True)`` reports a geometry column as one pointer per row,
    so this frame claims a few hundred bytes of geometry while rendering to
    hundreds of kilobytes of WKT.
    """
    ring = np.stack(
        [
            np.cos(np.linspace(0, 2 * np.pi, 400)),
            np.sin(np.linspace(0, 2 * np.pi, 400)),
        ],
        axis=1,
    )
    geometry = [shapely.Polygon(ring + offset) for offset in range(20)]
    return gpd.GeoDataFrame({"id": range(20)}, geometry=geometry, crs="EPSG:4326")


def emitted_bytes(frame, dropped=None) -> int:
    """What the block would actually serialize to — the number the fuse guards."""
    return len(inline_data._to_json(inline_data._for_json(frame, dropped=dropped)))


def estimate(frame, dropped=None, limit=FUSE) -> int:
    size, _rendered = inline_data._emitted_footprint(
        frame, dropped=dropped, limit=limit
    )
    return size


class TestTheEstimateIsAnUpperBound:
    """Every column kind whose in-memory size does not track its rendered size.

    ``memory_usage(deep=True)`` is only one level deep, and each of these breaks it
    in the UNSAFE direction — the fuse under-fires and inlines more than the
    ceiling. Sizing by a rendered sample is what makes them all one case.
    """

    def test_geometry_is_not_sized_as_one_pointer_per_row(self, polygon_frame):
        reported = int(polygon_frame.memory_usage(deep=True).sum())

        assert reported * 50 < emitted_bytes(polygon_frame), "frame under-reports"
        assert estimate(polygon_frame) >= emitted_bytes(polygon_frame)

    def test_an_object_column_holding_lists(self):
        """getsizeof does not recurse: the container reports, its contents do not.

        A DuckDB LIST column arrives as exactly this, and memory_usage under-read
        it by over 100x.
        """
        frame = pd.DataFrame({"payload": [["x" * 1000] * 1000] * 5})

        assert frame.memory_usage(deep=True).sum() * 50 < emitted_bytes(frame)
        assert estimate(frame) >= emitted_bytes(frame)

    def test_an_object_column_holding_dicts(self):
        """A DuckDB STRUCT/MAP column arrives as this."""
        frame = pd.DataFrame({
            "payload": [{f"k{i}": "v" * 100 for i in range(200)}] * 5
        })

        assert estimate(frame) >= emitted_bytes(frame)

    def test_a_categorical_column(self):
        """memory_usage counts each category once; to_json repeats it per row."""
        categories = [f"{'s' * 200}{i}" for i in range(300)]
        frame = pd.DataFrame({
            "c": pd.Categorical([categories[i % 300] for i in range(3000)])
        })

        assert frame.memory_usage(deep=True).sum() < emitted_bytes(frame)
        assert estimate(frame) >= emitted_bytes(frame)

    def test_geometry_carrying_a_z_ordinate(self):
        """A Z ordinate is bytes on the wire that a per-vertex count misses."""
        points = [shapely.Point(i, i, i * 100) for i in range(600)]
        frame = gpd.GeoDataFrame({"i": range(600)}, geometry=points, crs="EPSG:4326")

        assert estimate(frame) >= emitted_bytes(frame)

    def test_a_frame_whose_heavy_rows_are_grouped(self):
        """The sample is strided, so a sorted or appended frame is represented."""
        frame = pd.DataFrame({"s": ["a"] * 2000 + ["z" * 500] * 400})

        assert estimate(frame) >= emitted_bytes(frame)

    def test_a_frame_just_over_the_sample_with_its_heavy_rows_last(self):
        """The window a floored stride turned back into a head-only sample.

        At 400 rows against a 256-row sample, ``len // rows`` is 1, so the sample
        was ``head(256)`` — the light half — and the estimate under-read a frame
        whose weight is all in its tail. Every frame of 257-511 rows sat in that
        window, which is the same under-firing the sampled sizing exists to stop.
        """
        frame = pd.DataFrame({"s": ["a"] * 300 + ["z" * 2000] * 100})

        assert estimate(frame) >= emitted_bytes(frame)


class TestSizingDoesNotItselfAllocateTheResult:
    def test_a_short_but_enormous_frame_is_rejected_cheaply(self):
        """Measuring must not become the allocation the fuse exists to prevent.

        Rendering a frame to size it is fine for 50 rows and not for 250 rows of a
        megabyte each, so a probe bounds the cost before anything larger is built.
        """
        frame = pd.DataFrame({"blob": ["x" * 200_000] * 250})

        tracemalloc.start()
        try:
            assert build_data_block(frame, max_bytes=FUSE) is None
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        full = emitted_bytes(frame)
        assert full > FUSE * 5, "the fixture must be far over the ceiling"
        assert peak < full / 4, (
            f"sizing allocated {peak} of a {full}-byte result — it rendered too much"
        )

    def test_a_geometry_heavy_result_trips_the_fuse(self, polygon_frame):
        """Sized by pointers this frame looks tiny and would be inlined whole."""
        assert build_data_block(polygon_frame, max_bytes=50_000) is None

    def test_dropped_geometry_costs_nothing(self, polygon_frame):
        """Dropping the geometry both clears the fuse and skips the WKT render."""
        block = build_data_block(polygon_frame, max_bytes=50_000, drop_geometry=True)

        assert block is not None
        assert list(records(block)[0]) == ["id"]


class TestTheMemoryFuse:
    def test_an_oversized_result_returns_no_block(self, point_frame):
        """Above the ceiling the caller returns a handle only."""
        assert build_data_block(point_frame, max_bytes=1) is None

    def test_a_frame_that_cannot_be_sized_returns_no_block(self):
        """Fail closed: a frame we cannot measure is not inlined on faith.

        Breaks serialization rather than ``memory_usage`` because measuring is now
        a render — a test that breaks whatever the sizing no longer calls would
        pass without exercising anything.
        """

        class Unserializable(pd.DataFrame):
            def to_json(self, *args, **kwargs):
                raise RuntimeError("cannot serialize")

        assert build_data_block(Unserializable({"a": [1]}), max_bytes=FUSE) is None
