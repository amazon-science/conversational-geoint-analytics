# Spatial Analytics MCP Server

The `roots-geospatial-spatial-analytics` server provides statistically rigorous tools for analyzing spatial-temporal observation data — AIS vessel tracks, GPS pings, sensor feeds, and similar time-stamped location streams. It produces results that SQL fundamentally cannot: kernel density estimation, track reconstruction, corridor geometry, FFT-based cycle detection, and distributional anomaly scoring.

## Why This Exists

Geospatial intelligence questions like "where is activity concentrated?", "what routes do entities take?", and "is this behavior unusual?" require statistical methods that operate on the geometric and temporal structure of the data. SQL can count rows and compute averages, but it cannot fit a density surface, segment tracks by temporal gaps, detect periodic schedules via spectral analysis, or score an observation against a learned distribution.

This server encapsulates those methods as stateless MCP tools. Each tool reads a dataset from S3, performs one computation, and writes results back. The agent orchestrator (Entmoot) chains them into analytical pipelines.

## Mathematical Foundations

### Product Kernel Density Estimation

The core density estimator is a **product KDE** — a multivariate density estimate built by multiplying independent kernel functions across dimensions:

```
f(query) = (1/n) Σᵢ Πⱼ Kⱼ(queryⱼ, dataⱼ[i])
```

For a query point with spatial coordinates and a timestamp, the density is the average over all observations of the product of the spatial kernel weight × the temporal kernel weight. This factored form avoids the curse of dimensionality that plagues full multivariate KDE while still capturing cross-dimensional structure.

A full multivariate KDE uses a single kernel operating on all dimensions simultaneously. As dimensions increase, the volume of the space grows exponentially, requiring exponentially more data to maintain estimation quality — the curse of dimensionality. With 4–5 dimensions and typical dataset sizes, the estimates become sparse and noisy.

The product form sidesteps this by keeping each kernel in its own low-dimensional space (2D for spatial, 1D for time, 1D for speed, etc.), where density estimation is well-behaved. The multiplication is what captures cross-dimensional structure: an observation only gets a high combined weight if it scores well on every dimension. A location might be high-density at noon but low-density at midnight, and the product captures that, even though the spatial and temporal kernels are estimated independently.

The tradeoff is an independence assumption — the kernel shape in one dimension doesn't vary based on another (e.g., the spatial bandwidth doesn't change with speed). This is usually a reasonable approximation for spatial-temporal observation data, and far better than either ignoring extra dimensions or attempting full joint estimation with insufficient data.

The `ProductKDE` class (`fangorn/roots/geospatial/science/kde/estimator.py`) implements this. It accepts a dict of named kernels and a dict of named observation arrays, then evaluates the product at arbitrary query points. The spatial kernel runs first for pruning — only observations within the spatial bandwidth contribute, which makes evaluation tractable for large datasets.

#### Spatial Kernel (Quartic with Adaptive Bandwidth)

The spatial kernel (`SpatialKernel` in `fangorn/roots/geospatial/science/kde/kernels.py`) uses a quartic (biweight) profile on haversine distance:

```
K_space(q, xᵢ) = (1 - u²)² / hᵢ²    if u = d(q, xᵢ)/hᵢ ≤ 1, else 0
```

where `d(q, xᵢ)` is the great-circle distance in km and `hᵢ` is the per-observation bandwidth.

A `BallTree` with haversine metric provides O(log n) neighbor lookup. Only observations within the maximum bandwidth radius are evaluated — the quartic kernel has compact support, so everything outside is exactly zero.

**Adaptive bandwidth** follows Abramson's square-root law: areas with more observations get tighter bandwidths, areas with fewer get wider ones. The algorithm:

1. Fit a pilot density using a fixed bandwidth (the reference `bandwidth_km`).
2. For each observation, count neighbors within the pilot radius.
3. Compute the geometric mean of counts across all observations.
4. Set per-observation bandwidth: `hᵢ = h₀ · exp(0.5 · (log_geo_mean - log(countᵢ)))`.
5. Clamp to `[h₀/factor, h₀·factor]` to prevent extreme values.

This means dense clusters (ports, anchorages) get sharp peaks while sparse transit areas get smooth coverage — matching the intuition that we need more spatial precision where we have more data.

