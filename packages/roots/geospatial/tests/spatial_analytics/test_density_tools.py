"""Tool-body tests for BuildKDE, FindHotspots and EvaluateDensity.

These invoke the MCP handlers in ``tools/density.py`` in-process with a mocked
storage and worker context, following the harness documented in
``test_tool_invocation.py``. Two constraints carry over from there:

1. **Pass every parameter explicitly.** A ``@app.tool``-decorated function
   called directly from Python does not resolve its ``Field`` defaults, so an
   omitted argument arrives as a ``FieldInfo`` and fails deep inside NumPy.
2. **Patch ``get_worker_context`` where it is used** — in ``tools._helpers``.

BuildKDE additionally writes two companion artifacts (``.kde.npz`` and
``.bounds.npz``) through ``save_artifact``; the harness patches that name in
the ``density`` module and records what was written, so the tests can assert on
the *fitted* estimator rather than only on the summary row. FindHotspots and
EvaluateDensity read those artifacts back, so they are driven with a genuinely
fitted ``ProductKDE`` served through a patched ``load_artifact``.

Column names in the fixtures (``hull``/``ts``/``y``/``x``/``spd``/``brg``)
deliberately match no default in the package, so a test can only pass by
mapping every column role explicitly.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import NamedTuple
from unittest.mock import AsyncMock, MagicMock, patch

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest

os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_WARDEN_URL", "http://warden:8010")

from mcp.shared.exceptions import McpError  # noqa: E402

from fangorn.heartwood.mcp import WorkerContextError  # noqa: E402
from fangorn.roots.geospatial.science.density import kde_grid_bounds  # noqa: E402
from fangorn.roots.geospatial.science.kde import (  # noqa: E402
    CompositeCyclicDecayKernel,
    CyclicKernel,
    DecayKernel,
    GaussianKernel,
    ProductKDE,
    SpatialKernel,
    VonMisesKernel,
)
from fangorn.roots.geospatial.spatial_analytics.app import app  # noqa: E402
from fangorn.roots.geospatial.spatial_analytics.config import (  # noqa: E402
    SpatialAnalyticsWorkerConfig,
)
from fangorn.roots.geospatial.spatial_analytics.services.artifact_codec import (  # noqa: E402
    decode_artifact,
    encode_artifact,
)
from fangorn.roots.geospatial.spatial_analytics.tools.density import (  # noqa: E402
    build_kde,
    evaluate_density,
    find_hotspots_tool,
)

from ._state import restore_app_state  # noqa: F401

_PATCH_CTX = (
    "fangorn.roots.geospatial.spatial_analytics.tools._helpers.get_worker_context"
)
_SAVE = "fangorn.roots.geospatial.spatial_analytics.tools.density.save_artifact"
_LOAD = "fangorn.roots.geospatial.spatial_analytics.tools.density.load_artifact"

_CLUSTER_A = (-25.0, 113.0)
_CLUSTER_B = (-24.0, 114.0)


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


def _two_cluster_coords(n: int, seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
    """Two tight clusters ~150 km apart — separable by watershed at 15 km bw."""
    rs = np.random.RandomState(seed)
    half = n // 2
    lats = np.concatenate([
        _CLUSTER_A[0] + rs.normal(0, 0.03, half),
        _CLUSTER_B[0] + rs.normal(0, 0.03, n - half),
    ])
    lons = np.concatenate([
        _CLUSTER_A[1] + rs.normal(0, 0.03, half),
        _CLUSTER_B[1] + rs.normal(0, 0.03, n - half),
    ])
    return lats, lons


def _observations(n: int = 240, seed: int = 0) -> pd.DataFrame:
    """Observation frame with non-default column names for every role."""
    rs = np.random.RandomState(seed + 1)
    lats, lons = _two_cluster_coords(n, seed=seed)
    return pd.DataFrame({
        "hull": [f"v{i % 4}" for i in range(n)],
        "ts": pd.date_range("2024-01-01", periods=n, freq="1h"),
        "y": lats,
        "x": lons,
        "spd": rs.uniform(2, 15, n),
        "brg": rs.uniform(80, 100, n),
    })


def _diurnal_observations(n_days: int = 24) -> pd.DataFrame:
    """Observations confined to a 4-hour window each day.

    A 24-hour cycle is the whole point: ``analyze_cell_periodicity`` needs at
    least 50 filled 3-hour bins per H3 cell before it will report periods, so
    the span is long enough to clear that floor.
    """
    rows = []
    lats, lons = _two_cluster_coords(2, seed=3)
    for day in range(n_days):
        for hour in (6, 7, 8, 9):
            for v in range(3):
                rows.append({
                    "hull": f"v{v}",
                    "ts": pd.Timestamp("2024-01-01")
                    + pd.Timedelta(days=day, hours=hour),
                    "y": float(lats[v % 2]),
                    "x": float(lons[v % 2]),
                    "spd": 5.0 + v,
                    "brg": 90.0 + v,
                })
    return pd.DataFrame(rows)


def _harness(
    df: pd.DataFrame,
    *,
    max_kde_observations: int = 500_000,
    max_inline_result_bytes: int | None = None,
):
    """Wire app state to serve ``df``; return (worker_ctx, storage, dataset)."""
    worker_ctx = MagicMock()
    worker_ctx.workspace_id = "ws-test"
    worker_ctx.tool_call_id = "tc-test"
    worker_ctx.log_context.return_value = {}

    storage = MagicMock()
    storage.read_dataset = AsyncMock(return_value=gpd.GeoDataFrame(df))
    storage.persist_and_respond = AsyncMock(return_value=["persisted"])
    storage.get_output_location = MagicMock(return_value="s3://bucket/out.parquet")
    storage.workspace_prefix = MagicMock(return_value="s3://bucket/")
    storage.empty_result = MagicMock(return_value=["empty"])
    app.state.storage = storage

    # Real settings object — build_kde reads max_kde_observations off it and
    # find_hotspots reads max_inline_result_bytes off it.
    overrides = (
        {"max_inline_result_bytes": max_inline_result_bytes}
        if max_inline_result_bytes is not None
        else {}
    )
    config = SpatialAnalyticsWorkerConfig(
        s3_bucket="test-bucket",
        warden_url="http://warden:8010",
        max_kde_observations=max_kde_observations,
        **overrides,
    )
    app.state.config = config

    dataset = MagicMock()
    dataset.location = "s3://bucket/input.parquet"
    dataset.id = "ds-1"
    return worker_ctx, storage, dataset


class Invocation(NamedTuple):
    """What a tool call produced, plus the side effects it recorded."""

    result: list
    storage: MagicMock
    artifacts: dict


def _persisted_row(storage: MagicMock) -> pd.Series:
    return storage.persist_and_respond.await_args.kwargs["gdf"].iloc[0]


def _persisted_gdf(storage: MagicMock) -> gpd.GeoDataFrame:
    return storage.persist_and_respond.await_args.kwargs["gdf"]


def _error_code(exc: McpError) -> str:
    return exc.error.data["error_code"]


def _call_build_kde(
    df: pd.DataFrame,
    *,
    max_kde_observations: int = 500_000,
    worker_ctx_error: bool = False,
    save_error: Exception | None = None,
    read_error: Exception | None = None,
    **overrides,
) -> Invocation:
    worker_ctx, storage, dataset = _harness(
        df, max_kde_observations=max_kde_observations
    )
    if read_error is not None:
        storage.read_dataset = AsyncMock(side_effect=read_error)

    artifacts: dict = {}

    async def _save(uri, obj):
        if save_error is not None:
            raise save_error
        # Round-trip through the stored format, as a real save and load would.
        artifacts[uri] = decode_artifact(encode_artifact(obj))

    kwargs: dict = dict(
        ctx=MagicMock(),
        dataset=dataset,
        kernels="spatial",
        bandwidth_km=25.0,
        adaptive=False,
        lat_col="y",
        lon_col="x",
        time_col="ts",
        speed_col="spd",
        bearing_col="brg",
        entity_id_col=None,
        h3_resolution=4,
        output_title="kde-out",
    )
    kwargs.update(overrides)

    ctx_patch = (
        patch(_PATCH_CTX, side_effect=WorkerContextError("no workspace in context"))
        if worker_ctx_error
        else patch(_PATCH_CTX, return_value=worker_ctx)
    )
    with ctx_patch, patch(_SAVE, new=AsyncMock(side_effect=_save)):
        result = asyncio.run(build_kde(**kwargs))
    return Invocation(result=result, storage=storage, artifacts=artifacts)


def _hotspot_coords(n: int = 200) -> tuple[np.ndarray, np.ndarray]:
    """Two clusters plus four isolated single observations at the corners.

    The corner observations serve two purposes. They widen the grid extent so
    the clusters sit clear of the ``peak_local_max`` border exclusion (which is
    ``min_distance_km`` wide), and each is exactly the near-zero-density peak
    that ``min_peak_fraction`` exists to reject.
    """
    lats, lons = _two_cluster_coords(n, seed=7)
    corner_lats = np.array([-27.0, -27.0, -22.0, -22.0])
    corner_lons = np.array([111.0, 116.0, 111.0, 116.0])
    return (
        np.concatenate([lats, corner_lats]),
        np.concatenate([lons, corner_lons]),
    )


def _fitted_kde(
    *,
    with_decay: bool = False,
    with_speed: bool = False,
    n: int = 200,
    bandwidth_km: float = 15.0,
) -> tuple[ProductKDE, tuple]:
    """A genuinely fitted two-cluster KDE plus its grid bounds.

    ``with_speed`` adds a speed dimension whose observations are all identical.
    An unnormalized Gaussian kernel queried at that exact value weights every
    observation by 1.0, so density must be unchanged from the spatial-only
    fit — which is what makes the tools' "default to the median" substitution
    checkable rather than merely exercised.
    """
    lats, lons = _hotspot_coords(n)
    sk = SpatialKernel(bandwidth_km=bandwidth_km, adaptive=False).fit(lats, lons)
    kernels: dict = {"space": sk}
    data: dict = {"space": np.column_stack([lats, lons])}
    if with_decay:
        kernels["time"] = DecayKernel(halflife_hours=48.0)
        data["time"] = pd.date_range("2024-01-01", periods=len(lats), freq="1h").values
    if with_speed:
        kernels["speed"] = GaussianKernel(bandwidth=2.0)
        data["speed"] = np.full(len(lats), 10.0)
    return ProductKDE(kernels=kernels, data=data), kde_grid_bounds(lats, lons)


def _call_find_hotspots(
    kde_and_bounds: tuple | None = None,
    *,
    load_error: Exception | None = None,
    max_inline_result_bytes: int | None = None,
    **overrides,
) -> Invocation:
    worker_ctx, storage, dataset = _harness(
        _observations(20), max_inline_result_bytes=max_inline_result_bytes
    )
    artifacts: dict = {}

    async def _save(uri, obj):
        # Round-trip through the stored format, as a real save and load would.
        artifacts[uri] = decode_artifact(encode_artifact(obj))

    if load_error is not None:
        load = AsyncMock(side_effect=load_error)
    else:
        kde, bounds = kde_and_bounds
        load = AsyncMock(side_effect=[kde, bounds])

    kwargs: dict = dict(
        ctx=MagicMock(),
        kde_dataset=dataset,
        min_distance_km=30.0,
        min_prominence=0.1,
        min_peak_fraction=0.05,
        grid_resolution=50,
        query_time=None,
        output_title="hotspots-out",
    )
    kwargs.update(overrides)

    with (
        patch(_PATCH_CTX, return_value=worker_ctx),
        patch(_SAVE, new=AsyncMock(side_effect=_save)),
        patch(_LOAD, new=load),
    ):
        result = asyncio.run(find_hotspots_tool(**kwargs))
    return Invocation(result=result, storage=storage, artifacts=artifacts)


def _call_evaluate_density(
    kde: ProductKDE | None = None,
    *,
    load_error: Exception | None = None,
    **overrides,
) -> list[dict]:
    """Invoke EvaluateDensity and return the decoded ``points`` list."""
    worker_ctx, _storage, dataset = _harness(_observations(20))
    load = (
        AsyncMock(side_effect=load_error) if load_error else AsyncMock(return_value=kde)
    )
    kwargs: dict = dict(
        ctx=MagicMock(),
        kde_dataset=dataset,
        latitudes="-25.0",
        longitudes="113.0",
        timestamps="",
    )
    kwargs.update(overrides)
    with patch(_PATCH_CTX, return_value=worker_ctx), patch(_LOAD, new=load):
        result = asyncio.run(evaluate_density(**kwargs))
    return json.loads(result[0].text)["points"]


# ---------------------------------------------------------------------------
# BuildKDE
# ---------------------------------------------------------------------------


class TestBuildKDESummary:
    """The summary row is the only thing an agent sees; it must describe the fit."""

    def test_spatial_summary_reports_requested_bandwidth_and_row_count(self):
        df = _observations(120)
        call = _call_build_kde(df, kernels="spatial", bandwidth_km=25.0)

        row = _persisted_row(call.storage)
        assert row["kernels"] == ["spatial"]
        assert row["n_observations"] == len(df)
        assert row["spatial"] == {"bandwidth_km": 25.0, "adaptive": False}
        assert call.result == ["persisted"]

    def test_adaptive_flag_is_recorded_as_requested(self):
        """The caller's adaptive choice overrides what AnalyzeSignal inferred."""
        call = _call_build_kde(_observations(120), kernels="spatial", adaptive=True)
        assert _persisted_row(call.storage)["spatial"]["adaptive"] is True
        assert call.artifacts["s3://bucket/out.kde.npz"].kernels["space"].adaptive

    def test_summary_text_states_observation_count_and_kernel_list(self):
        call = _call_build_kde(_observations(60), kernels="spatial,speed")
        summary = call.storage.persist_and_respond.await_args.kwargs["summary"]
        assert "60 observations" in summary
        assert "spatial,speed" in summary


