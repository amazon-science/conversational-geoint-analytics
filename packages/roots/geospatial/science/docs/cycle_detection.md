# Cycle Detection — Detrending, the Flat-Input Guard, Gapped Coverage, and Directional Reversal

`analyze_periodicity` in `signal.py` detects dominant periods in
a regularly-sampled series via FFT. Two pre-processing decisions in that function
need justification, because neither is visible from its signature and both change
what the function reports:

1. The series is **detrended** before the transform.
2. A series whose detrended residual is **indistinguishable from round-off** is
   rejected outright, and the threshold for that judgement is a tuned constant.

The guard exists because of `upstream#717`.
It is reached in production through `AnalyzeSignal(dimension="periodicity")` and
`DetectCycles`, and via `analyze_cell_periodicity` for per-H3-cell analysis.

## Why detrend

An FFT decomposes a series into periodic components, and it assumes what is left
after the mean is removed is periodic. A non-zero mean or a monotonic trend is
neither — but both still have to be expressed somewhere in the spectrum, so they
land in the lowest-frequency bins. Left in place, a mild upward drift dominates
the power spectrum and buries whatever real cycles exist.

`analyze_periodicity` therefore removes a polynomial trend first, with the degree
controlled by `detrend_order`:

| `detrend_order` | Method | Removes |
|---|---|---|
| `1` (default) | `scipy.signal.detrend(type="linear")` | mean and linear slope |
| any other value | `np.polyfit` / `np.polyval` of that degree | mean, slope, and curvature |

The zero-frequency bin is discarded after the transform (`freqs[1:]`) as well,
since detrending has already made it meaningless.

Detrending is also what makes the flat-input problem possible, so the guard below
is a direct consequence of this step rather than an unrelated safety check.

## The failure that motivated the guard

Before the guard, a series with no variation whatsoever reported confident,
"statistically significant" cycles. The reported count depended on the length of
the input, which is why it survived casual testing:

| Input | Reported periods | Top result |
|---|---|---|
| `np.full(50, 4.0)` | 6 | 150.0 h at 0.780 power fraction |
| `np.full(60, 4.0)` | 8 | 180.0 h at 0.669 power fraction |
| `np.full(64, 5.0)` | 0 | — |
| `np.full(100, 4.0)` | 7 | 300.0 h at 0.549 power fraction |
| `np.full(240, 7.0)` | 7 | 720.0 h at 0.525 power fraction |

The mechanism has two steps:

1. **Detrending a constant does not yield exactly zero.** It yields floating-point
   residue of order `1e-16`, because the fitted trend is computed in finite
   precision and subtracted from a value it cannot represent exactly.
2. **Normalising by total power rescales that residue into O(1).** The function
   reports `power_frac = power / total_power`. When every entry of `power` is pure
   round-off, `total_power` is round-off too, and the ratio is not small — the
   round-off is measured against itself. Fractions of 0.5 to 0.8 comfortably
   cleared the default `power_threshold` of 0.01.

The old guard was an exact-equality test:

```python
if total_power == 0:  # never true for a constant series
    return _empty_periodicity()
```

An exact-zero test is the one value the quantity never takes. It fired for
`np.zeros(64)` — where the residue really is exactly zero, because subtracting a
zero trend from zero data is exact — which is why an all-zero test passed while
constants stayed broken.

The consequence was fabricated cycles with plausible-looking power fractions for
any quiet or saturated region, and it propagated: `analyze_cell_periodicity`
counted a flat cell as having cycles, inflating `cycle_coverage`.

## The guard

A series is treated as flat when its detrended residual is no larger than the
round-off floor of a double-precision series of that magnitude:

```python
_FLAT_RESIDUAL_ULPS = 32.0


def _is_flat(raw, detrended):
    scale = float(np.max(np.abs(raw)))
    residual_rms = float(np.sqrt(np.mean(detrended**2)))
    return residual_rms <= _FLAT_RESIDUAL_ULPS * np.finfo(float).eps * scale
```

Each part carries weight:

- **`residual_rms`** — root-mean-square, not a sum, so the measure does not grow
  with the length of the input and one threshold works at every `n`.
- **`np.max(np.abs(raw))`** — the scale reference. The round-off left by
  detrending is proportional to the magnitude of the values being detrended, so
  a *relative* comparison is the only kind that can hold across magnitudes. A
  fixed absolute threshold would have to be simultaneously above the `1e-4`
  residue of a constant `1e12` series and below any real signal in a series of
  values near `1e-6` — there is no such number.
