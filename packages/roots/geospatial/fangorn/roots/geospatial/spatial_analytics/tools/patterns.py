"""Pattern analysis tools: DetectCycles, ProfileRegion, CompareDistributions, ScorePattern."""

from __future__ import annotations

from textwrap import dedent

import numpy as np
import pandas as pd
from mcp.server.fastmcp import Context
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import WorkspaceObject
from fangorn.roots.geospatial.science.cells import (
    compute_cell_axial_reversal,
    compute_cell_counts,
    compute_cell_kinematics,
    detect_cell_cycles,
)
from fangorn.roots.geospatial.science.density.region import profile_region
from fangorn.roots.geospatial.science.schema import resolve_col
from fangorn.roots.geospatial.science.scoring.patterns import score_pattern
from fangorn.roots.geospatial.science.signal import analyze_periodicity
from fangorn.roots.geospatial.science.spatial.h3 import assign_h3_cells
from fangorn.roots.geospatial.science.stats import compare_distributions
from fangorn.roots.geospatial.spatial_analytics.app import app
from fangorn.roots.geospatial.spatial_analytics.services.artifacts import (
    load_artifact,
)
from fangorn.roots.geospatial.spatial_analytics.tools._helpers import (
    _raise_tool_error,
    companion_artifact_uri,
    get_ctx,
    read_dataset,
    text_result,
)

# The signals DetectCycles accepts, each mapped to the per-cell series whose
# periodicity it analyses. "activity" is served from cell counts and
# "bearing_reversal" from an axial projection, each on its own branch — both need
# a frame the kinematics table cannot supply. `bearing_dir` — "heading reversals"
# — was advertised but absent, so a .get(signal, ["median_speed"]) fallback
# answered a heading question with speed; `bearing_reversal` is that
# capability implemented rather than advertised.
_SIGNAL_SERIES = {
    "activity": None,
    "speed": ["median_speed"],
    "bearing": ["bearing_R"],
    "bearing_bidir": ["bearing_R2"],
    "bearing_reversal": None,
}


