"""Tests for fangorn.roots.geospatial.science.density.metrics evaluation scores.

These are pure array functions with exact analytic values, so every assertion
here pins a closed-form result or a structural invariant (identity between
``pai`` and ``hit_rate``, monotonicity in coverage, antisymmetry of the log
lift) rather than a smoke-test "it returned something".
"""

import warnings

import numpy as np
import pytest

from fangorn.roots.geospatial.science.density.metrics import (
    hit_rate,
    log_density_lift,
    pai,
    pei,
    temporal_discrimination_auc,
)


def _descending_density(n_cells: int) -> np.ndarray:
    """Build a density whose rank order is exactly cell index order.

    Args:
        n_cells: Number of cells.

    Returns:
        Array where cell 0 has the highest density and cell n-1 the lowest,
        so the top-K selection is deterministically cells ``0..K-1``.
    """
    return np.arange(n_cells, 0, -1, dtype=float)


class TestMetricDefaults:
    """The default coverage and the top-K rule are part of the contract.

    Every other test in this file passes ``coverage`` explicitly, so a changed
    default would go unnoticed even though callers relying on it would silently
    switch to a different area fraction. Likewise the selection uses ``int()``
    truncation with a floor of one cell, which decides how many cells a given
    coverage actually selects.
    """

    def test_pei_default_coverage_is_twenty_percent(self):
        import inspect

        from fangorn.roots.geospatial.science.density.metrics import pei

        assert inspect.signature(pei).parameters["coverage"].default == 0.20

    def test_pai_default_coverage_is_five_percent(self):
        import inspect

        from fangorn.roots.geospatial.science.density.metrics import pai

        assert inspect.signature(pai).parameters["coverage"].default == 0.05

    def test_top_k_truncates_rather_than_rounds(self):
        """19 cells at 10% must select 1 cell, not 2 — ``int()`` floors.

        The difference is only observable when the second-ranked cell holds
        events, so the counts are arranged to split them across the top two
        cells: truncation captures half the events, rounding would capture all
        of them and double the reported PAI.
        """
        n_cells = 19
        coverage = 0.10
        density = np.arange(float(n_cells))[::-1]
        counts = np.zeros(n_cells)
        counts[0] = 5.0
        counts[1] = 5.0

        # int(19 * 0.10) == 1 -> only cell 0 selected -> hit_rate 0.5, over the
        # 1/19 of the area that one cell actually spends (#728).
        assert pai(density, counts, coverage=coverage) == pytest.approx(0.5 / (1 / 19))
        assert hit_rate(density, counts, coverage=coverage) == pytest.approx(0.5)


class TestHitRate:
    def test_all_events_in_top_cells_gives_hit_rate_one(self):
        """Every event inside the selected top-K cells captures the whole mass."""
        density = _descending_density(10)
        test_counts = np.array([50, 30, 20, 0, 0, 0, 0, 0, 0, 0])
        # coverage 0.3 -> n_top = 3, which is exactly where all events sit.
        assert hit_rate(density, test_counts, coverage=0.3) == 1.0

    def test_no_events_in_top_cells_gives_hit_rate_zero(self):
        """Events entirely outside the top-K cells capture nothing."""
        density = _descending_density(10)
        test_counts = np.array([0, 0, 0, 0, 0, 0, 0, 10, 20, 30])
        assert hit_rate(density, test_counts, coverage=0.3) == 0.0

    def test_hit_rate_equals_captured_count_fraction(self):
        """Hit rate is the plain fraction of event mass in the top-K cells."""
        density = _descending_density(10)
        test_counts = np.array([4, 4, 4, 4, 4, 4, 4, 4, 4, 4])
        # coverage 0.2 -> n_top = 2 -> 8 of 40 events captured.
        np.testing.assert_allclose(
            hit_rate(density, test_counts, coverage=0.2), 0.2, rtol=1e-12
        )

    def test_empty_test_period_returns_zero(self):
        """With no test events there is no mass to capture, so the score is 0."""
        density = _descending_density(10)
        assert hit_rate(density, np.zeros(10, dtype=int), coverage=0.2) == 0.0

    def test_coverage_below_one_cell_selects_a_single_cell(self):
        """n_top is floored at 1 so a tiny coverage never selects zero cells."""
        density = _descending_density(10)
        test_counts = np.array([7, 0, 0, 0, 0, 0, 0, 0, 0, 3])
        # 10 * 0.001 truncates to 0 cells; the floor keeps the single best cell.
        np.testing.assert_allclose(
            hit_rate(density, test_counts, coverage=0.001), 0.7, rtol=1e-12
        )

    def test_hit_rate_is_non_decreasing_in_coverage(self):
        """Widening the selected area can only capture more event mass."""
        rng = np.random.default_rng(7)
        density = rng.uniform(0.0, 1.0, 500)
        test_counts = rng.poisson(4, 500)
        rates = [
            hit_rate(density, test_counts, coverage=c)
            for c in (0.02, 0.05, 0.1, 0.25, 0.5, 1.0)
        ]
        assert rates == sorted(rates)
        assert rates[-1] == pytest.approx(1.0)

    def test_hit_rate_stays_within_unit_interval(self):
        """The score is a mass fraction, so it is bounded by 0 and 1."""
        rng = np.random.default_rng(11)
        density = rng.normal(0.0, 1.0, 200)
        test_counts = rng.poisson(2, 200)
        for coverage in (0.05, 0.2, 0.75):
            value = hit_rate(density, test_counts, coverage=coverage)
            assert 0.0 <= value <= 1.0