- **`np.finfo(float).eps`** — double-precision epsilon, `2.22e-16`. Expressing
  the threshold as a multiple of it makes the unit "ulps of the input magnitude"
  and ties the constant to the arithmetic rather than to a dataset.

The guard runs immediately after detrending and before the FFT, so it is
independent of the `min_period_hours` / `max_period_hours` band filter.

### Why the residual, and not the raw input's variation

`upstream#717`
suggested two options: compare `total_power` against the scale of the input, or
test whether `np.ptp(values)` is within tolerance of zero. A `ptp` test on the
**raw** input is simpler and would have fixed the reported symptom, but it checks
the wrong series.

A pure linear ramp has a large `ptp`, so it passes any raw-variation test — yet
detrending removes a ramp *completely*, leaving exactly the same round-off as a
constant. Before the guard:

| Input | Reported periods |
|---|---|
| `np.arange(50)` | 12 |
| `np.arange(60)` | 16 |
| `np.arange(240)` | 34 |
| `100 + 3 * np.arange(60)` | 18 |

Testing the post-detrend residual covers both cases with one condition, because
it asks the question that actually matters: *after removing the trend, is there
anything left?* Both a constant and a pure ramp answer no.

## Choosing 32 ulps

The threshold is a cut on **relative amplitude**, and it is worth being precise
about that, because an earlier version of this section claimed something weaker
and wrong: that degenerate and genuine inputs form two empirically separated
populations with an empty gap between them. They do not. Sampled widely enough
the two overlap, and no threshold separates them. What follows is the actual
justification.

### The degenerate side is arithmetic round-off

Swept over lengths 4 to 10 000, magnitudes `1e-6` to `1e12` including negatives,
and both detrend orders, the residual left by an input carrying no signal is:

| Input family | Residual RMS (ulps of input magnitude) |
|---|---|
| Constant | ≤ 7.14 |
| Pure linear ramp | ≤ 7.85 |

Both have a *post-detrend relative amplitude of exactly zero* — there is no
variation left to measure — so what remains is purely the round-off of computing
and subtracting the trend. That is why the figure is a small multiple of eps and
barely moves with length or magnitude.

### The genuine side follows a formula, not a distribution

For a sinusoid of amplitude `a` on a series of magnitude `b`, detrending removes
the offset and leaves the sinusoid, whose RMS is `a / sqrt(2)`. Expressed in ulps
of the magnitude:

```
residual_ulps  ~=  (1 / sqrt(2)) * (a / b) / eps  =  0.707 * r / eps
```

where `r = a / b` is the relative amplitude. This predicts measurement to two
significant figures across five orders of magnitude of offset and four of
amplitude:

| Offset | Amplitude | Relative amplitude `r` | Measured (ulps) | Predicted (ulps) |
|---|---|---|---|---|
| 4 | 1 | 2.0 × 10⁻¹ | 6.37 × 10¹⁴ | 6.37 × 10¹⁴ |
| 10³ | 10⁻² | 1.0 × 10⁻⁵ | 3.18 × 10¹⁰ | 3.18 × 10¹⁰ |
| 10⁶ | 10⁻⁶ | 1.0 × 10⁻¹² | 3.18 × 10³ | 3.18 × 10³ |
| 10⁹ | 10⁻⁴ | 1.0 × 10⁻¹³ | 3.18 × 10² | 3.18 × 10² |
| 10¹² | 10⁻² | 1.0 × 10⁻¹⁴ | 3.20 × 10¹ | 3.18 × 10¹ |

So the residual carries no information about whether the input is "a real signal".
It reports relative amplitude and nothing else. A faint cycle on a large offset
and a constant series are not two populations; they are two points on one
continuum, and the guard chooses where on that continuum to stop believing the
variation.

### Where the cut lands

Inverting the formula turns the threshold into a statement about data rather than
about ulps:

| Quantity | Value |
|---|---|
| Guard threshold | 32 ulps |
| Equivalent relative amplitude | `32 * eps / 0.707` ≈ **1.0 × 10⁻¹⁴** |
| Machine epsilon | 2.2 × 10⁻¹⁶ |
| Headroom above representability | ≈ 45× |