**Bandwidth selection** (`analyze_spatial` in `fangorn/roots/geospatial/science/signal.py`) uses nearest-neighbor statistics: compute the median nearest-neighbor distance across a subsample, then set `bandwidth_km = 5 × nn_median`, clamped to [max(0.1% of the data extent, 0.01 km), 200 km]. The old flat 10 km floor was removed: at harbour scale it always won, over-smoothing by ~38x. The density coefficient of variation (CV) across a coarse grid determines whether adaptive mode is warranted — CV > 1.5 indicates clustered data.

#### Temporal Kernels: Cyclic vs Decay

The product KDE supports two temporal kernels that model fundamentally different assumptions about how time matters in the data. They answer different questions and can be combined.

The **cyclic kernel** treats time as a repeating phase. An observation from 6 months ago at noon is just as relevant as one from yesterday at noon, because the pattern repeats. It cares about *where you are in the cycle*, not *how long ago it was*. Use this when the data has schedules, tidal rhythms, or seasonal patterns — the density surface will shift based on the time-of-day or time-of-year of the query.

The **decay kernel** treats time as a one-way arrow. Recent observations are more relevant than old ones because the underlying situation is changing. It cares about *how long ago it was*, not what phase it was. Use this when the data shows trends — a port that's growing, a route that's shifting, a conflict zone that's expanding.

These can be combined (`spatial,cyclic,decay`) for data that has both seasonal rhythms and a long-term trend — e.g., a port with daily operational cycles that is also growing year-over-year. The cyclic kernel captures the phase structure while the decay kernel ensures the density reflects the current scale of activity.

#### Cyclic Temporal Kernel

The cyclic kernel (`CyclicKernel` in `fangorn/roots/geospatial/science/kde/kernels.py`) models periodic temporal structure using a dampened cosine sum:

```
K_time(q, xᵢ) = max(Σⱼ wⱼ · cos(2π · Δt / Tⱼ) / β + 1, 0)
```

where `Δt = |t_query - t_observation|` in hours, `Tⱼ` are detected period lengths, `wⱼ` are their power fractions (normalized to sum to 1), and `β` is a dampening parameter.

This kernel upweights observations that are at the same phase of a detected cycle as the query time. If a port has a 24-hour activity cycle, querying at noon will weight noon observations more heavily than midnight ones.

The kernel supports **per-cell periods**: different H3 cells can have different dominant periods. A shipping lane might have a 12-hour tidal cycle while a nearby port has a 24-hour operational cycle. The `cell_periods` dict maps each observation's spatial cell to its own set of (period, weight) pairs.

**Period detection** (`analyze_periodicity` in `fangorn/roots/geospatial/science/signal.py`) uses FFT on regularly-sampled time series:

1. Detrend the series (linear or polynomial).
2. Compute the power spectrum via `np.fft.rfft`.
3. Identify peaks above a power fraction threshold.
4. Run a permutation test (default 199 shuffles) for each detected period — the p-value is the fraction of random shuffles that produced equal or greater power at that frequency. Periods with p < 0.05 are statistically significant, not artifacts of noise.

The dampening parameter `β` is derived from total cycle power: `β = clip(3 × total_cycle_power, 0.1, 3.0)`. Strong periodicity gets strong modulation; weak periodicity gets gentle modulation.

#### Exponential Decay Kernel

The decay kernel (`DecayKernel`) implements exponential recency weighting:

```
K_decay(q, xᵢ) = exp(-Δt / τ)    where τ = halflife / ln(2)
```

This downweights old observations. The halflife is derived from trend analysis (`analyze_trend`) or temporal autocorrelation (`analyze_temporal_autocorrelation`):

- **Trend analysis** fits a linear slope to the time series. Steep trends (>10% change per month) get short halflives (recent data matters more); flat trends get long halflives.
- **Autocorrelation analysis** computes the ACF via FFT and finds the decorrelation time (first lag where ACF < 1/e). The halflife is set to 1.5× the decorrelation time, clamped to [24h, half the data span].

#### Gaussian Kernel (Speed)

For scalar dimensions like speed, a standard Gaussian kernel is used:

