"""Tool-body tests for the pattern analysis handlers in ``tools/patterns.py``.

DetectCycles, ProfileRegion, CompareDistributions and ScorePattern are the four
tools whose bodies decide *what* gets analyzed: which column plays which role,
which science primitive receives the frame, and which failure the caller is
told about. The science beneath them is covered elsewhere; the wiring above it
was not, so a role mapped to the wrong column, or an error reported as the
wrong kind, would go unnoticed.

These run in-process against a mocked storage and worker context, following
``test_tool_invocation.py``. Two gotchas carried over from there:

1. **Pass every parameter explicitly.** Calling an ``@app.tool``-decorated
   function directly does not resolve its ``Field`` defaults — ``h3_resolution``
   arrives as a ``FieldInfo`` and surfaces as ``TypeError: an integer is
   required`` from deep inside H3. FastMCP resolves defaults at invocation
   time; direct calls bypass that.
2. **Patch ``get_worker_context`` where it is used** — in ``tools._helpers`` —
   not at its definition in ``fangorn.heartwood.mcp``.

Every fixture frame here names its columns ``hull``/``ts``/``y``/``x``/``spd``/
``brg``, matching none of the tools' defaults, so a test can only pass if the
handler propagates the role parameters it was given.
"""

from __future__ import annotations

import asyncio
import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest

os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_WARDEN_URL", "http://warden:8010")

from mcp.shared.exceptions import McpError  # noqa: E402

from fangorn.heartwood.mcp import WorkerContextError  # noqa: E402
from fangorn.roots.geospatial.spatial_analytics.app import app  # noqa: E402
from fangorn.roots.geospatial.spatial_analytics.config import (  # noqa: E402
    SpatialAnalyticsWorkerConfig,
)
from fangorn.roots.geospatial.spatial_analytics.tools.patterns import (  # noqa: E402
    compare_distributions_tool,
    detect_cycles,
    detect_cycles_tool,
    profile_region_tool,
    score_pattern_tool,
)

from ._state import restore_app_state  # noqa: F401

_PATCH_CTX = (
    "fangorn.roots.geospatial.spatial_analytics.tools._helpers.get_worker_context"
)
_PATCH_ARTIFACT = (
    "fangorn.roots.geospatial.spatial_analytics.tools.patterns.load_artifact"
)

# Two locations that fall in different H3 cells at resolution 4
# (edge length ~22 km, so 5 degrees of latitude is unambiguous).
_SITE_A = (-25.0, 113.0)
_SITE_B = (-20.0, 118.0)


def _cyclic_observations(
    days: int = 40,
    sites: tuple[tuple[float, float], ...] = (_SITE_A,),
    speed_offset_per_site: float = 0.0,
) -> pd.DataFrame:
    """Observations carrying a 24-hour rhythm in both headcount and speed.

    Between 06:00 and 18:00 six entities report; outside that window only one
    does, so distinct-entity counts per time bin cycle daily. Speed carries the
    same 24-hour period as a sinusoid, so the kinematic signals cycle too.
    Long enough (40 days at 3-hour strides) to clear the adapter's 50-point
    per-cell minimum.

    ``speed_offset_per_site`` shifts each site's speeds by a fixed amount,
    creating dispersion *between* cells at every instant — which is what
    ScorePattern's ``speed_spread`` measure quantifies.
    """
    times = pd.date_range("2024-01-01", periods=days * 24, freq="1h")
    rows = []
    for site_i, (lat, lon) in enumerate(sites):
        for t in times:
            hour_angle = 2 * np.pi * (t.hour + 24 * t.dayofyear) / 24
            n_active = 6 if 6 <= t.hour < 18 else 1
            for e in range(n_active):
                rows.append((
                    f"s{site_i}v{e}",
                    t,
                    lat + 0.001 * e,
                    lon + 0.001 * e,
                    8.0
                    + 5.0 * np.sin(hour_angle)
                    + 0.1 * e
                    + site_i * speed_offset_per_site,
                    (90.0 + 30.0 * np.sin(hour_angle)) % 360,
                ))
    return pd.DataFrame(rows, columns=["hull", "ts", "y", "x", "spd", "brg"])


def _two_period_observations(days: int = 40) -> pd.DataFrame:
    """One cell whose speed carries two well-separated periods (24h and 9h).

    The 15-hour gap between them exceeds the adapter's 6-hour binning width, so
    they must be reported as two entries rather than merged into one.
    """
    times = pd.date_range("2024-01-01", periods=days * 24, freq="1h")
    lat, lon = _SITE_A
    elapsed = np.arange(len(times), dtype=float)
    return pd.DataFrame({
        "hull": "v0",
        "ts": times,
        "y": lat,
        "x": lon,
        "spd": 8.0
        + 5.0 * np.sin(2 * np.pi * elapsed / 24)
        + 3.0 * np.sin(2 * np.pi * elapsed / 9),
        "brg": 90.0,
    })


def _flat_observations(n: int = 240) -> pd.DataFrame:
    """Short, aperiodic observations — below the adapter's per-cell minimum."""
    rs = np.random.RandomState(7)
    lat, lon = _SITE_A
    return pd.DataFrame({
        "hull": [f"v{i % 4}" for i in range(n)],
        "ts": pd.date_range("2024-01-01", periods=n, freq="1h"),
        "y": lat + rs.normal(0, 0.01, n),
        "x": lon + rs.normal(0, 0.01, n),
        "spd": rs.uniform(2, 15, n),
        "brg": rs.uniform(0, 360, n),
    })


def _two_cluster_observations(per_cluster: int = 100) -> pd.DataFrame:
    """Deterministic points split between two well-separated clusters."""
    rows = []
    for site_i, (lat, lon) in enumerate((_SITE_A, _SITE_B)):
        for i in range(per_cluster):
            offset = 0.04 * (i / per_cluster) - 0.02
            rows.append((
                f"s{site_i}v{i % 5}",
                pd.Timestamp("2024-01-01") + pd.Timedelta(hours=i),
                lat + offset,
                lon + offset,
                3.0 + 10.0 * (i % 7) / 7.0 + site_i,
                (i * 13) % 360,
            ))
    return pd.DataFrame(rows, columns=["hull", "ts", "y", "x", "spd", "brg"])