A signal is discarded only when its variation is within roughly 45× of the point
where a double cannot hold that variation at all — where the cycle occupies the
last one or two significant digits of the stored values. Above that cut,
detection is unaffected.

Why not tighter or looser:

- **Lower (8 or 16 ulps)** leaves 1–2× margin over the 7.85 round-off ceiling.
  Round-off is stochastic and the sweep is not exhaustive, so a 2× margin invites
  the original bug back at some untested length or magnitude.
- **Higher (256 ulps)** moves the cut to a relative amplitude of `8e-14` for no
  benefit; the round-off ceiling does not require it.

The asymmetry is deliberate. A missed cycle at the edge of representability is a
quiet false negative on data that could not support the conclusion anyway. A
fabricated cycle at a 0.67 power fraction is a confident false positive that
propagates into `cycle_coverage` and downstream scoring.

### Known limitations

Two cases are reported as flat despite carrying signal. Both are consequences of
the analysis above rather than surprises.

**1. Relative amplitude below ~1e-14.** Unavoidable, and not really a threshold
choice: at `r` near eps the variation is not reliably represented in the input
array, so no guard placed anywhere could distinguish it from round-off. A cut has
to exist somewhere in that region.

**2. Over-parameterised detrending on very short series.** A separate effect,
which lowers the residual *below* what relative amplitude predicts because the
fit absorbs real signal:

| Input | Residual (ulps) |
|---|---|
| `1e9 + 1e-4 * sin(...)`, `n = 4`, `detrend_order = 2` | 8.86 |
| `1e9 + 1e-4 * sin(...)`, `n = 5`, `detrend_order = 2` | 8.97 |

A degree-2 polynomial has three free parameters; fitting it through 4 points
leaves one residual degree of freedom, so it legitimately absorbs nearly all the
variation. At the 3 h default stride a 24 h cycle spans 8 samples, so these
series hold less than one full period — no method can responsibly report a 24 h
cycle from half of one. `detrend_order` defaults to 1 and no caller in the
repository overrides it, so reaching this requires opting in explicitly.

At ordinary magnitudes neither limitation is close: `4.0 + 1.0 * sin(...)` scores
above `1e13` ulps even at `n = 4`, twelve orders clear of the guard.

## Reproducing the measurement

```python
import numpy as np
from scipy.signal import detrend as scipy_detrend

EPS = np.finfo(float).eps


def residual_ulps(raw, order=1):
    """Residual RMS after detrending, in ulps of the input magnitude."""
    if order == 1:
        detrended = scipy_detrend(raw, type="linear")
    else:
        x = np.arange(len(raw), dtype=float)
        detrended = raw - np.polyval(np.polyfit(x, raw, order), x)
    scale = float(np.max(np.abs(raw)))
    if scale == 0.0:
        return 0.0
    return float(np.sqrt(np.mean(detrended**2))) / (EPS * scale)


# Degenerate: must land below _FLAT_RESIDUAL_ULPS
print(
    max(
        residual_ulps(np.full(n, v), o)
        for n in (4, 50, 60, 64, 240, 2048, 10000)
        for v in (1e-6, 4.0, 1e6, 1e12)
        for o in (1, 2)
    )
)  # ~6.5

# Real signal: must land above it
hours = np.arange(240, dtype=float) * 3.0
print(residual_ulps(4.0 + np.sin(2 * np.pi * hours / 24.0)))  # ~6.4e14
```

This abbreviated sweep peaks at about 6.5 ulps; the 7.14 ceiling in the table
above comes from the full sweep, which adds more magnitudes, negative values and
additional lengths.

To check the relative-amplitude relation that sets where the cut lands:

```python
hours = np.arange(240, dtype=float) * 3.0
for b, a in [(4.0, 1.0), (1e3, 1e-2), (1e6, 1e-6), (1e9, 1e-4), (1e12, 1e-2)]:
    raw = b + a * np.sin(2 * np.pi * hours / 24.0)
    r = a / float(np.max(np.abs(raw)))
    print(
        f"r={r:.1e}  measured={residual_ulps(raw):.2e}  predicted={0.707 * r / EPS:.2e}"
    )

# The threshold expressed as data rather than ulps
print(32 * EPS / 0.707)  # ~1.0e-14 relative amplitude
```

## What the tests pin

In `tests/test_signal.py`:

