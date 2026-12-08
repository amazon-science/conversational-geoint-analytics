"""Tests for fangorn.roots.geospatial.science.network subpackage."""

import numpy as np
import pandas as pd

from fangorn.roots.geospatial.science.network import (
    flow_asymmetry,
    network_stats,
    od_matrix,
)


class TestODMatrix:
    def test_od_matrix_basic(self):
        visits = pd.DataFrame({
            "track_id": [0, 0, 0, 1, 1],
            "entity_id": ["A", "A", "A", "B", "B"],
            "hotspot_index": [0, 1, 2, 0, 1],
            "visit_order": [0, 1, 2, 0, 1],
        })
        result = od_matrix(visits, n_hotspots=3)
        mat = np.array(result["matrix"])
        assert mat.shape == (3, 3)
        assert mat[0, 1] == 2  # Both A and B go 0→1
        assert mat[1, 2] == 1  # Only A goes 1→2
        assert result["top_routes"][0]["count"] == 2

    def test_od_matrix_empty(self):
        visits = pd.DataFrame(
            columns=["track_id", "entity_id", "hotspot_index", "visit_order"]
        )
        result = od_matrix(visits)
        assert result["matrix"] == []


class TestNetworkStats:
    def test_network_stats_basic(self):
        # 3 nodes with flows: 0→1 (5), 1→0 (2), 0→2 (3), 2→1 (1)
        matrix = np.array([[0, 5, 3], [2, 0, 0], [0, 1, 0]])
        result = network_stats(matrix)
        assert result["n_nodes"] == 3
        assert result["n_edges"] == 4
        assert result["total_flow"] == 11
        assert 0 < result["density"] < 1
        assert result["reciprocity"] > 0  # 0↔1 is bidirectional

    def test_network_stats_with_labels(self):
        matrix = np.array([[0, 1], [1, 0]])
        result = network_stats(matrix, labels=["Port A", "Port B"])
        assert result["nodes"][0]["label"] in ["Port A", "Port B"]

    def test_short_labels_fall_back_per_index(self):
        """A label list shorter than the matrix names the rest by index."""
        # 0→1 (4), 1→2 (2): node 0 out_flow 4, node 2 in_flow 2.
        matrix = np.array([[0, 4, 0], [0, 0, 2], [0, 0, 0]])
        result = network_stats(matrix, labels=["Port A"])
        by_label = {node["label"]: node for node in result["nodes"]}
        assert set(by_label) == {"Port A", "hotspot_1", "hotspot_2"}
        assert by_label["Port A"]["out_flow"] == 4
        assert by_label["hotspot_2"]["in_flow"] == 2

    def test_network_stats_empty(self):
        result = network_stats(np.array([]).reshape(0, 0))
        assert "error" in result


class TestNetworkStatsSelfLoops:
    """Self-loops count as flow but not as network structure (#746).

    A non-zero diagonal is routine rather than exotic: ``od_matrix`` increments
    ``matrix[i][i]`` whenever a track visits the same hotspot twice in a row,
    which is what an anchorage or a port call looks like. The old arithmetic
    counted the diagonal in density's numerator but not its denominator, so the
    reported density left [0, 1] on ordinary data.
    """

    def test_density_stays_within_the_unit_interval_with_a_non_zero_diagonal(self):
        """The ticket's reproduction: density read 2.0, twice its maximum."""
        result = network_stats(np.array([[5, 1], [1, 5]]))

        assert result["density"] == 1.0
        assert 0.0 <= result["density"] <= 1.0

    def test_density_counts_only_edges_between_distinct_nodes(self):
        """Both real edges of two possible, so 1.0 — the self-loops are not
        extra structure, they are the same two nodes dwelling."""
        result = network_stats(np.array([[5, 1], [1, 5]]))

        assert result["n_edges"] == 4  # flow view keeps the self-loops
        assert result["n_self_loops"] == 2
        # density is built on n_edges - n_self_loops over N*(N-1)
        assert result["density"] == (result["n_edges"] - result["n_self_loops"]) / (
            2 * 1
        )

    def test_self_loops_alone_are_not_reciprocity(self):
        """Two self-loops and no inter-node edge reported reciprocity 1.0.

        A self-loop is trivially its own reverse edge, so counting it made a
        graph with no reciprocated pair look perfectly reciprocated.
        """
        result = network_stats(np.array([[5, 0], [0, 5]]))

        assert result["reciprocity"] == 0.0
        assert result["density"] == 0.0
        assert result["n_self_loops"] == 2

    def test_reciprocity_ignores_the_diagonal_when_scoring_one_way_flow(self):
        """One inter-node edge, one-way, so reciprocity is 0.0 — previously the
        two self-loops diluted it to 0.6667."""
        result = network_stats(np.array([[5, 1], [0, 5]]))

        assert result["reciprocity"] == 0.0
        assert result["density"] == 0.5

    def test_a_single_node_with_a_self_loop_has_no_density(self):
        """N == 1 admits no ordered pair of distinct nodes, so density is 0.0
        rather than the 1.0 the old ``or 1`` denominator produced."""
        result = network_stats(np.array([[5]]))

        assert result["density"] == 0.0
        assert result["reciprocity"] == 0.0
        assert result["n_self_loops"] == 1
        assert result["total_flow"] == 5  # the dwell itself is still reported

    def test_a_zero_diagonal_matrix_is_unaffected(self):
        """Nothing moves for data that never had a self-loop, so recorded
        figures from loop-free matrices stay comparable."""
        matrix = np.array([[0, 5, 3], [2, 0, 0], [0, 1, 0]])

        result = network_stats(matrix)

        assert result["n_self_loops"] == 0
        assert result["density"] == round(4 / 6, 4)
        assert result["reciprocity"] == 0.5  # 0->1 and 1->0 of four edges

    def test_bounds_hold_across_random_matrices_with_dense_diagonals(self):
        rng = np.random.default_rng(11)
        for _ in range(50):
            n = int(rng.integers(1, 7))
            m = rng.integers(0, 4, size=(n, n))
            np.fill_diagonal(m, rng.integers(0, 5, size=n))

            result = network_stats(m)

            assert 0.0 <= result["density"] <= 1.0
            assert 0.0 <= result["reciprocity"] <= 1.0

    def test_od_matrix_produces_the_diagonal_this_guards(self):
        """The defect was reachable from ordinary tool input, not just a
        hand-written matrix: a track revisiting a hotspot builds a self-loop.
        """
        visits = pd.DataFrame({
            "track_id": ["t1", "t1", "t1"],
            "hotspot_index": [0, 0, 1],
            "visit_order": [1, 2, 3],
        })

        matrix = np.array(od_matrix(visits, n_hotspots=2)["matrix"])

        assert matrix[0, 0] == 1
        assert network_stats(matrix)["density"] <= 1.0


class TestFlowAsymmetry:
    def test_flow_asymmetry_symmetric(self):
        matrix = np.array([[0, 5], [5, 0]])
        result = flow_asymmetry(matrix)
        assert len(result) == 1
        assert result.iloc[0]["asymmetry"] == 0.0

    def test_flow_asymmetry_one_directional(self):
        matrix = np.array([[0, 10], [0, 0]])
        result = flow_asymmetry(matrix)
        assert len(result) == 1
        assert result.iloc[0]["asymmetry"] == 1.0