def _harness(df: pd.DataFrame) -> tuple[MagicMock, MagicMock]:
    """Wire app.state.storage to serve ``df``; return (worker_ctx, dataset)."""
    worker_ctx = MagicMock()
    worker_ctx.workspace_id = "ws-test"
    worker_ctx.log_context.return_value = {}

    storage = MagicMock()
    storage.read_dataset = AsyncMock(return_value=gpd.GeoDataFrame(df))
    storage.get_output_location = MagicMock(return_value="s3://bucket/out.parquet")
    storage.workspace_prefix = MagicMock(return_value="s3://bucket/")
    app.state.storage = storage

    # The real settings object, not a mock: these handlers read genuine
    # defaults off it and production uses the same values.
    app.state.config = SpatialAnalyticsWorkerConfig(
        s3_bucket="test-bucket", warden_url="http://warden:8010"
    )

    dataset = MagicMock()
    dataset.location = "s3://bucket/input.parquet"
    dataset.id = "ds-input"
    return worker_ctx, dataset


def _payload(result: list) -> dict:
    """Decode the single TextContent a pattern tool returns."""
    assert len(result) == 1, "pattern tools return exactly one content block"
    assert result[0].type == "text"
    return json.loads(result[0].text)


def _run(tool, df, kwargs, *, ctx_error=None, read_side_effect=None):
    """Invoke a single-dataset tool body with roles bound to the odd names."""
    worker_ctx, dataset = _harness(df)
    if read_side_effect is not None:
        app.state.storage.read_dataset = AsyncMock(side_effect=read_side_effect)
    call: dict = {"ctx": MagicMock(), "dataset": dataset}
    call.update(kwargs)
    patcher = (
        patch(_PATCH_CTX, side_effect=ctx_error)
        if ctx_error is not None
        else patch(_PATCH_CTX, return_value=worker_ctx)
    )
    with patcher:
        return asyncio.run(tool(**call))


_CYCLE_ROLES = dict(
    signal="activity",
    stride_hours=3.0,
    h3_resolution=4,
    entity_id_col="hull",
    lat_col="y",
    lon_col="x",
    speed_col="spd",
    bearing_col="brg",
    time_col="ts",
)


def _call_detect_cycles(df, **overrides):
    kwargs = dict(_CYCLE_ROLES)
    ctx_error = overrides.pop("ctx_error", None)
    read_side_effect = overrides.pop("read_side_effect", None)
    kwargs.update(overrides)
    return _run(
        detect_cycles_tool,
        df,
        kwargs,
        ctx_error=ctx_error,
        read_side_effect=read_side_effect,
    )


_PROFILE_ROLES = dict(
    hotspots_dataset=None,
    hotspot_index=-1,
    speed_col="spd",
    bearing_col="brg",
    lat_col="y",
    lon_col="x",
)


def _call_profile_region(df, **overrides):
    kwargs = dict(_PROFILE_ROLES)
    ctx_error = overrides.pop("ctx_error", None)
    read_side_effect = overrides.pop("read_side_effect", None)
    kwargs.update(overrides)
    return _run(
        profile_region_tool,
        df,
        kwargs,
        ctx_error=ctx_error,
        read_side_effect=read_side_effect,
    )


_SCORE_ROLES = dict(
    window_start="2024-01-05T00:00:00",
    window_end="2024-01-06T00:00:00",
    measure="activity",
    h3_resolution=4,
    stride_hours=3.0,
    entity_id_col="hull",
    lat_col="y",
    lon_col="x",
    speed_col="spd",
    bearing_col="brg",
    time_col="ts",
)


def _call_score_pattern(df, **overrides):
    kwargs = dict(_SCORE_ROLES)
    ctx_error = overrides.pop("ctx_error", None)
    read_side_effect = overrides.pop("read_side_effect", None)
    kwargs.update(overrides)
    return _run(
        score_pattern_tool,
        df,
        kwargs,
        ctx_error=ctx_error,
        read_side_effect=read_side_effect,
    )


def _call_compare(
    df_a: pd.DataFrame,
    df_b: pd.DataFrame,
    column: str = "spd",
    *,
    circular: bool = False,
    ctx_error=None,
    read_side_effect=None,
):
    worker_ctx, dataset_a = _harness(df_a)
    dataset_b = MagicMock()
    dataset_b.location = "s3://bucket/input-b.parquet"
    dataset_b.id = "ds-input-b"
    app.state.storage.read_dataset = AsyncMock(
        side_effect=read_side_effect
        if read_side_effect is not None
        else [gpd.GeoDataFrame(df_a), gpd.GeoDataFrame(df_b)]
    )
    patcher = (
        patch(_PATCH_CTX, side_effect=ctx_error)
        if ctx_error is not None
        else patch(_PATCH_CTX, return_value=worker_ctx)
    )
    with patcher:
        return asyncio.run(
            compare_distributions_tool(
                ctx=MagicMock(),
                dataset_a=dataset_a,
                dataset_b=dataset_b,
                column=column,
                circular=circular,
            )
        )


# Built once: the cyclic frames are the expensive fixtures here (FFT plus a
# 199-shuffle permutation test per cell), and every consumer treats them as
# read-only input.
_ONE_SITE_CYCLIC = _cyclic_observations()
_TWO_SITE_CYCLIC = _cyclic_observations(sites=(_SITE_A, _SITE_B))
_OFFSET_SITE_CYCLIC = _cyclic_observations(
    sites=(_SITE_A, _SITE_B), speed_offset_per_site=6.0
)
_TWO_PERIOD_CYCLIC = _two_period_observations()