| Test | Property |
|---|---|
| `test_constant_series_reports_zero_periods_at_every_length` | The reported bug: zero periods at `n = 50, 60, 64`, the lengths that previously disagreed |
| `test_flat_guard_holds_across_orders_of_magnitude` | The guard is scale-relative — holds for `1e-6` through `1e12` and negatives |
| `test_constant_series_reports_zero_periods_under_polynomial_detrend` | The `detrend_order = 2` path leaves its own round-off and is also guarded |
| `test_pure_linear_ramp_reports_zero_periods` | The sibling case a raw-`ptp` check would have missed |
| `test_faint_cycle_on_a_large_offset_survives_the_flat_guard` | The guard from the other side: a `1e-4` amplitude on a `1e9` offset is still detected, so the tolerance cannot be widened unnoticed |
| `test_all_zero_series_reports_zero_periods` | The exactly-zero case, where the residue genuinely is zero |
| `test_period_band_excluding_every_frequency_reports_zero_periods` | The surviving `total_power` check, whose only remaining job is a band that excludes every frequency |

The last two matter for more than coverage. `test_all_zero_series_...` used to be
the test that exercised the `total_power` branch; once the flat guard catches
all-zero input earlier, that branch is only reachable through an empty period
band, so it needs a test of its own.

## Gapped coverage and the Lomb-Scargle path

A third decision, added for `upstream#718`:
`analyze_periodicity` chooses between two spectral estimators depending on
whether the series was fully observed.

### The failure

The FFT treats consecutive array entries as consecutive in time. A kinematics
frame contains only the bins where observations exist, so with duty-cycled or
daylight-only coverage the time axis stops corresponding to elapsed time. A true
24h speed cycle observed only between 06:00 and 18:00 at `stride_hours=3`
reported:

```
period_hours: 12.0   power_fraction: 0.749   pvalue: 0.005
```

12.0h is the four surviving bins per day times the 3h stride — the period
contracts by the coverage factor, and the permutation test calls it significant.
Confidently wrong, which is the worse failure mode.

### Why not fill the gaps

The obvious fix is to reindex onto the regular grid the way the *activity* path
does, and it does not work. Measured on that fixture:

| approach | reported period | p-value |
|---|---|---|
| compressed, no reindex | 12.0h | 0.005 |
| reindex + zero fill | 24.6h | 0.27 |
| reindex + linear interpolation | 23.4h | 0.4 |
| reindex + mean fill | 12.0h | 0.23 |
| Lomb-Scargle over the real times | **24.0h** | 0.005 |

Zero-filling is right for *counts* — an absent bin genuinely is zero activity —
which is why `detect_cell_cycles` does it. It is wrong for kinematics: speed 0
means a stationary entity, so filling gaps invents a fleet that stops every
night, and the invented rhythm sits at exactly the coverage period. It also
turns a false positive into a false negative, reporting a real daily rhythm at
p=0.27.

So the two paths share the *grid sizing* (`regular_grid_coverage`) and
deliberately do not share the fill.

### Two choices inside the estimator

Both were made against measurement, and both had a plausible alternative that
produces the original wrong answer.

**Frequency resolution is oversampled, not the FFT's grid.** Reusing
`rfftfreq` looked attractive for comparability between the paths. For a 20-day
record it contains 12.0h exactly and 24.0h not at all, so the true cycle cannot
be reported and the alias wins — reproducing the defect. The grid is instead
spaced `1 / (5 * baseline)`.

**The ceiling is the Nyquist limit of the observed spacing, not the nominal
stride.** A series thinned to every other bin has a real spacing of two strides.
Evaluating up to `1 / (2 * stride)` let the 8h alias of the 24h cycle win at
power 0.992.

### What cannot be recovered, and is disclosed instead

Sampling that repeats on a cycle of its own cannot separate a period from its
aliases. Observations confined to a six-hour daily window fit a 24h cycle and its
8h alias equally well; no estimator can choose. Two guards apply:

- A candidate whose samples occupy fewer than three of six phase bins is dropped.
  The Lomb-Scargle model fits `a*cos + b*sin + c` — three free parameters — so
  such a fit is exact whatever the data holds, and its power would outrank every
  genuine cycle. This is what makes once-per-day sampling report nothing.
- `alias_ambiguity` reports the runner-up peak's power over the winner's. Near 0
  the period is well resolved; near 1 the reported period is one of several the
  sampling cannot distinguish.

