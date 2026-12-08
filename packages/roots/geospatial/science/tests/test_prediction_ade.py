"""Tests for the ADE metrics.

ADE is a full-trajectory measure and is tested apart from FDE because the two answer
different questions: FDE scores one endpoint, ADE averages the whole path, and a prediction
can be good by one and bad by the other.

The property most worth pinning is that best-of-N is **path-level**. Taking the minimum
error at each step independently would describe an oracle that switches branches
mid-trajectory and would report a number no single prediction achieved. It is always at
least as low, so the mistake looks like an improvement.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from fangorn.roots.geospatial.science.prediction.metrics import (
    ade,
    ade_by_step,
    best_of_n_ade,
    fde,
    top1_ade,
)
from fangorn.roots.geospatial.science.spatial.geo import haversine


@dataclass
class FakeBranch:
    """Stand-in for an inference Branch: positions include the origin at index 0."""

    positions: list[tuple[float, float]]


ORIGIN = (56.0, 11.0)
# Truth for steps 1..3, tracking due north in even increments.
TRUTH = [(56.1, 11.0), (56.2, 11.0), (56.3, 11.0)]
PERFECT = [ORIGIN, *TRUTH]


class TestAde:
    def test_zero_for_a_perfect_path(self):
        assert ade(PERFECT, TRUTH) == pytest.approx(0.0, abs=1e-9)

    def test_averages_across_steps(self):
        """One step wrong by d, three steps scored -> d/3."""
        off = haversine(56.15, 11.0, TRUTH[0][0], TRUTH[0][1])
        path = [ORIGIN, (56.15, 11.0), TRUTH[1], TRUTH[2]]
        assert ade(path, TRUTH) == pytest.approx(off / 3)

    def test_penalises_a_detour_that_ends_on_target(self):
        """The distinction from FDE: same endpoint, worse path."""
        detour = [ORIGIN, (56.1, 11.5), (56.2, 11.5), TRUTH[2]]
        assert fde(detour, TRUTH, step=3) == pytest.approx(0.0, abs=1e-9)
        assert ade(detour, TRUTH) > 10

    def test_uses_the_origin_including_convention(self):
        """positions[k] is compared with truth_positions[k-1], as in fde()."""
        # Aligning 1:1 instead would compare the origin against truth[0] and be non-zero.
        assert ade(PERFECT, TRUTH) == pytest.approx(0.0, abs=1e-9)

    def test_steps_limits_the_horizon_averaged_over(self):
        path = [ORIGIN, TRUTH[0], TRUTH[1], (57.0, 11.0)]
        # The bad third step is excluded when only two are requested.
        assert ade(path, TRUTH, steps=2) == pytest.approx(0.0, abs=1e-9)
        assert ade(path, TRUTH, steps=3) > 0

    def test_is_cumulative_not_pointwise(self):
        """ADE at step 3 includes steps 1 and 2, unlike FDE at step 3."""
        path = [ORIGIN, (57.0, 11.0), TRUTH[1], TRUTH[2]]
        assert fde(path, TRUTH, step=3) == pytest.approx(0.0, abs=1e-9)
        assert ade(path, TRUTH, steps=3) > 0

    def test_scores_only_the_steps_both_sequences_support(self):
        short_path = [ORIGIN, TRUTH[0]]
        assert ade(short_path, TRUTH) == pytest.approx(0.0, abs=1e-9)

    def test_nan_when_there_is_nothing_to_score(self):
        """Not 0.0: an empty comparison is unknown accuracy, not perfect accuracy."""
        assert ade([ORIGIN], TRUTH) != ade([ORIGIN], TRUTH)
        assert ade(PERFECT, []) != ade(PERFECT, [])

    def test_requesting_more_steps_than_available_is_nan(self):
        """A two-step average must not be reported under a three-step horizon's name."""
        short_path = [ORIGIN, TRUTH[0], TRUTH[1]]
        assert ade(short_path, TRUTH, steps=3) != ade(short_path, TRUTH, steps=3)
        # steps=None is the way to ask for whatever is available.
        assert ade(short_path, TRUTH, steps=None) == pytest.approx(0.0, abs=1e-9)


class TestTop1Ade:
    def test_scores_the_first_branch(self):
        wandering = FakeBranch([ORIGIN, (56.5, 11.5), (56.6, 11.6), TRUTH[2]])
        clean = FakeBranch(PERFECT)
        assert top1_ade([wandering, clean], TRUTH) == pytest.approx(
            ade(wandering.positions, TRUTH)
        )

    def test_nan_without_branches(self):
        assert top1_ade([], TRUTH) != top1_ade([], TRUTH)