class TestDetectCyclesAdapter:
    """The module-level adapter, exercised without the MCP plumbing."""

    def test_activity_signal_without_counts_reports_zero_cells_analyzed(self):
        """The activity branch cannot derive counts itself, so it must say so
        rather than fabricate an empty period list over unknown cells."""
        result = detect_cycles(_flat_observations(), signal="activity")
        assert result == {
            "signal": "activity",
            "periods": [],
            "total_cells_analyzed": 0,
            "cells_with_cycles": 0,
        }

    def test_kinematic_signal_below_point_minimum_reports_cells_without_cycles(self):
        # 100 hourly observations bin to 34 three-hour bins, under the
        # 50-point minimum an FFT needs to be worth running.
        df = _flat_observations(n=100)
        df["h3_cell"] = "8abcdef"
        result = detect_cycles(
            df, signal="speed", speed_col="spd", bearing_col="brg", time_col="ts"
        )
        assert result["signal"] == "speed"
        assert result["periods"] == []
        assert result["total_cells_analyzed"] == 1
        assert result["cells_with_cycles"] == 0

    def test_kinematic_signal_names_the_missing_cell_column(self):
        """A frame without an H3 column must fail on the column, not later."""
        with pytest.raises(KeyError) as exc:
            detect_cycles(
                _flat_observations(),
                signal="speed",
                speed_col="spd",
                bearing_col="brg",
                time_col="ts",
            )
        assert "h3_cell" in str(exc.value)

    def test_kinematic_signal_names_the_missing_speed_column(self):
        df = _flat_observations()
        df["h3_cell"] = "8abcdef"
        with pytest.raises(KeyError) as exc:
            detect_cycles(df, signal="speed", time_col="ts")
        msg = str(exc.value)
        assert "speed" in msg
        assert "spd" in msg, "the error must list the columns that are present"


class TestDetectCyclesToolActivitySignal:
    def test_daily_headcount_rhythm_is_reported_as_the_strongest_period(self):
        """A 24-hour cycle built into the data must come out on top.

        Periods are ranked by mean_power_fraction, so the dominant entry is the
        tool's answer to "what is this area's rhythm?".
        """
        payload = _payload(_call_detect_cycles(_ONE_SITE_CYCLIC))
        assert payload["signal"] == "activity"
        assert payload["periods"], "a daily rhythm must be detected"
        top = payload["periods"][0]
        assert 20.0 <= top["period_hours"] <= 28.0
        assert top["period_days"] == pytest.approx(top["period_hours"] / 24, abs=0.01)
        assert top["max_power_fraction"] >= top["mean_power_fraction"]

    def test_cells_with_cycles_never_exceeds_cells_analyzed(self):
        payload = _payload(_call_detect_cycles(_TWO_SITE_CYCLIC))
        assert payload["total_cells_analyzed"] == 2
        assert 0 < payload["cells_with_cycles"] <= payload["total_cells_analyzed"]

    def test_coarser_h3_resolution_merges_separated_sites_into_one_cell(self):
        """Resolution is the knob that decides spatial granularity, so it must
        reach H3 rather than being dropped en route."""
        fine = _payload(_call_detect_cycles(_TWO_SITE_CYCLIC, h3_resolution=4))
        coarse = _payload(_call_detect_cycles(_TWO_SITE_CYCLIC, h3_resolution=0))
        assert fine["total_cells_analyzed"] == 2
        assert coarse["total_cells_analyzed"] == 1

    def test_entity_column_absent_from_frame_raises_naming_available_columns(self):
        with pytest.raises(McpError) as exc:
            _call_detect_cycles(_flat_observations(), entity_id_col="mmsi")
        msg = str(exc.value)
        assert "Cycle detection failed" in msg
        assert "mmsi" in msg
        assert "hull" in msg, "the caller needs the real column names"

    @pytest.mark.parametrize("role", ["lat_col", "lon_col", "time_col"])
    def test_absent_role_column_raises_naming_the_requested_column(self, role):
        with pytest.raises(McpError) as exc:
            _call_detect_cycles(_flat_observations(), **{role: "nope"})
        assert "nope" in str(exc.value)

    def test_dataset_read_failure_is_reported_as_a_read_failure(self):
        """The read error must not be relabelled as a detection error, or the
        caller will look for the fault in the wrong place."""
        with pytest.raises(McpError) as exc:
            _call_detect_cycles(
                _flat_observations(), read_side_effect=OSError("s3 unavailable")
            )
        msg = str(exc.value)
        assert "Failed to read dataset" in msg
        assert "s3 unavailable" in msg

    def test_absent_worker_context_raises_before_any_read(self):
        with pytest.raises(McpError) as exc:
            _call_detect_cycles(
                _flat_observations(), ctx_error=WorkerContextError("no workspace")
            )
        assert "no workspace" in str(exc.value)
        assert app.state.storage.read_dataset.await_count == 0

    def test_empty_frame_raises_a_detection_failure(self):
        empty = _flat_observations().iloc[:0]
        with pytest.raises(McpError) as exc:
            _call_detect_cycles(empty)
        assert "Cycle detection failed" in str(exc.value)


