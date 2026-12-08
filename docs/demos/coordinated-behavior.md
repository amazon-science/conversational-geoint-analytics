# Coordinated Behavior Detection Demo

Scenario 5. An analyst asks for pairs of vessels that have repeatedly
deviated from their expected routes *at the same time as each other*, and the agent
produces a ranked coordination matrix — correlation in time without any requirement
of proximity in space.

Uses **DMA AIS data for the Danish Straits**, the whole region rather than a
sub-area. This is the one story where the source region matters more than the source:
see [Why the whole region](#why-the-whole-region-and-not-a-sub-area).

---

# Run the demo

Total: ~10 minutes.

**Before you start:** cluster up (`make dev`), AWS credentials valid
(`make refresh-creds`), `S3_BUCKET` set in `.env`, and the source data fetched once —
shared with the rendezvous and forecast demos:

```bash
./packages/demos/scripts/fetch-data.sh --source dma
```

49 MB from a public repository, about five seconds, no credentials needed.

### 1. Create a fresh workspace

Create one in the UI and note its name. Use a new one per run — datasets are
workspace-scoped, so a workspace you have already demoed in holds that run's derived
datasets.

### 2. Prepare the data

```bash
./packages/demos/scripts/prepare-dataset.sh \
    --dataset-file packages/demos/datasets/ais-danish-straits.json \
    --workspace <your-workspace-name> \
    --input data/dma/processed \
    --source-start 2019-01-01 --source-end "2019-04-01" \
    --split-at "2019-03-31T23:00:00Z"
```

Everything is history — this story is retrospective, so there is no feed and nothing
arrives during the demo. 721,021 observations across 2,627 vessels: roughly 594,000
for training the predictor and 127,000 across 1,019 vessels in the analysis window.

### 3. Ask the question

Open your workspace in the UI as `admin`, start a chat, and paste:

Can you find pairs of vessels in the Danish Straits that look like they have been
acting together over the last couple of weeks? I'm interested in vessels that made
significant unexpected departures from their normal routes at around the same time
as each other, and that have done it on more than one occasion.

That is the whole prompt. Everything the analysis needs beyond it — how extreme a
departure has to be before it counts, how close in time is "the same time", and
which apparent coordination is an artefact of the data's edges — the agent has to
work out for itself. [What it should conclude](#what-the-agent-has-to-work-out) sets
out the right answers and why, so you can tell on camera whether it got there.

### 4. What the answer should be

**On unmodified data: no pairs survive.** That is the correct answer and it is worth
showing — at the top 1% with a boundary guard, real traffic in this region produces
15 deviation events across 11 vessels and **zero** pairs that deviate together more
than once.

That makes the null case the default, which is unusual and useful: the analyst sees
what "nothing here" looks like before seeing what a finding looks like.

To show a finding, the fixture needs an injected coordinated pair — see
[Producing a finding](#producing-a-finding).

### 5. Show why it is a finding, not a coincidence

The count matrix on its own is not convincing. Two things make it legible:

- **The chance baseline.** Shuffling *when* each vessel's deviations happened, while
  keeping how many it had, produces a maximum pair count of 1 at this threshold (200
  shuffles, 95th percentile). So a pair with count 4 or more is not something chance
  produces here.
- **The two tracks side by side**, with their deviation moments aligned on a shared
  timeline. This is the beat that makes "coordinated" mean something.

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

## Why DMA and not OMTAD

This story runs route-deviation scoring across an entire fleet, so it needs the same
things the [rendezvous demo](rendezvous-prediction.md) needs: a fine observation
cadence and many vessels. OMTAD's 65-minute cadence forces a 6.5-hour minimum
prediction step, at which measured deviation separation collapses to 5.6x; DMA's
10-minute cadence supports a 2-hour horizon at 8.4x.

It also needs *enough vessels to pair up*. The analysis window here holds 1,019
vessels. On OMTAD's West Grid roughly 50 vessels are spread across 11° × 21°, and the
pair matrix would be built from a handful of tracks that never interact.

## Why the whole region and not a sub-area

The other DMA demos slice to a bbox. This one deliberately does not, and the reason
is the dominant false-positive mechanism for this story.

Route deviation currently flags vessels for merely leaving the dataset's spatial
coverage: the track truncates, the prediction runs on past the last observation, and
the vessel is scored as having deviated. Vessels leave through the same few exits at
overlapping times, so those artefacts **co-occur systematically** — and the `count > 1`
filter, which exists to suppress coincidence, would promote them instead. A pair that
repeatedly leaves the region together becomes the top "coordinated" result.

Slicing to a bbox makes this worse, because it creates new artificial edges wherever
the box cuts across real traffic. Registering the whole region means the only edges
are the data's own.

Measured on this data, extreme deviations really do cluster at the boundary:

| deviation threshold | events | within 10 km of edge | within 20 km | median edge distance |
|---|---:|---:|---:|---:|
| p50 | 1,402 | 16% | 31% | 29 km |
| p90 | 281 | 20% | 32% | 29 km |
| p95 | 141 | 26% | 36% | 26 km |
| **p99** | **29** | **31%** | **48%** | **22 km** |

The more extreme the deviation, the closer to the edge it is — the signature of
censoring rather than behaviour. Median deviation by distance from the edge tells the
same story: 11.8 km within 10 km of the edge, against 7.5 km in the deep interior
40–80 km in.

## What the agent has to work out

Three judgements decide whether the answer means anything. None of them belongs in
the user's prompt — an analyst would not know them, and a tool that needs to be told
them is not doing the work. Each is measured on this data, so you can check the
agent's choice against the right answer.

### How extreme a departure has to count

The story asks for pairs that coincide on more than one occasion. Whether `count > 1`
means anything at all depends entirely on how rare a "departure" is. Against a
permutation null — each vessel's number of deviation events held fixed, timings
shuffled, 200 times:

| deviation cutoff | observed max pair count | null median | null p95 | is `count > 1` meaningful? |
|---|---:|---:|---:|---|
| top 5% (≥58.8 km) | 2, across 6 pairs | 2 | **2** | **No — chance produces exactly this** |
| top 1% (≥96.5 km) | 1, across 0 pairs | 1 | **1** | **Yes** |

At the top 5%, 73 of 120 vessels have at least one event, so pairs sharing a 2-hour
bucket are routine and all six qualifying pairs are indistinguishable from noise. At
the top 1% the events are rare enough that co-occurrence carries information.

**Expected:** the agent picks a strict cutoff and can say why. If it uses a loose one
and returns six pairs, it has produced noise — and the permutation baseline is the
argument, so if it cannot make that argument the finding is not supported.

### That the data's edges manufacture coincidence

Vessels are scored as deviating when they leave the data's spatial coverage — the
track truncates and the prediction runs on past the last observation.
Vessels exit through the same few places at overlapping times, so these artefacts
**co-occur systematically** and the `count > 1` filter promotes them rather than
suppressing them. A pair that repeatedly leaves the region together becomes the top
"coordinated" result.

Measured here, extreme deviations really do cluster at the boundary:

| deviation cutoff | events | within 10 km of edge | within 20 km | median edge distance |
|---|---:|---:|---:|---:|
| top 50% | 1,402 | 16% | 31% | 29 km |
| top 5% | 141 | 26% | 36% | 26 km |
| **top 1%** | **29** | **31%** | **48%** | **22 km** |

The more extreme the deviation, the closer to the edge — the signature of censoring
rather than behaviour. Median deviation falls from 11.8 km near the edge to 7.5 km in
the deep interior. Excluding a 20 km margin cuts 29 events to 15 and removes every
pair.

**Expected:** the agent notices that its top pairs sit near the coverage edge and
discounts them. If the leading result is a pair that leaves the region together,
that is the failure this data is most likely to produce.

### How close in time is "the same time"

The deviation scoring stride is the finest resolution at which two events can be
called simultaneous. Shorter than that is below the measurement; longer inflates
coincidence, because a wider bucket catches more unrelated pairs.

**Expected:** the agent states the window it used. "Deviated at the same time" is
meaningless without it.

## Parameters

| Parameter | Value | Why |
|---|---|---|
| *no* `--bbox` | — | The whole region, so the only spatial edges are the data's own. See above. |
| `--source-start` | `2019-01-01` | ~594,000 observations across 2,385 vessels before the analysis window — the population the predictor trains on. |
| `--split-at` | `2019-03-31T23:00:00Z` | The end of the dense quarter. Everything is history; the tail is ~400 rows and nothing is fed during the demo. |
| `--source-end` | `2019-04-01` | Stops before the sparse remainder of the year. |
| *no* `--identities` | — | Real DMA MMSIs pass through, as with the other DMA demos. |
| *no* feed | — | Retrospective analysis. `publish-feed.sh` is not used. |

Agent-facing settings: `step_offset=6` and `sampling_interval_min=10` (1-hour steps),
`bandwidth_km=3`, `prediction_horizon_hours=2`, `eval_interval_hours=2`. The tool
defaults of 5 km and 6 hours are tuned for open ocean.

**The analysis window is 11 days, not the story's 3 months.** Every number above was
measured on 2019-03-21 to 03-31, the dense end of the source data. Co-deviation
opportunities grow with the window, so a longer window raises the chance ceiling and
the permutation baseline would have to be re-measured. Keep the window as documented
or re-derive the null.

## Producing a finding

On unmodified data the honest answer is "no coordinated pairs", which is worth
showing but is not a finding. A recording that ends there has no beat 5.

A finding requires an injected pair: two vessels given synchronised deviations at
four or five separate times, placed **deeper than 20 km from the region edge** so they
survive the boundary guard, and **far apart from each other** so the result is
genuinely remote synchronisation rather than two vessels in the same lane reacting to
the same thing. Four episodes clears the permutation ceiling of 1 with margin.

The contrast is what makes the demo work: the injected pair at count 4–5, every real
pair at 0–1. That shows the `count > 1` filter doing its job rather than asserting
that it would.

The toolchain cannot yet produce this. `--modify` applies one of a fixed set of
perturbations to *all* vessels in the tail; this needs a mode that targets two named
vessels at chosen times within the head. Until then steps 2 to 4 are demonstrable —
including the null result — and step 5 is not.

## Substitutions to state on camera

- **Region and fleet** are placeholders. The capability is the reasoning chain.
- **The analysis window is 11 days, not 3 months**, because the chance baseline was
  measured on that window.
- **Coordination is an inference, not a finding.** Two vessels deviating in the same
  2-hour bucket is a correlation. Shared weather, a traffic-separation change, a
  naval exercise and a coincident AIS gap all produce it. Say this explicitly — the
  ticket requires it, and the permutation baseline is what makes the claim defensible
  rather than rhetorical.
- **If the pair is injected, say so**, and say how many episodes were injected.
- **Time is shifted, not scaled.** The underlying data is early 2019.
- **Identity.** Runs as `admin`: `prepare-dataset.sh` registers the dataset as
  the `KEYCLOAK_USERNAME` user (default `admin`), and a workspace's data is
  readable only by its members, so sign in as that user and use a workspace it
  belongs to.

## Watch for these on camera

**A pair that shares a shipping lane.** The strongest real pair found in scouting had
both vessels in the Øresund at the same time — correlated because they were in the
same traffic, not because they were coordinating. Check the two tracks are actually in
different places before calling it remote synchronisation.

**A pair with coincident AIS gaps.** A data gap produces a large apparent deviation
on resumption, so two vessels with
overlapping gaps present as a coordinated pair. Hard to spot live, so check gap
structure before believing a pair.

**Deviation magnitudes measured against a flawed expectation.** Beam search
currently carries the initial speed through every step, so predicted routes are
kinematically inconsistent and the deviation they imply is off.

## Troubleshooting

### Too many pairs, all of them unconvincing
The deviation threshold is at the top 5% rather than the top 1%. At p95, 73 of 120
vessels have an event and co-occurrence is chance. Tighten to p99.

### The top pairs are all near the region edge
The boundary guard was not applied. Roughly half of extreme deviations sit within
20 km of the data edge. Exclude them.

### Every vessel looks anomalous
The predictor was trained on too little, or on one vessel. `BuildTransitionTable`
rejects a single-entity table, which is the right behaviour — train on the fleet.

### No data found
- Check `ais-danish-straits` is registered in the xylem catalogue
- Check S3: `aws s3 ls s3://$S3_BUCKET/<workspace-id>/replay/danish-straits-ais/`
  should show `000_head.parquet`

## Architecture

```
┌──────────────────────────────────────────────────────────────┐
│ prepare-dataset.sh              (step 2)                     │
│   DMA processed parquet, whole region, no bbox slice          │
│     -> shift timestamps, upload the history portion            │
└───────────────────────────┬──────────────────────────────────┘
                            │ DuckDB read_parquet(glob)
┌───────────────────────────▼──────────────────────────────────┐
│ Fangorn platform (k3s)                                       │
│                                                              │
│  RunSQLQuery ───────────→ 3 months of fleet traffic          │
│       ↓                                                      │
│  BuildTransitionTable ──→ fleet-normal movement model        │
│       ↓                                                      │
│  DetectRouteDeviations ─→ per-vessel, per-window deviations   │
│       ↓                   (needs timestamps + all vessels)    │
│  analytics.sql() ───────→ filter to top 1%, drop within       │
│       ↓                   20 km of the edge, self-join on     │
│       ↓                   2-hour buckets, count per pair      │
│  ranked pair matrix, count > 1              (steps 3-5)      │
└──────────────────────────────────────────────────────────────┘
```

No feed, no plan, no schedule, no alert — which makes this the most self-contained of
the six stories. It is also the only one where the agent does relational reasoning
over the output of its own analytical tool, which is the thing worth showing.