def detect_cycles(
    df,
    signal="activity",
    h3_col="h3_cell",
    stride_hours=3.0,
    power_threshold=0.01,
    min_points=50,
    period_bin_hours=6.0,
    cell_counts_df=None,
    **col_kwargs,
):
    """Adapter: delegates to fangorn.roots.geospatial.science primitives for cycle detection."""
    if signal == "activity":
        if cell_counts_df is None:
            return {
                "signal": signal,
                "periods": [],
                "total_cells_analyzed": 0,
                "cells_with_cycles": 0,
            }
        result = detect_cell_cycles(
            cell_counts_df,
            stride_hours=stride_hours,
            power_threshold=power_threshold,
            min_points=min_points,
            period_bin_hours=period_bin_hours,
        )
        result["signal"] = signal
        return result

    # Kinematic signals: compute per-cell kinematics then FFT
    speed_col = resolve_col(df, col_kwargs.get("speed_col", "speed"))
    bearing_col = resolve_col(df, col_kwargs.get("bearing_col", "bearing"))
    time_col = resolve_col(df, col_kwargs.get("time_col", "timestamp"))
    h3_col = resolve_col(df, h3_col)

    hotspot_cells = set(df[h3_col].unique())

    # Reversal has its own branch because it is not a column of the kinematics
    # table: it needs one axial reference per cell, and that reference is derived
    # from the second-order circular mean, which compute_cell_kinematics reduces
    # to a magnitude (bearing_R2) and discards the direction of.
    if signal == "bearing_reversal":
        rev = compute_cell_axial_reversal(
            df,
            h3_col=h3_col,
            stride=pd.Timedelta(hours=stride_hours),
            bearing_col=bearing_col,
            time_col=time_col,
        )
        all_periods = []
        cells_with = 0
        for cell_id, grp in rev["series"].groupby("h3_cell"):
            if cell_id not in hotspot_cells or len(grp) < min_points:
                continue
            result = analyze_periodicity(
                grp["axial_projection"].values.astype(float),
                stride_hours=stride_hours,
                power_threshold=power_threshold,
                sample_times=grp["timestamp"].values,
            )
            if result["n_periods"] == 0:
                continue
            cells_with += 1
            for _, r in result["periods"].iterrows():
                all_periods.append((
                    float(r.period_hours),
                    float(r.power_fraction),
                    cell_id,
                    float(r.pvalue) if "pvalue" in r.index else float("nan"),
                ))
        scored = rev["cells"][rev["cells"]["scored"]]
        return {
            "signal": signal,
            "periods": _bin_periods(all_periods, period_bin_hours),
            "total_cells_analyzed": len(hotspot_cells),
            "cells_with_cycles": cells_with,
            # Why a cell was not scored, so a nil result is readable rather than
            # indistinguishable from "no reversal anywhere".
            "cells_undirected": rev["n_cells_undirected"],
            "cells_without_reversal": rev["n_cells_without_reversal"],
            "median_reversal_amplitude": (
                round(float(scored["amplitude"].median()), 4) if len(scored) else None
            ),
        }

    kin = compute_cell_kinematics(
        df,
        h3_col=h3_col,
        stride=pd.Timedelta(hours=stride_hours),
        speed_col=speed_col,
        bearing_col=bearing_col,
        time_col=time_col,
    )

    # Direct lookup, never a fallback: an unrecognised signal is rejected by the
    # tool before this point, and must not quietly become a speed answer.
    value_cols = _SIGNAL_SERIES[signal]

    all_periods = []
    cells_with = 0
    for cell_id in hotspot_cells:
        cell_df = kin[kin["h3_cell"] == cell_id].sort_values("timestamp")
        if len(cell_df) < min_points:
            continue
        found = False
        for col in value_cols:
            if col not in cell_df.columns:
                continue
            vals = cell_df[col].values.astype(float)
            # Pass the observation times, not just the values: kinematics frames
            # contain only bins where observations exist, so treating them as
            # consecutive contracted a 24h cycle to 12h at p=0.005.
            result = analyze_periodicity(
                vals,
                stride_hours=stride_hours,
                power_threshold=power_threshold,
                sample_times=cell_df["timestamp"].values,
            )
            if result["n_periods"] > 0:
                found = True
                for _, r in result["periods"].iterrows():
                    pv = float(r.pvalue) if "pvalue" in r.index else float("nan")
                    all_periods.append((
                        float(r.period_hours),
                        float(r.power_fraction),
                        cell_id,
                        pv,
                    ))
        if found:
            cells_with += 1

    # No early return for the empty case: _bin_periods([]) is [] and cells_with
    # is 0 whenever no period was found, so the single exit covers both.
    return {
        "signal": signal,
        "periods": _bin_periods(all_periods, period_bin_hours),
        "total_cells_analyzed": len(hotspot_cells),
        "cells_with_cycles": cells_with,
    }


def _bin_periods(all_periods, period_bin_hours):
    """Group per-cell periods into bands and summarise each.

    Shared by the kinematic and reversal branches so the two cannot drift in how
    they aggregate power, cell counts or significance.
    """
    if not all_periods:
        return []

    sorted_p = sorted(all_periods, key=lambda x: x[0])
    bins = [[sorted_p[0]]]
    for p in sorted_p[1:]:
        if p[0] - bins[-1][-1][0] <= period_bin_hours:
            bins[-1].append(p)
        else:
            bins.append([p])

    periods = []
    for b in bins:
        hours = [p[0] for p in b]
        powers = [p[1] for p in b]
        cells = set(p[2] for p in b)
        pvals = [p[3] for p in b if not np.isnan(p[3])]
        entry = {
            "period_hours": round(float(np.mean(hours)), 1),
            "period_days": round(float(np.mean(hours)) / 24, 2),
            "mean_power_fraction": round(float(np.mean(powers)), 4),
            "max_power_fraction": round(float(np.max(powers)), 4),
            "n_cells": len(cells),
        }
        if pvals:
            entry["median_pvalue"] = round(float(np.median(pvals)), 4)
            entry["frac_significant"] = round(
                sum(1 for p in pvals if p < 0.05) / len(pvals), 3
            )
        periods.append(entry)
    periods.sort(key=lambda x: x["mean_power_fraction"], reverse=True)
    return periods