class TestBuildKDEArtifacts:
    """BuildKDE's real output is the pickled estimator, not the summary row."""

    def test_spatial_kernel_artifact_is_fitted_to_every_observation(self):
        df = _observations(120)
        call = _call_build_kde(df, kernels="spatial", bandwidth_km=25.0)

        kde = call.artifacts["s3://bucket/out.kde.npz"]
        assert isinstance(kde.kernels["space"], SpatialKernel)
        assert kde.kernels["space"].bandwidth_km == 25.0
        assert kde.n == len(df)
        assert kde.data["space"].shape == (len(df), 2)

    def test_bounds_artifact_extends_past_the_observation_extent(self):
        """Unpadded bounds clip edge clusters out of the watershed."""
        df = _observations(120)
        call = _call_build_kde(df, kernels="spatial")

        bounds = call.artifacts["s3://bucket/out.bounds.npz"]
        assert bounds.min_lat < df["y"].min()
        assert bounds.max_lat > df["y"].max()
        assert bounds.min_lon < df["x"].min()
        assert bounds.max_lon > df["x"].max()

    def test_both_companion_artifacts_derive_from_the_output_location(self):
        call = _call_build_kde(_observations(60), kernels="spatial")
        assert set(call.artifacts) == {
            "s3://bucket/out.kde.npz",
            "s3://bucket/out.bounds.npz",
        }