```
K_speed(q, xᵢ) = exp(-0.5 · ((q - xᵢ)/h)²) / (h · √(2π))
```

Bandwidth is estimated via Scott's rule (`h = σ · n^(-1/5)`) or Silverman's rule. For heavy-tailed distributions (skewness > 1.5 or range ratio > 20), the kernel operates in log space — `log(speed)` is used instead of raw speed, which prevents fast outliers from dominating the bandwidth estimate.

The `analyze_distribution` function characterizes the distribution shape and decides whether to use log-transform based on skewness and range ratio.

#### Von Mises Kernel (Bearing)

Bearing/course data is circular — 359° and 1° are 2° apart, not 358°. The von Mises kernel handles this:

```
K_bearing(q, xᵢ) = vonmises_pdf(q_rad - xᵢ_rad, κ)
```

where `κ` is the concentration parameter. High κ means tight directional preference; low κ means diffuse.

The concentration is estimated from the data via `analyze_circular`:

1. Compute the mean resultant length R1 = |mean(e^(iθ))|. R1 near 1 means strong unimodal direction; R1 near 0 means uniform.
2. Compute R2 from doubled angles — high R2 with low R1 indicates bidirectional flow (e.g., a shipping lane with traffic in both directions).
3. Estimate κ via the Mardia & Jupp approximation: `κ = R1(2 - R1²)/(1 - R1²)`, clamped to [0.5, 50].
4. Run a Rayleigh test for uniformity — p < 0.05 means the bearing distribution is significantly non-uniform.

### Hotspot Detection (Watershed Segmentation)

Hotspot detection (`fangorn/roots/geospatial/science/density/hotspots.py`) converts a continuous density surface into discrete activity areas:

1. **Grid evaluation**: Evaluate the KDE on a regular lat/lon grid covering the region of interest. The `precompute_grid` method caches spatial weights for efficiency.
2. **Peak detection**: Find local maxima in the density grid using `skimage.peak_local_max` with a minimum separation distance (converted from km to grid cells).
3. **Watershed segmentation**: Each peak seeds a basin. The watershed algorithm on the negated density surface grows basins outward until they meet, partitioning the grid into regions.
4. **Prominence filtering**: For each peak, compute the saddle density (highest density on the basin boundary shared with another basin). Prominence = peak - saddle. Peaks with prominence < `min_prominence × peak_density` are discarded — they're shoulders of a larger peak, not distinct hotspots.
5. **Boundary extraction**: Contour tracing at the saddle level produces a polygon boundary for each hotspot.
6. **Centroid computation**: Density-weighted centroid (not geometric centroid) — the center of mass of the density surface within the basin.

### Track Segmentation

`segment_tracks` (`fangorn/roots/geospatial/science/movement/tracks.py`) reconstructs individual entity journeys from raw observation pings:

1. Sort by (entity_id, timestamp).
2. Split into tracks wherever the time gap between consecutive pings exceeds `gap_hours` or the entity ID changes.
3. Drop tracks with fewer than `min_points` pings.
4. Assign sequential `track_id` integers.

This is a prerequisite for visit tagging, corridor extraction, and entity profiling.

### Visit Tagging

`tag_visits` (`fangorn/roots/geospatial/science/movement/visits.py`) assigns track segments to hotspots:

1. For each observation, test whether it falls inside any hotspot boundary using `matplotlib.path.Path.contains_points`.
2. Detect visit boundaries: a new visit starts when the hotspot assignment changes or the track ID changes.
3. For each visit, record: track_id, entity_id, hotspot_index, entry_time, exit_time, dwell_hours, n_pings, visit_order.

This bridges the density model (Layer 1) and the movement model (Layer 2).

### Corridor Extraction

`extract_corridors` (`fangorn/roots/geospatial/science/movement/corridors.py`) maps dominant routes between hotspot pairs:

1. From the visit sequence, extract **legs** — the observations between exiting one hotspot and entering the next.
2. Group legs by (origin, destination) pair.
3. For each pair with enough distinct entities (≥ `min_vessels`):
   - **Median route**: Normalize each leg to `n_waypoints` via linear interpolation, stack them, take the element-wise median. This produces a representative route that is robust to individual deviations.
   - **Transit time statistics**: Median, P25, P75 of transit durations across all legs.
   - **Bearing analysis**: Von Mises circular statistics on the aggregate bearing distribution.
   - **Per-leg deviation**: For each historical leg, compute the mean haversine distance from each ping to the nearest waypoint on the median route. This distribution is used later for route deviation anomaly scoring.

