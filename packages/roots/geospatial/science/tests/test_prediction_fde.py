"""Tests for the FDE metrics.

FDE is what the paper reports, so it is what replication needs. These pin the two things
that make an endpoint metric easy to get wrong: the off-by-one between a branch's positions
(which include the origin) and the truth list (which does not), and the difference between
scoring the top-ranked branch and scoring the closest of N.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from fangorn.roots.geospatial.science.prediction.metrics import (
    best_of_n_fde,
    fde,
    fde_by_step,
    top1_fde,
)
from fangorn.roots.geospatial.science.spatial.geo import haversine


@dataclass
class FakeBranch:
    """Stand-in for an inference Branch: positions include the origin at index 0."""

    positions: list[tuple[float, float]]


ORIGIN = (56.0, 11.0)
# Truth for steps 1..3, moving north.
TRUTH = [(56.1, 11.0), (56.2, 11.0), (56.3, 11.0)]


class TestFde:
    def test_zero_when_the_branch_lands_on_truth(self):
        branch = [ORIGIN, *TRUTH]
        assert fde(branch, TRUTH, step=3) == pytest.approx(0.0, abs=1e-9)

    def test_measures_the_requested_step_only(self):
        """An endpoint measure: an early error does not affect a later step's score."""
        branch = [ORIGIN, (57.0, 11.0), TRUTH[1], TRUTH[2]]
        assert fde(branch, TRUTH, step=1) > 50
        assert fde(branch, TRUTH, step=3) == pytest.approx(0.0, abs=1e-9)

    def test_matches_a_direct_haversine(self):
        branch = [ORIGIN, (56.15, 11.0), (56.25, 11.0), (56.35, 11.0)]
        expected = haversine(56.35, 11.0, TRUTH[2][0], TRUTH[2][1])
        assert fde(branch, TRUTH, step=3) == pytest.approx(expected)

    def test_alignment_is_offset_by_one(self):
        """positions[k] is scored against truth_positions[k-1], not truth_positions[k]."""
        branch = [ORIGIN, TRUTH[0], TRUTH[1], TRUTH[2]]
        # Step 1 lands exactly on the first truth point.
        assert fde(branch, TRUTH, step=1) == pytest.approx(0.0, abs=1e-9)
        # Had the origin been compared to truth[0], this would be a large error instead.

    def test_nan_when_the_branch_is_too_short(self):
        assert fde([ORIGIN, TRUTH[0]], TRUTH, step=3) != fde(
            [ORIGIN, TRUTH[0]], TRUTH, step=3
        )

    def test_nan_when_truth_is_too_short(self):
        branch = [ORIGIN, *TRUTH]
        assert fde(branch, TRUTH[:1], step=3) != fde(branch, TRUTH[:1], step=3)

    def test_rejects_step_zero(self):
        """Step 0 is the origin, not a prediction."""
        branch = [ORIGIN, *TRUTH]
        assert fde(branch, TRUTH, step=0) != fde(branch, TRUTH, step=0)


class TestBestOfN:
    def test_takes_the_closest_branch(self):
        near = FakeBranch([ORIGIN, *TRUTH])
        far = FakeBranch([ORIGIN, (57.0, 12.0), (57.5, 12.5), (58.0, 13.0)])
        assert best_of_n_fde([far, near], TRUTH, step=3) == pytest.approx(0.0, abs=1e-9)

    def test_is_never_worse_than_top1(self):
        near = FakeBranch([ORIGIN, *TRUTH])
        far = FakeBranch([ORIGIN, (57.0, 12.0), (57.5, 12.5), (58.0, 13.0)])
        branches = [far, near]  # ranked worst-first, deliberately
        assert best_of_n_fde(branches, TRUTH, step=3) <= top1_fde(
            branches, TRUTH, step=3
        )

    def test_infinite_when_no_branch_reaches_the_step(self):
        short = FakeBranch([ORIGIN, TRUTH[0]])
        assert best_of_n_fde([short], TRUTH, step=3) == float("inf")

    def test_ignores_branches_that_are_too_short(self):
        short = FakeBranch([ORIGIN, TRUTH[0]])
        full = FakeBranch([ORIGIN, *TRUTH])
        assert best_of_n_fde([short, full], TRUTH, step=3) == pytest.approx(
            0.0, abs=1e-9
        )


class TestTop1:
    def test_scores_the_first_branch(self):
        """Branches arrive sorted by log-density, so top-1 is branches[0]."""
        first = FakeBranch([ORIGIN, (57.0, 12.0), (57.5, 12.5), (58.0, 13.0)])
        second = FakeBranch([ORIGIN, *TRUTH])
        assert top1_fde([first, second], TRUTH, step=3) == pytest.approx(
            fde(first.positions, TRUTH, step=3)
        )

    def test_nan_without_branches(self):
        assert top1_fde([], TRUTH, step=3) != top1_fde([], TRUTH, step=3)


class TestFdeByStep:
    def test_reports_every_requested_step(self):
        branches = [FakeBranch([ORIGIN, *TRUTH])]
        assert sorted(fde_by_step(branches, TRUTH, (1, 2, 3))) == [1, 2, 3]

    def test_each_entry_carries_top1_and_best_of_n(self):
        branches = [FakeBranch([ORIGIN, *TRUTH])]
        assert set(fde_by_step(branches, TRUTH, (3,))[3]) == {"top1", "best_of_n"}

    def test_omits_steps_no_branch_reaches(self):
        branches = [FakeBranch([ORIGIN, TRUTH[0]])]
        assert list(fde_by_step(branches, TRUTH, (1, 2, 3))) == [1]

    def test_keys_are_step_indices_not_duration_labels(self):
        """Step duration is a property of the transition table, not of the metric."""
        branches = [FakeBranch([ORIGIN, *TRUTH])]
        assert all(isinstance(k, int) for k in fde_by_step(branches, TRUTH, (1, 3)))