class TestBuildKDEKernelSpecs:
    """Each kernel spec must produce the kernel type the description promises."""

    def test_cyclic_kernel_reports_cycle_coverage_and_fits_a_cyclic_time_kernel(self):
        call = _call_build_kde(
            _diurnal_observations(),
            kernels="spatial,cyclic",
            entity_id_col="hull",
        )

        info = _persisted_row(call.storage)
        assert set(info["cyclic"]) == {"cells_with_cycles", "cycle_coverage"}
        assert info["cyclic"]["cells_with_cycles"] >= 1, (
            "a 24-hour activity cycle must be detected in at least one cell"
        )
        assert 0.0 < info["cyclic"]["cycle_coverage"] <= 1.0
        kde = call.artifacts["s3://bucket/out.kde.npz"]
        assert isinstance(kde.kernels["time"], CyclicKernel)

    def test_decay_kernel_halflife_is_within_the_supported_range(self):
        call = _call_build_kde(_observations(240), kernels="spatial,decay")

        halflife = _persisted_row(call.storage)["decay"]["halflife_hours"]
        assert 24.0 <= halflife <= 672.0
        kde = call.artifacts["s3://bucket/out.kde.npz"]
        assert isinstance(kde.kernels["time"], DecayKernel)
        assert kde.kernels["time"].halflife_hours == halflife

    def test_cyclic_and_decay_collapse_into_one_composite_time_kernel(self):
        """Two temporal kernels share the ``time`` slot, so they must compose."""
        call = _call_build_kde(
            _diurnal_observations(),
            kernels="spatial,cyclic,decay",
            entity_id_col="hull",
        )

        kde = call.artifacts["s3://bucket/out.kde.npz"]
        composite = kde.kernels["time"]
        assert isinstance(composite, CompositeCyclicDecayKernel)
        assert isinstance(composite.cyclic, CyclicKernel)
        assert isinstance(composite.decay, DecayKernel)
        assert set(kde.kernels) == {"space", "time"}

    def test_speed_kernel_bandwidth_is_positive_and_recorded(self):
        call = _call_build_kde(_observations(120), kernels="spatial,speed")

        params = _persisted_row(call.storage)["speed"]
        assert params["bandwidth"] > 0
        assert params["log"] in (True, False)
        kde = call.artifacts["s3://bucket/out.kde.npz"]
        assert isinstance(kde.kernels["speed"], GaussianKernel)
        assert kde.kernels["speed"].bandwidth == params["bandwidth"]

    def test_bearing_kernel_kappa_stays_inside_the_clamped_range(self):
        call = _call_build_kde(_observations(120), kernels="spatial,bearing")

        kappa = _persisted_row(call.storage)["bearing"]["kappa"]
        assert 0.5 <= kappa <= 50.0
        kde = call.artifacts["s3://bucket/out.kde.npz"]
        assert isinstance(kde.kernels["bearing"], VonMisesKernel)
        assert kde.kernels["bearing"].kappa == kappa

    def test_every_kernel_spec_combined_yields_four_kde_dimensions(self):
        call = _call_build_kde(
            _diurnal_observations(),
            kernels="spatial,cyclic,decay,speed,bearing",
            entity_id_col="hull",
        )

        kde = call.artifacts["s3://bucket/out.kde.npz"]
        assert set(kde.kernels) == {"space", "time", "speed", "bearing"}
        assert set(kde.data) == {"space", "time", "speed", "bearing"}
        assert _persisted_row(call.storage)["kernels"] == [
            "spatial",
            "cyclic",
            "decay",
            "speed",
            "bearing",
        ]

    def test_kernel_spec_tolerates_whitespace_between_names(self):
        call = _call_build_kde(_observations(60), kernels="spatial , speed")
        kde = call.artifacts["s3://bucket/out.kde.npz"]
        assert set(kde.kernels) == {"space", "speed"}

    def test_speed_only_kernel_omits_a_spatial_dimension(self):
        """A non-spatial KDE is legal — the spatial slot stays unfitted."""
        call = _call_build_kde(_observations(60), kernels="speed")
        kde = call.artifacts["s3://bucket/out.kde.npz"]
        assert set(kde.kernels) == {"speed"}
        assert kde._spatial_key is None


