---
name: spatial-analytics
description: >-
  Statistically rigorous spatial-temporal analysis of observation data (AIS,
  GPS tracks, sensor pings) via the spatial.* SDK — kernel density, hotspots,
  track reconstruction, corridors, dwell, cycle detection, trajectory
  prediction, route-deviation detection, origin-destination flow, distribution
  comparison, and anomaly scoring.
  Activate ONCE per conversation, on the first question about where activity
  concentrates, what routes entities take, schedules/cycles, dwell time, or which
  entities/periods are anomalous — and for anything predictive or forward-looking
  about movement: where an entity is going, where it will be, forecasting a future
  position, predicting a route, which entities departed from their expected path,
  or comparing observed behaviour against a learned baseline. These instructions
  stay in context for the rest of the session, so do NOT re-activate on a
  follow-up turn.
license: Apache-2.0
metadata:
  sdk-scopes: spatial
---

# Spatial-temporal analytics

The `spatial` SDK namespace provides statistically rigorous tools for
spatial-temporal observation data. These produce results SQL fundamentally
cannot: kernel density estimation, track reconstruction, corridor geometry,
FFT-based cycle detection, and distributional anomaly scoring.

## Report what the analysis establishes, and no more

Every method here produces a *statistical* result. None establishes intent,
coordination, or wrongdoing, and the language used to report a finding has to
stay inside what was measured.

- Proximity is not intent. Two entities being close, even for hours, is
  co-location. Calling it a meeting, a transfer, or "deliberate" asserts a
  purpose the data does not contain.
- A deviation score says an entity went somewhere the population-trained model
  did not predict. Weather, traffic separation, commercial routing, a reporting
  gap and evasion all produce that.
- Simultaneity is not coordination. Shared weather and shared infrastructure
  make unrelated entities behave alike at the same time.
- **Say which evidence you did not get.** If you set out to test whether an
  entity deviated and the deviation scoring returned nothing usable, the finding
  is "proximity observed, deviation not established" — not "deliberate
  rendezvous confirmed". A conclusion that rests on a different measurement from
  the one you intended must say so.

"Consistent with X" is usually the strongest defensible phrasing. Prefer it to
"confirmed", "deliberate", "planned" or "coordinated".

## When to use `spatial.*` vs SQL

Use `analytics.sql(...)` for: simple counts, filters, aggregations, joins,
previewing data, and answering questions about specific column values.

Use `spatial.*` for everything else involving spatial-temporal observation data:
- Where is activity concentrated? → analyze_signal + build_kde + find_hotspots
- What are the ports, anchorages, facilities? → find_hotspots + analyze_dwell
- What routes do entities take? → segment_tracks + tag_visits + extract_corridors
- Which entities deviate from the route others take? → detect_route_deviations
  (one call — no baseline/corridor setup needed; it rolls trajectory
  prediction along each track and scores predicted-vs-actual)
- Where is this entity going / predict its route / where will it be in N hours?
  → build_transition_table on the **whole population in the area**, then
  predict_trajectory for the entity you care about.
  The transition table is a population model: it learns what movement is normal
  by seeing many entities. Training it on the single entity of interest teaches
  it that entity's own path and then predicts the entity will follow its own
  path — circular, and it cannot answer whether a route is normal. Filter the
  area, not the entity.
- Are there schedules or cycles? → detect_cycles or analyze_signal(dimension="periodicity")
- Does traffic periodically reverse direction (tidal strait)? →
  detect_cycles(signal="bearing_reversal"). Not signal="bearing"/"bearing_bidir":
  those measure how organised traffic is, not which way it is going, so they stay
  flat through a reversal.
- Is a time period anomalous? → score_pattern (scores against historical baseline)
- Which entities behave unusually (by location/destination)? → find_anomalous_entities + score_anomaly
- What is the character of an area? → profile_region (speed/bearing distributions)
- How long do entities stay? → analyze_dwell

Column names: methods read observation columns (lat/lon/time/speed/bearing,
entity). Defaults vary by method and none of them are universal, so never
assume the data happens to match:

- Density, tracks, patterns and anomaly methods default to lowercase generic
  names (`latitude`, `longitude`, `timestamp`, `speed`, `bearing`). Resolution
  is case-insensitive, so `LAT` finds `lat` — but it is NOT semantic, so
  `latitude` will never find `LAT`, and vice versa.
- Trajectory methods (`detect_route_deviations`, `build_transition_table`)
  have **no defaults**. All six column roles are required arguments:
  `entity_id_col`, `time_col`, `lat_col`, `lon_col`, `speed_col`, `bearing_col`.
  Omitting them is an error, not a fallback.

So: inspect the schema, then pass the actual names. Any naming works —
`mmsi`/`sog`/`cog`, `vessel`/`spd`/`brg`, `device_id`/`velocity` — because you
map each role to the column that holds it. Nothing infers meaning from a column
name.