class TestPai:
    def test_pai_equals_hit_rate_over_realised_coverage(self):
        """PAI is the hit rate normalised by the area the selection spent.

        300 cells divides 5%, 10% and 40% evenly, so realised and requested
        coverage agree here and the two readings coincide. The cases where they
        diverge are covered below.
        """
        rng = np.random.default_rng(3)
        density = rng.uniform(0.0, 1.0, 300)
        test_counts = rng.poisson(3, 300)
        for coverage in (0.05, 0.1, 0.4):
            assert int(300 * coverage) == 300 * coverage
            np.testing.assert_allclose(
                pai(density, test_counts, coverage=coverage),
                hit_rate(density, test_counts, coverage=coverage) / coverage,
                rtol=1e-12,
            )

    def test_the_one_cell_floor_does_not_inflate_pai(self):
        """A coverage too small to buy a cell still gets charged for the one it
        takes.

        10 cells at 5% cannot select half a cell, so the floor selects one — 10%
        of the area. Dividing by the requested 0.05 reported 20.0, twice the
        ceiling actually available, and the overstatement grew as the grid got
        coarser, so PAI was not comparable across resolutions (#728).
        """
        density = np.arange(10.0)[::-1]
        counts = np.zeros(10)
        counts[0] = 10.0

        assert pai(density, counts, coverage=0.05) == pytest.approx(10.0)
        # 1/realised is the ceiling a perfect forecast can attain, and it does.
        assert hit_rate(density, counts, coverage=0.05) == pytest.approx(1.0)

    def test_truncation_does_not_understate_pai(self):
        """The error runs the other way when ``int()`` truncates downward.

        20 cells at 12% buys 2 cells, not 2.4 — 10% of the area. Dividing by the
        requested 0.12 understated PAI, so the direction of the #728 discrepancy
        depends on whether the floor or the truncation dominates.
        """
        density = np.arange(20.0)[::-1]
        counts = np.zeros(20)
        counts[:2] = 5.0

        assert pai(density, counts, coverage=0.12) == pytest.approx(1.0 / 0.10)

    def test_pai_reaches_inverse_realised_coverage_when_all_events_are_captured(self):
        """A perfect forecast attains the maximum possible PAI, ``n_cells/n_top``.

        20 cells at 20% selects exactly 4, so the realised area equals the
        requested and the ceiling is the familiar ``1/coverage``. That equality is
        the special case, not the rule (#728) — see the floor and truncation tests
        above for grids where it does not hold.
        """
        density = _descending_density(20)
        test_counts = np.zeros(20, dtype=int)
        test_counts[:4] = 25  # all mass in the top 20% of cells
        np.testing.assert_allclose(
            pai(density, test_counts, coverage=0.2), 20 / 4, rtol=1e-12
        )

    def test_empty_test_period_returns_zero(self):
        """No test events means the index is undefined and reported as 0."""
        density = _descending_density(20)
        assert pai(density, np.zeros(20, dtype=int), coverage=0.2) == 0.0

    def test_inverted_forecast_scores_below_one(self):
        """Ranking cells backwards concentrates events outside the hotspots."""
        counts = np.array([0, 0, 0, 0, 0, 5, 10, 15, 20, 25])
        density = _descending_density(10)
        assert pai(density, counts, coverage=0.2) < 1.0
        # Reversing the density to match the counts beats random.
        assert pai(density[::-1], counts, coverage=0.2) > 1.0