class TestBuildKDEColumnResolution:
    """Columns are resolved per kernel, so only the columns in use may be required."""

    def test_spatial_kernel_builds_from_a_frame_without_speed_or_bearing(self):
        df = _observations(120).drop(columns=["spd", "brg"])
        call = _call_build_kde(df, kernels="spatial")
        assert _persisted_row(call.storage)["n_observations"] == len(df)

    def test_speed_kernel_on_a_frame_without_a_speed_column_raises(self):
        df = _observations(120).drop(columns=["spd"])
        with pytest.raises(McpError) as exc:
            _call_build_kde(df, kernels="spatial,speed")
        assert "spd" in str(exc.value)
        assert _error_code(exc.value) == "INVOCATION_ERROR"

    def test_unresolved_latitude_column_error_lists_the_available_columns(self):
        with pytest.raises(McpError) as exc:
            _call_build_kde(_observations(60), kernels="spatial", lat_col="latitude")
        msg = str(exc.value)
        assert "latitude" in msg
        assert "Available columns" in msg
        for col in ("hull", "ts", "y", "x"):
            assert col in msg

    def test_column_names_resolve_case_insensitively(self):
        call = _call_build_kde(
            _observations(60), kernels="spatial", lat_col="Y", lon_col="X"
        )
        assert _persisted_row(call.storage)["n_observations"] == 60

    def test_cyclic_kernel_without_entity_id_col_names_the_kernel_and_parameter(self):
        """Grouping by the wrong column returns confident nonsense, so it raises."""
        with pytest.raises(McpError) as exc:
            _call_build_kde(
                _diurnal_observations(), kernels="spatial,cyclic", entity_id_col=None
            )
        msg = str(exc.value)
        assert "cyclic" in msg, "the error must name the kernel that needed it"
        assert "entity_id_col" in msg, "and the parameter to pass"
        assert "hull" in msg, "and the columns available to choose from"

    def test_cyclic_kernel_with_an_unknown_entity_column_raises(self):
        with pytest.raises(McpError) as exc:
            _call_build_kde(
                _diurnal_observations(), kernels="spatial,cyclic", entity_id_col="mmsi"
            )
        assert "mmsi" in str(exc.value)


class TestBuildKDEFailureModes:
    def test_unknown_kernel_name_is_quoted_in_the_error(self):
        with pytest.raises(McpError) as exc:
            _call_build_kde(_observations(60), kernels="spatial,teleport")
        assert "teleport" in str(exc.value)

    @pytest.mark.parametrize("kernel", ["speed", "bearing"])
    def test_repeating_a_kernel_spec_is_rejected_by_name(self, kernel):
        """One dimension cannot be fitted twice — the second would overwrite it."""
        with pytest.raises(McpError) as exc:
            _call_build_kde(_observations(60), kernels=f"spatial,{kernel},{kernel}")
        assert f"Duplicate kernel key '{kernel}'" in str(exc.value)

    def test_empty_dataset_raises_a_build_failure(self):
        empty = _observations(0).iloc[0:0]
        with pytest.raises(McpError) as exc:
            _call_build_kde(empty, kernels="spatial")
        assert "KDE build failed" in str(exc.value)

    def test_unreadable_dataset_is_reported_as_a_read_failure(self):
        with pytest.raises(McpError) as exc:
            _call_build_kde(
                _observations(60),
                kernels="spatial",
                read_error=OSError("s3 object missing"),
            )
        msg = str(exc.value)
        assert "Failed to read dataset" in msg
        assert "s3 object missing" in msg
        assert _error_code(exc.value) == "QUERY_ERROR"

    def test_artifact_write_failure_is_reported_as_a_persist_failure(self):
        with pytest.raises(McpError) as exc:
            _call_build_kde(
                _observations(60),
                kernels="spatial",
                save_error=OSError("bucket denied"),
            )
        assert "Failed to persist KDE" in str(exc.value)
        assert "bucket denied" in str(exc.value)

    def test_absent_worker_context_raises_auth_required(self):
        with pytest.raises(McpError) as exc:
            _call_build_kde(_observations(60), worker_ctx_error=True)
        assert _error_code(exc.value) == "AUTH_REQUIRED"
        assert "no workspace in context" in str(exc.value)

    def test_non_spatial_kde_succeeds_and_writes_no_bounds(self):
        """A speed-only KDE over a frame with no coordinates is legitimate.

        Kernel column resolution is lazy, so a speed-only KDE needs no
        coordinates. But the bounds pickle was written *after*
        ``persist_and_respond`` had already succeeded and read ``df[lat_col]``
        unconditionally — so the call persisted the summary dataset, then raised
        ``"Failed to persist KDE: 'latitude'"``, blaming persistence for a missing
        column and leaving the dataset behind (#721).

        Bounds describe the extent a grid is built over, so they only exist for a
        KDE with a spatial kernel. This call now succeeds and writes only the KDE
        pickle; ``FindHotspots`` rejects such a KDE by name rather than tripping
        over the absent artifact.
        """
        df = _observations(60)[["hull", "ts", "spd"]]

        call = _call_build_kde(df, kernels="speed")

        assert call.storage.persist_and_respond.await_count == 1
        assert set(call.artifacts) == {"s3://bucket/out.kde.npz"}
        assert "space" not in call.artifacts["s3://bucket/out.kde.npz"].kernels

    def test_spatial_bounds_are_computed_before_anything_is_persisted(self):
        """The ordering that makes the failure mode above impossible.

        A bounds problem must surface while the workspace is still untouched. The
        fault is injected rather than provoked with bad data, because the spatial
        kernel fits from the same coordinates and would fail first — there is no
        input that reaches the bounds step and breaks only there.

        The harness is built here rather than through ``_call_build_kde`` because
        the storage mock has to be inspected *after* the call raises, and an
        assertion inside ``pytest.raises`` never runs.
        """
        worker_ctx, storage, dataset = _harness(_observations(60))

        with (
            patch(_PATCH_CTX, return_value=worker_ctx),
            patch(
                "fangorn.roots.geospatial.spatial_analytics.tools.density.save_artifact",
                new=AsyncMock(),
            ),
            patch(
                "fangorn.roots.geospatial.spatial_analytics.tools.density.kde_grid_bounds",
                side_effect=RuntimeError("bounds exploded"),
            ),
            pytest.raises(McpError) as exc,
        ):
            asyncio.run(
                build_kde(
                    ctx=MagicMock(),
                    dataset=dataset,
                    kernels="spatial",
                    bandwidth_km=25.0,
                    adaptive=False,
                    lat_col="y",
                    lon_col="x",
                    time_col="ts",
                    speed_col="spd",
                    bearing_col="brg",
                    entity_id_col=None,
                    h3_resolution=4,
                    output_title="kde-out",
                )
            )

        assert storage.persist_and_respond.await_count == 0, (
            "nothing may be persisted when bounds cannot be computed"
        )
        message = str(exc.value)
        assert "bounds" in message.lower()
        assert "Failed to persist" not in message, (
            "the error must name the stage that actually failed"
        )