### Dwell Analysis

`dwell_profile` (`fangorn/roots/geospatial/science/movement/dwell.py`) characterizes how long entities stay at locations using log-space KDE mode detection:

1. Fit a 1D Gaussian KDE to dwell durations (in log space if the distribution is heavy-tailed).
2. Scan for modes (local maxima) in the density curve.
3. Multiple modes indicate distinct behavioral classes — e.g., a port might show modes at 0.5h (brief stops), 6h (loading/unloading), and 48h (extended berth).

Dwell patterns classify area types: <0.5h transit, 0.5–3h operational stop, 3–12h anchorage, >12h port.

### Cycle Detection

`detect_cell_cycles` (`fangorn/roots/geospatial/science/cells.py`) finds repeating temporal patterns per H3 cell:

1. For each H3 cell, extract the time series of the chosen signal (activity count, median speed, bearing concentration, etc.).
2. Zero-fill onto a regular time grid.
3. Run `analyze_periodicity` (FFT + permutation test) on each cell's series.
4. Aggregate: bin similar periods across cells, report the fraction of cells showing each rhythm.

This supports multiple signal types:
- **activity**: Entity count per cell per time bin (from `compute_cell_counts`).
- **speed**: Median speed per cell per time bin (from `compute_cell_kinematics`).
- **bearing**: First-order directional concentration (R1) per cell — how
  unidirectional the traffic is over time.
- **bearing_bidir**: Second-order axial concentration (R2) per cell — how
  strongly traffic aligns to one axis regardless of direction along it.
- **bearing_reversal**: Whether traffic periodically *turns round* — a tidal
  strait running one way for six hours and the other way for the next six (from
  `compute_cell_axial_reversal`).

`bearing` and `bearing_bidir` measure how *organised* traffic is and are blind to
which way it is going, so neither can answer the reversal question: on a clean
0°↔180° reversal both stay flat and report only a spurious 96 h band at power
0.05, while `bearing_reversal` reports 12 h at power 1.00.

A plain FFT of the mean bearing cannot answer it either. The series is circular,
so a 20-degree wobble across due north jumps 340 degrees numerically and scores as
strongly as a real 180-degree reversal. `bearing_reversal` instead projects each
bin's mean heading *vector* onto one axial reference per cell — the corridor line,
from the observation-weighted second-order circular mean — so the series runs near
+1 one way along the corridor and near −1 the other, and a reversal becomes a
square wave. Cells with no dominant direction are excluded and counted rather than
scored, and the reversal amplitude is reported because `power_fraction` saturates
for any clean square wave however small its swing. Design and measurements:
`packages/roots/geospatial/science/docs/cycle_detection.md`.

An earlier `bearing_dir` signal was advertised for this and never implemented; it
silently answered with the speed series and was withdrawn (`upstream#720`). `bearing_reversal`
is that capability implemented rather than advertised (`upstream#760`).

### Anomaly Scoring

Six types of anomaly scoring, all returning continuous values (no thresholds — the LLM interprets context):

**Presence anomaly** (`score_presence` in `fangorn/roots/geospatial/science/scoring/anomaly.py`): Score an observation's density percentile against the fitted KDE. A reference distribution is built by evaluating the KDE at a random sample of its own training points, then the query density is ranked against it. Low percentile = unusual location/time.

**Destination anomaly** (`score_destination`): Given an OD matrix, score how unusual a destination is from a given origin. Uses the transition probability (count / total departures) and rank among all destinations.

**Transit time anomaly** (`score_transit_time`): Score an observed transit duration against the historical distribution for that corridor. Returns the percentile and ratio to median.

**Route deviation anomaly** (`score_route_deviation`): Score how much a leg deviates from the median corridor route. For each ping, compute the minimum haversine distance to any waypoint on the median route. The mean deviation is ranked against historical leg deviations.