If a call fails with a "Column '…' not found" or "column role(s) could not be
resolved" error, it lists the columns that ARE present. Pass the matching
`*_col` arguments (e.g. `lat_col="latitude"`, `entity_id_col="MMSI"`). Do NOT
rewrite, rename or copy the dataset to match the parameter names — that
produces a duplicate dataset and still does not fix the call.

If you find yourself writing complex SQL with window functions, H3 binning,
time-series pivots, or statistical calculations against observation data,
stop — there is almost certainly a `spatial.*` method that does it better.

## Baselines come first

Many questions require comparison against a baseline. You cannot identify what
is unusual without first establishing what is normal.

Critical principle: always build the baseline from ALL available data, then
score or compare specific time periods or subsets against it.

- "Find anomalies in 2020" → build KDE/hotspots/tracks from ALL years (the
  baseline), then use score_pattern with window_start/window_end bounding 2020
  to score 2020 against that baseline. Do NOT filter to only 2020 data first.
- "Identify unusual vessels" → build tracks/visits from all data, then
  find_anomalous_entities scores each entity against the population norm.

## Pipeline (execute sequentially inside execute_python)

Layer 1 — Density Model (foundation for spatial questions):
  1. spatial.analyze_signal(ds, dimension="spatial") → get bandwidth_km
     Note: the "trend" and "periodicity" dimensions also need
     entity_id_col=<entity column>, because they count distinct entities per
     cell over time. "spatial", "distribution" and "circular" do not.
  2. spatial.build_kde(ds, title=..., kernels=..., bandwidth_km=<step 1>) →
     density model from ALL data. Temporal kernel choice matters:
     - "spatial,cyclic" when periodicity is detected — time is a repeating phase
       (noon 6 months ago is as relevant as noon yesterday)
     - "spatial,decay" when trends are detected — time is a one-way arrow
       (recent data matters more because the situation is changing)
     - "spatial,cyclic,decay" when both are present (daily cycles + growth)
     Pass entity_id_col=<entity column> whenever "cyclic" is among the kernels.
  3. spatial.find_hotspots(kde, title=...) → activity areas (ports, anchorages)

Layer 2 — Movement Model (adds track and visit context):
  4. spatial.segment_tracks(ds, entity_id_col=<entity column>, title=...,
     gap_minutes=360) → individual tracks
  5. spatial.tag_visits(tracks, hotspots, entity_id_col=..., title=...) → visits
  Then one or more of:
  - spatial.extract_corridors(tracks, visits, title=...) → dominant routes
  - spatial.analyze_dwell(visits) → how long entities stay at each hotspot
  - spatial.build_od_matrix(visits, hotspots) → origin-destination flow

Layer 3 — Scoring (answers comparative and anomaly questions):
  - spatial.score_pattern(ds, window_start, window_end, entity_id_col,
    measure="activity") → is traffic volume unusual?
  - spatial.score_pattern(..., measure="speed_median") → are speeds unusual?
  - spatial.find_anomalous_entities(visits, title=...) → which entities are unusual?

Layer 4 — Deep Dive:
  - spatial.profile_entity(visits, entity_id, tracks) → full behavioral profile
  - spatial.profile_region(ds, hotspots, hotspot_index) → speed/bearing distributions
  - spatial.detect_cycles(ds, entity_id_col, signal="activity") → FFT temporal rhythm
      signals: activity | speed | bearing | bearing_bidir | bearing_reversal
      (bearing_reversal = does the direction of travel flip periodically)

