"""Origin-destination flow matrix between hotspots."""

from __future__ import annotations

import numpy as np
import pandas as pd


def od_matrix(
    visits_df: pd.DataFrame,
    n_hotspots: int | None = None,
    hotspot_labels: list[str] | None = None,
) -> dict:
    """Build NxN flow matrix from visit sequences.

    Args:
        visits_df: Output of tag_visits (needs track_id, hotspot_index, visit_order).
        n_hotspots: Total hotspot count (inferred from data if None).
        hotspot_labels: Optional labels.

    Returns:
        Dict with matrix, top_routes, hotspot_stats.
    """
    if visits_df.empty:
        return {"matrix": [], "top_routes": [], "hotspot_stats": []}

    if n_hotspots is None:
        n_hotspots = int(visits_df["hotspot_index"].max()) + 1

    matrix = np.zeros((n_hotspots, n_hotspots), dtype=int)

    for _, grp in visits_df.sort_values("visit_order").groupby("track_id"):
        indices = grp["hotspot_index"].values
        for i in range(len(indices) - 1):
            matrix[indices[i], indices[i + 1]] += 1

    top_routes = []
    for i in range(n_hotspots):
        for j in range(n_hotspots):
            if matrix[i, j] > 0:
                top_routes.append({
                    "origin": int(i),
                    "destination": int(j),
                    "origin_label": hotspot_labels[i]
                    if hotspot_labels and i < len(hotspot_labels)
                    else f"hotspot_{i}",
                    "destination_label": hotspot_labels[j]
                    if hotspot_labels and j < len(hotspot_labels)
                    else f"hotspot_{j}",
                    "count": int(matrix[i, j]),
                })
    top_routes.sort(key=lambda r: r["count"], reverse=True)

    hotspot_stats = []
    for i in range(n_hotspots):
        outbound = int(matrix[i, :].sum())
        inbound = int(matrix[:, i].sum())
        label = (
            hotspot_labels[i]
            if hotspot_labels and i < len(hotspot_labels)
            else f"hotspot_{i}"
        )
        hotspot_stats.append({
            "hotspot_index": i,
            "label": label,
            "inbound": inbound,
            "outbound": outbound,
            "net_flow": outbound - inbound,
        })

    return {
        "matrix": matrix.tolist(),
        "top_routes": top_routes,
        "hotspot_stats": hotspot_stats,
    }
