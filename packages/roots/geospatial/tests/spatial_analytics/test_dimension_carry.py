"""Dimension lineage through the spatial-analytics tools.

Two distinct claims are pinned here, and the difference between them is the
whole point:

* **Row-derived, one output row per input row** (SegmentTracks filters rows
  and appends ``track_id``): the input's dimensions pass through *raw*, so a
  declared identity column survives on its own terms — it is still unique
  over a subset of the rows it identified.
* **Row-derived but aggregating** (TagVisits, FindAnomalousEntities,
  DetectRouteDeviations): each output row summarises many input rows, so the
  identity column no longer identifies anything even when the *name* survives
  in the schema. Since ``build_dimensions`` judges survival by column
  presence alone, these tools must strip the tabular axis themselves —
  ``fangorn.roots.geospatial.common.dimensions.without_tabular`` — leaving spatial and temporal lineage to
  propagate on their own terms.

Tools that mint their own row key (ExtractCorridors) declare it outright and
carry nothing, because they aggregate more than one row-source input.

The harness is shared with ``test_tracks_tools`` / ``test_anomaly_tools``:
every ``Field`` default is supplied explicitly, and ``get_worker_context`` is
patched at its use site in ``tools._helpers``.
"""

from __future__ import annotations

import asyncio
import inspect
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.models import (
    Dimensions,
    SpatialInfo,
    TabularInfo,
    WorkspaceObject,
)

os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_WARDEN_URL", "http://warden:8010")

from fangorn.roots.geospatial.common.dimensions import without_tabular  # noqa: E402
from fangorn.roots.geospatial.spatial_analytics.services.correlation import (  # noqa: E402
    CorrelationService,
)
from fangorn.roots.geospatial.spatial_analytics.tools.corroboration import (  # noqa: E402
    space_time_corroboration_tool,
)
from fangorn.roots.geospatial.spatial_analytics.tools.density import find_hotspots_tool  # noqa: E402
from fangorn.roots.geospatial.spatial_analytics.tools.tracks import (  # noqa: E402
    extract_corridors_tool,
    segment_tracks_tool,
    tag_visits_tool,
)

_PATCH_CTX = (
    "fangorn.roots.geospatial.spatial_analytics.tools._helpers.get_worker_context"
)

from ._state import restore_app_state  # noqa: E402, F401
from .test_anomaly_tools import (  # noqa: E402
    _call_find_anomalous,
    _population_visits,
)
from .test_tracks_tools import (  # noqa: E402
    _HOTSPOT_A,
    _HOTSPOT_B,
    _harness,
    _persisted,
    _segmented_tracks,
    _two_runs_per_entity,
    _visits_for_segmented_tracks,
    _worker_context,
)

DIMS = Dimensions(
    tabular=TabularInfo(
        columns=[
            {"name": "hull", "type": "string"},
            {"name": "ping_id", "type": "string"},
        ],
        identity_column="ping_id",
    ),
    spatial=SpatialInfo(crs="EPSG:4326", latitude_column="y", longitude_column="x"),
)


def _dataset(name: str = "input", *, dims: Dimensions | None = None) -> WorkspaceObject:
    """A real WorkspaceObject, so ``.dimensions`` is a real Dimensions."""
    return WorkspaceObject(
        id=f"{name}-1",
        workspace_id="ws-test",
        structure=DataStructure.STRUCTURED,
        mime_type="application/vnd.apache.parquet",
        location=f"s3://bucket/{name}.parquet",
        title=name,
        dimensions=(DIMS if dims is None else dims).model_copy(deep=True),
    )


def _carried(storage: MagicMock) -> Dimensions | None:
    return _persisted(storage).get("base_dimensions")


def _declared(storage: MagicMock) -> str | None:
    return _persisted(storage).get("identity_column")


class TestRowPreservingCarriesRaw:
    def test_segment_tracks_passes_input_dimensions_through(self):
        """Each output row IS an input observation, plus a track_id."""
        dataset = _dataset()
        worker_ctx, storage = _harness(_two_runs_per_entity())
        with _worker_context(worker_ctx):
            asyncio.run(
                segment_tracks_tool(
                    ctx=MagicMock(),
                    dataset=dataset,
                    gap_minutes=360.0,
                    min_points=5,
                    entity_id_col="hull",
                    time_col="ts",
                    output_title="Tracks",
                )
            )

        carried = _carried(storage)
        assert carried is dataset.dimensions
        assert carried.tabular is not None
        assert carried.tabular.identity_column == "ping_id"


