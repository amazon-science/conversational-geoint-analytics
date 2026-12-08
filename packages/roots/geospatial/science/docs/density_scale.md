# Choosing a Bandwidth and a Peak Separation for the Scale You Are Analysing

Both numbers that control the density pipeline are **scale-relative**, and neither
can be chosen in absolute kilometres without knowing the extent of the analysis.
Getting this wrong made `FindHotspots` return zero hotspots on a harbour scene
containing three obvious clusters (`upstream#761`).

This is also the fourth acceptance criterion of `upstream#682`, which asked for guidance on
bandwidth and separation versus analysis extent, and specifically that
`adaptive=True` does not substitute for choosing a bandwidth.

## The two numbers

| Number | What it controls | Where it comes from |
|---|---|---|
| `bandwidth_km` | How far each observation's influence spreads | `analyze_spatial` derives `5 * nn_median_km` |
| `min_distance_km` | How far apart two peaks must be to count as separate hotspots | `find_hotspots` derives 5% of the grid width when not given |

## Read the bandwidth against the extent, never in absolute terms

A 10 km bandwidth is unremarkable across a coastline and catastrophic across a
harbour, where it covers about a third of the scene and smooths every berth into
one blob. `analyze_spatial` reports `extent_km` — the diagonal of the data's
bounding box — for exactly this comparison.

As a rough orientation, on the fixtures used to develop this the derived bandwidth
lands near 1% of the extent:

| scene | extent | derived bandwidth |
|---|---|---|
| harbour | 13 km | 0.11 km |
| regional coastline | 565 km | 2.55 km |

## `bandwidth_clamped` distinguishes advice from measurement

`analyze_spatial` returns three related fields:

- `bandwidth_km_derived` — `5 * nn_median_km`, what your data implies.
- `bandwidth_km` — that value after bounds are applied.
- `bandwidth_clamped` — whether a bound changed it.

When `bandwidth_clamped` is true, `bandwidth_km` is a constant rather than a
measurement of your data, and it should not be used without a look at
`bandwidth_km_derived`.

This exists because the old lower bound of 10 km silently won on every harbour-scale
dataset. Nearest-neighbour spacing there is tens of metres, so `5 * nn_median_km`
came to 0.26 km and 10.0 was returned — 38x more smoothing than the data implied,
with nothing in the result saying so, while `BuildKDE`'s own description tells
agents to use this value. A caller doing exactly the right thing got silently wrong
advice.

What remains at the bottom is a degeneracy guard, not a preference: when every
observation is a duplicate, `5 * nn_median_km` is zero, which is not a usable
bandwidth. The 200 km ceiling is retained. Both bounds now announce themselves.
The constants `5`, the guard fraction and `200` are unsourced — see `upstream#744`.

### The floor was not protecting against under-smoothing

The obvious worry about removing a floor is the other direction: `nn_median` is a
*local* spacing measure driven by the densest cluster, so a berth full of
near-identical pings could in principle produce a bandwidth too small for the
scene. Measured across six seeds on a scene with one very dense berth plus two
looser clusters, that does not happen — and reinstating an extent-relative floor
makes the result strictly worse:

| lower bound | clusters found (truth = 3) |
|---|---|
| guard only | 3, 3, 1, 2, 6, 5 |
| `extent * 0.005` | 1, 1, 1, 2, 1, 2 |
| `extent * 0.01` | 1, 1, 1, 1, 1, 1 |

The instability in the first row is real but is **not** a bandwidth problem — see
"When only the densest cluster is returned" below.

## Peak separation is a property of the extent, not of kilometres

`min_distance_km` is converted to grid cells, so the same kilometre figure means
completely different things at different scales. The old fixed default of 30 km
was:

- 7 cells on a 110-cell regional grid — sensible;
- 170 cells on a 110-cell harbour grid — wider than the grid, so peak detection
  had nothing left to search and returned no peaks at all. With no peaks there is
  no basin to contour, which is the mechanism behind the "1 degenerate blob
  (obs=0, no usable boundary)" symptom reported in `upstream#682`.

Omitting `min_distance_km` derives 5% of the grid width instead. That fraction was
chosen to reproduce the old default at the scale where it worked — 25.9 km on a
564 km scene — while giving 1.1 km on an 18 km scene.

### Separation no longer decides what is searched

`find_hotspots` used to pass the separation to `peak_local_max` as `min_distance`
alone, and skimage defaults `exclude_border` to that same number. One knob
therefore set both "how far apart must peaks be" and "how wide a border cannot
contain a peak". The coupling was perverse: asking for stricter separation, a
legitimate analytic choice, progressively blinded more of the map.

`exclude_border=False` is now passed explicitly. A peak at the edge of the
analysed extent is ordinary — a terminal at a harbour mouth, an anchorage at the
edge of the requested AOI — and the extent is the caller's own data, not a natural
boundary. Separation still merges nearby peaks; it no longer decides where
detection is allowed to look.

## `adaptive=True` scales around the bandwidth you give it

`adaptive` is not a way to avoid choosing a bandwidth. Its pilot radius **is** the
bandwidth passed to `SpatialKernel`, and per-observation bandwidths are clamped to
a factor of `clamp_factor` (default 4) around it. So it amplifies a suitable
choice and cannot recover an unsuitable one. Measured on a 43 km harbour scene of two tight terminals plus a diffuse anchorage:

| `bandwidth_km` passed | adaptive | resulting per-observation bandwidth |
|---|---|---|
| 10.0 (the old clamped advice) | False | 10.0 flat |
| 10.0 | True | min 8.21, median 8.50, **max 40.0** km |
| 0.2633 (what the data implied) | True | min 0.11, median 0.17, max 1.05 km |

The maximum of exactly 40.0 is `10.0 * clamp_factor`, which is the bound rather
than anything measured from the data.

With the clamped bandwidth, adaptive barely shrinks and mostly *expands*. The
reason is structural: with a 10 km pilot radius on a 43 km scene almost every point
has thousands of neighbours, so the neighbour counts are near-uniform and the local
density correction is about 1. Adaptive is blind to structure it has already
smoothed over. It is scale-*relative*, not scale-*finding*.

Note also that `find_hotspots` never sees a kernel. It segments a density surface
handed to it, so `adaptive` cannot affect peak detection except through the shape
of that surface.

## When only the densest cluster is returned

`min_peak_fraction` (default 0.05) rejects peaks below 5% of the global maximum
density. This exists to drop near-zero peaks such as transiting pings lingering at
a route waypoint, which the prominence gate cannot catch.

It has a consequence worth knowing: when one cluster is far denser than the rest —
a berth with thousands of pings alongside a diffuse anchorage — the others can fall
below 5% of *its* peak and be rejected wholesale. On a synthetic scene of that
shape the recovered cluster count varied between 1 and 6 across noise seeds purely
through this gate. Lower `min_peak_fraction` to recover diffuse clusters alongside
tight ones. This is the mechanism `upstream#682` is about, and it is independent of the two
scale defects above.

## Related

- Issue `upstream#761` — the two scale defects fixed here
- Issue `upstream#682` — diffuse-but-persistent clusters; its fourth criterion is this document
- Issue `upstream#744` — the unsourced constants
- `signal.py` — `analyze_spatial`
- `density/hotspots.py` — `find_hotspots`, `_DEFAULT_SEPARATION_FRACTION`
- `kde/kernels.py` — `SpatialKernel`, the adaptive bandwidth law

