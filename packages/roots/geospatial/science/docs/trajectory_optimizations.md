# Trajectory Prediction — Batch Optimizations

Performance optimizations applied to the trajectory prediction pipeline,
targeting the `batch_lookup` / `predict_beam_batch` / `detect_route_deviations`
hot path.

Benchmarked on a 2000-transition table with 15 km bandwidth (representative of
production workloads).

## Summary of changes

| # | Optimization | Where | Speedup |
|---|---|---|---|
| 1 | Batched BallTree `query_radius` | `SpatialKernel.batch_weights` | amortizes tree traversal |
| 2 | Vectorized spatial kernel (concat→kernel→split) | `SpatialKernel.batch_weights` | included in row 3 |
| 3 | Vectorized product-kernel weighting (flat array + `np.repeat`) | `TransitionTable.batch_lookup` | 1.7x (lookup layer) |
| 4 | Inline von Mises (replace `scipy.stats.vonmises.pdf`) | `TransitionTable.lookup` / `batch_lookup` | 1.47x serial lookup |
| 5 | Pre-computed `curr_cog_rad` at table build time | `TransitionTable.build` | eliminates `np.deg2rad` per call |
| 6 | Transition table LRU cache (30 min TTL, 4 entries) | `fangorn/roots/geospatial/spatial_analytics/tools/trajectory.py` | avoids rebuild on repeated calls |
| 7 | `_smooth_step_batch` — vectorized candidate smoothing | `inference.py` | 1.8x reduction in smooth_step time |
| 8 | `predict_beam_batch` — batched beam search | `inference.py` | 2.2x end-to-end |

## Total improvement vs original code

Comparing the current optimized batch path against the original serial-only
baseline (before any optimizations in this branch):

| Operation | Original serial | Current batch | Total speedup |
|---|---|---|---|
| 100 × lookup | 18.2 ms | 7.2 ms | **2.5x** |
| 50 × predict_beam | 214.0 ms | 81.5 ms | **2.6x** |

The serial path itself also improved (inline von Mises benefits both paths):

| Operation | Original serial | Current serial | Speedup |
|---|---|---|---|
| lookup() per call | 0.182 ms | 0.124 ms | **1.47x** |
| predict_beam() per call | 4.279 ms | 3.422 ms | **1.25x** |

## Detailed breakdown

### 1–3. Vectorized `batch_lookup` (concat/flat pattern)

**Problem:** The original `batch_lookup` iterated over each query in a Python
loop, calling per-query kernel functions (`VonMisesKernel`,
`_gaussian_weights`, `_cyclic_gaussian_weights`) that each allocated small NumPy
arrays.

**Solution:** Concatenate all ragged BallTree results into flat 1-D arrays.
Expand per-query values (bearing, speed, hour, dow) to match neighbor counts
using `np.repeat`. Apply all kernel multiplications in single vectorized passes
over the entire flat array. Use `np.add.reduceat` for per-query normalization.

**Benchmark (batch_lookup vs N × serial lookup):**

| N queries | Serial | Batch (vectorized) | Speedup |
|---|---|---|---|
| 10 | 1.24 ms | 0.82 ms | 1.5x |
| 50 | 6.28 ms | 3.69 ms | 1.7x |
| 100 | 12.43 ms | 7.23 ms | 1.7x |
| 200 | 24.71 ms | 14.38 ms | 1.7x |
| 500 | 62.28 ms | 40.29 ms | 1.5x |

### 4–5. Inline von Mises + pre-computed `curr_cog_rad`

**Problem:** `scipy.stats.vonmises.pdf(x, kappa)` goes through the generic
`rv_continuous` dispatch: input validation, NaN checks, loc/scale handling,
range wrapping, and computes the full normalization `1/(2π·I₀(κ))`.

**Justification for removal:** We normalize all product-kernel weights to sum=1
immediately after computation. Any constant multiplicative factor (like
`1/(2π·I₀(κ))`) cancels during normalization. The only quantity that matters
for ranking neighbors is the relative magnitude `exp(κ·cos(Δθ))`.