**Pattern anomaly** (`score_pattern` in `fangorn/roots/geospatial/science/scoring/patterns.py`): Score aggregate system behavior in a time window against its historical distribution. Supports activity volume, median speed, speed spread (IQR), bearing concentration (R1), and bidirectional concentration (R2). Non-overlapping historical windows provide the reference distribution.

**Entity population scoring** (`score_entity_population` in `fangorn/roots/geospatial/science/scoring/entity.py`): Rank all entities against the population on multiple behavioral dimensions (median dwell, visit interval CV, route entropy, visit count, median speed). Each dimension is percentile-ranked; the composite score is the mean absolute distance from the 50th percentile. Entities far from the population center on multiple dimensions are flagged.


### Trajectory Prediction & Route Deviation Detection

`detect_route_deviations` (`tools/trajectory.py`) identifies entities whose actual routes diverged most from what the population-learned model predicted. It is a self-contained pipeline — no prior KDE, hotspots, or corridors are needed.

#### Algorithm

**Phase 1 — Transition Table Construction** (`extract_transitions` in `fangorn/roots/geospatial/science/prediction/data.py`):

1. Resample all tracks to uniform time intervals (auto-detected from median observation gaps).
2. Split on time gaps > `max_gap_hours` (separate voyages — no interpolation across gaps).
3. For each resampled segment, pair each observation with the one `step_offset` positions later.
4. Emit structured transitions: `(curr_lat, curr_lon, curr_sog, curr_cog, curr_hour, curr_dow) → (next_lat, next_lon)`.
5. Cap at `max_transitions` (default 150,000) via random subsampling to bound memory and lookup time.
6. Build a `TransitionTable`: fits a `BallTree` (haversine metric) on current positions for O(log n) spatial neighbor lookup.

**Phase 2 — Rolling Prediction Evaluation** (`evaluate_route_deviations`):

For each entity with sufficient observations:
1. At regular intervals along the track (`eval_interval_hours` observations apart), predict the trajectory N steps ahead using beam search.
2. **Beam search** (`predict_beam` in `fangorn/roots/geospatial/science/prediction/inference.py`): At each step, for each active branch, query the transition table for similar historical states. Similarity is a product kernel:
   - Spatial: BallTree radius query → quartic kernel weight on haversine distance
   - Bearing: von Mises kernel (circular similarity)
   - Speed: Gaussian kernel
   - Time-of-day: cyclic Gaussian (optional)
   - Day-of-week: cyclic Gaussian (optional)

   Sample `candidates_per_branch` next positions from the weighted distribution, retain top `beam_width` branches by cumulative log-density.
3. **Scoring**: Compute ADE (Average Displacement Error) — the mean great-circle distance between the best predicted branch and the entity's actual future positions at corresponding steps.
4. **Aggregation**: For each entity, compute mean and max ADE across all evaluation points.
5. **Ranking**: Return the top-N entities by mean ADE (most anomalous first).

#### Design Decisions & Limitations

**Shared baseline (no train/test split):** The transition table is built from ALL entities in the input dataset, and each entity is scored against that same table. This is a deliberate pragmatic choice:
- Leave-one-out scoring would require building ~N separate transition tables (one per entity), making the tool ~N× more expensive (minutes → hours for typical fleet sizes).
- With typical fleet sizes (hundreds+ entities) and 150K transitions, any single entity contributes <0.1% of the table. The leakage effect on scores is negligible.
- **Caveat:** For very small datasets (<20 entities) or when a single entity dominates the data, scores may be attenuated because the entity's own patterns partially define "normal." Users should be aware of this when interpreting results on small populations.

**Kinematic-only model:** The prediction considers position, speed, bearing, and time-of-day — NOT weather, currents, port schedules, cargo, or external events. A vessel deviating for weather avoidance will score as anomalous even though its behavior is rational given conditions. High deviation scores mean "statistically unexpected given fleet kinematic patterns" — not "suspicious" or "illegal."

**Population-relative scoring:** "Anomalous" is defined relative to the fleet in the input dataset. A vessel following a route common in other regions but rare in this dataset will score high. Interpretation requires domain context.

**Subsampling:** With >150K candidate transitions, the table is randomly subsampled. This means results are not perfectly deterministic across runs (though the seed is fixed by default). Subsampling preserves the overall distribution but may lose rare edge cases.

