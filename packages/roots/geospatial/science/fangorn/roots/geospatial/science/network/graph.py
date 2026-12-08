"""Network statistics from an OD flow matrix."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd


def network_stats(
    matrix: np.ndarray, labels: list[str] | None = None
) -> dict[str, Any]:
    """Compute graph metrics from an origin-destination flow matrix.

    An edge exists wherever ``matrix[i][j] > 0``. Non-zero diagonal entries are
    self-loops — an entity leaving a hotspot and returning to the same one, which
    is routine for anchorages and port calls. They are **counted** in
    ``n_edges``, ``total_flow`` and the per-node degree and flow figures, because
    that dwell is real, and **excluded** from ``density``, ``reciprocity``,
    ``betweenness`` and ``clustering``, which describe the network between
    distinct nodes. ``n_self_loops`` is reported so the two views reconcile.

    Args:
        matrix: NxN integer flow matrix (matrix[i][j] = trips from i to j).
        labels: Optional node labels; defaults to ``hotspot_{i}``.

    Returns:
        On failure, a single-key dict ``{"error": str}`` returned in band rather
        than raised. The only failure is an empty matrix (zero rows), giving
        ``{"error": "empty matrix"}``; callers must check for ``error`` before
        reading any metric. Note that non-square input is not validated.

        On success, a dict with:

        - ``n_nodes`` (int): N, the number of rows in the matrix.
        - ``n_edges`` (int): Count of ordered pairs with non-zero flow,
          including self-loops.
        - ``n_self_loops`` (int): How many of those edges are self-loops, i.e.
          non-zero diagonal entries. ``n_edges - n_self_loops`` is the
          inter-node edge count that ``density`` and ``reciprocity`` are built
          on.
        - ``total_flow`` (int): Sum of every matrix entry, in trips.
        - ``density`` (float in [0, 1], 4 dp): Inter-node edges over the
          possible ordered pairs of distinct nodes,
          ``(n_edges - n_self_loops) / (N * (N - 1))``. Self-loops are excluded
          from both sides; counting them in the numerator alone put density
          above 1.0, outside the definition. ``0.0`` when N < 2, where no
          pair of distinct nodes exists.
        - ``reciprocity`` (float in [0, 1], 4 dp): Fraction of inter-node edges
          whose reverse edge also carries flow. Self-loops are excluded — one is
          trivially its own reverse, so including them reported perfect
          reciprocity for a matrix with no inter-node edge at all.
          ``0.0`` when there are no inter-node edges.
        - ``nodes`` (list[dict]): One entry per node, sorted by descending
          ``betweenness``, so position in this list is *not* the node index —
          use ``label`` to identify a node. Each entry has:

          - ``label`` (str): Node label.
          - ``out_degree`` / ``in_degree`` (int): Number of distinct
            destinations / origins with non-zero flow, counting a self-loop.
          - ``out_flow`` / ``in_flow`` (int): Total trips leaving / entering the
            node (row / column sum, truncated to int).
          - ``net_flow`` (int): ``out_flow - in_flow``; positive means a net
            source of trips, negative a net sink.
          - ``betweenness`` (float, 4 dp): Fraction of ordered node pairs whose
            shortest path passes through this node, normalised by
            ``(N - 1) * (N - 2)`` (``1`` when N < 3). Path cost is
            ``-log(flow / total_flow)`` per edge, so heavier flows are
            "shorter". One shortest path is kept per pair — ties are not split,
            unlike the usual Brandes definition — so values are approximate and
            normally in [0, 1].
          - ``clustering`` (float, 4 dp): Weighted clustering coefficient after
            Barrat et al., adapted to directed flow by symmetrising weights
            (``m[i][j] + m[j][i]``) and using the node's combined in+out
            strength. ``0.0`` for a node with fewer than two distinct
            neighbours, with no connected neighbour pair, or with zero
            strength; larger values mean the node's neighbours are more
            interconnected and carry more flow. Typically in [0, 1].
    """
    m = np.asarray(matrix, dtype=float)
    n = m.shape[0]
    if n == 0:
        return {"error": "empty matrix"}

    # Fall back per index, like od_matrix: a short list must not IndexError.
    given = labels or []
    labels = [given[i] if i < len(given) else f"hotspot_{i}" for i in range(n)]

    adj = (m > 0).astype(float)
    total_flow = float(m.sum())

    out_degree = adj.sum(axis=1)
    in_degree = adj.sum(axis=0)
    out_strength = m.sum(axis=1)
    in_strength = m.sum(axis=0)

    # Betweenness via Floyd-Warshall on -log(flow/total) distances
    with np.errstate(divide="ignore"):
        dist = np.where(m > 0, -np.log(m / max(total_flow, 1)), np.inf)
    np.fill_diagonal(dist, 0)
    nxt = np.full((n, n), -1, dtype=int)
    for i in range(n):
        for j in range(n):
            if dist[i, j] < np.inf:
                nxt[i, j] = j
    for k in range(n):
        for i in range(n):
            for j in range(n):
                if dist[i, k] + dist[k, j] < dist[i, j]:
                    dist[i, j] = dist[i, k] + dist[k, j]
                    nxt[i, j] = nxt[i, k]

    betweenness = np.zeros(n)
    for i in range(n):
        for j in range(n):
            if i == j or nxt[i, j] < 0:
                continue
            k = nxt[i, j]
            while k != j:
                betweenness[k] += 1
                k = nxt[k, j]
    denom = max((n - 1) * (n - 2), 1)
    betweenness_norm = betweenness / denom

    # Clustering coefficient (weighted, Barrat et al.)
    clustering = np.zeros(n)
    for i in range(n):
        neighbors = np.where(adj[i] + adj[:, i] > 0)[0]
        neighbors = neighbors[neighbors != i]
        ki = len(neighbors)
        if ki < 2:
            continue
        si = out_strength[i] + in_strength[i]
        tri = 0.0
        for j in neighbors:
            for h in neighbors:
                if j != h and (adj[j, h] + adj[h, j]) > 0:
                    tri += (m[i, j] + m[j, i] + m[i, h] + m[h, i]) / 2
        clustering[i] = tri / (si * (ki - 1)) if si > 0 else 0

    # Density and reciprocity describe the network *between distinct* nodes, so
    # both exclude the diagonal. The numerator used to count self-loops while the
    # denominator excluded them, so a returning vessel pushed density above 1.0 —
    # outside the definition. Reciprocity was inflated the same way: a
    # self-loop is its own reverse edge, so a matrix of nothing but self-loops
    # reported perfect reciprocity with no inter-node edge at all. Excluding here
    # also matches what the rest of this function already does — ``clustering``
    # drops self-neighbours and ``betweenness`` zeroes the diagonal before the
    # path search, so these two were the outliers.
    edges = m > 0
    off_diagonal = ~np.eye(n, dtype=bool)
    n_self_loops = int(np.count_nonzero(np.diag(edges)))
    n_inter_node_edges = int(np.count_nonzero(edges & off_diagonal))

    possible_edges = n * (n - 1)
    density = n_inter_node_edges / possible_edges if possible_edges else 0.0
    n_mutual = int(np.count_nonzero(edges & edges.T & off_diagonal))
    reciprocity = n_mutual / n_inter_node_edges if n_inter_node_edges else 0.0

    nodes = []
    for i in range(n):
        nodes.append({
            "label": labels[i],
            "out_degree": int(out_degree[i]),
            "in_degree": int(in_degree[i]),
            "out_flow": int(out_strength[i]),
            "in_flow": int(in_strength[i]),
            "net_flow": int(out_strength[i] - in_strength[i]),
            "betweenness": round(float(betweenness_norm[i]), 4),
            "clustering": round(float(clustering[i]), 4),
        })
    nodes.sort(key=lambda x: x["betweenness"], reverse=True)

    return {
        "n_nodes": n,
        "n_edges": int(adj.sum()),
        "n_self_loops": n_self_loops,
        "total_flow": int(total_flow),
        "density": round(density, 4),
        "reciprocity": round(reciprocity, 4),
        "nodes": nodes,
    }


def flow_asymmetry(matrix: np.ndarray) -> pd.DataFrame:
    """Per-edge flow asymmetry: |A→B - B→A| / (A→B + B→A).

    Args:
        matrix: NxN flow matrix (matrix[i][j] = trips from i to j).

    Returns:
        DataFrame with one row per unordered node pair ``i < j`` that carries
        flow in at least one direction; pairs with no flow and the diagonal are
        omitted, so the frame is empty for an empty or all-zero matrix. Columns:

        - ``origin`` (int): Node index ``i`` — an index, not a label.
        - ``destination`` (int): Node index ``j``.
        - ``forward`` (int): Trips from ``i`` to ``j``.
        - ``reverse`` (int): Trips from ``j`` to ``i``.
        - ``asymmetry`` (float in [0, 1], 4 dp): 0 when the two directions carry
          equal flow, 1 when all flow is one-way.
    """
    m = np.asarray(matrix, dtype=float)
    n = m.shape[0]
    records = []
    for i in range(n):
        for j in range(i + 1, n):
            fwd, rev = m[i, j], m[j, i]
            if fwd + rev > 0:
                records.append({
                    "origin": i,
                    "destination": j,
                    "forward": int(fwd),
                    "reverse": int(rev),
                    "asymmetry": round(float(abs(fwd - rev) / (fwd + rev)), 4),
                })
    return pd.DataFrame(records)
