"""Space-time correlation via H3 binning with pluggable backend.

The three functions here default their column names to ``latitude`` /
``longitude`` / ``timestamp``. They used to disagree — ``pairwise_cooccurrence``
lower-case, the other two ``LAT`` / ``LON`` / ``TIMESTAMP`` — which meant one
call succeeded and the next failed on the same frame. Lower-case is the
direction the layer above already went: the ``roots`` spatial-analytics tools all
default this way, and it matches AIS-standard naming.

Resolution is case-insensitive but never semantic, so ``latitude`` will not find
``LAT``. Callers with other names must pass the columns; these defaults are a
convenience for the common shape, not a guess that can be relied on.
"""

from __future__ import annotations

from typing import Protocol

import h3 as h3_lib
import numpy as np
import pandas as pd

from fangorn.roots.geospatial.science.schema import parse_timestamps, resolve_col
from fangorn.roots.geospatial.science.spatial.h3 import (
    assign_h3_cells,
    h3_resolution_for_distance,
)


class CorrelationBackend(Protocol):
    """Protocol for correlation query backends."""

    def query_cooccurrence(
        self,
        datasets: list[pd.DataFrame],
        h3_resolution: int,
        time_window_seconds: int,
        lat_col: str,
        lon_col: str,
        time_col: str,
    ) -> pd.DataFrame: ...


class DataFrameBackend:
    """In-memory pandas-based correlation (default)."""

    def query_cooccurrence(
        self,
        datasets: list[pd.DataFrame],
        h3_resolution: int,
        time_window_seconds: int,
        lat_col: str,
        lon_col: str,
        time_col: str,
    ) -> pd.DataFrame:
        binned = []
        for i, df in enumerate(datasets):
            lc = resolve_col(df, lat_col)
            lnc = resolve_col(df, lon_col)
            tc = resolve_col(df, time_col)
            tmp = df[[lc, lnc, tc]].copy()
            tmp.columns = ["lat", "lon", "time"]
            tmp["time"] = parse_timestamps(tmp["time"])
            tmp["h3_cell"] = [
                h3_lib.latlng_to_cell(lat, lon, h3_resolution)
                for lat, lon in zip(tmp["lat"].values, tmp["lon"].values)
            ]
            tmp["source"] = i
            binned.append(tmp[["h3_cell", "time", "source"]])

        combined = pd.concat(binned, ignore_index=True)
        window = pd.Timedelta(seconds=time_window_seconds)

        records = []
        for cell, grp in combined.groupby("h3_cell"):
            sources = grp["source"].unique()
            if len(sources) < 2:
                continue
            grp = grp.sort_values("time")
            for i in range(len(grp)):
                for j in range(i + 1, len(grp)):
                    if grp.iloc[j]["time"] - grp.iloc[i]["time"] > window:
                        break
                    if grp.iloc[i]["source"] != grp.iloc[j]["source"]:
                        records.append({
                            "h3_cell": cell,
                            "source_a": int(grp.iloc[i]["source"]),
                            "source_b": int(grp.iloc[j]["source"]),
                            "time_a": grp.iloc[i]["time"],
                            "time_b": grp.iloc[j]["time"],
                        })

        return (
            pd.DataFrame(records)
            if records
            else pd.DataFrame(
                columns=["h3_cell", "source_a", "source_b", "time_a", "time_b"]
            )
        )


def spacetime_correlate(
    datasets: list[pd.DataFrame],
    within_meters: float,
    within_seconds: int,
    min_sources: int = 2,
    backend: CorrelationBackend | None = None,
    lat_col: str = "latitude",
    lon_col: str = "longitude",
    time_col: str = "timestamp",
    source_labels: list[str] | None = None,
) -> pd.DataFrame:
    """Find space-time co-occurrences across multiple datasets.

    Args:
        datasets: List of DataFrames, each a different source.
        within_meters: Spatial proximity threshold (determines H3 resolution).
        within_seconds: Temporal proximity threshold.
        min_sources: Minimum number of sources for a co-occurrence.
        backend: Correlation backend (defaults to DataFrameBackend).
        lat_col, lon_col, time_col: Column names.
        source_labels: Optional labels for each dataset.

    Returns:
        DataFrame of co-occurrence events.
    """
    if backend is None:
        backend = DataFrameBackend()

    h3_res = h3_resolution_for_distance(within_meters)
    cooc = backend.query_cooccurrence(
        datasets, h3_res, within_seconds, lat_col, lon_col, time_col
    )

    if cooc.empty:
        return cooc

    # Filter by min_sources if needed
    if min_sources > 2 and not cooc.empty:
        # Group by cell and time window, count distinct sources
        cooc["time_mid"] = cooc[["time_a", "time_b"]].mean(axis=1)
        cell_groups = (
            cooc.groupby("h3_cell")["source_a"].nunique()
            + cooc.groupby("h3_cell")["source_b"].nunique()
        )
        valid_cells = cell_groups[cell_groups >= min_sources].index
        cooc = cooc[cooc["h3_cell"].isin(valid_cells)]

    if source_labels and not cooc.empty:
        cooc["label_a"] = cooc["source_a"].map(
            lambda i: source_labels[i] if i < len(source_labels) else f"source_{i}"
        )
        cooc["label_b"] = cooc["source_b"].map(
            lambda i: source_labels[i] if i < len(source_labels) else f"source_{i}"
        )

    return cooc