class TestPei:
    """PEI replaces FAI, which was extremal at chance performance (#727, #745).

    FAI computed ``|1 - hit_rate/coverage|`` and was described as "lower is
    better", so its best value fell exactly at chance; ``_experiment/eval_hu.py``
    used ``1 - |hit_rate - coverage|`` and mirrored the defect. PEI divides what
    the selected cells captured by what the busiest cells of that size held, so
    1.0 is the best achievable allocation and skill raises it.
    """

    def test_selecting_the_busiest_cells_scores_one(self):
        """Nothing could have done better with the same area."""
        density = _descending_density(10)
        test_counts = np.array([10, 10, 0, 0, 0, 0, 0, 0, 0, 0])

        # Coverage 0.2 selects cells 0 and 1, which hold every event.
        assert pei(density, test_counts, coverage=0.2) == 1.0

    def test_missing_the_busiest_cells_scores_below_one(self):
        """Same hit rate accounting, but now measured against the achievable."""
        density = _descending_density(10)
        # The events sit in the two *least* dense cells, so the ranking misses.
        test_counts = np.array([0, 0, 0, 0, 0, 0, 0, 0, 10, 10])

        assert pei(density, test_counts, coverage=0.2) == 0.0

    def test_a_flat_forecast_captures_only_its_area_share(self):
        density = np.full(10, 3.0)
        test_counts = np.array([10, 10, 0, 0, 0, 0, 0, 0, 0, 0])

        # Every cell ties, so 2 of 10 cells' worth of a 20-event total is 4,
        # against the 20 the two busiest cells hold.
        assert pei(density, test_counts, coverage=0.2) == pytest.approx(0.2)

    def test_skill_never_scores_worse_than_chance(self):
        """The property FAI violated, asserted directly (#745 AC).

        A density that matches where the events actually are must not score below
        a uniform one that carries no information.
        """
        rng = np.random.default_rng(11)
        test_counts = rng.poisson(3, 300).astype(float)
        informed = test_counts + rng.normal(0, 0.25, 300)
        chance = np.full(300, 1.0)

        for coverage in (0.05, 0.2, 0.5):
            assert pei(informed, test_counts, coverage=coverage) >= pei(
                chance, test_counts, coverage=coverage
            )

    def test_pei_stays_within_the_unit_interval(self):
        """Bounded above, unlike PAI, because the benchmark is achievable."""
        rng = np.random.default_rng(5)
        density = rng.uniform(0.0, 1.0, 400)
        test_counts = rng.poisson(3, 400).astype(float)

        for coverage in (0.05, 0.2, 0.6):
            value = pei(density, test_counts, coverage=coverage)
            assert 0.0 <= value <= 1.0

    def test_zero_coverage_returns_zero(self):
        """No area selected, so nothing was captured."""
        density = _descending_density(10)
        assert pei(density, np.full(10, 2), coverage=0.0) == 0.0

    def test_no_events_returns_zero_rather_than_dividing_by_zero(self):
        """With nothing to capture, no allocation is better than another."""
        density = _descending_density(10)
        assert pei(density, np.zeros(10), coverage=0.2) == 0.0

    def test_pei_and_pai_disagree_when_events_are_concentrated(self):
        """Why both are reported: they answer different questions.

        All 20 events sit in one cell while coverage buys four. PAI reports 5.0,
        its ceiling here — 20 cells over the 4 selected, which coincides with
        1/coverage because the division is exact — and that reads as flawless.
        PEI reports 1.0 too — but the pair is only informative because PEI is
        bounded: a PAI of 5.0 at 5% coverage would mean something very different.
        """
        density = _descending_density(20)
        test_counts = np.zeros(20)
        test_counts[0] = 20

        assert pai(density, test_counts, coverage=0.2) == 5.0
        assert pei(density, test_counts, coverage=0.2) == 1.0


class TestTemporalDiscriminationAuc:
    def test_inverted_separation_scores_zero(self):
        """Scoring troughs strictly above peaks is perfectly wrong: AUC 0."""
        peak = np.array([1.0, 2.0, 3.0])
        trough = np.array([8.0, 9.0, 10.0])
        assert temporal_discrimination_auc(peak, trough) == 0.0

    def test_known_pairwise_ranking_gives_expected_auc(self):
        """AUC equals the fraction of peak/trough pairs ranked correctly."""
        peak = np.array([3.0, 1.0])
        trough = np.array([2.0, 0.0])
        # Correct pairs: 3>2, 3>0, 1>0. Incorrect: 1<2. -> 3/4
        np.testing.assert_allclose(
            temporal_discrimination_auc(peak, trough), 0.75, rtol=1e-12
        )

    def test_constant_scores_return_chance_level(self):
        """A KDE that assigns one density everywhere cannot discriminate."""
        peak = np.full(5, 2.5)
        trough = np.full(5, 2.5)
        assert temporal_discrimination_auc(peak, trough) == 0.5

    def test_single_class_input_returns_chance_level(self):
        """With no trough observations there is no contrast to measure."""
        peak = np.array([1.0, 2.0, 3.0])
        assert temporal_discrimination_auc(peak, np.array([])) == 0.5

    def test_swapping_groups_reflects_auc_about_one_half(self):
        """AUC(peak, trough) + AUC(trough, peak) == 1 for distinct scores."""
        rng = np.random.default_rng(13)
        peak = rng.normal(1.0, 1.0, 60)
        trough = rng.normal(0.0, 1.0, 60)
        forward = temporal_discrimination_auc(peak, trough)
        reverse = temporal_discrimination_auc(trough, peak)
        np.testing.assert_allclose(forward + reverse, 1.0, rtol=1e-12)