#### Related Tools

- `build_transition_table` + `predict_trajectory`: Explicit "where is this entity going from here?" prediction. Same transition table construction, but predicts from a single specified state rather than rolling evaluation across a fleet.
- `extract_corridors`: An alternative approach to route analysis that uses median-route geometry from visit-tagged tracks. Better for "what are the normal routes?" — worse for "who is deviating?" because it requires the full pipeline (KDE → hotspots → tracks → visits → corridors) as prerequisites.

### Space-Time Correlation (H3)

The `CorrelationService` (`services/correlation.py`) finds spatial-temporal co-occurrences across N datasets using H3 hexagonal binning and DuckDB:

1. **H3 resolution selection**: Pick the smallest H3 resolution whose edge length is ≤ the distance threshold. This optimizes for recall.
2. **Geometry-aware cell assignment**: Points use `h3_latlng_to_cell_string`, polygons use `h3_polygon_wkt_to_cells_experimental_string` (covering all overlapping cells), lines use centroid.
3. **Temporal pairing**: Within each H3 cell, find pairs of records from different datasets whose timestamps are within `within_seconds`.
4. **Aggregation**: Count distinct sources per cell, filter to cells with ≥ `min_sources`.

Supports both strict time windows (each pair is independent) and transitive windows (if A correlates with B and B with C, all three are grouped).

### Statistical Comparison

`compare_distributions` (`fangorn/roots/geospatial/science/stats.py`) provides nonparametric two-sample tests:

- **Linear data**: Kolmogorov-Smirnov test, Mann-Whitney U test, rank-biserial effect size.
- **Circular data**: Kuiper two-sample test (circular analog of KS), R1 concentration comparison.

### Network Analysis

`network_stats` (`fangorn/roots/geospatial/science/network/graph.py`) computes graph metrics from an OD flow matrix:

- **Node metrics**: In/out degree, in/out flow strength, net flow, betweenness centrality (Floyd-Warshall on -log(flow) distances), weighted clustering coefficient (Barrat et al.).
- **Network metrics**: Node count, edge count, self-loop count, total flow, density, reciprocity.
- **Self-loops**: A non-zero diagonal means an entity left a hotspot and returned to the same one — routine for anchorages and port calls. Self-loops are counted in the edge count, total flow and per-node degrees and flows, and excluded from density, reciprocity, betweenness and clustering, which describe the network between distinct nodes. `n_self_loops` is reported so the two views reconcile.

Per-edge asymmetry is a separate function, `flow_asymmetry`, which returns one row per unordered node pair carrying flow — `|A→B - B→A| / (A→B + B→A)`, 0 when the directions are balanced and 1 when all flow is one-way. It is not part of the `network_stats` output.

## Pipeline Architecture

The tools form a layered pipeline. Each layer builds on the previous:

```
Layer 1 — Density Model          Layer 2 — Movement Model
┌──────────────┐                 ┌────────────────┐
│ AnalyzeSignal│                 │ SegmentTracks   │
└──────┬───────┘                 └───────┬────────┘
       ↓                                 ↓
┌──────────────┐                 ┌────────────────┐
│   BuildKDE   │                 │   TagVisits     │←── FindHotspots
└──────┬───────┘                 └───────┬────────┘
       ↓                                 ↓
┌──────────────┐                 ┌───────┴────────────────────┐
│ FindHotspots │                 │                 │          │
└──────────────┘           ExtractCorridors AnalyzeDwell BuildODMatrix

Layer 3 — Scoring                Layer 4 — Deep Dive
┌──────────────────┐             ┌────────────────┐
│  ScorePattern    │             │ ProfileEntity  │
│  ScoreAnomaly    │             │ ProfileRegion  │
│  FindAnomalous   │             │ DetectCycles   │
│  CompareDistrib. │             │ CompareDistrib.│
└──────────────────┘             └────────────────┘
```

**Baseline principle**: Layer 1 and 2 are always built from ALL available data. Layer 3 scores specific time windows or entities against that baseline. Never filter the data before building the baseline.

## MCP Tools