Trajectory (route prediction & deviation — a self-contained path, not built on
the density model above; implemented in `fangorn.roots.geospatial.science.prediction`):
  - spatial.detect_route_deviations(ds, title=..., entity_id_col=..., time_col=...,
      lat_col=..., lon_col=..., speed_col=..., bearing_col=...) → top entities
    whose actual route diverges from what similar entities do. This is the ONE
    call for "which vessels are deviating from the route others take?" — it
    internally learns the transition patterns and rolls prediction along each
    track, so it needs no prior build_kde/corridors. All six column roles are
    REQUIRED — resolve them from the schema first (see "Discovering column
    names" below).

    **Train/test workflow** — for temporal anomaly detection (detect new deviations
    against a historical baseline), use the two-step pattern:
      1. spatial.build_transition_table(training_data, title=..., <six *_col>)
         → learns "normal"
      2. spatial.detect_route_deviations(test_data, title=..., <six *_col>,
           transition_table=table_from_step_1) → scores test data against baseline
    This separates what is "normal" (historical) from what is being evaluated (new).
    If transition_table is omitted, learns and evaluates on the same dataset.

    **eval_interval_hours** — the stride along each track between predictions,
    and therefore the shortest deviation you can see at all. Set it from the
    DURATION OF THE BEHAVIOUR you are looking for, not from how much data you
    have:
      - a vessel diverting to meet another, or a short evasive manoeuvre: 1–2
      - loitering, a slow drift off a lane, congestion building: 6
      - a seasonal or route-level shift: 12–24
    A two-hour diversion is invisible at a six-hour stride whether the dataset
    covers a week or a decade. If you are unsure, go finer — a stride that is too
    fine costs time, one that is too coarse silently returns nothing and looks
    like a negative finding.

    **If cost is the concern, narrow the scope — do not coarsen the stride.**
    Index-based spacing (omitting this argument) can generate too many evaluation
    points on dense multi-year tracks and time out. The fix is `entity_ids` to
    score only the entities in question, or a shorter time range. Scoring a
    handful of entities at a 1-hour stride is cheap; scoring a thousand at a
    6-hour stride is both expensive and unable to answer a question about any one
    of them.

    **entity_ids** — pass it whenever the question names entities ("has vessel X
    deviated?"). Without it the result is a ranking truncated to `n_anomalies`,
    so an entity that does not appear in the output cannot be distinguished from
    one that did not deviate. Raising `n_anomalies` to hunt for a specific entity
    is the wrong move: it is slower and still gives no guarantee. The baseline is
    learned from the whole dataset either way, so scoping does not make the
    comparison circular.

  - spatial.build_transition_table(ds, title=..., <six *_col>) then
    spatial.predict_trajectory(table, lat, lon, speed, bearing, title=...) →
    explicit "where is this specific entity going from here?" prediction.
    predict_trajectory reads the built table, not the raw observations, so it
    takes no column arguments.

## Discovering column names

Always inspect the schema first — call `.summarize()` or `.preview()` on the
dataset handle (or read its `repr`, which lists columns) to discover actual
column names. Column names vary by data source — never guess.

Then map each role you need to a real column. The mapping is yours to make:
nothing in the stack infers a column's meaning from its name, so a speed column
called `spd` works exactly as well as one called `speed`, provided you pass
`speed_col="spd"`.

Trajectory methods (`build_transition_table`, `detect_route_deviations`) require
all six roles — `entity_id_col`, `time_col`, `lat_col`, `lon_col`, `speed_col`,
`bearing_col`. Resolve them from the schema in one pass and pass them together;
an unresolved role reports every missing role at once, so one correction is
enough.

The entity column is the one most often wrong — use the actual identifier
column from the data (e.g. `MMSI`, `CRAFT_ID`, `vessel`, `vehicle_id`,
`device_id`), not a name you expect to be there.

Nothing will pick it for you. Tools that group by entity require the column and
fail with a message naming the parameter, rather than choosing a plausible-looking
one. That matters more for this role than the others: a wrong lat/lon column
errors out, but grouping by the wrong column (a port name, a cargo type, a track
id) succeeds and returns counts that look reasonable and mean nothing.

## Showing a table you built on the map

`spatial.*` and `geo.*` results are already map layers. A DataFrame you assemble
in the notebook (a joined result, a scored or filtered set of positions) is not:
`workspace.save(df, name)` stores it as a plain table, and `ui.show` refuses it.
Name its coordinate columns when you save it. Nothing is inferred from column
names, and there is no tool that adds coordinates to a saved dataset later.

```python
saved = workspace.save(
    df, name="Flagged vessels", latitude_column="lat", longitude_column="lon"
)
ui.show(saved, style="points", color_field="category")
```

Pass `crs="EPSG:<code>"` when the columns are not lon/lat degrees. A GeoDataFrame
keeps its own geometry. A missing, non-numeric or out-of-range column fails the
save with a message naming it.

## How the methods work (for explaining results to users)

When users ask "how was this analysis performed?" or "what does this score mean?",
use these explanations. Do not speculate beyond what the method actually does.

### `detect_route_deviations`

Learns typical (state → next-position) patterns from the entire fleet, then at
regular intervals along each entity's track, predicts where it should go next and
measures how far the actual path diverged. "State" = position + speed + bearing +
time-of-day, weighted by product kernels (von Mises for bearing, Gaussian for
speed, cyclic Gaussian for time-of-day — all from the unified kernel library in
`fangorn.roots.geospatial.science.kde.kernels`). Scoring metric: ADE (Average Displacement Error) in
km — mean great-circle distance between predicted and actual positions across
evaluation points.

High score = vessel consistently went where the fleet-learned model didn't predict.

**What it does NOT tell you:** Why the vessel deviated. Possible causes include
weather avoidance, route optimization, data gaps, or genuinely unusual behavior.
A high score is statistical, not operational — do not claim intent or illegality.

**Key limitation:** The baseline is built from the same data being scored (no
train/test split). This is negligible for large fleets (any one entity is <0.1%
of the transition table) but may attenuate scores for datasets with <20 entities.
The model is kinematic-only — no weather, currents, or external context.

### `build_kde` + `find_hotspots`

Product KDE: multiplies spatial × temporal × speed × bearing kernels. Adaptive
bandwidth (dense areas get sharp peaks, sparse areas get smooth coverage).
Hotspots = watershed segmentation on the density surface. They represent
concentrated *observed activity* — not necessarily ports or facilities.

### `score_pattern` / `find_anomalous_entities`

`score_pattern`: z-score-like comparison of a time window against the full
historical baseline. `find_anomalous_entities`: ranks entities by how much their
visit pattern differs from the population norm across multiple dimensions.