_READONLY = MCPToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
)


@app.tool(
    name="DetectCycles",
    description=dedent("""\
        Detect repeating temporal patterns within a region via per-cell FFT.

        WHEN TO USE: When you want to understand the temporal rhythm of activity
        in an area. Useful for:
        - Identifying daily/weekly/seasonal schedules
        - Detecting tidal effects on maritime activity
        - Finding operational rhythms (shift changes, delivery schedules)
        - Comparing temporal structure across different areas

        SIGNAL TYPES:
        - "activity": Entity count per time bin. Reveals traffic schedules —
          when is this area busiest? Common periods: ~12h (tidal), ~24h (daily),
          ~168h (weekly).
        - "speed": Median speed per cell per time bin. Reveals operational rhythm —
          when do entities speed up or slow down?
        - "bearing": Directional concentration (R1) over time. Reveals when
          traffic becomes more or less organized directionally.
        - "bearing_bidir": Axial alignment (R2) over time. Best for corridors —
          detects when bidirectional flow strengthens or weakens.
        - "bearing_reversal": Does traffic periodically turn round? The
          tidal-strait pattern — everything runs one way for six hours and the
          other way for the next six. Use this for "when does the direction of
          travel change", NOT "bearing" or "bearing_bidir": those two measure how
          *organised* traffic is and are blind to which way it is going, so on a
          clean reversal they report nothing (measured: reversal detected at 12h
          power 1.00, while bearing and bearing_bidir found only a spurious 96h
          at power 0.05 on the same data).

        READING "bearing_reversal": it adds three fields. "cells_undirected" is
        cells with no dominant direction to reverse — an anchorage rather than a
        corridor. "cells_without_reversal" is cells whose heading varies without
        the direction actually flipping, such as a wobble across north.
        "median_reversal_amplitude" is 0-1 for how complete the turn is: 1.0 is a
        full about-turn, and it is the field to read because power_fraction
        saturates near 1.00 for any clean square wave however small its swing.

        INTERPRETING RESULTS: Each detected period includes:
        - period_hours/period_days: the cycle length
        - mean_power_fraction: signal strength (higher = stronger cycle)
        - n_cells: how many spatial cells show this period (spatial robustness)
        - median_pvalue: <0.05 means statistically significant (not noise)
        - frac_significant: >0.5 means the signal is spatially robust

        A period with high power but high p-value is likely noise. A period with
        moderate power but low p-value across many cells is a real signal."""),
    annotations=_READONLY,
)
async def detect_cycles_tool(
    ctx: Context,
    dataset: WorkspaceObject = Field(description="Input observation dataset."),
    signal: str = Field(
        default="activity",
        description=f"Signal type: {', '.join(_SIGNAL_SERIES)}.",
    ),
    stride_hours: float = Field(default=3.0, description="Time bin width."),
    h3_resolution: int = Field(default=4, description="H3 resolution."),
    entity_id_col: str = Field(description="Entity identifier column."),
    lat_col: str = Field(default="latitude", description="Latitude column."),
    lon_col: str = Field(default="longitude", description="Longitude column."),
    speed_col: str = Field(default="speed", description="Speed column."),
    bearing_col: str = Field(default="bearing", description="Bearing column."),
    time_col: str = Field(default="timestamp", description="Timestamp column."),
) -> list:
    """Detect temporal cycles in the data."""
    worker_ctx, storage = get_ctx(ctx)
    with logger.contextualize(**worker_ctx.log_context()):
        # Validate before reading anything. An unrecognised signal used to fall
        # through to the speed series and be reported under the name the caller
        # asked for, so a heading question came back as a speed answer with
        # nothing marking the substitution.
        if signal not in _SIGNAL_SERIES:
            _raise_tool_error(
                f"Unknown signal '{signal}'. Valid signals: "
                f"{', '.join(_SIGNAL_SERIES)}.",
                ErrorCode.SCHEMA_MISMATCH,
            )

        try:
            df = await read_dataset(storage, dataset.location, worker_ctx.workspace_id)
        except Exception as e:
            _raise_tool_error(f"Failed to read dataset: {e}", ErrorCode.QUERY_ERROR)

        try:
            df_h3 = assign_h3_cells(df, lat_col, lon_col, h3_resolution)

            cell_counts_df = None
            if signal == "activity":
                cell_counts_df = compute_cell_counts(
                    df_h3,
                    entity_id_col=entity_id_col,
                    time_col=time_col,
                    stride=pd.Timedelta(hours=stride_hours),
                )

            result = detect_cycles(
                df_h3,
                signal=signal,
                h3_col="h3_cell",
                stride_hours=stride_hours,
                cell_counts_df=cell_counts_df,
                lat_col=lat_col,
                lon_col=lon_col,
                speed_col=speed_col,
                bearing_col=bearing_col,
                time_col=time_col,
            )
        except Exception as e:
            _raise_tool_error(
                f"Cycle detection failed: {e}", ErrorCode.INVOCATION_ERROR
            )

        return text_result(result)