The ambiguity is reported rather than gated because the two cases do not
separate cleanly: the correct daylight-06-18 answer scores 0.87 and the
unresolvable 09-15 case scores 0.99. A threshold between them would be fitted to
these two fixtures rather than derived, so the number is surfaced and the choice
left to the reader.

Candidate estimators that were tried and rejected: the **spectral window** (the
periodogram of the sampling pattern alone) is not a usable discriminator here —
it reads 0.851 at the *correct* peak and 0.000 at the wrong one, so gating on it
would invert the verdict.

### Measured behaviour

| coverage | n | estimator | reported period | alias_ambiguity |
|---|---|---|---|---|
| complete | 160 | fft | 24.00h | n/a |
| 06:00-18:00 | 80 | lomb_scargle | 23.97h | 0.87 |
| every other bin | 80 | lomb_scargle | 23.94h | 0.01 |
| weekdays only | 120 | lomb_scargle | 24.10h | 0.15 |
| 09:00-15:00 | 40 | lomb_scargle | 6.01h | 0.99 (unresolvable) |
| one bin per day | 20 | lomb_scargle | none reported | n/a |

A fully observed series takes the FFT path whether or not `sample_times` is
supplied, so nothing that never had gaps changes.

### The limitation worth knowing

The permutation test shuffles values against fixed times, so significance is
judged against the actual sampling pattern. That is the right null for asking
"is this cycle real given when I looked", but it does not protect against
aliasing: a spurious alias is destroyed by shuffling just as a real cycle is, so
the 09:00-15:00 case above reports p=0.005 for its 6h alias. `alias_ambiguity`
is the field that catches it; the p-value is not.

## Reversal of travel direction

`compute_cell_axial_reversal` in `cells.py` produces the series behind
`DetectCycles(signal="bearing_reversal")`. It answers "does traffic here
periodically turn round?" — the tidal-strait pattern where everything runs north
for six hours and south for the next six. It exists because
`upstream#760`
asked for a capability that had been advertised as `bearing_dir` and never
implemented; that map entry fell through to the speed series and answered a
heading question with speed, so it was withdrawn in
`upstream#720`.

### Why the existing bearing signals cannot answer it

`bearing` reads first-order concentration (R1) and `bearing_bidir` reads
second-order axial alignment (R2). Both measure how *organised* traffic is, and
both are invariant to which way it is going — through a clean reversal the traffic
stays exactly as organised as it was, so both series are flat. Measured on a
0°↔180° reversal with a 12 h period:

| signal | detected |
|---|---|
| `bearing_reversal` | **12.0 h, power 1.00** |
| `bearing` | 96 h, power 0.05 (spurious) |
| `bearing_bidir` | 96 h, power 0.05 (spurious) |
| `speed` | no cycle |

### Why not FFT the mean bearing

Because the series is circular, a plain FFT conflates the *size* of a heading
change with its *numeric* jump. Measured on a 12-bin cycle:

| series | true heading change | FFT of `mean_bearing` | axial projection |
|---|---|---|---|
| 0° ↔ 180° — a real reversal | 180° | T=6.6 h, power 0.05 — garbage | **T=12.0 h, power 1.00** |
| 350° ↔ 10° — a wobble across north | 20° | **T=12.0 h, power 1.00 — false positive** | power 0.07 — rejected |

The wobble outscores the genuine reversal, exactly inverted from the truth. The
real reversal degrades further than the raw 180° swing suggests because
`mean_bearing` is taken mod 360, so traffic centred on north oscillates
numerically between ~358 and ~2 and the series carries that noise on top of the
swing.

`np.unwrap` does not rescue it, and is worth understanding before reaching for
it: it splits on jumps strictly greater than π, and a 180° reversal is exactly π,
so it leaves the real reversal untouched *and* the wobble inflated. It happens to
be harmless here rather than helpful.

### The projection

Each cell gets one axial reference — the observation-weighted second-order
circular mean over the whole window, which is the corridor line and is the same
whichever way traffic currently runs. A per-bin axis would track the traffic and
flatten the alternation being measured. Each bin's mean heading vector is then
projected onto it:

```
projection = cos_mean · cos(axis) + sin_mean · sin(axis)
           = bearing_R · cos(mean_bearing − axis)
```

so the series sits near +1 while traffic runs one way along the corridor and near
−1 while it runs the other, and a reversal is a square wave that FFT or
Lomb-Scargle reads directly.