class TestDetectCyclesToolKinematicSignals:
    def test_speed_signal_detects_the_daily_speed_rhythm_in_both_cells(self):
        """The kinematic branch bins per cell then FFTs each series; a period
        shared by both cells must be reported once with n_cells=2."""
        payload = _payload(_call_detect_cycles(_TWO_SITE_CYCLIC, signal="speed"))
        assert payload["signal"] == "speed"
        assert payload["total_cells_analyzed"] == 2
        assert payload["cells_with_cycles"] == 2
        top = payload["periods"][0]
        assert 20.0 <= top["period_hours"] <= 28.0
        assert top["n_cells"] == 2
        assert 0.0 <= top["median_pvalue"] <= 1.0
        assert 0.0 <= top["frac_significant"] <= 1.0

    def test_periods_are_ordered_by_descending_mean_power_fraction(self):
        """Ranking is the tool's statement of which rhythm dominates, so the
        strongest period must come first."""
        payload = _payload(_call_detect_cycles(_TWO_PERIOD_CYCLIC, signal="speed"))
        powers = [p["mean_power_fraction"] for p in payload["periods"]]
        assert len(powers) >= 2, "the fixture carries two periods"
        assert powers == sorted(powers, reverse=True)
        assert payload["periods"][0]["period_hours"] == pytest.approx(24.0, abs=2.0), (
            "the 24-hour component is the stronger of the two"
        )

    def test_binned_periods_are_separated_by_more_than_the_bin_width(self):
        """Binning collapses periods within 6 hours of each other into one
        entry, so a signal with a 24-hour and a 9-hour component must yield two
        distinct entries and every reported entry must be further apart than
        the bin width."""
        payload = _payload(_call_detect_cycles(_TWO_PERIOD_CYCLIC, signal="speed"))
        hours = sorted(p["period_hours"] for p in payload["periods"])
        assert len(hours) >= 2, hours
        assert any(20.0 <= h <= 28.0 for h in hours), hours
        assert any(7.0 <= h <= 11.0 for h in hours), hours
        gaps = [b - a for a, b in zip(hours, hours[1:])]
        assert all(gap > 6.0 for gap in gaps), hours

    @pytest.mark.parametrize("signal", ["bearing", "bearing_bidir"])
    def test_bearing_signals_detect_the_semidiurnal_concentration_cycle(self, signal):
        """R1/R2 are bounded, so a bearing cycle is a cycle in concentration,
        not in heading. Headings here sweep a sinusoid about due east, whose
        concentration peaks at both turning points — twice per day — so the
        detected period is 12 hours even though the heading period is 24."""
        payload = _payload(_call_detect_cycles(_TWO_SITE_CYCLIC, signal=signal))
        assert payload["signal"] == signal
        assert payload["total_cells_analyzed"] == 2
        assert payload["cells_with_cycles"] == 2
        top = payload["periods"][0]
        assert top["period_hours"] == pytest.approx(12.0, abs=0.5)
        assert top["n_cells"] == 2
        assert top["median_pvalue"] < 0.05

    def test_bearing_and_bearing_bidir_read_different_concentration_measures(self):
        """``bearing`` must read R1 and ``bearing_bidir`` must read R2.

        The two signals return identical output on a track whose R1 and R2 move
        together, so a fixture that separates them is required — otherwise the
        two value columns could be exchanged with nothing to notice.

        Here headings alternate daily between unidirectional (all due north) and
        bidirectional (an even split of north and south). Unidirectional
        concentration R1 therefore swings 0 -> 1 with a 48-hour period, while
        bidirectional concentration R2 stays pinned at 1.0 throughout, because
        both mixes occupy the same axis. So ``bearing`` must report the 48h
        cycle and ``bearing_bidir`` must report none.
        """
        rows = []
        base = pd.Timestamp("2024-01-01")
        for day in range(24):
            unidirectional = day % 2 == 0
            for hour in range(0, 24, 2):
                for k in range(6):
                    bearing = 0.0 if (unidirectional or k % 2 == 0) else 180.0
                    rows.append({
                        "hull": f"v{k}",
                        "ts": base + pd.Timedelta(days=day, hours=hour),
                        "y": -25.0,
                        "x": 113.0,
                        "spd": 8.0,
                        "brg": bearing,
                    })
        df = pd.DataFrame(rows)

        r1 = _payload(_call_detect_cycles(df, signal="bearing"))
        r2 = _payload(_call_detect_cycles(df, signal="bearing_bidir"))

        assert r1["periods"], "R1 swings 0->1 daily, so a cycle must be detected"
        assert r1["periods"][0]["period_hours"] == pytest.approx(48.0, abs=2.0), (
            f"expected the 48h alternation, got {r1['periods'][0]['period_hours']}"
        )

        # R2 is exactly constant here, so the correct answer is no cycle at all.
        # Asserting that directly also guards #717: a flat series must not yield
        # periods manufactured from detrending round-off.
        assert r2["periods"] == [], (
            f"a constant R2 series must report no periods, got {r2['periods']}"
        )
        assert r2["cells_with_cycles"] == 0

    def test_an_unrecognised_signal_is_rejected_naming_the_valid_ones(self):
        """``bearing_dir`` was advertised and never implemented (#720).

        It had no entry in the value-column map, and the lookup fell back to
        ``median_speed``, so a heading question returned a speed series reported
        under the name the caller asked for — nothing in the response marked the
        substitution. The signal is withdrawn from the tool and parameter
        descriptions, and any unrecognised signal is now rejected.

        The capability itself now exists as ``bearing_reversal`` (#760), so the
        rejection must offer it: a caller reaching for the old name is asking a
        question the tool can now answer, and the message is the only place that
        connection gets made.
        """
        with pytest.raises(McpError) as exc:
            _call_detect_cycles(_ONE_SITE_CYCLIC, signal="bearing_dir")

        message = str(exc.value)
        assert "Unknown signal 'bearing_dir'" in message
        for valid in (
            "activity",
            "speed",
            "bearing",
            "bearing_bidir",
            "bearing_reversal",
        ):
            assert valid in message, f"{valid} should be offered as an alternative"

    @pytest.mark.parametrize("signal", ["", "BEARING", "heading", "median_speed"])
    def test_no_signal_silently_becomes_the_speed_series(self, signal: str):
        """The fallback is gone, so nothing resolves to speed by accident."""
        with pytest.raises(McpError) as exc:
            _call_detect_cycles(_ONE_SITE_CYCLIC, signal=signal)
        assert "Unknown signal" in str(exc.value)

    @staticmethod
    def _tidal_strait(
        first: float = 0.0,
        second: float = 180.0,
        cell_seed: int = 0,
        days: int = 8,
    ) -> pd.DataFrame:
        """Traffic running one way for 6h and the other for the next 6h.

        The pattern ``bearing_reversal`` exists for: a 12-hour reversal of travel
        direction, with the heading itself — not its concentration — alternating.
        """
        rng = np.random.default_rng(cell_seed)
        rows = []
        base = pd.Timestamp("2024-01-01")
        headings = ([first] * 2 + [second] * 2) * (days * 4)  # 3h bins
        for index, heading in enumerate(headings):
            stamp = base + pd.Timedelta(hours=index * 3)
            for k in range(20):
                rows.append({
                    "hull": f"v{k}",
                    "ts": stamp,
                    "y": -25.0,
                    "x": 113.0,
                    "spd": 8.0,
                    "brg": float(rng.normal(heading, 8.0) % 360),
                })
        return pd.DataFrame(rows)

    def test_bearing_reversal_detects_a_tidal_direction_flip(self):
        """The capability #760 asked for, at the tool boundary."""
        payload = _payload(
            _call_detect_cycles(self._tidal_strait(), signal="bearing_reversal")
        )

        assert payload["signal"] == "bearing_reversal"
        assert payload["cells_with_cycles"] == 1
        top = payload["periods"][0]
        assert top["period_hours"] == pytest.approx(12.0, abs=1.0)
        assert top["mean_power_fraction"] > 0.9
        assert payload["median_reversal_amplitude"] > 0.9

    def test_the_existing_bearing_signals_cannot_see_a_reversal(self):
        """Why the signal had to be added rather than documented around.

        ``bearing`` reads R1 and ``bearing_bidir`` reads R2. Both measure how
        *organised* traffic is, and a reversal leaves organisation untouched — so
        on the same fixture that ``bearing_reversal`` reads at power >0.9, neither
        finds the 12-hour rhythm. If this ever starts passing, one of those two
        signals began answering a direction question and the distinction the tool
        description draws has broken.
        """
        strait = self._tidal_strait()

        for signal in ("bearing", "bearing_bidir"):
            payload = _payload(_call_detect_cycles(strait, signal=signal))
            twelve_hour = [
                p
                for p in payload["periods"]
                if abs(p["period_hours"] - 12.0) < 1.0
                and p["mean_power_fraction"] > 0.5
            ]
            assert not twelve_hour, (
                f"{signal} reported the reversal rhythm at "
                f"{twelve_hour}; it measures organisation, not direction"
            )

    def test_bearing_reversal_rejects_a_wobble_across_north(self):
        """350 <-> 10 is a 20-degree change that a plain FFT of the mean bearing
        scores as strongly as a real flip, because the numbers jump 340."""
        payload = _payload(
            _call_detect_cycles(
                self._tidal_strait(first=350.0, second=10.0),
                signal="bearing_reversal",
            )
        )

        assert payload["periods"] == []
        assert payload["cells_with_cycles"] == 0
        assert payload["cells_without_reversal"] == 1
        assert payload["median_reversal_amplitude"] is None

    def test_bearing_reversal_separates_undirected_cells_from_unreversed_ones(self):
        """A nil result must say which nothing it found: an anchorage with no
        direction to reverse, or a corridor that never turns round.
        """
        rng = np.random.default_rng(7)
        rows = []
        base = pd.Timestamp("2024-01-01")
        for index in range(128):
            stamp = base + pd.Timedelta(hours=index * 3)
            for k in range(20):
                rows.append({
                    "hull": f"v{k}",
                    "ts": stamp,
                    "y": -25.0,
                    "x": 113.0,
                    "spd": 8.0,
                    "brg": float(rng.uniform(0, 360)),
                })

        payload = _payload(
            _call_detect_cycles(pd.DataFrame(rows), signal="bearing_reversal")
        )

        assert payload["cells_with_cycles"] == 0
        assert payload["cells_undirected"] == 1
        assert payload["cells_without_reversal"] == 0

    def test_a_cell_with_too_few_bins_is_scored_but_not_analysed(self):
        """``min_points`` is a floor on the number of time bins, applied after the
        reversal gates. Such a cell still reports its amplitude — it does reverse —
        but contributes no period, so a short window cannot manufacture a rhythm.
        """
        # 16 bins of 3h: reverses cleanly but far short of the 50-bin floor.
        short_window = self._tidal_strait(days=2)

        payload = _payload(_call_detect_cycles(short_window, signal="bearing_reversal"))

        assert payload["periods"] == []
        assert payload["cells_with_cycles"] == 0
        assert payload["cells_undirected"] == 0
        assert payload["cells_without_reversal"] == 0
        assert payload["median_reversal_amplitude"] > 0.9

    def test_a_reversing_cell_with_no_rhythm_contributes_no_period(self):
        """Reversing is not the same as reversing *periodically*.

        Traffic that flips direction at random passes both gates — it is
        directional and the along-corridor component does change sign — but no
        frequency dominates, so above the noise floor nothing is reported. The
        amplitude is still surfaced so a caller can see the flipping was real.

        Exercised against the adapter rather than the tool because
        ``power_threshold`` is not a tool parameter.
        """
        rng = np.random.default_rng(5)
        rows = []
        base = pd.Timestamp("2024-01-01")
        for index in range(128):
            heading = float(rng.choice([0.0, 180.0]))
            stamp = base + pd.Timedelta(hours=index * 3)
            for k in range(20):
                rows.append({
                    "h3_cell": "cell-a",
                    "timestamp": stamp,
                    "bearing": float(rng.normal(heading, 8.0) % 360),
                    "speed": 8.0,
                })

        result = detect_cycles(
            pd.DataFrame(rows),
            signal="bearing_reversal",
            power_threshold=0.2,
        )

        assert result["periods"] == []
        assert result["cells_with_cycles"] == 0
        assert result["median_reversal_amplitude"] > 0.9

    def test_adding_the_reversal_signal_left_the_other_signals_unchanged(self):
        """Regression guard for the shared period-binning refactor.

        The reversal branch reuses the binning helper the kinematic branch uses,
        and the empty-result early return was removed once that helper handled the
        empty case. Pin the four pre-existing signals' output shape so neither
        change altered them.
        """
        for signal in ("activity", "speed", "bearing", "bearing_bidir"):
            payload = _payload(_call_detect_cycles(_TWO_SITE_CYCLIC, signal=signal))
            assert payload["signal"] == signal
            assert set(payload) == {
                "signal",
                "periods",
                "total_cells_analyzed",
                "cells_with_cycles",
            }, f"{signal} gained or lost a key"
            assert payload["total_cells_analyzed"] == 2
            for period in payload["periods"]:
                assert {
                    "period_hours",
                    "period_days",
                    "mean_power_fraction",
                    "max_power_fraction",
                    "n_cells",
                } <= set(period)

    def test_a_signal_that_finds_nothing_still_returns_the_documented_shape(self):
        """The removed early return covered this path; the binning helper does now."""
        flat = _TWO_SITE_CYCLIC.copy()
        flat["spd"] = 8.0

        payload = _payload(_call_detect_cycles(flat, signal="speed"))

        assert payload["periods"] == []
        assert payload["cells_with_cycles"] == 0
        assert payload["total_cells_analyzed"] == 2

    def test_absent_bearing_column_raises_naming_the_requested_column(self):
        with pytest.raises(McpError) as exc:
            _call_detect_cycles(_flat_observations(), signal="speed", bearing_col="cog")
        msg = str(exc.value)
        assert "Cycle detection failed" in msg
        assert "cog" in msg