@app.tool(
    name="ProfileRegion",
    description=dedent("""\
        Analyze speed and bearing distributions within a region or hotspot.

        WHEN TO USE: When you want to understand the operational character of an
        area. This is the kinematic complement to dwell analysis — dwell tells
        you how long entities stay, ProfileRegion tells you how they move.

        SPEED PROFILE INTERPRETATION:
        - Modes near 0-3 kn: stationary activity (port, anchorage, fishing)
        - Modes near 8-15 kn: transiting (corridor, shipping lane)
        - Multiple modes: mixed behavior (e.g. port with both berthed and
          maneuvering vessels)
        - Compare across hotspots to classify them operationally

        BEARING PROFILE INTERPRETATION:
        - High R1 + high R2: unidirectional flow (one-way traffic)
        - Low R1 + high R2: bidirectional corridor (opposing flows along one axis)
        - Low R1 + low R2: dispersed bearings (port, anchorage, fishing ground)
        - n_modes=1: unidirectional, n_modes=2: typically bidirectional,
          n_modes=3+: complex intersection or multi-approach area

        Provide hotspots_dataset and hotspot_index to profile a specific hotspot,
        or omit them to profile the full dataset region."""),
    annotations=_READONLY,
)
async def profile_region_tool(
    ctx: Context,
    dataset: WorkspaceObject = Field(description="Input observation dataset."),
    hotspots_dataset: WorkspaceObject | None = Field(
        default=None,
        description="FindHotspots output (optional).",
    ),
    hotspot_index: int = Field(
        default=-1,
        description="Hotspot index to profile (-1 for full region).",
    ),
    speed_col: str = Field(default="speed", description="Speed column."),
    bearing_col: str = Field(default="bearing", description="Bearing column."),
    lat_col: str = Field(default="latitude", description="Latitude column."),
    lon_col: str = Field(default="longitude", description="Longitude column."),
) -> list:
    """Profile speed and bearing distributions."""
    worker_ctx, storage = get_ctx(ctx)
    with logger.contextualize(**worker_ctx.log_context()):
        try:
            df = await read_dataset(storage, dataset.location, worker_ctx.workspace_id)
        except Exception as e:
            _raise_tool_error(f"Failed to read dataset: {e}", ErrorCode.QUERY_ERROR)

        boundary = None
        if hotspot_index >= 0 and hotspots_dataset:
            try:
                hotspots = await load_artifact(
                    companion_artifact_uri(
                        storage,
                        hotspots_dataset.id,
                        worker_ctx.workspace_id,
                        ".hotspots.npz",
                    ),
                    worker_ctx.workspace_id,
                )
                if hotspot_index < len(hotspots):
                    boundary = hotspots[hotspot_index].get("boundary")
            except Exception:
                logger.warning("Could not load hotspot boundaries")

        try:
            result = profile_region(
                df,
                boundary=boundary,
                speed_col=speed_col,
                bearing_col=bearing_col,
                lat_col=lat_col,
                lon_col=lon_col,
            )
        except Exception as e:
            _raise_tool_error(f"Profiling failed: {e}", ErrorCode.INVOCATION_ERROR)

        # Strip KDE curves to save tokens
        for key in ("speed_profile", "bearing_profile"):
            if result.get(key):
                result[key] = {
                    k: v for k, v in result[key].items() if k not in ("kde_x", "kde_y")
                }

        return text_result(result)