class TestBestOfNAde:
    def test_takes_the_best_whole_path(self):
        clean = FakeBranch(PERFECT)
        wandering = FakeBranch([ORIGIN, (56.5, 11.5), (56.6, 11.6), TRUTH[2]])
        assert best_of_n_ade([wandering, clean], TRUTH) == pytest.approx(0.0, abs=1e-9)

    def test_is_path_level_not_per_step_minimum(self):
        """The critical semantic: no branch-switching mid-trajectory.

        Branch A is exact at step 1 and wrong afterwards; branch B is the reverse. A
        per-step minimum would report ~0 by taking A's step 1 and B's steps 2-3. Neither
        branch achieves that, so best-of-N must return the better of the two whole paths.
        """
        a = FakeBranch([ORIGIN, TRUTH[0], (57.0, 11.0), (57.5, 11.0)])
        b = FakeBranch([ORIGIN, (57.0, 11.0), TRUTH[1], TRUTH[2]])
        result = best_of_n_ade([a, b], TRUTH)

        per_step_oracle = (
            sum(
                min(
                    haversine(br.positions[k][0], br.positions[k][1], *TRUTH[k - 1])
                    for br in (a, b)
                )
                for k in (1, 2, 3)
            )
            / 3
        )
        assert result > per_step_oracle
        assert result == pytest.approx(
            min(ade(a.positions, TRUTH), ade(b.positions, TRUTH))
        )

    def test_is_never_better_than_the_best_branch(self):
        a = FakeBranch([ORIGIN, TRUTH[0], (57.0, 11.0), (57.5, 11.0)])
        b = FakeBranch([ORIGIN, (57.0, 11.0), TRUTH[1], TRUTH[2]])
        assert best_of_n_ade([a, b], TRUTH) >= min(
            ade(a.positions, TRUTH), ade(b.positions, TRUTH)
        )

    def test_is_never_worse_than_top1(self):
        wandering = FakeBranch([ORIGIN, (56.5, 11.5), (56.6, 11.6), TRUTH[2]])
        clean = FakeBranch(PERFECT)
        branches = [wandering, clean]  # ranked worst-first, deliberately
        assert best_of_n_ade(branches, TRUTH) <= top1_ade(branches, TRUTH)

    def test_infinite_when_no_branch_can_be_scored(self):
        assert best_of_n_ade([FakeBranch([ORIGIN])], TRUTH) == float("inf")

    def test_ignores_unscorable_branches(self):
        assert best_of_n_ade(
            [FakeBranch([ORIGIN]), FakeBranch(PERFECT)], TRUTH
        ) == pytest.approx(0.0, abs=1e-9)


class TestAdeByStep:
    def test_reports_every_requested_step(self):
        assert sorted(ade_by_step([FakeBranch(PERFECT)], TRUTH, (1, 2, 3))) == [1, 2, 3]

    def test_each_entry_carries_top1_and_best_of_n(self):
        assert set(ade_by_step([FakeBranch(PERFECT)], TRUTH, (3,))[3]) == {
            "top1",
            "best_of_n",
        }

    def test_entries_are_cumulative(self):
        """Step 3 averages steps 1-3, so a late error raises it above step 1's value."""
        path = [ORIGIN, TRUTH[0], TRUTH[1], (57.0, 11.0)]
        scored = ade_by_step([FakeBranch(path)], TRUTH, (1, 3))
        assert scored[1]["top1"] == pytest.approx(0.0, abs=1e-9)
        assert scored[3]["top1"] > 0

    def test_omits_steps_that_cannot_be_scored(self):
        assert list(
            ade_by_step([FakeBranch([ORIGIN, TRUTH[0]])], TRUTH, (1, 2, 3))
        ) == [1]

    def test_keys_are_step_indices_not_duration_labels(self):
        assert all(
            isinstance(k, int)
            for k in ade_by_step([FakeBranch(PERFECT)], TRUTH, (1, 3))
        )


class TestAdeVersusFde:
    def test_they_agree_when_only_one_step_is_scored(self):
        """With a single step there is nothing to average, so the two coincide."""
        path = [ORIGIN, (56.15, 11.0)]
        assert ade(path, TRUTH, steps=1) == pytest.approx(fde(path, TRUTH, step=1))

    def test_they_disagree_on_a_path_that_recovers(self):
        recovering = [ORIGIN, (57.0, 11.0), (56.8, 11.0), TRUTH[2]]
        assert fde(recovering, TRUTH, step=3) == pytest.approx(0.0, abs=1e-9)
        assert ade(recovering, TRUTH) > 0
