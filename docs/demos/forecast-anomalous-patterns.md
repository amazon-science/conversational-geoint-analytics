# Forecast Anomalous Area Patterns Demo

Scenario 4. An analyst profiles an area's normal traffic behaviour and gets
a report, then asks for a recurring forecast: predict where current vessels are
heading, compare that against the behavioural baseline, and alert when the *forecast*
looks anomalous — warning before the change happens rather than after.

Uses **DMA AIS data for the approaches to Gothenburg** — the Vinga anchorage and the
northern Kattegat lanes. That area is chosen because this story is the only one that
needs both halves at once: an area rich enough to profile, and a fine enough
observation cadence to forecast from. See
[Why this area](#why-dma-gothenburg-and-not-omtad-fremantle).

---

# Run the demo

Total: ~12 minutes.

**Before you start:** cluster up (`make dev`), AWS credentials valid
(`make refresh-creds`), `S3_BUCKET` set in `.env`, and the source data fetched once —
this story shares the DMA source with the rendezvous demos:

```bash
./packages/demos/scripts/fetch-data.sh --source dma
```

49 MB from a public repository, about five seconds, no credentials needed.

### 1. Create a fresh workspace

Create one in the UI and note its name. Use a new one per run — datasets are
workspace-scoped, so a workspace you have already demoed in holds that run's derived
datasets and the agent may answer from one of those.

### 2. Prepare the data

```bash
./packages/demos/scripts/prepare-dataset.sh \
    --dataset-file packages/demos/datasets/ais-gothenburg-approaches.json \
    --workspace <your-workspace-name> \
    --input data/dma/processed \
    --bbox "57.45,11.40,57.85,12.10" \
    --source-start 2019-01-01 --source-end "2019-03-31T13:00:00Z" \
    --split-at "2019-03-30T13:00:00Z"
```

Three months of history ending at the demo instant, plus 24 hours after it held back
for step 6.

### 3. Profile the area and get a report

Open your workspace in the UI as `admin`, start a chat, and paste:

Pull the AIS data for the Gothenburg approaches (bounding box 11.40 to 12.10
longitude, 57.45 to 57.85 latitude) for the last three months. Then build a profile
of typical traffic behaviour here — departure angles, dwell times, traffic density,
and the schedule by time of day and day of week. Write it up as a report I can
export, with the plots.

Expect ~44,500 position reports across ~1,990 vessels. See
[what to watch for](#what-to-watch-for-in-the-profile).

### 4. Ask for the forecast

Next, paste:

Now I'd like to get ahead of changes here rather than react to them. Can you work
out where the vessels currently out there are likely to end up over the next few
hours, compare that against what's normal for this area, and tell me whether it
looks like it is heading somewhere unusual? Run it once a day and let me know when
it does.

The horizon, the comparison, the metric and the threshold are all the agent's to
settle. Each has a measured right answer, and two of them it can get wrong quietly:
[What the agent has to work out](#what-the-agent-has-to-work-out).

### 5. Check the schedule registered

The plan should be scheduled for daily execution. Compress it for the recording and
say so — see [cadence](#cadence).

### 6. What actually happened (optional)

```bash
./packages/demos/scripts/publish-feed.sh \
    --replay-dir data/replay/ais-gothenburg-approaches --duration 3
```

Delivers the following 24 hours over ~3 minutes. Then ask:

The next day's traffic has come in. How did the forecast compare to what actually
happened?

### Reset for another run

Create a new workspace and repeat from step 2.

---

# Reference

## Prerequisites

- Running k3s cluster with Fangorn deployed (`make dev`)
- AWS credentials valid (`make refresh-creds` if expired)
- `S3_BUCKET` set in `.env`
- `uv`, `aws` CLI, `jq`, `curl` on PATH
- `./packages/demos/scripts/fetch-data.sh --source dma` — 49 MB, public, once

## Why DMA Gothenburg and not OMTAD Fremantle

This is the only story that needs area profiling *and* trajectory forecasting in the
same place. Two others each need one half:
[location-change](location-change-detection.md) profiles an area and never predicts;
[rendezvous](rendezvous-prediction.md) predicts and never profiles.

Fremantle on OMTAD profiles adequately but has a 65-minute observation cadence, which
forces a 6.5-hour minimum prediction step — so the forecast half cannot be done there
at any useful resolution. DMA's 10-minute cadence gives 1-hour steps.

Having to move to DMA turned out to *improve* the profiling half. Measured across
both sources for the four dimensions the story asks about:

| | Fremantle (OMTAD) | **Gothenburg (DMA)** |
|---|---|---|
| Observation cadence | 65 min | **10 min** |
| Observations | 26,108 | **63,455** |
| Observations per day | 24 | **189** |
| Dwell — share stopped | 24.5% | **44.9%** |
| Schedule — hour-of-day amplitude | 1.4x | **2.15x** |
| Schedule — day-of-week amplitude | 1.19x | **1.48x** |
| Departure angles — bins over 8% | 4 | **6** (top bin only 15%) |
| hour × day-of-week cells filled | 168/168, min 109 | **168/168, min 151** |

The schedule dimension is the one that matters. Fremantle runs continuously — hourly
traffic varies only 1.4x and day-of-week is essentially flat — so the "times of day
and days of week" the story asks for is barely there — and the periodicity analysis
now rejects a series with no variation rather than reporting a rhythm in it, so
Fremantle simply returns nothing to narrate. Gothenburg has a genuine
diurnal shape, smoothly rising from 0.5x the mean at 01:00 to 1.2x at 18:00, and
enough observations per hour × day-of-week cell (min 151) to condition on both axes
rather than one.

I also measured the Øresund ferry crossings on the theory that scheduled ferries
would give the strongest rhythm. They do not — 1.47x hourly and only 2.3% stopped,
because the source's voyage-length filter drops short repetitive crossings. Worth
recording so nobody re-runs that idea.

## What the agent has to work out

None of this is in the prompt, and none of it should be. Each has a measured right
answer.

### Comparing against the matching time of day

The area has a real 2.15x daily rhythm, so an evening forecast legitimately sits well
above the daily mean. *Expected:* the comparison is time-conditioned. Against an
all-hours average the forecast reads as anomalous every evening — a failure that looks
like a working alert.

### Deriving the kernels from diagnostics

`AnalyzeSignal` exists to say which kernels to combine and at what bandwidth. The
stock 80 km spatial default collapses the whole area into one hotspot; the derived
value is sub-kilometre and resolves the anchorage separately from the lanes that
feed it — read the actual figure off `AnalyzeSignal` rather than quoting one here,
since it is derived from this region's own point spacing. *Expected:* the agent
runs the diagnostics and uses what they report, audibly — that is the difference
between this and a dashboard with a hand-tuned threshold.

### A named metric with a defended threshold

*Expected:* both stated, and the threshold argued for rather than picked.

### The forecast horizon is 6 hours, not "tomorrow"

The story asks where vessels will be *tomorrow*. That is not supportable and the
demo should not pretend otherwise. Measured prediction error against held-out track,
at 3 km bandwidth:

| Horizon | Median error | p95 | Separation |
|---|---:|---:|---:|
| 1 h | 1.5 km | 12.6 km | 8.3x |
| 2 h | 2.4 km | 20.6 km | 8.4x |
| 3 h | 3.7 km | 29.8 km | 8.1x |
| **6 h** | **10.5 km** | **44.2 km** | **5.6x** |
| 24 h | — | — | meaningless |

Six hours is the outer edge of usefulness and is what the step 4 prompt asks for. The
*schedule* is still daily, which is the part of the story that carries over: a monitor
that runs each day and forecasts the hours ahead.

Note the asymmetry — the KDE half projects to any future time perfectly happily,
because a cyclic kernel just evaluates at the requested hour. It is the trajectory
half that decays. Say so if asked why the forecast is not 24 hours.

## Cadence

Step 4 asks for daily execution and the plan should carry that. Compress it to ~2
minutes for the recording and state the difference on camera:

> "In production this runs once a day. I've set it to two minutes so you can see it
> complete."

Do not put both cadences in the prompt — the agent will reconcile them by picking one.

## Parameters

| Parameter | Value | Why |
|---|---|---|
| `--bbox` | `57.45,11.40,57.85,12.10` | Gothenburg approaches, ~44 × 42 km. Includes the Vinga anchorage, which supplies the dwell signal, and the lanes feeding it, which supply the moving vessels the forecast needs. |
| `--source-start` | `2019-01-01` | ~44,500 observations of history — 265 per hour × day-of-week cell, enough to condition the KDE on both axes. |
| `--split-at` | `2019-03-30T13:00:00Z` | Chosen by measurement: 8 vessels underway, each with a full 6 hours of prior track to forecast from, plus one stopped. Of 527 hours in March, 360 have at least 4 movers; this is among the best. |
| `--source-end` | `2019-03-31T13:00:00Z` | 24 hours past the split, so step 6 can show what actually happened. |
| `--duration` | `3` (minutes) | Step 6 only. The forecast itself reads history. |
| *no* `--identities` | — | Real DMA MMSIs pass through, as with the rendezvous demos. |

Agent-facing settings: `step_offset=6` and `sampling_interval_min=10` (1-hour steps),
`bandwidth_km=3`, `prediction_horizon_hours=6`. The tool defaults of 5 km and 6 hours
are tuned for open ocean; this is a confined approach.

## What to watch for in the profile

| Dimension | Tools | What good looks like |
|---|---|---|
| Traffic density | `AnalyzeSignal` → `BuildKDE` → `FindHotspots` | The Vinga anchorage resolving as a distinct cluster from the transit lanes |
| Dwell times | `SegmentTracks` → `TagVisits` → `AnalyzeDwell` | A dwell distribution per hotspot. 44.9% of observations are stopped, so there is a lot to characterise |
| Departure angles | `AnalyzeSignal(circular)`, `ProfileRegion` | Six directional bins over 8%, top bin only 15% — genuinely multimodal, not one lane |
| Schedules | `AnalyzeSignal(periodicity)`, `DetectCycles` | A ~24 h cycle, 2.15x peak-to-trough. Unlike Fremantle, a real answer exists here |

**Kernel choice must come from the diagnostics.** `AnalyzeSignal` exists to tell the
agent which kernels to combine and at what bandwidth; the story's differentiator is
the agent reading that and acting on it rather than accepting defaults. If it reaches
a cyclic kernel for time-of-day and a circular kernel for bearing *because the
diagnostics said so*, get that reasoning on camera — it is beat 3 of the recording
and the difference between this and a canned pipeline.

## Substitutions to state on camera

- **Region.** Gothenburg approaches, not any named operational area. Locations are
  placeholders in this story.
- **The forecast horizon is 6 hours, not 24.** With the reason: trajectory prediction
  error passes 10 km median at 6 hours and is meaningless at 24. The daily *schedule*
  is unchanged.
- **The schedule cadence is compressed** to ~2 minutes for the recording.
- **Time is shifted, not scaled.** The underlying data is early 2019, shifted so the
  history ends now. Shifted rather than compressed because hour-of-day and
  day-of-week structure is exactly what the baseline profiles.
- **If the anomaly is induced, say which.** See below.
- **Identity.** Runs as `admin`: `prepare-dataset.sh` registers the dataset as
  the `KEYCLOAK_USERNAME` user (default `admin`), and a workspace's data is
  readable only by its members, so sign in as that user and use a workspace it
  belongs to.

## Making the forecast anomalous

Beat 6 of the recording is the alert firing, and that needs a forecast that actually
diverges from the baseline. On an ordinary day it will not — which is correct
behaviour and worth showing once as the null case, but it does not produce an alert.

The anomaly has to be induced, and it has to be induced in the **vessel states the
forecast is computed from** — the last observations before the split — not in the
data that arrives afterwards. Rotating the courses of the vessels underway at the
demo instant sends their predicted routes off-lane and into low-density cells, which
is precisely what the comparison metric should catch.

The toolchain cannot currently do this: `--modify` applies only to the tail, the
portion the feed delivers, because that is where an induced change belongs — it is
what [location-change](location-change-detection.md) uses it for. A
`--modify-scope recent` that applies the modification to the last N hours before the
split would cover this story, and is the smallest change that makes beat 6
recordable. Until then, steps 3 to 5 are demonstrable and step 6 is not.

## Troubleshooting

### The forecast is flagged anomalous every evening
The comparison is against an all-hours baseline rather than the matching time of day.
The area has a real 2.15x daily rhythm, so an evening forecast legitimately sits well
above the daily mean. Ask for a time-conditioned comparison.

### Only one hotspot, covering the whole area
Bandwidth is at the 80 km default instead of being derived. Ask the agent to run
`AnalyzeSignal` first and use the bandwidth it reports.

### The schedule analysis reports an implausible period
The analysis itself is sound here — the counts path reindexes sparse bins onto a
regular grid with zero fill, and each detected period keeps its own p-value. The
expected answer is a ~24 h cycle at 2.15x; if something else appears, treat it as a
finding about the data rather than a tool defect.

### No data found
- Check `ais-gothenburg-approaches` is registered in the xylem catalogue
- Check S3: `aws s3 ls s3://$S3_BUCKET/<workspace-id>/replay/gothenburg-ais/` should
  show `000_head.parquet`

## Architecture

```
┌──────────────────────────────────────────────────────────────┐
│ prepare-dataset.sh              (step 2)                     │
│   DMA processed parquet -> bbox slice, shift timestamps       │
│     -> upload the HISTORY only, register dataset             │
└───────────────────────────┬──────────────────────────────────┘
                            │
┌───────────────────────────▼──────────────────────────────────┐
│ S3: s3://bucket/<workspace-id>/replay/gothenburg-ais/        │
│   000_head.parquet    3 months of history, at prep           │
│   100_batch.parquet   the following 24 h, step 6 only        │
└───────────────────────────┬──────────────────────────────────┘
                            │ DuckDB read_parquet(glob)
┌───────────────────────────▼──────────────────────────────────┐
│ Fangorn platform (k3s)                                       │
│                                                              │
│  AnalyzeSignal ────────→ which kernels, what bandwidth        │
│       ↓                                                      │
│  BuildKDE + FindHotspots, TagVisits + AnalyzeDwell,          │
│  ProfileRegion, DetectCycles          -> report   (step 3)   │
│       ↓                                                      │
│  BuildTransitionTable ─→ population movement model            │
│       ↓                                                      │
│  PredictTrajectory ────→ 6 h forecast for vessels underway    │
│       ↓                                                      │
│  forecast vs KDE at the matching hour -> divergence metric    │
│       ↓                                                      │
│  Scheduled daily plan -> threshold -> notification (step 5-6)│
└──────────────────────────────────────────────────────────────┘
```

Append-only: the feed adds observations for a period after the history and never
rewrites one already reported.
