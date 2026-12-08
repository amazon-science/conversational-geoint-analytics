# Hotspot Metrics — Why PEI Replaced FAI, and How Ranking Handles NaN and Ties

`density/metrics.py` scores a predicted density surface against what actually
happened: select the densest cells up to some area budget, then ask how many of
the test events fell inside them. Three decisions in that path are not visible
from the signatures and change what the numbers mean:

1. **PEI replaced FAI**, because both implementations of FAI were extremal at
   chance performance and so ranked a coin-flip model above a perfect one.
2. **Non-finite density raises by default** rather than returning a neutral
   result, which is a deliberate exception to the package's degenerate-data
   convention.
3. **Ties at the top-K boundary contribute pro rata**, because cell order is an
   artefact of grid flattening and must not change a score.

These come from `upstream#727`
and `upstream#745`.

## The metrics, and why two of them

| Metric | Question | Ideal | Bounded? |
|---|---|---|---|
| `hit_rate` | What share of events did the selected cells capture? | 1.0 | [0, 1] |
| `pai` | How many times better than chance is that? | high | no, ceiling is `n_cells / n_top` |
| `pei` | How close is it to the best any cells of that size could do? | 1.0 | [0, 1] |

PAI and PEI are meant to be read together because they fail to be informative in
opposite situations. PAI is unbounded and inflates at small coverage: on a
200-cell grid at 5% coverage its ceiling is 20, so "PAI 8" is not interpretable
without knowing the budget. PEI is bounded by construction — its denominator is the
events held by the busiest cells of the same count, an allocation no model could
beat — so 1.0 means there is no headroom left. A model can post a strong PAI and a
weak PEI when the events are concentrated in far fewer cells than the coverage
budget bought.

PAI's denominator is the area the selection *realised*, `n_top / n_cells`, not the
`coverage` asked for. They coincide only when the grid size divides the coverage
evenly. The selection floors at one cell and truncates otherwise, so on a 10-cell
grid 5% coverage selects one cell — 10% of the area — and the ceiling is 10, not
20. Dividing by the requested value reported 20.0 there, above what the grid
allows, and PAI stopped being comparable across resolutions (`upstream#728`). Under
`on_non_finite="exclude"` the cell count is the surviving one, so the realised
area reflects only the cells that were actually scored.

## Why FAI had to go

`fai` was documented as the "Forecast Accuracy Index", computed as
`|1 - hit_rate/coverage|`, and described as "lower is better". Read the arithmetic
at 20% coverage:

| model quality | hit_rate | PAI | FAI `|1 - hr/cov|` | eval_hu FAI `1 - |hr - cov|` |
|---|---|---|---|---|
| chance | 0.20 | 1.00 | **0.00** ← "best" | **1.00** ← "best" |
| good | 0.70 | 3.50 | 2.50 | 0.50 |
| perfect | 1.00 | 5.00 | 4.00 | 0.20 |

FAI is minimised — its best value under "lower is better" — exactly when the hit
rate equals the area fraction, which is chance. A perfect model scored 4.0 and a
coin flip scored 0.0. `_experiment/eval_hu.py` independently implemented the
additive form `1 - |hit_rate - coverage|` and mirrored the same defect the other
way up, reading 1.0 at chance and falling with skill. Both were presented
alongside PAI/FPI, where higher is better, so the direction was easy to misread
even after reading the formula.

Neither could be corrected into the published definition. Hu et al. (2023) report
a **lower** `abs(1 - FAI)` and a **higher** FPI as simultaneous improvements of
the same model. That is impossible for any quantity that is extremal at chance,
because `abs(1 - FAI)` can only fall as the hit rate approaches the area
fraction, which is precisely where FPI equals 1. So the published FAI must be a
quantity whose ideal genuinely is 1, and it is neither of the two forms in this
package. The paper is paywalled and no citing source restates the formula.

Rather than guess, `pei` uses the efficiency index the same literature pairs with
PAI — the NIJ Real-Time Crime Forecasting Challenge scored submissions on PAI and
PEI — whose ideal is 1 by construction. A consequence worth stating plainly:
figures from this package are no longer comparable to the paper's published FAI
column. FPI/PAI remains directly comparable.

## Non-finite density raises

The package convention is that degenerate data returns a neutral result rather
than raising, so that a caller analysing thousands of cells need not guard every
call. Ranking metrics are a deliberate exception.

`np.argsort` places NaN at the end ascending, so the descending order used for
selection put it **first**. A single NaN cell was chosen as the top hotspot ahead
of every real one, and the metric reported a near-zero score for a model that had
placed the true hotspot correctly — `pai` returned 0.0 where 5.0 was right. A
neutral result would be just as misleading here, because these numbers are used
to compare models and gate releases: the failure mode is not a missing answer but
a confident wrong one. `+inf` is refused for the same reason; it also sorts to the
front, so testing `isnan` alone would not be enough.

`on_non_finite="exclude"` evaluates the finite subset. It drops the events inside
excluded cells from the denominator too, and warns with both counts:

```python
pei(density, counts, coverage=0.2, on_non_finite="exclude")
# RuntimeWarning: Excluded 1 of 5 cells with non-finite density, along with the
# 40 of 50 test events they hold. Coverage is now measured against the 4 cells
# that were scored.
```

Keeping those events would charge the model for cells it never scored. Dropping
them silently would hide the case that matters most — when the events were
concentrated exactly where no prediction existed, the score is meaningless
whatever it says, and only the event count reveals it.

`temporal_discrimination_auc` already refuses NaN by way of scikit-learn.
`log_density_lift` is the one exception: its `> 0` mask drops non-finite values
silently, because the logarithm requires strictly positive input regardless, so
the filtering there is a domain requirement rather than a policy about NaN.

## Ties contribute pro rata

Grid cells arrive in whatever order the surface was flattened in, so a metric
must not depend on that order. `np.argsort` broke equal densities by position,
which means it did. With four equally dense cells straddling a two-cell budget,
shuffling the *same* ten cells moved `hit_rate` between 0.2 and 0.6.

A stable sort is not the fix. It makes the result reproducible for a fixed input
while leaving it position-dependent, so the number still changes when the same
surface is flattened differently.

The tied group spanning the boundary instead contributes the fraction of itself
that fits — the expected capture under a uniform random choice among the tied
cells. In the example above, one of four tied cells fits, so the group
contributes a quarter of its events, and every permutation gives 0.4. Where no
tie straddles the cut this reduces to the exact top-K sum, so ordinary cases are
untouched. PEI needs no equivalent care in its denominator: any K-subset of
equally busy cells sums to the same total.