class TestBuildKDEDownsampling:
    def test_observations_above_the_configured_cap_are_downsampled(self):
        df = _observations(300)
        call = _call_build_kde(df, kernels="spatial", max_kde_observations=50)

        assert _persisted_row(call.storage)["n_observations"] == 50
        assert call.artifacts["s3://bucket/out.kde.npz"].n == 50

    def test_observations_at_or_below_the_cap_are_all_retained(self):
        df = _observations(50)
        call = _call_build_kde(df, kernels="spatial", max_kde_observations=50)

        assert _persisted_row(call.storage)["n_observations"] == 50
        assert call.artifacts["s3://bucket/out.kde.npz"].n == 50

    def test_downsampling_is_reproducible_across_calls(self):
        """A fixed seed means two builds of one dataset agree — KDEs are cached."""
        df = _observations(300)
        first = _call_build_kde(df, kernels="spatial", max_kde_observations=40)
        second = _call_build_kde(df, kernels="spatial", max_kde_observations=40)

        np.testing.assert_array_equal(
            first.artifacts["s3://bucket/out.kde.npz"].data["space"],
            second.artifacts["s3://bucket/out.kde.npz"].data["space"],
        )

    def test_builds_from_a_pyarrow_backed_frame(self):
        """Production reads parquet, which yields Arrow-backed columns.

        Every other fixture in this file supplies plain-NumPy columns, which
        production never produces, so the coercion at the read boundary
        (``_helpers._to_numpy_dtypes``) goes unexercised. That coercion exists
        because BuildKDE hit ``'ArrowExtensionArray' object has no attribute
        'max'`` on a live request: the KDE and grid code feed ``df[col].values``
        straight into NumPy, and an Arrow-backed column's ``.values`` is not an
        ``ndarray``.

        Passing an Arrow-backed frame here means removing that coercion fails a
        test in this file rather than only in ``test_read_dataset_dtypes.py``.
        """
        df = _observations(120).convert_dtypes(dtype_backend="pyarrow")
        assert pd.api.types.is_extension_array_dtype(df["y"].dtype), (
            "fixture must actually be Arrow-backed for this test to mean anything"
        )

        call = _call_build_kde(df, kernels="spatial", max_kde_observations=500)

        row = _persisted_row(call.storage)
        assert row["n_observations"] == 120
        kde = call.artifacts["s3://bucket/out.kde.npz"]
        assert kde.n == 120
        assert isinstance(kde.data["space"], np.ndarray)

    def test_downsampling_draws_from_the_whole_dataset_not_a_leading_slice(self):
        """The retained rows must be a sample, not the first N observations.

        Reproducibility alone cannot establish this: comparing two runs of the
        same code passes for any deterministic choice, including ``head()``,
        because the oracle is the code itself. The fixture's coordinates come in
        two spatially separated clusters assigned in index order, so a leading
        slice would draw from one cluster only, biasing the density model while
        still looking like a valid KDE.
        """
        n, cap = 300, 40
        df = _observations(n)
        call = _call_build_kde(df, kernels="spatial", max_kde_observations=cap)

        kept = call.artifacts["s3://bucket/out.kde.npz"].data["space"]
        assert len(kept) == cap

        # Latitude spread of the retained sample vs of the first `cap` rows.
        kept_lat_span = float(np.ptp(kept[:, 0]))
        leading_lat_span = float(np.ptp(df["y"].to_numpy()[:cap]))
        full_lat_span = float(np.ptp(df["y"].to_numpy()))

        assert kept_lat_span > leading_lat_span, (
            "a random sample should span more latitude than the leading rows; "
            f"kept={kept_lat_span:.4f} leading={leading_lat_span:.4f}"
        )
        assert kept_lat_span == pytest.approx(full_lat_span, rel=0.35), (
            "the sample should cover roughly the dataset's full extent"
        )


# ---------------------------------------------------------------------------
# FindHotspots
# ---------------------------------------------------------------------------


class TestFindHotspotsRequiresASpatialKDE:
    """A KDE with no spatial kernel cannot be gridded, and must say so.

    Hotspots are cut from a spatial grid built over the bounds artifact, which
    only exists for a spatial KDE. Before #721 every KDE carried bounds — the
    build wrote them unconditionally — so this case surfaced, if at all, as a
    failed artifact load pointing the caller at storage rather than at the KDE
    they built.
    """

    def test_a_speed_only_kde_is_rejected_by_name(self):
        speed_only = ProductKDE(
            kernels={"speed": GaussianKernel(bandwidth=2.0)},
            data={"speed": np.full(50, 10.0)},
        )

        with pytest.raises(McpError) as exc:
            _call_find_hotspots((speed_only, None))

        message = str(exc.value)
        assert "no spatial dimension" in message
        assert "speed" in message, "the message should name the kernels it does have"
        assert "spatial" in message, "and how to fix it"
        assert "NoneType" not in message, (
            "without the guard this surfaced as a NoneType unpack from the absent "
            "bounds artifact, which points the caller at storage"
        )

    def test_the_rejection_points_at_the_tool_that_does_find_modes(self):
        """A caller who built a speed KDE and asked for hotspots wants modes.

        Rejecting them correctly but without a destination costs a turn. 1D mode
        detection exists — ``ProductKDE.mode_detect``, surfaced for speed and
        bearing by ProfileRegion — so the error names it.
        """
        speed_only = ProductKDE(
            kernels={"speed": GaussianKernel(bandwidth=2.0)},
            data={"speed": np.full(50, 10.0)},
        )

        with pytest.raises(McpError) as exc:
            _call_find_hotspots((speed_only, None))

        assert "ProfileRegion" in str(exc.value)


class TestFindHotspotsAttributesObservations:
    """``total_obs`` is advertised as a count, so it must count something.

    The tool did not pass the observations to ``find_hotspots``, so every hotspot
    reported 0 — "an area of concentrated activity containing nothing", which is
    self-contradictory evidence for anything downstream that has to explain it.
    """

    def test_every_hotspot_attributes_a_positive_observation_count(self):
        call = _call_find_hotspots(_fitted_kde())

        gdf = _persisted_gdf(call.storage)
        assert (gdf["total_obs"] > 0).all(), list(gdf["total_obs"])

    def test_no_more_observations_are_attributed_than_the_kde_was_fitted_on(self):
        kde, bounds = _fitted_kde(n=200)
        call = _call_find_hotspots((kde, bounds))

        gdf = _persisted_gdf(call.storage)
        assert gdf["total_obs"].sum() <= len(kde.data["space"])

    def test_the_two_equal_clusters_are_each_credited_with_about_half(self):
        """Attribution has to follow the data, not merely be non-zero. The fixture
        splits its observations evenly between two clusters, so each boundary
        should enclose about half of them and almost none should go unattributed.
        """
        kde, bounds = _fitted_kde(n=200)
        call = _call_find_hotspots((kde, bounds))

        gdf = _persisted_gdf(call.storage)
        fitted = len(kde.data["space"])
        shares = sorted(gdf["total_obs"] / fitted)

        assert len(shares) == 2
        assert all(0.4 < share < 0.6 for share in shares), shares
        assert gdf["total_obs"].sum() >= 0.9 * fitted