class TestAggregatingStripsTabular:
    def test_tag_visits_strips_the_tabular_axis(self):
        """A visit summarises many pings; the ping identity cannot survive."""
        dataset = _dataset("tracks")
        worker_ctx, storage = _harness(_segmented_tracks())
        loader = AsyncMock(return_value=[_HOTSPOT_A, _HOTSPOT_B])
        with (
            _worker_context(worker_ctx),
            patch(
                "fangorn.roots.geospatial.spatial_analytics.tools.tracks.load_artifact",
                new=loader,
            ),
        ):
            asyncio.run(
                tag_visits_tool(
                    ctx=MagicMock(),
                    tracks_dataset=dataset,
                    hotspots_dataset=_dataset("hotspots"),
                    min_pings=2,
                    entity_id_col="hull",
                    time_col="ts",
                    lat_col="y",
                    lon_col="x",
                    output_title="Visits",
                )
            )

        carried = _carried(storage)
        assert carried is not None
        assert carried.tabular is None
        assert carried.spatial == DIMS.spatial, "other axes still propagate"

    def test_tag_visits_does_not_mutate_the_input_dimensions(self):
        dataset = _dataset("tracks")
        worker_ctx, _storage = _harness(_segmented_tracks())
        loader = AsyncMock(return_value=[_HOTSPOT_A, _HOTSPOT_B])
        with (
            _worker_context(worker_ctx),
            patch(
                "fangorn.roots.geospatial.spatial_analytics.tools.tracks.load_artifact",
                new=loader,
            ),
        ):
            asyncio.run(
                tag_visits_tool(
                    ctx=MagicMock(),
                    tracks_dataset=dataset,
                    hotspots_dataset=_dataset("hotspots"),
                    min_pings=2,
                    entity_id_col="hull",
                    time_col="ts",
                    lat_col="y",
                    lon_col="x",
                    output_title="Visits",
                )
            )

        assert dataset.dimensions.tabular is not None

    def test_find_anomalous_entities_declares_entity_and_strips_tabular(self):
        """One row per entity — a generated key over an aggregate."""
        dataset = _dataset("visits")
        _result, storage = _call_find_anomalous(
            [_population_visits()], visits_dataset=dataset
        )

        assert _declared(storage) == "entity_id"
        carried = _carried(storage)
        assert carried is not None
        assert carried.tabular is None

    def test_find_anomalous_entities_carries_nothing_with_two_row_sources(self):
        """A tracks dataset makes it a two-parent aggregate: no single parent."""
        _result, storage = _call_find_anomalous(
            [_population_visits(), _tracks_frame()],
            visits_dataset=_dataset("visits"),
            tracks_dataset=_dataset("tracks"),
        )

        assert _declared(storage) == "entity_id"
        assert _carried(storage) is None


class TestMintedIdentities:
    def test_extract_corridors_declares_its_own_index_and_carries_nothing(self):
        worker_ctx, storage = _harness(
            _segmented_tracks(), _visits_for_segmented_tracks()
        )
        saver = AsyncMock()
        with (
            _worker_context(worker_ctx),
            patch(
                "fangorn.roots.geospatial.spatial_analytics.tools.tracks.save_artifact",
                new=saver,
            ),
        ):
            asyncio.run(
                extract_corridors_tool(
                    ctx=MagicMock(),
                    tracks_dataset=_dataset("tracks"),
                    visits_dataset=_dataset("visits"),
                    min_entities=2,
                    time_col="ts",
                    lat_col="y",
                    lon_col="x",
                    speed_col="spd",
                    bearing_col="brg",
                    output_title="Corridors",
                )
            )

        assert _declared(storage) == "corridor_index"
        assert _carried(storage) is None
        gdf = _persisted(storage)["gdf"]
        assert gdf["corridor_index"].is_unique