def correlation_matrix(
    datasets: list[pd.DataFrame],
    h3_resolution: int = 7,
    metric: str = "jaccard",
    lat_col: str = "latitude",
    lon_col: str = "longitude",
) -> np.ndarray:
    """Compute pairwise spatial similarity between datasets based on H3 cell overlap.

    Args:
        datasets: List of DataFrames.
        h3_resolution: H3 resolution for binning.
        metric: "jaccard" or "overlap".
        lat_col, lon_col: Column names.

    Returns:
        NxN similarity matrix.
    """
    cell_sets = []
    for df in datasets:
        lc = resolve_col(df, lat_col)
        lnc = resolve_col(df, lon_col)
        cells = set(
            h3_lib.latlng_to_cell(lat, lon, h3_resolution)
            for lat, lon in zip(df[lc].values, df[lnc].values)
        )
        cell_sets.append(cells)

    n = len(datasets)
    matrix = np.zeros((n, n))
    for i in range(n):
        for j in range(n):
            if i == j:
                matrix[i, j] = 1.0
            else:
                inter = len(cell_sets[i] & cell_sets[j])
                if metric == "overlap":
                    denom = min(len(cell_sets[i]), len(cell_sets[j]))
                else:  # jaccard
                    denom = len(cell_sets[i] | cell_sets[j])
                matrix[i, j] = inter / denom if denom > 0 else 0.0
    return matrix


def pairwise_cooccurrence(
    df_a: pd.DataFrame,
    df_b: pd.DataFrame,
    h3_resolution: int = 7,
    time_window_seconds: int = 3600,
    lat_col: str = "latitude",
    lon_col: str = "longitude",
    time_col: str = "timestamp",
) -> pd.DataFrame:
    """Find space-time co-occurrences between two datasets.

    Two observations co-occur if they fall in the same H3 cell within
    the time window. Returns the matching pairs.

    Args:
        df_a: First dataset.
        df_b: Second dataset.
        h3_resolution: H3 resolution for spatial binning.
        time_window_seconds: Maximum time difference in seconds.
        lat_col: Latitude column.
        lon_col: Longitude column.
        time_col: Timestamp column.

    Returns:
        DataFrame of co-occurrence pairs with columns from both datasets,
        time_diff_seconds, and h3_cell.
    """
    # Each frame may spell the time column differently (any case); rename it
    # to the requested name so the merge yields ``{time_col}_a``/``_b``.
    df_a = df_a.rename(columns={resolve_col(df_a, time_col): time_col})
    df_b = df_b.rename(columns={resolve_col(df_b, time_col): time_col})
    a = assign_h3_cells(
        df_a.copy(), lat_col=lat_col, lon_col=lon_col, resolution=h3_resolution
    )
    b = assign_h3_cells(
        df_b.copy(), lat_col=lat_col, lon_col=lon_col, resolution=h3_resolution
    )

    a[time_col] = parse_timestamps(a[time_col])
    b[time_col] = parse_timestamps(b[time_col])

    merged = a.merge(b, on="h3_cell", suffixes=("_a", "_b"))

    time_a = merged[f"{time_col}_a"]
    time_b = merged[f"{time_col}_b"]
    time_diff = (time_a - time_b).abs().dt.total_seconds()

    merged["time_diff_seconds"] = time_diff
    return merged[merged["time_diff_seconds"] <= time_window_seconds].reset_index(
        drop=True
    )