class TestLogDensityLift:
    def test_uniform_multiplicative_gain_returns_its_log(self):
        """Scaling every density by e^k yields a mean log lift of exactly k."""
        spatial = np.array([0.5, 1.0, 2.0, 4.0])
        with_temporal = spatial * np.exp(0.5)
        np.testing.assert_allclose(
            log_density_lift(with_temporal, spatial), 0.5, rtol=1e-12
        )

    def test_swapping_arguments_negates_the_lift(self):
        """The metric is a mean log-ratio, so reversing the ratio negates it."""
        rng = np.random.default_rng(17)
        spatial = rng.uniform(0.1, 5.0, 50)
        with_temporal = rng.uniform(0.1, 5.0, 50)
        forward = log_density_lift(with_temporal, spatial)
        reverse = log_density_lift(spatial, with_temporal)
        np.testing.assert_allclose(forward, -reverse, rtol=1e-12)

    def test_identical_scores_give_zero_lift(self):
        """Adding no temporal information leaves the density unchanged."""
        scores = np.array([0.2, 1.5, 3.0])
        assert log_density_lift(scores, scores) == 0.0

    def test_non_positive_entries_are_excluded_from_the_mean(self):
        """Zero-density points carry no log-ratio and must not skew the mean."""
        spatial = np.array([1.0, 1.0, 1.0])
        with_temporal = np.array([np.e, 0.0, np.e**3])
        # Only entries 0 and 2 are valid -> mean(log([e, e^3])) == mean([1, 3]).
        np.testing.assert_allclose(
            log_density_lift(with_temporal, spatial), 2.0, rtol=1e-12
        )

    def test_no_positive_pairs_returns_zero(self):
        """With no jointly positive point the lift is undefined and reported 0."""
        spatial = np.array([0.0, 0.0, 1.0])
        with_temporal = np.array([1.0, 2.0, 0.0])
        assert log_density_lift(with_temporal, spatial) == 0.0