class TestProfileRegionTool:
    def test_full_region_profile_summarizes_every_observation(self):
        df = _two_cluster_observations()
        payload = _payload(_call_profile_region(df))
        assert payload["n_obs"] == len(df)
        speed = payload["speed_profile"]
        assert speed["median"] == pytest.approx(float(np.median(df["spd"])), rel=1e-6)
        assert speed["mean"] == pytest.approx(float(np.mean(df["spd"])), rel=1e-6)
        assert speed["std"] == pytest.approx(float(np.std(df["spd"])), rel=1e-6)
        assert speed["n_modes"] == len(speed["modes"])
        bearing = payload["bearing_profile"]
        assert bearing["R1"] < 0.2, "the fixture's headings are near-uniform"
        assert 0.0 <= bearing["circular_mean"] < 360.0
        assert bearing["n_modes"] == len(bearing["modes"])

    def test_kde_curves_are_excluded_from_the_response(self):
        """The curves are hundreds of floats of model-facing context with no
        analytic value once modes and summary statistics are reported."""
        payload = _payload(_call_profile_region(_two_cluster_observations()))
        for key in ("speed_profile", "bearing_profile"):
            assert "kde_x" not in payload[key]
            assert "kde_y" not in payload[key]
            assert "modes" in payload[key]

    def test_sample_below_the_profiling_minimum_returns_null_profiles(self):
        df = _two_cluster_observations(per_cluster=5)
        payload = _payload(_call_profile_region(df))
        assert payload["n_obs"] == 10
        assert payload["speed_profile"] is None
        assert payload["bearing_profile"] is None

    @staticmethod
    def _site_a_boundary() -> list[tuple[float, float]]:
        """A (lat, lon) polygon enclosing cluster A only — the format
        FindHotspots persists in its companion artifact."""
        lat, lon = _SITE_A
        return [
            (lat - 0.5, lon - 0.5),
            (lat - 0.5, lon + 0.5),
            (lat + 0.5, lon + 0.5),
            (lat + 0.5, lon - 0.5),
        ]

    def test_hotspot_boundary_restricts_the_profile_to_enclosed_points(self):
        df = _two_cluster_observations()
        lat, _ = _SITE_A
        inside = (df["y"] - lat).abs() < 0.5
        expected = int(inside.sum())
        hotspots_ds = MagicMock()
        hotspots_ds.id = "ds-hotspots"
        artifact = AsyncMock(return_value=[{"boundary": self._site_a_boundary()}])
        with patch(_PATCH_ARTIFACT, new=artifact):
            payload = _payload(
                _call_profile_region(df, hotspots_dataset=hotspots_ds, hotspot_index=0)
            )
        assert expected == 100, "the fixture must split evenly between clusters"
        assert payload["n_obs"] == expected
        assert payload["speed_profile"]["median"] == pytest.approx(
            float(np.median(df[inside]["spd"])), rel=1e-6
        )
        assert artifact.await_args[0][0].endswith(".hotspots.npz"), (
            "the boundary must be read from the hotspots companion artifact"
        )

    def test_hotspot_index_beyond_the_artifact_profiles_the_full_region(self):
        """Index 9 against a one-hotspot artifact must widen to the whole
        region rather than reusing hotspot 0's boundary or failing."""
        df = _two_cluster_observations()
        hotspots_ds = MagicMock()
        hotspots_ds.id = "ds-hotspots"
        artifact = AsyncMock(return_value=[{"boundary": self._site_a_boundary()}])
        with patch(_PATCH_ARTIFACT, new=artifact):
            payload = _payload(
                _call_profile_region(df, hotspots_dataset=hotspots_ds, hotspot_index=9)
            )
        assert payload["n_obs"] == len(df)

    def test_unreadable_hotspot_artifact_profiles_the_full_region(self):
        """A missing companion artifact degrades to the whole region rather
        than failing the call, since the profile is still meaningful."""
        df = _two_cluster_observations()
        hotspots_ds = MagicMock()
        hotspots_ds.id = "ds-hotspots"
        with patch(_PATCH_ARTIFACT, new=AsyncMock(side_effect=OSError("no such key"))):
            payload = _payload(
                _call_profile_region(df, hotspots_dataset=hotspots_ds, hotspot_index=0)
            )
        assert payload["n_obs"] == len(df)

    def test_negative_hotspot_index_skips_artifact_loading(self):
        artifact = AsyncMock(return_value=[{"boundary": self._site_a_boundary()}])
        with patch(_PATCH_ARTIFACT, new=artifact):
            payload = _payload(
                _call_profile_region(_two_cluster_observations(), hotspot_index=-1)
            )
        assert artifact.await_count == 0
        assert payload["n_obs"] == 200

    def test_hotspot_index_without_a_hotspots_dataset_profiles_the_full_region(self):
        """The index alone identifies nothing; there is no artifact to read."""
        artifact = AsyncMock(return_value=[{"boundary": self._site_a_boundary()}])
        with patch(_PATCH_ARTIFACT, new=artifact):
            payload = _payload(
                _call_profile_region(
                    _two_cluster_observations(),
                    hotspots_dataset=None,
                    hotspot_index=0,
                )
            )
        assert artifact.await_count == 0
        assert payload["n_obs"] == 200

    @pytest.mark.parametrize("role", ["speed_col", "bearing_col"])
    def test_absent_kinematic_column_raises_a_profiling_failure(self, role):
        with pytest.raises(McpError) as exc:
            _call_profile_region(_two_cluster_observations(), **{role: "unknown"})
        msg = str(exc.value)
        assert "Profiling failed" in msg
        assert "unknown" in msg

    def test_dataset_read_failure_is_reported_as_a_read_failure(self):
        with pytest.raises(McpError) as exc:
            _call_profile_region(
                _two_cluster_observations(), read_side_effect=OSError("s3 down")
            )
        assert "Failed to read dataset" in str(exc.value)

    def test_absent_worker_context_raises_before_any_read(self):
        with pytest.raises(McpError) as exc:
            _call_profile_region(
                _two_cluster_observations(),
                ctx_error=WorkerContextError("no workspace"),
            )
        assert "no workspace" in str(exc.value)
        assert app.state.storage.read_dataset.await_count == 0