@app.tool(
    name="CompareDistributions",
    description=dedent("""\
        Statistically compare two distributions from different datasets or subsets.

        WHEN TO USE: When you need to determine whether two groups are
        statistically different. Common scenarios:
        - Compare speed distributions at two hotspots: are they operationally
          different? (e.g. port vs anchorage)
        - Compare the same area across two time periods: did behavior change?
        - Compare bearing distributions: did traffic direction shift?
        - Compare any numeric column between two filtered subsets

        INTERPRETING RESULTS (non-circular):
        - ks_statistic: 0 = identical distributions, 1 = completely different.
          >0.2 is usually meaningful.
        - ks_pvalue: <0.05 means the difference is statistically significant
        - mannwhitney_pvalue: <0.05 means significant location shift
        - rank_biserial: effect size. 0 = no difference, ±0.3 = medium, ±0.5 = large
        - median_diff: B minus A (positive = B is higher)

        INTERPRETING RESULTS (circular, for bearings):
        - kuiper_D: circular analog of KS statistic
        - R1_a, R1_b: directional concentration per group (higher = more focused)

        Set circular=True when comparing bearing/course/heading columns."""),
    annotations=_READONLY,
)
async def compare_distributions_tool(
    ctx: Context,
    dataset_a: WorkspaceObject = Field(description="First dataset."),
    dataset_b: WorkspaceObject = Field(description="Second dataset."),
    column: str = Field(description="Column name to compare."),
    circular: bool = Field(
        default=False,
        description="True for circular data (bearings in degrees).",
    ),
) -> list:
    """Compare distributions between two datasets."""
    worker_ctx, storage = get_ctx(ctx)
    with logger.contextualize(**worker_ctx.log_context()):
        try:
            df_a = await read_dataset(
                storage, dataset_a.location, worker_ctx.workspace_id
            )
            df_b = await read_dataset(
                storage, dataset_b.location, worker_ctx.workspace_id
            )
        except Exception as e:
            _raise_tool_error(f"Failed to load datasets: {e}", ErrorCode.QUERY_ERROR)

        try:
            col_a = resolve_col(df_a, column)
            col_b = resolve_col(df_b, column)
            a_vals = df_a[col_a].dropna().values
            b_vals = df_b[col_b].dropna().values
            result = compare_distributions(a_vals, b_vals, circular=circular)
        except KeyError:
            _raise_tool_error(
                f"Column '{column}' not found in one or both datasets",
                ErrorCode.SCHEMA_MISMATCH,
            )
        except Exception as e:
            _raise_tool_error(f"Comparison failed: {e}", ErrorCode.INVOCATION_ERROR)

        result["column"] = column
        return text_result(result)


# The measures score_pattern accepts. Declared here so the tool can reject an
# unknown one before computing anything, and so the Field description below and
# the validation cannot drift apart.
_MEASURES = (
    "activity",
    "speed_median",
    "speed_spread",
    "bearing_concentration",
    "bearing_bidirectional",
)