class TestNonFiniteDensity:
    """Non-finite density must not be ranked (#727).

    ``np.argsort`` sends NaN to the end ascending, so the descending order used
    for hotspot selection put it *first*: the NaN cell was chosen as the top
    hotspot ahead of every real one, and the metric reported a near-zero score
    for a model that had in fact placed the true hotspot correctly.

    The three ranking metrics now refuse it by default, so a caller cannot
    receive that number at all, and ``on_non_finite="exclude"`` is the explicit
    way to evaluate the finite subset.
    """

    # The ticket's reproduction: all events in cell 3, the true hotspot, with a
    # NaN in cell 2. Correct PAI at 20% coverage is 5.0; the old code said 0.0.
    DENSITY = np.array([1.0, 2.0, np.nan, 3.0, 0.5])
    COUNTS = np.array([0, 0, 0, 10, 0])

    @pytest.mark.parametrize("metric", [pai, hit_rate, pei])
    def test_every_ranking_metric_refuses_non_finite_density(self, metric):
        """All three share one helper, so they cannot diverge on this."""
        with pytest.raises(ValueError, match="non-finite"):
            metric(self.DENSITY, self.COUNTS, 0.2)

    @pytest.mark.parametrize("metric", [pai, hit_rate, pei])
    def test_positive_infinity_is_refused_as_well(self, metric):
        """+inf also sorts to the front, so isnan alone would not be enough."""
        density = np.array([1.0, 2.0, np.inf, 3.0, 0.5])
        with pytest.raises(ValueError, match="non-finite"):
            metric(density, self.COUNTS, 0.2)

    def test_the_error_names_the_counts_and_the_way_out(self):
        with pytest.raises(ValueError) as exc:
            pai(self.DENSITY, self.COUNTS, 0.2)

        message = str(exc.value)
        assert "1 non-finite value(s) of 5" in message
        assert 'on_non_finite="exclude"' in message

    def test_excluding_gives_the_answer_the_finite_cells_imply(self):
        """4.0, not the 0.0 the NaN-first ranking produced.

        Four cells survive the screen and 20% of four buys one, so the realised
        area is 25% and a perfect capture attains 4.0 — its ceiling. Dividing by
        the requested 0.20 reported 5.0, above what the scored subset could
        possibly reach (#728).
        """
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            assert pai(self.DENSITY, self.COUNTS, 0.2, on_non_finite="exclude") == 4.0

    def test_excluding_warns_with_the_cell_and_event_counts(self):
        """Events inside dropped cells leave the denominator, so say how many.

        Keeping them would charge the model for cells it never scored; dropping
        them silently would hide that the events were concentrated exactly where
        no prediction existed. The count is what lets a caller tell the metric is
        meaningless — here 40 of 50 events sat in the unscored cell.
        """
        counts = np.array([0, 0, 40, 10, 0])

        with pytest.warns(RuntimeWarning, match="40 of 50 test events"):
            value = hit_rate(self.DENSITY, counts, 0.2, on_non_finite="exclude")

        assert value == 1.0

    def test_all_cells_non_finite_reports_no_skill_rather_than_indexing_empty(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            assert (
                pai(np.full(5, np.nan), self.COUNTS, 0.2, on_non_finite="exclude")
                == 0.0
            )

    def test_an_unknown_policy_is_rejected_naming_the_valid_ones(self):
        with pytest.raises(ValueError, match="raise, exclude"):
            pai(np.arange(5.0), self.COUNTS, 0.2, on_non_finite="ignore")

    def test_misaligned_arrays_are_rejected_rather_than_mis_indexed(self):
        with pytest.raises(ValueError, match="aligned per cell"):
            hit_rate(np.arange(5.0), np.arange(4.0), 0.2)

    def test_finite_density_is_unaffected_by_the_guard(self):
        density = _descending_density(20)
        counts = np.zeros(20)
        counts[0] = 10
        assert hit_rate(density, counts, 0.2) == 1.0


class TestDensityTies:
    """Cell order is an artefact of grid flattening, so it must not change a score.

    When equal densities straddle the top-K boundary, ``argsort`` picked winners
    by position: shuffling the same cells moved ``hit_rate`` between 0.2 and 0.6.
    The tied group now contributes pro rata — the expected share under a uniform
    random choice among the tied cells — which is invariant to ordering.
    """

    # One cell above the cut, then four tied cells spanning it, two of which hold
    # all the events. Coverage 0.2 of 10 cells selects 2, so one of the four tied
    # cells fits: the group contributes a quarter of its 40 events.
    DENSITY = np.array([9.0, 5.0, 5.0, 5.0, 5.0, 1.0, 1.0, 1.0, 1.0, 1.0])
    COUNTS = np.array([10, 0, 0, 20, 20, 0, 0, 0, 0, 0])

    def test_a_boundary_tie_gives_the_same_answer_under_any_permutation(self):
        rng = np.random.default_rng(0)
        values = set()
        for _ in range(200):
            order = rng.permutation(len(self.DENSITY))
            values.add(
                round(hit_rate(self.DENSITY[order], self.COUNTS[order], 0.2), 12)
            )

        assert values == {0.4}, f"ordering changed the result: {sorted(values)}"

    def test_the_tied_group_contributes_its_share_not_all_or_nothing(self):
        """(10 whole + a quarter of 40) / 50 == 0.4, between the 0.2 and 0.6 extremes."""
        assert hit_rate(self.DENSITY, self.COUNTS, 0.2) == pytest.approx(0.4)

    def test_pai_inherits_the_same_invariance(self):
        rng = np.random.default_rng(1)
        values = set()
        for _ in range(100):
            order = rng.permutation(len(self.DENSITY))
            values.add(round(pai(self.DENSITY[order], self.COUNTS[order], 0.2), 12))

        assert len(values) == 1

    def test_no_tie_at_the_boundary_is_an_exact_top_k_sum(self):
        """The pro-rata path must not perturb the ordinary case."""
        density = _descending_density(10)
        counts = np.array([5, 5, 1, 1, 1, 1, 1, 1, 1, 1])

        # Top 2 of 10 are cells 0 and 1, holding 10 of 18 events.
        assert hit_rate(density, counts, 0.2) == pytest.approx(10 / 18)

    def test_every_cell_tied_spreads_events_by_area_share(self):
        """A flat density has no hotspots, so top-K captures its area share."""
        density = np.full(10, 3.0)
        counts = np.arange(10, dtype=float)

        assert hit_rate(density, counts, 0.2) == pytest.approx(0.2)