class TestFindHotspotsResolvesTheKernelToTheGrid:
    """A bandwidth narrower than a grid cell cannot be represented by the grid.

    ``AnalyzeSignal`` derives a bandwidth from ping spacing knowing nothing about
    the grid it will be sampled on, and ``grid_resolution`` is chosen knowing
    nothing about the bandwidth. This tool is the only place both numbers exist.
    Left unreconciled, the surface aliases: peak heights track grid alignment
    rather than the data, and ``min_peak_fraction`` culls real clusters whose peak
    node happened to land off-centre.
    """

    def test_a_sub_cell_bandwidth_still_finds_both_clusters(self):
        """The two clusters are 150 km apart and each a few hundred metres wide —
        a 0.05 km bandwidth is far below the cell of a 50-node grid over that
        extent, which is exactly when the aliased surface loses one of them."""
        call = _call_find_hotspots(_fitted_kde(bandwidth_km=0.05))

        assert len(_persisted_gdf(call.storage)) == 2

    def test_the_smoothing_is_reported_rather_than_applied_silently(self):
        call = _call_find_hotspots(_fitted_kde(bandwidth_km=0.05))

        summary = call.storage.persist_and_respond.await_args.kwargs["summary"]
        assert "0.05km bandwidth" in summary
        assert "effective bandwidth" in summary
        assert "grid_resolution" in summary

    def test_a_bandwidth_the_grid_resolves_is_left_alone_and_unreported(self):
        """A 200-node grid over this ~130 km extent has sub-kilometre cells, which
        the 15 km bandwidth spans many times over, so nothing is changed and the
        summary must not claim otherwise."""
        call = _call_find_hotspots(_fitted_kde(), grid_resolution=200)

        summary = call.storage.persist_and_respond.await_args.kwargs["summary"]
        assert "effective bandwidth" not in summary

    def test_the_hotspot_count_does_not_track_the_grid_resolution(self):
        counts = {
            grid_res: len(
                _persisted_gdf(
                    _call_find_hotspots(
                        _fitted_kde(bandwidth_km=0.05), grid_resolution=grid_res
                    ).storage
                )
            )
            for grid_res in (50, 100)
        }

        assert set(counts.values()) == {2}, counts


class TestFindHotspots:
    def test_two_separated_clusters_produce_one_hotspot_each(self):
        call = _call_find_hotspots(_fitted_kde())

        gdf = _persisted_gdf(call.storage)
        assert len(gdf) == 2
        centroids = sorted(zip(gdf["centroid_lat"], gdf["centroid_lon"]))
        for (lat, lon), (exp_lat, exp_lon) in zip(centroids, [_CLUSTER_A, _CLUSTER_B]):
            assert abs(lat - exp_lat) < 0.15
            assert abs(lon - exp_lon) < 0.15

    def test_hotspot_rows_carry_the_columns_the_summary_advertises(self):
        call = _call_find_hotspots(_fitted_kde())

        gdf = _persisted_gdf(call.storage)
        assert list(gdf.columns) == [
            "hotspot_index",
            "label",
            "centroid_lat",
            "centroid_lon",
            "peak_density",
            "prominence",
            "total_obs",
            "area_cells",
            "geometry",
        ]
        assert list(gdf["hotspot_index"]) == [0, 1]
        assert gdf["area_cells"].min() > 0
        assert call.storage.persist_and_respond.await_args.kwargs["crs"] == "EPSG:4326"

    def test_hotspot_boundaries_are_polygons_containing_their_centroid(self):
        from shapely.geometry import Point

        call = _call_find_hotspots(_fitted_kde())
        gdf = _persisted_gdf(call.storage)

        assert gdf.crs == "EPSG:4326"
        for _, row in gdf.iterrows():
            assert row.geometry.geom_type == "Polygon"
            # geometry is (lon, lat) per the GeoJSON convention.
            centroid = Point(row["centroid_lon"], row["centroid_lat"])
            assert row.geometry.buffer(1e-9).contains(centroid)

    def test_hotspots_are_ordered_by_descending_peak_density(self):
        call = _call_find_hotspots(_fitted_kde())
        densities = list(_persisted_gdf(call.storage)["peak_density"])
        assert densities == sorted(densities, reverse=True)

    def test_raw_hotspot_dicts_are_saved_for_downstream_tools(self):
        call = _call_find_hotspots(_fitted_kde())

        hotspots = call.artifacts["s3://bucket/out.hotspots.npz"]
        assert len(hotspots) == len(_persisted_gdf(call.storage))
        assert {"peak_density", "centroid", "boundary", "area_cells"} <= set(
            hotspots[0]
        )

    def test_peak_floor_above_the_global_maximum_rejects_every_peak(self):
        call = _call_find_hotspots(_fitted_kde(), min_peak_fraction=1.1)

        call.storage.persist_and_respond.assert_not_awaited()
        summary = call.storage.empty_result.call_args.kwargs["summary"]
        assert "No hotspots detected" in summary
        assert call.result == ["empty"]

    def test_larger_min_distance_merges_neighbouring_peaks(self):
        """The tuning guidance promises this knob merges nearby hotspots."""
        near = _call_find_hotspots(_fitted_kde(), min_distance_km=30.0)
        merged = _call_find_hotspots(_fitted_kde(), min_distance_km=160.0)

        assert len(_persisted_gdf(near.storage)) == 2
        assert len(_persisted_gdf(merged.storage)) == 1, (
            "clusters ~150 km apart must merge once separation exceeds that"
        )

    def test_disabling_the_peak_floor_admits_isolated_single_observation_peaks(self):
        """min_peak_fraction=0 is documented to disable the noise rejection.

        The fixture holds two dense clusters and four lone observations. Only
        the clusters survive the default 5% floor; with the floor disabled all
        six register.
        """
        floored = _call_find_hotspots(_fitted_kde(), min_peak_fraction=0.05)
        unfloored = _call_find_hotspots(_fitted_kde(), min_peak_fraction=0.0)

        assert len(_persisted_gdf(floored.storage)) == 2
        assert len(_persisted_gdf(unfloored.storage)) == 6

    def test_temporal_kde_defaults_the_query_time_to_the_median_observation(self):
        call = _call_find_hotspots(_fitted_kde(with_decay=True), query_time=None)
        assert len(_persisted_gdf(call.storage)) == 2

    def test_query_time_long_after_the_data_lowers_peak_density(self):
        """A decay kernel must down-weight observations far from the query time."""
        during = _call_find_hotspots(
            _fitted_kde(with_decay=True), query_time="2024-01-05T00:00:00"
        )
        long_after = _call_find_hotspots(
            _fitted_kde(with_decay=True), query_time="2024-06-01T00:00:00"
        )

        assert (
            _persisted_gdf(long_after.storage)["peak_density"].max()
            < _persisted_gdf(during.storage)["peak_density"].max()
        )

    def test_missing_kde_artifact_is_reported_as_a_load_failure(self):
        with pytest.raises(McpError) as exc:
            _call_find_hotspots(load_error=FileNotFoundError("no such key"))
        msg = str(exc.value)
        assert "Failed to load KDE artifact" in msg
        assert "no such key" in msg
        assert _error_code(exc.value) == "QUERY_ERROR"

    def test_speed_dimension_is_queried_at_the_median_observed_speed(self):
        """Non-temporal extra dimensions get the median, not an arbitrary value."""
        spatial_only = _call_find_hotspots(_fitted_kde())
        with_speed = _call_find_hotspots(_fitted_kde(with_speed=True))

        assert list(
            _persisted_gdf(with_speed.storage)["peak_density"]
        ) == pytest.approx(list(_persisted_gdf(spatial_only.storage)["peak_density"]))

    def test_single_point_grid_is_reported_as_a_detection_failure(self):
        """grid_resolution=1 cannot describe a surface — it must not persist one."""
        with pytest.raises(McpError) as exc:
            _call_find_hotspots(_fitted_kde(), grid_resolution=1)
        assert "Hotspot detection failed" in str(exc.value)
        assert _error_code(exc.value) == "INVOCATION_ERROR"

    def test_absent_worker_context_raises_auth_required(self):
        worker_ctx, _storage, dataset = _harness(_observations(20))
        with (
            patch(
                _PATCH_CTX, side_effect=WorkerContextError("no workspace in context")
            ),
            pytest.raises(McpError) as exc,
        ):
            asyncio.run(
                find_hotspots_tool(
                    ctx=MagicMock(),
                    kde_dataset=dataset,
                    min_distance_km=30.0,
                    min_prominence=0.1,
                    min_peak_fraction=0.05,
                    grid_resolution=50,
                    query_time=None,
                    output_title="hotspots-out",
                )
            )
        assert _error_code(exc.value) == "AUTH_REQUIRED"
        assert worker_ctx.log_context.call_count == 0