class TestCorroborationMintsItsOwnKey:
    def test_declares_the_service_minted_id_and_carries_nothing(self):
        """CorrelationService mints ``id`` from its group keys; N inputs."""
        from .test_corroboration_tools import _correlation_cells
        from .test_corroboration_tools import _dataset as _spatial_dataset
        from .test_corroboration_tools import _harness as _corroboration_harness

        cells = _correlation_cells(3)
        cells["id"] = [f"87283472{i}ffffff_2024-01-01-00-00-00" for i in range(3)]
        worker_ctx, storage, _correlate = _corroboration_harness(cells)
        with _worker_context(worker_ctx):
            asyncio.run(
                space_time_corroboration_tool(
                    ctx=MagicMock(),
                    datasets=[_spatial_dataset("a"), _spatial_dataset("b")],
                    within_meters=1000,
                    within_seconds=3600,
                    min_sources=2,
                    output_title="Corroborated Cells",
                )
            )

        assert _declared(storage) == "id"
        assert _carried(storage) is None, "aggregates N inputs — no single parent"

    def test_the_query_mints_id_from_the_group_keys(self):
        """The declaration is only honest because the SQL generates the key."""
        sql = inspect.getsource(CorrelationService.generate_correlation_query)
        assert "strftime(first_seen, '%Y-%m-%d-%H-%M-%S') as id" in sql
        assert "strftime(window_start, '%Y-%m-%d-%H-%M-%S') as id" in sql


class TestDensityAndTrajectoryDeclareGeneratedKeys:
    def test_find_hotspots_declares_hotspot_index(self):
        """One row per detected hotspot, keyed by a dense 0..n-1 index."""
        from .test_density_tools import _fitted_kde, _observations
        from .test_density_tools import _harness as _density_harness

        kde, bounds = _fitted_kde()
        worker_ctx, storage, kde_dataset = _density_harness(_observations(20))
        with (
            patch(_PATCH_CTX, return_value=worker_ctx),
            patch(
                "fangorn.roots.geospatial.spatial_analytics.tools.density.save_artifact",
                new=AsyncMock(),
            ),
            patch(
                "fangorn.roots.geospatial.spatial_analytics.tools.density.load_artifact",
                new=AsyncMock(side_effect=[kde, bounds]),
            ),
        ):
            asyncio.run(
                find_hotspots_tool(
                    ctx=MagicMock(),
                    kde_dataset=kde_dataset,
                    min_distance_km=30.0,
                    min_prominence=0.1,
                    min_peak_fraction=0.05,
                    grid_resolution=50,
                    query_time=None,
                    output_title="hotspots-out",
                )
            )

        assert _declared(storage) == "hotspot_index"
        assert _carried(storage) is None, "the input is a KDE artifact, not rows"
        assert _persisted(storage)["gdf"]["hotspot_index"].is_unique

    def test_detect_route_deviations_declares_entity_and_strips_tabular(self):
        """One scored record per entity, each aggregating a whole track."""
        from fangorn.roots.geospatial.spatial_analytics.app import app
        from fangorn.roots.geospatial.spatial_analytics.tools.trajectory import (
            detect_route_deviations,
        )

        from .test_tool_invocation import _call_trajectory, _tracks

        dataset = _dataset("tracks")
        _call_trajectory(
            detect_route_deviations, _tracks(n_entities=6), dataset=dataset
        )
        storage = app.state.storage

        assert _declared(storage) == "entity_id"
        carried = _carried(storage)
        assert carried is not None
        assert carried.tabular is None
        assert carried.spatial == DIMS.spatial


class TestSharedHelper:
    """The spatial-analytics tools use the one common helper, not a copy."""

    def test_helper_is_the_common_one(self):
        from fangorn.roots.geospatial.common import dimensions as common_dimensions
        from fangorn.roots.geospatial.spatial_analytics.tools import tracks

        assert tracks.without_tabular is common_dimensions.without_tabular

    def test_strips_only_tabular(self):
        stripped = without_tabular(DIMS)
        assert stripped is not None
        assert stripped.tabular is None
        assert stripped.spatial == DIMS.spatial

    def test_none_passes_through(self):
        assert without_tabular(None) is None

    @pytest.mark.parametrize("dims", [None, Dimensions(spatial=DIMS.spatial)])
    def test_already_untabular_input_is_unchanged(self, dims: Dimensions | None):
        result = without_tabular(dims)
        if dims is None:
            assert result is None
        else:
            assert result is not None
            assert result.tabular is None
            assert result.spatial == dims.spatial


def _tracks_frame():
    """Import-time indirection so the fixture module is loaded once."""
    from .test_anomaly_tools import _tracks

    return _tracks()