class TestCompareDistributionsTool:
    @staticmethod
    def _numeric(offset: float = 0.0, n: int = 200, seed: int = 3) -> pd.DataFrame:
        rs = np.random.RandomState(seed)
        return pd.DataFrame({
            "spd": rs.normal(10.0 + offset, 1.0, n),
            "brg": rs.uniform(0, 360, n),
        })

    def test_shifted_samples_report_a_significant_positive_median_difference(self):
        payload = _payload(self._call_shifted())
        assert payload["column"] == "spd"
        assert payload["n_a"] == 200 and payload["n_b"] == 200
        assert payload["median_diff"] == pytest.approx(5.0, abs=0.5)
        assert payload["ks_statistic"] > 0.5
        assert payload["ks_pvalue"] < 0.01
        assert payload["mannwhitney_pvalue"] < 0.01
        assert abs(payload["rank_biserial"]) > 0.5

    def _call_shifted(self):
        return _call_compare(self._numeric(), self._numeric(offset=5.0, seed=11))

    def test_identical_samples_report_no_separation(self):
        same = self._numeric()
        payload = _payload(_call_compare(same, same.copy()))
        assert payload["ks_statistic"] == 0.0
        assert payload["ks_pvalue"] > 0.05
        assert payload["median_diff"] == 0.0
        assert payload["median_ratio"] == 1.0

    def test_circular_comparison_reports_kuiper_and_concentration(self):
        """Bearings must not be compared with rank tests that assume a line;
        the circular path replaces them with their angular analogues."""
        a = pd.DataFrame({"brg": np.full(200, 90.0) + np.arange(200) % 5})
        b = pd.DataFrame({"brg": np.full(200, 270.0) + np.arange(200) % 5})
        payload = _payload(_call_compare(a, b, column="brg", circular=True))
        assert payload["column"] == "brg"
        assert "ks_statistic" not in payload
        assert payload["kuiper_D"] > 0.9
        assert payload["circular_mean_a"] == pytest.approx(92.0, abs=1.0)
        assert payload["circular_mean_b"] == pytest.approx(272.0, abs=1.0)
        assert payload["R1_a"] > 0.99 and payload["R1_b"] > 0.99

    def test_column_name_resolves_case_insensitively_in_both_datasets(self):
        payload = _payload(
            _call_compare(self._numeric(), self._numeric(seed=11), column="SPD")
        )
        assert payload["column"] == "SPD", "the requested name is echoed back"
        assert payload["n_a"] == 200 and payload["n_b"] == 200

    def test_null_values_are_excluded_from_the_sample_counts(self):
        a = self._numeric()
        a.loc[:19, "spd"] = np.nan
        payload = _payload(_call_compare(a, self._numeric(seed=11)))
        assert payload["n_a"] == 180
        assert payload["n_b"] == 200

    def test_column_absent_from_one_dataset_raises_a_schema_mismatch(self):
        b = self._numeric(seed=11).rename(columns={"spd": "sog"})
        with pytest.raises(McpError) as exc:
            _call_compare(self._numeric(), b)
        msg = str(exc.value)
        assert "not found in one or both datasets" in msg
        assert "spd" in msg

    def test_sample_below_the_test_minimum_reports_an_error_with_the_column(self):
        """Five observations per group is the floor for the rank tests, so the
        tool returns a stated error rather than an unstable statistic."""
        payload = _payload(
            _call_compare(self._numeric(n=3), self._numeric(n=3, seed=11))
        )
        assert "at least 5 samples" in payload["error"]
        assert payload["column"] == "spd"

    def test_non_numeric_column_raises_a_comparison_failure(self):
        """Rank and circular statistics need numbers. A text column must be
        rejected as a failed comparison, distinct from a missing column, so the
        caller knows the name was right but the dtype was not."""
        a = pd.DataFrame({"name": [f"alpha{i}" for i in range(20)]})
        b = pd.DataFrame({"name": [f"beta{i}" for i in range(20)]})
        with pytest.raises(McpError) as exc:
            _call_compare(a, b, column="name")
        msg = str(exc.value)
        assert "Comparison failed" in msg
        assert "not found" not in msg

    def test_dataset_read_failure_is_reported_as_a_load_failure(self):
        with pytest.raises(McpError) as exc:
            _call_compare(
                self._numeric(),
                self._numeric(seed=11),
                read_side_effect=OSError("s3 down"),
            )
        msg = str(exc.value)
        assert "Failed to load datasets" in msg
        assert "s3 down" in msg

    def test_absent_worker_context_raises_before_any_read(self):
        with pytest.raises(McpError) as exc:
            _call_compare(
                self._numeric(),
                self._numeric(seed=11),
                ctx_error=WorkerContextError("no workspace"),
            )
        assert "no workspace" in str(exc.value)
        assert app.state.storage.read_dataset.await_count == 0