# ---------------------------------------------------------------------------
# EvaluateDensity
# ---------------------------------------------------------------------------


class TestEvaluateDensity:
    def test_one_result_per_query_point_in_the_requested_order(self):
        kde, _bounds = _fitted_kde()
        points = _call_evaluate_density(
            kde, latitudes="-25.0,-24.0,-30.0", longitudes="113.0,114.0,120.0"
        )

        assert [(p["lat"], p["lon"]) for p in points] == [
            (-25.0, 113.0),
            (-24.0, 114.0),
            (-30.0, 120.0),
        ]

    def test_whitespace_around_coordinates_is_tolerated(self):
        kde, _bounds = _fitted_kde()
        points = _call_evaluate_density(
            kde, latitudes=" -25.0 , -24.0 ", longitudes=" 113.0 , 114.0 "
        )
        assert [p["lat"] for p in points] == [-25.0, -24.0]


class TestEvaluateDensityRejectsMismatchedCoordinates:
    """No query point may be discarded without saying so.

    The points were built with a bare ``zip``, which truncates to the shortest
    list. Asking about three locations with one longitude returned a single
    well-formed density and no indication the other two were dropped — output an
    agent would report as the answer to the question it asked (#722).
    """

    @pytest.mark.parametrize(
        ("latitudes", "longitudes"),
        [
            ("-25.0,-24.0,-23.0", "113.0"),  # the reported case
            ("-25.0", "113.0,114.0,115.0"),  # the mirror of it
            ("-25.0,-24.0", "113.0,114.0,115.0"),
        ],
    )
    def test_unequal_coordinate_counts_raise_reporting_both(
        self, latitudes: str, longitudes: str
    ):
        kde, _bounds = _fitted_kde()
        with pytest.raises(McpError) as exc:
            _call_evaluate_density(kde, latitudes=latitudes, longitudes=longitudes)

        message = str(exc.value)
        assert str(len(latitudes.split(","))) in message
        assert str(len(longitudes.split(","))) in message

    def test_timestamps_of_the_wrong_length_are_rejected(self):
        kde, _bounds = _fitted_kde()
        with pytest.raises(McpError) as exc:
            _call_evaluate_density(
                kde,
                latitudes="-25.0,-24.0,-23.0",
                longitudes="113.0,114.0,115.0",
                timestamps="2024-01-01",
            )
        assert "one value per query point" in str(exc.value)

    def test_no_timestamps_stays_valid_for_a_non_temporal_kde(self):
        """The legitimate empty case the fix must not break."""
        kde, _bounds = _fitted_kde()
        points = _call_evaluate_density(
            kde, latitudes="-25.0,-24.0", longitudes="113.0,114.0", timestamps=""
        )
        assert len(points) == 2

    def test_unparseable_coordinate_names_the_problem(self):
        kde, _bounds = _fitted_kde()
        with pytest.raises(McpError) as exc:
            _call_evaluate_density(
                kde, latitudes="-25.0,north", longitudes="113.0,114.0"
            )
        assert "Could not parse coordinates" in str(exc.value)

    def test_cluster_centre_is_denser_than_the_gap_between_clusters(self):
        kde, _bounds = _fitted_kde()
        points = _call_evaluate_density(
            kde, latitudes="-25.0,-24.5", longitudes="113.0,113.5"
        )
        assert points[0]["density"] > points[1]["density"]

    def test_point_beyond_the_bandwidth_scores_zero_density(self):
        kde, _bounds = _fitted_kde()
        points = _call_evaluate_density(kde, latitudes="-40.0", longitudes="130.0")
        assert points[0]["density"] == 0.0

    def test_temporal_kde_without_timestamps_asks_for_timestamps(self):
        kde, _bounds = _fitted_kde(with_decay=True)
        with pytest.raises(McpError) as exc:
            _call_evaluate_density(
                kde, latitudes="-25.0", longitudes="113.0", timestamps=""
            )
        msg = str(exc.value)
        assert "temporal kernels" in msg
        assert "timestamps" in msg
        assert _error_code(exc.value) == "QUERY_ERROR"

    def test_timestamp_far_after_the_data_scores_lower_than_one_inside_it(self):
        kde, _bounds = _fitted_kde(with_decay=True)
        points = _call_evaluate_density(
            kde,
            latitudes="-25.0,-25.0",
            longitudes="113.0,113.0",
            timestamps="2024-01-01T00:00:00,2025-01-01T00:00:00",
        )
        assert points[0]["density"] > points[1]["density"] > 0.0

    def test_non_temporal_kde_ignores_supplied_timestamps(self):
        """A spatial-only KDE has no time kernel, so time cannot change density."""
        kde, _bounds = _fitted_kde()
        with_time = _call_evaluate_density(
            kde,
            latitudes="-25.0",
            longitudes="113.0",
            timestamps="2024-01-01T00:00:00",
        )
        without_time = _call_evaluate_density(
            kde, latitudes="-25.0", longitudes="113.0", timestamps=""
        )
        assert with_time[0]["density"] == without_time[0]["density"]

    def test_missing_kde_artifact_is_reported_as_a_load_failure(self):
        with pytest.raises(McpError) as exc:
            _call_evaluate_density(load_error=FileNotFoundError("no such key"))
        msg = str(exc.value)
        assert "Failed to load KDE" in msg
        assert "no such key" in msg
        assert _error_code(exc.value) == "QUERY_ERROR"

    def test_speed_dimension_is_queried_at_the_median_observed_speed(self):
        """The caller supplies no speed, so the KDE's median must stand in."""
        spatial_only, _bounds = _fitted_kde()
        with_speed, _bounds = _fitted_kde(with_speed=True)

        baseline = _call_evaluate_density(
            spatial_only, latitudes="-25.0", longitudes="113.0"
        )
        scored = _call_evaluate_density(
            with_speed, latitudes="-25.0", longitudes="113.0"
        )
        assert scored[0]["density"] == pytest.approx(baseline[0]["density"])
        assert scored[0]["density"] > 0.0

    def test_absent_worker_context_raises_auth_required(self):
        _worker_ctx, _storage, dataset = _harness(_observations(20))
        with (
            patch(
                _PATCH_CTX, side_effect=WorkerContextError("no workspace in context")
            ),
            pytest.raises(McpError) as exc,
        ):
            asyncio.run(
                evaluate_density(
                    ctx=MagicMock(),
                    kde_dataset=dataset,
                    latitudes="-25.0",
                    longitudes="113.0",
                    timestamps="",
                )
            )
        assert _error_code(exc.value) == "AUTH_REQUIRED"