Projecting the mean **vector** rather than the mean **angle** weights each bin by
its own directional coherence for free. A bin whose traffic straddles the turn —
both directions present at once, `bearing_R` near zero — contributes about nothing
instead of an arbitrary mean angle. Measured with every other bin straddling, the
angle form reports power 0.92 and the vector form 1.00.

The projection's **sign is arbitrary**. An axial mean is a line, not a direction,
so `axis` and `axis + 180°` are equally valid and flip the whole series.
Periodogram power is invariant under a global sign flip, so the detected period is
unaffected — but which end of the corridor is "outbound" is not recoverable, and
is therefore not reported.

### Why the gate is R1, not R2

`upstream#760` proposed excluding cells whose `bearing_R2` is near zero, on the grounds that
the axis is then arbitrary. That gate is wrong, and it would have silently
discarded real reversals.

For traffic alternating between two headings Δ apart, pooled R2 is approximately
*concentration × |cos Δ|*. It therefore approaches zero **both** when the cell has
no axis at all and when the two headings are near 90° apart — which is where
reversals begin:

| case | pooled R2 | mean R1 | amplitude | is it a reversal? |
|---|---|---|---|---|
| uniform bearings | 0.017 | 0.14 | 0.18 | no — nothing to reverse |
| 0° ↔ 90° | 0.003 | 0.99 | 0.10 | no — a turn, axis undefined |
| **0° ↔ 95°** | **0.081** | 0.99 | 0.75 | **yes** |
| 0° ↔ 110° | 0.326 | 0.99 | 0.83 | yes |
| 0° ↔ 180° | 0.962 | 0.99 | 0.99 | yes |

Any R2 threshold that excludes the first row also excludes the third. R2 is
corrupted by the very reversal it would be gating. Mean per-bin `bearing_R` asks
the right question — "does this cell have a direction at all?" — and separates the
cases 0.14 against 0.99.

The null level of `bearing_R` falls as roughly 1/√n in the observations per bin, so
a cell with very few observations per bin is harder to distinguish from
undirected. `n_obs` is returned per bin so a caller can judge.

### Why amplitude is reported

`power_fraction` is a share of in-band spectral power, so it saturates near 1.00
for *any* clean square wave regardless of how small the swing is. At exactly
Δ = 90° the doubled angles cancel, the axis is genuinely arbitrary, and the
projection carries only jitter — yet `power_fraction` still reads 0.96. Amplitude
is what separates that case:

| Δ | 0° | 20° | 45° | 70° | 85° | 90° | 95° | 110° | 135° | 160° | 180° |
|---|---|---|---|---|---|---|---|---|---|---|---|
| amplitude | 0.00 | 0.01 | 0.01 | 0.02 | 0.02 | 0.10 | 0.75 | 0.83 | 0.92 | 0.98 | 0.99 |
| scored | no | no | no | no | no | no | **yes** | yes | yes | yes | yes |

The step lands at Δ > 90° and the response is monotonic above it. That threshold
is the **definition** rather than a tuned constant: a reversal is when the
along-corridor component changes sign, and that happens precisely when the heading
change exceeds 90°. Amplitude is reported so a caller can tell a full about-turn
(1.0) from a partial one, which power can never express. It is half the 5th-to-95th
percentile spread rather than min-to-max, so one outlier bin cannot set it.

Because Δ = 90° is the crossover, a cell alternating between exactly perpendicular
headings is not scored. That is a real pattern the signal cannot see, and it is
excluded rather than reported with an arbitrary sign.

### What the tests pin

`tests/test_cells_reversal.py` asserts the reversal is detected and the wobble is
not, that the two exclusion reasons are distinguished, that the response is
monotonic above 90° and gated below it, and that the sign flip does not change the
detected period. `packages/roots/geospatial/tests/spatial_analytics/test_patterns_tools.py` asserts the same
at the tool boundary, and that `bearing`, `bearing_bidir`, `speed` and `activity`
are unchanged by the addition.

## Related

- Issue `upstream#717` — the flat-input defect
- Issue `upstream#718` — the sparse-coverage defect
- Issue `upstream#720` — the withdrawn `bearing_dir` signal
- Issue `upstream#760` — reversal of travel direction
- `signal.py` — `analyze_periodicity`, `_is_flat`, `analyze_cell_periodicity`
- `cells.py` — `compute_cell_axial_reversal`