class TestScorePatternTool:
    def test_activity_window_is_ranked_against_the_historical_distribution(self):
        payload = _payload(_call_score_pattern(_ONE_SITE_CYCLIC))
        assert payload["measure"] == "mean_entity_count"
        assert payload["window_value"] > 0
        assert 0.0 <= payload["percentile"] <= 100.0
        assert payload["n_historical_windows"] >= 30
        assert payload["historical_p5"] <= payload["historical_median"]
        assert payload["historical_median"] <= payload["historical_p95"]

    def test_window_outside_the_data_range_scores_as_the_lowest_percentile(self):
        """No observations in the window means zero activity, which must rank
        below every historical window rather than being silently dropped."""
        payload = _payload(
            _call_score_pattern(
                _ONE_SITE_CYCLIC,
                window_start="2025-06-01T00:00:00",
                window_end="2025-06-02T00:00:00",
            )
        )
        assert payload["window_value"] == 0.0
        assert payload["percentile"] == 0.0
        assert payload["historical_median"] > 0

    @pytest.mark.parametrize(
        "measure", ["speed_median", "bearing_concentration", "bearing_bidirectional"]
    )
    def test_kinematic_measures_are_scored_without_an_entity_grouping(self, measure):
        """These read per-cell kinematics, so they must not depend on distinct
        entity counts the way the activity measure does."""
        payload = _payload(_call_score_pattern(_TWO_SITE_CYCLIC, measure=measure))
        assert payload["measure"] == measure
        assert payload["window_value"] > 0
        assert 0.0 <= payload["percentile"] <= 100.0
        if measure.startswith("bearing"):
            assert payload["window_value"] <= 1.0, "R1/R2 are unit-bounded"
        else:
            assert payload["window_value"] == pytest.approx(
                float(_TWO_SITE_CYCLIC["spd"].median()), abs=1.0
            )

    def test_speed_spread_measures_dispersion_between_cells(self):
        """The spread is an inter-cell IQR of per-cell median speeds: cells
        moving alike give zero, cells with offset speeds give a positive value
        near the offset."""
        alike = _payload(_call_score_pattern(_TWO_SITE_CYCLIC, measure="speed_spread"))
        offset = _payload(
            _call_score_pattern(_OFFSET_SITE_CYCLIC, measure="speed_spread")
        )
        assert alike["measure"] == "speed_spread"
        assert alike["window_value"] == 0.0
        assert offset["window_value"] == pytest.approx(3.0, abs=0.5)
        assert offset["n_historical_windows"] >= 30

    @pytest.mark.parametrize("measure", ["speed_p99", "", "ACTIVITY"])
    def test_unrecognized_measure_raises_and_reports_the_rejected_name(self, measure):
        """An invalid measure fails like every other invalid input on this path.

        It used to be detected only *after* the full per-cell kinematics had been
        computed, then returned as ``{"error": ...}`` in normal text content —
        success-shaped, so a caller checking for a tool error saw none (#725).
        ``ACTIVITY`` is among the rejects on purpose: case is not normalised,
        matching the package's no-guessing stance on caller-supplied names.
        """
        with pytest.raises(McpError) as exc:
            _call_score_pattern(_TWO_SITE_CYCLIC, measure=measure)
        message = str(exc.value)
        assert "Unknown measure" in message
        assert measure in message
        # The valid set is listed, so one round trip is enough to recover.
        assert "activity" in message and "bearing_bidirectional" in message

    def test_absent_entity_column_raises_a_scoring_failure(self):
        with pytest.raises(McpError) as exc:
            _call_score_pattern(_flat_observations(), entity_id_col="mmsi")
        msg = str(exc.value)
        assert "Pattern scoring failed" in msg
        assert "mmsi" in msg
        assert "hull" in msg

    def test_absent_speed_column_raises_only_for_kinematic_measures(self):
        """The activity measure never reads speed, so a bad speed column must
        not fail it — and must fail the measures that do read it."""
        activity = _payload(_call_score_pattern(_ONE_SITE_CYCLIC, speed_col="sog"))
        assert activity["measure"] == "mean_entity_count"
        with pytest.raises(McpError) as exc:
            _call_score_pattern(
                _ONE_SITE_CYCLIC, measure="speed_median", speed_col="sog"
            )
        assert "sog" in str(exc.value)

    @pytest.mark.parametrize("role", ["lat_col", "lon_col", "time_col"])
    def test_absent_role_column_raises_naming_the_requested_column(self, role):
        with pytest.raises(McpError) as exc:
            _call_score_pattern(_flat_observations(), **{role: "nope"})
        assert "nope" in str(exc.value)

    def test_empty_frame_raises_a_scoring_failure(self):
        with pytest.raises(McpError) as exc:
            _call_score_pattern(_flat_observations().iloc[:0])
        assert "Pattern scoring failed" in str(exc.value)

    def test_dataset_read_failure_is_reported_as_a_read_failure(self):
        with pytest.raises(McpError) as exc:
            _call_score_pattern(
                _flat_observations(), read_side_effect=OSError("s3 down")
            )
        assert "Failed to read dataset" in str(exc.value)

    def test_absent_worker_context_raises_before_any_read(self):
        with pytest.raises(McpError) as exc:
            _call_score_pattern(
                _flat_observations(), ctx_error=WorkerContextError("no workspace")
            )
        assert "no workspace" in str(exc.value)
        assert app.state.storage.read_dataset.await_count == 0