class TestFindHotspotsReturnsRowsInline:
    """Hotspot attributes ride back on the same call that persists them.

    Naming only the columns would force the agent to make a second call to see
    values it had just computed — the read-back the inline-rows pattern exists to
    remove. Geometry stays on the handle: a boundary polygon is far heavier per
    row than the scalars the agent reasons over.
    """

    @staticmethod
    def _data_blocks(result: list) -> list:
        return [
            b
            for b in result
            if getattr(getattr(b, "annotations", None), "label", None) == "data"
        ]

    def _invoke(self, **kwargs):
        return _call_find_hotspots(_fitted_kde(), **kwargs)

    def test_a_data_block_is_appended(self):
        inv = self._invoke()

        blocks = self._data_blocks(inv.result)
        assert len(blocks) == 1

    def test_rows_carry_the_hotspot_attributes(self):
        inv = self._invoke()

        records = json.loads(self._data_blocks(inv.result)[0].text)
        assert records, "at least one hotspot row must be inlined"
        row = records[0]
        for field in (
            "hotspot_index",
            "label",
            "centroid_lat",
            "centroid_lon",
            "peak_density",
            "prominence",
            "total_obs",
            "area_cells",
        ):
            assert field in row

    def test_every_hotspot_comes_back_not_just_the_right_shape(self):
        """ "All the rows" is the contract the pattern exists to deliver.

        Asserting the key set alone would pass a block built from the wrong frame,
        or one carrying fewer rows than the tool computed, so compare against the
        frame that was actually persisted.
        """
        inv = self._invoke()

        records = json.loads(self._data_blocks(inv.result)[0].text)
        persisted = inv.storage.persist_and_respond.await_args.kwargs["gdf"]

        assert len(records) == len(persisted)
        assert [r["hotspot_index"] for r in records] == list(persisted["hotspot_index"])

    def test_geometry_is_not_inlined(self):
        """It rides the handle — WKT polygons are the heavy part of the row."""
        inv = self._invoke()

        records = json.loads(self._data_blocks(inv.result)[0].text)
        assert "geometry" not in records[0]

    def test_persisted_frame_keeps_its_geometry(self):
        """Dropping geometry from the INLINE copy must not affect what is saved."""
        inv = self._invoke()

        persisted = inv.storage.persist_and_respond.await_args.kwargs["gdf"]
        assert "geometry" in persisted.columns

    def test_summary_names_the_inlined_attribute_columns(self):
        """On the chat path the model sees only the prose, so the summary must
        name every inlined attribute column — derived here from the persisted
        frame so it stays honest if the hotspot schema changes."""
        inv = self._invoke()

        kwargs = inv.storage.persist_and_respond.await_args.kwargs
        summary = kwargs["summary"]
        persisted = kwargs["gdf"]
        geom_col = persisted._geometry_column_name

        assert "Columns:" not in summary
        for column in persisted.columns:
            if column != geom_col:
                assert column in summary, f"{column} missing from summary"

    def test_an_oversized_result_returns_a_handle_only(self):
        """Over the ceiling: no block, so the SDK raises a catchable too-large error."""
        inv = self._invoke(max_inline_result_bytes=1)

        assert self._data_blocks(inv.result) == []

    def test_the_summary_stops_promising_rows_it_did_not_attach(self):
        """The prose must agree with what was attached.

        On the chat path the DATA block is stripped from the model's view, so this
        sentence is all the agent has. Claiming inline rows the fuse withheld
        sends it looking for data that is not there — the same information problem
        naming the columns was added to fix, inverted.
        """
        inv = self._invoke(max_inline_result_bytes=1)
        summary = inv.storage.persist_and_respond.await_args.kwargs["summary"]

        assert "returned inline" not in summary
        assert "too large to return inline" in summary
        # The columns are still named, so the agent knows what it can query.
        assert "hotspot_index" in summary