@app.tool(
    name="ScorePattern",
    description=dedent("""\
        Score whether aggregate traffic patterns in a time window are unusual
        compared to the historical norm.

        WHEN TO USE: When you want to detect system-level anomalies rather than
        individual entity anomalies. This answers "Is the overall pattern in this
        area unusual right now?" rather than "Is this specific entity unusual?"

        SCENARIOS:
        - A port that's unusually quiet (activity percentile <5th)
        - A corridor with abnormal speed distribution (speed_spread percentile >95th)
        - A region where bearing patterns shifted (bearing_concentration changed)
        - Detecting the impact of events (storms, holidays, incidents) on activity

        MEASURES:
        - "activity": Total entity count per time bin. Detects unusual traffic
          volume. Percentile <5th = unprecedented low, >95th = unprecedented high.
        - "speed_median": Median of per-cell median speeds. Detects unusual
          speed patterns across the area.
        - "speed_spread": Speed IQR across cells. High = heterogeneous speeds
          (some areas fast, some slow). Detects operational disruption.
        - "bearing_concentration": Mean R1 across cells. High = organized
          directional flow. Low = disorganized. Detects traffic pattern changes.
        - "bearing_bidirectional": Mean R2 across cells. Detects changes in
          axial alignment (e.g. a corridor becoming less organized).

        INTERPRETING PERCENTILES:
        - 0-5th: unprecedented low (e.g. port nearly empty)
        - 5-25th: unusually low
        - 25-75th: normal range
        - 75-95th: unusually high
        - 95-100th: unprecedented high (e.g. activity surge)"""),
    annotations=_READONLY,
)
async def score_pattern_tool(
    ctx: Context,
    dataset: WorkspaceObject = Field(description="Input observation dataset."),
    window_start: str = Field(description="Start of query window (ISO timestamp)."),
    window_end: str = Field(description="End of query window (ISO timestamp)."),
    measure: str = Field(
        default="activity",
        description=f"Measure: {', '.join(_MEASURES)}.",
    ),
    h3_resolution: int = Field(default=4, description="H3 resolution."),
    stride_hours: float = Field(default=3.0, description="Time bin width."),
    entity_id_col: str = Field(description="Entity identifier column."),
    lat_col: str = Field(default="latitude", description="Latitude column."),
    lon_col: str = Field(default="longitude", description="Longitude column."),
    speed_col: str = Field(default="speed", description="Speed column."),
    bearing_col: str = Field(default="bearing", description="Bearing column."),
    time_col: str = Field(default="timestamp", description="Timestamp column."),
) -> list:
    """Score aggregate pattern anomalies."""
    worker_ctx, storage = get_ctx(ctx)
    with logger.contextualize(**worker_ctx.log_context()):
        # Validate before doing the work. An unknown measure used to be detected
        # only after the full per-cell kinematics had been computed, and then
        # returned as {"error": ...} inside normal text content — success-shaped,
        # unlike every other invalid input on this path. Case is not
        # normalised: "ACTIVITY" is rejected, consistent with the package's
        # no-guessing stance on caller-supplied names.
        if measure not in _MEASURES:
            _raise_tool_error(
                f"Unknown measure '{measure}'. Valid measures: {', '.join(_MEASURES)}.",
                ErrorCode.SCHEMA_MISMATCH,
            )

        try:
            df = await read_dataset(storage, dataset.location, worker_ctx.workspace_id)
        except Exception as e:
            _raise_tool_error(f"Failed to read dataset: {e}", ErrorCode.QUERY_ERROR)

        try:
            df_h3 = assign_h3_cells(df, lat_col, lon_col, h3_resolution)

            cc = None
            ck = None
            if measure == "activity":
                cc = compute_cell_counts(
                    df_h3,
                    entity_id_col=entity_id_col,
                    time_col=time_col,
                    stride=pd.Timedelta(hours=stride_hours),
                )
            else:
                ck = compute_cell_kinematics(
                    df_h3,
                    stride=pd.Timedelta(hours=stride_hours),
                    speed_col=speed_col,
                    bearing_col=bearing_col,
                    time_col=time_col,
                )

            result = score_pattern(
                cell_counts_df=cc,
                cell_kinematics_df=ck,
                window_start=window_start,
                window_end=window_end,
                measure=measure,
            )
        except Exception as e:
            _raise_tool_error(
                f"Pattern scoring failed: {e}", ErrorCode.INVOCATION_ERROR
            )

        return text_result(result)