| Tool | Module | Purpose |
|------|--------|---------|
| `AnalyzeSignal` | `tools/density.py` | Characterize a data dimension (spatial, periodicity, distribution, circular, trend) to inform kernel selection |
| `BuildKDE` | `tools/density.py` | Fit a product KDE from observation data |
| `FindHotspots` | `tools/density.py` | Watershed segmentation on KDE grid → hotspot polygons |
| `EvaluateDensity` | `tools/density.py` | Query density at specific points |
| `SegmentTracks` | `tools/tracks.py` | Reconstruct entity tracks from raw pings |
| `TagVisits` | `tools/tracks.py` | Assign track segments to hotspot boundaries |
| `BuildTransitionTable` | Build the movement transition table used by trajectory prediction |
| `PredictTrajectory` | Beam-search forward prediction over the transition table |
| `DetectRouteDeviations` | Flag tracks departing their expected corridor |
| `ExtractCorridors` | `tools/tracks.py` | Map dominant routes between hotspot pairs |
| `AnalyzeDwell` | `tools/tracks.py` | Dwell time analysis per hotspot |
| `BuildODMatrix` | `tools/tracks.py` | Origin-destination flow matrix + network stats |
| `ScoreAnomaly` | `tools/anomaly.py` | Score observations (presence, destination, transit, route) |
| `FindAnomalousEntities` | `tools/anomaly.py` | Rank entities by multi-dimensional behavioral anomaly |
| `ProfileEntity` | `tools/anomaly.py` | Full behavioral profile of one entity |
| `DetectCycles` | `tools/patterns.py` | Per-cell FFT cycle detection on multiple signal types |
| `ProfileRegion` | `tools/patterns.py` | Speed/bearing KDE mode detection within an area |
| `CompareDistributions` | `tools/patterns.py` | Nonparametric two-sample tests (KS, Mann-Whitney, Kuiper) |
| `ScorePattern` | `tools/patterns.py` | Score aggregate behavior in a time window against history |
| `SpaceTimeCorroboration` | `tools/corroboration.py` | H3-based multi-dataset spatial-temporal correlation |

## Code Structure

The computation lives in the `fangorn.roots.geospatial.science` package; this server is the MCP
surface over it. See `packages/roots/geospatial/science/README.md` for that package's layout —
`kde`, `signal`, `density`, `movement`, `prediction`, `scoring`, `spatial`,
`network`, `cells`, `stats`.

```
spatial_analytics/
├── app.py                       # FastMCP app, lifespan, shared state, tool registration
├── server.py                    # Entry point — create_app / main only
├── config.py                    # SpatialAnalyticsWorkerConfig (env-based settings)
├── tools/                       # MCP tool handlers (thin wrappers over fangorn.roots.geospatial.science)
│   ├── density.py               # AnalyzeSignal, BuildKDE, FindHotspots, EvaluateDensity
│   ├── tracks.py                # SegmentTracks, TagVisits, ExtractCorridors, AnalyzeDwell, BuildODMatrix
│   ├── anomaly.py               # ScoreAnomaly, FindAnomalousEntities, ProfileEntity
│   ├── patterns.py              # DetectCycles, ProfileRegion, CompareDistributions, ScorePattern
│   ├── trajectory.py            # BuildTransitionTable, PredictTrajectory, DetectRouteDeviations
│   ├── corroboration.py         # SpaceTimeCorroboration
│   └── _helpers.py              # Shared tool utilities (context extraction, error handling)
├── services/                    # I/O-bound services only — computation is in fangorn.roots.geospatial.science
│   ├── __init__.py              # Re-exports the signal analysers + resolve_col the tools call
│   ├── artifact_codec.py        # Companion-artifact format (.npz + JSON tree, never pickled)
│   ├── artifacts.py             # Save/load companion artifacts in S3 (workspace read credentials)
│   └── correlation.py           # H3 space-time correlation via DuckDB
└── models/                      # Pydantic models (currently minimal)
```

The `tools/` layer handles MCP protocol concerns — parameter validation, dataset
I/O, error codes — and delegates every computation to `fangorn.roots.geospatial.science`, whose
functions are pure: they accept DataFrames and return dicts or DataFrames, so
they are testable without a server. Only genuinely I/O-bound work (artifact
serialization, DuckDB-backed correlation) remains under `services/`.