**Replacement:**
```python
# Before (scipy dispatch overhead + runtime deg2rad)
w *= vonmises.pdf(np.deg2rad(bearing) - np.deg2rad(self.curr_cog[obs_idx]), kappa)

# After (bare exponential + pre-computed radians)
w *= np.exp(kappa * np.cos(np.deg2rad(bearing) - self.curr_cog_rad[obs_idx]))
```

**Microbenchmark (10K elements, 100 iterations):**
- `vonmises.pdf`: 52.7 ms
- `np.exp(κ·cos(x))`: 11.8 ms
- **Speedup: 4.4x** for the bearing kernel in isolation

**Impact on serial `lookup()` (per-call):**
- Before: 0.182 ms/call
- After: 0.124 ms/call
- **1.47x faster**

**Impact on serial `predict_beam()` (per-call):**
- Before: 4.279 ms/call
- After: 3.422 ms/call
- **1.25x faster**

Note: this speeds up both serial and batch paths equally, so the batch-vs-serial
*ratio* is preserved rather than created by it — see the final table below for the
ratios that hold after every optimisation. The absolute times improve for both.

### 6. Transition table cache

Thread-safe LRU cache keyed on `(dataset_location, step_offset, bandwidth_km)`.
Avoids the expensive `extract_transitions → TransitionTable.build` pipeline
(~2–5 s for 2K transitions) on repeated calls to `DetectRouteDeviations` with
the same dataset.

### 7. `predict_beam_batch` end-to-end

Includes `_smooth_step_batch` — a vectorized version that processes all
candidates for a branch in one call. Observation bearings (`arctan2`) are
computed once per branch, then the (K, N_obs) smoothing matrix is built
and multiplied in a single NumPy pass. Eliminates 3× redundant `arctan2` +
`np.average` calls per branch (K = `candidates_per_branch`).

**Profile impact:**
- Before: `_smooth_step` = 0.433s self time, 18,000 calls (53% of non-BallTree time)
- After: `_smooth_step_batch` = 0.237s self time, 6,000 calls

**Benchmark (predict_beam_batch vs N × serial predict_beam, final):**

| N entities | Serial | Batch | vs serial | vs original |
|---|---|---|---|---|
| 10 | 34.1 ms | 15.5 ms | 2.2x | 2.8x |
| 50 | 175.1 ms | 81.5 ms | 2.1x | 2.6x |
| 100 | 348.5 ms | 162.4 ms | 2.1x | 2.6x |
| 200 | 700.4 ms | 324.2 ms | 2.2x | 2.6x |

## Remaining opportunities

### Profile data (50 entities × 3 steps × beam_width=8, 10 reps — after all optimizations)

Total: 0.896s. Breakdown by self time:

| Function | Self time | % of total | Calls | Notes |
|---|---|---|---|---|
| `batch_weights` (BallTree + spatial) | 0.341s | 38.1% | 30 | Irreducible tree cost |
| `_smooth_step_batch` | 0.237s | 26.4% | 6,000 | ~~Was 0.433s with 18K calls~~ |
| `predict_beam_batch` body | 0.133s | 14.8% | 10 | Dict ops, list appends |
| `batch_lookup` body | 0.033s | 3.7% | 30 | Already vectorized ✓ |
| `_bearing_weights` | 0.021s | 2.3% | 30 | Already fast ✓ |

### Priority order

1. ~~**Structured arrays for branches**~~ — Attempted; numpy array
   pre-allocation per step was more expensive than dict creation.
   The `positions` list-of-lists still requires Python allocation regardless.
   Net effect: architectural improvement but no wall-clock gain.
2. **Cross-entity mega-batch** — batch all eval points from all entities into
   a single `predict_beam_batch` call instead of per-entity calls.
3. **BallTree alternatives** — the tree query is now 38% of time; could
   explore approximate nearest neighbors or grid-based spatial indexing.
