# Coordinated Behavior Detection — Rendezvous Demo

Scenario 6. An analyst names one vessel of interest and asks whether it has
ever left its expected route *in order to* close on another vessel — and whether it has
done so with the same partner more than once.

Uses **DMA AIS data for the Danish Straits**, whole region. The pattern is **real**: over
February and March 2019, vessel `265797830` met four different vessels at sea, and one
of them **twice, eleven days apart**. Nothing is planted.

> **Overlaps with the [rendezvous prediction demo](rendezvous-prediction.md).** Both
> centre on `265797830`, because it is the only vessel in this data with a genuine
> repeat partner. They ask opposite questions in opposite time directions — that one
> predicts its *next* meeting, this one looks back and finds it has met the same vessel
> before. See [Overlap with Scenario 3](#overlap-with-scenario-3) for how to keep
> the two recordings distinct, and for the alternative if you would rather they share
> nothing.

---

# Run the demo

Total: ~10 minutes.

**Before you start:** cluster up (`make dev`), AWS credentials valid
(`make refresh-creds`), `S3_BUCKET` set in `.env`, and the source data fetched once —
shared with the other DMA demos:

```bash
./packages/demos/scripts/fetch-data.sh --source dma
```

49 MB from a public repository, about five seconds, no credentials needed.

### 1. Create a fresh workspace

Create one in the UI and note its name. Use a new one per run — datasets are
workspace-scoped.

### 2. Prepare the data

```bash
./packages/demos/scripts/prepare-dataset.sh \
    --dataset-file packages/demos/datasets/ais-danish-straits.json \
    --workspace <your-workspace-name> \
    --input data/dma/processed \
    --source-start 2019-01-01 --source-end "2019-04-01" \
    --split-at "2019-03-28T06:00:00Z"
```

Everything the demo needs is history — this is retrospective, so no feed is started
and nothing arrives during the recording. The earlier `--split-at` puts 679,688
observations across 2,556 vessels into history; the ~3.7-day remainder is written as a
drip segment and simply never uploaded.

### 3. Ask the question

Open your workspace in the UI as `admin`, start a chat, and paste:

I'm tracking vessel 265797830 in the Danish Straits. I want to know whether it has
ever deviated from its expected route in order to meet/rendezvous with another
vessel and whether it has done that with the same vessel more than once.

That is the whole prompt. What the agent has to work out unaided — that fleet
movement is the baseline rather than this vessel's own history, how fine a stride
is needed to see a diversion at all, and how close counts as a meeting — is set
out in [What the agent has to work out](#what-the-agent-has-to-work-out).

### 4. What the answer should be

| Partner | Episodes | Closest | Verdict |
|---|---:|---:|---|
| **215058000** | **2** — 16 Mar and 27 Mar | 45 m | **the answer** |
| 248863000 | 1 — 27 Mar | 44 m | excluded by `> 1` |
| 664444000 | 1 — 21 Mar | 478 m | excluded by `> 1` |
| 538006912 | 1 — 21 Mar | 881 m | excluded by `> 1` |

Four real partners; one recurs. The `> 1` filter has something genuine to both keep
and discard, which is what makes it worth showing.

### 5. Show the vessel that came close and was NOT flagged

If time, next ask:

Vessel 304146000 passed within about 500 metres of 265797830 on 21 March. Why is it not on the list?

**Because 265797830 never left its route and never stopped.** `304146000` came within
**518 m** — comparable to `664444000` at 478 m and closer than `538006912`
at 881 m, both of which *are* genuine rendezvous. Proximity alone cannot
tell them apart. Only "did the vessel deviate and stop" can.

Without this contrast a viewer cannot distinguish this capability from a proximity
search. Three more real close passes exist if you want a second example: `275484000`
at 718 m, `235102583` at 968 m, `265882000` at 977 m — all while `265797830` was under
way.

### 6. Drill into one episode (optional)

Show me the 16 March episode — 265797830's predicted route, where it actually went, and 215058000's track on the same map.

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

## What the agent has to work out

None of this belongs in the user's prompt. An analyst would not know it, and a system
that has to be told it is not doing the work. Each has a measured right answer, so you
can judge on camera whether the agent got there.

**That the baseline is the fleet, not this vessel's own history.** Scoring a vessel
against its own past asks whether it is behaving unusually *for itself*, which a
vessel that always does this would pass. `BuildTransitionTable` rejects a
single-entity table for that reason. *Expected:* it trains on the area's traffic, then
scores the one vessel against it.

**That the stride has to be fine enough to see a diversion.** These meetings are
preceded by a diversion lasting a few hours. Evaluate the track every six hours and
the diversion falls between measurements and is invisible — the analysis returns a
confident negative. *Expected:* a stride of about an hour. Observed failing in
practice, at which point the agent concluded the vessel had not deviated.

**That it should scope to the vessel rather than rank the fleet.** Asking for the top
N deviators and looking for this vessel in the list is not the same question, and its
absence carries no information.
*Expected:* it scores the named vessel directly.

**That proximity alone is not the answer.** This is the one that separates the
capability from a distance query, and the contrast case in step 5 is how you test it.
*Expected:* deviation is required, not just closeness — see below.

**That two meetings is a choice, not a statistic.** *Expected:* it says so rather than
presenting `> 1` as principled.

## Why DMA and not OMTAD

Same reasons as the other trajectory stories. OMTAD's 65-minute cadence forces a
6.5-hour minimum prediction step, at which deviation separation collapses to 5.6x
against 8.4x at DMA's 2-hour horizon. And this story needs vessels close enough to
each other to *have* rendezvous at all: OMTAD's ~50 vessels across 11° × 21° give a
median of 0 neighbours within 60 km, DMA's give 22.

More specifically, this story needs the pattern to exist. Real repeated at-sea
meetings between the same two vessels are rare, and DMA has one.

## Why the whole region and not a sub-area

Same reasoning as the [coordinated behaviour demo](coordinated-behavior.md). Route
deviation flags vessels merely for leaving the data's coverage, and slicing to a
bbox adds artificial edges wherever it cuts real traffic. Vessel X ranges over lat
56.86–57.72 and lon 10.58–12.46, comfortably inside the region, so no slice is needed.

Measured on this data, extreme deviations really do cluster at the boundary: 31% of
top-1% deviation events sit within 10 km of the region edge against 16% for median
events. If a flagged episode is near the edge, treat it as an artefact.

## How the fixture was found

Casual proximity is worthless as a signal here. Vessels pass within 2 km of each other
constantly in the Danish Straits — 62,648 such events in an 11-day window involving 990
of 1,006 vessels. That is traffic, not rendezvous.

A **meeting** was defined as: both vessels under 2 knots, within 1 km, sustained 30
minutes or more, more than 15 km from the two dominant anchorages (Skagen Reden and
Vinga, which produce most slow co-locations), and with no more than four other vessels
within 5 km — a pair, not a crowd. Contact runs separated by more than 6 hours count as
separate **episodes**.

Across January to March 2019 that yields **33 pairs with at least one meeting**, and
**exactly one pair with more than one episode**: `215058000` + `265797830`.

That one pair is the whole reason this story is demonstrable on real data. The ticket
anticipated it would have to be planted.

## Why vessel X is the mover

`215058000` is the more prominent half of the pair — 2,650 observations, present across
the quarter — but it is **stationary**: median speed 0.2 knots over 2,818 ten-minute
slots. It gets visited; it never deviates. The story asks whether *vessel X* left its
route to meet someone, so a vessel that never moves cannot be X.

`265797830` is the mover: 316 observations, median 8.0 knots, under way 66% of the
time, six separate appearances between 24 February and 28 March, ranging across the
Kattegat. It goes to the others. Its behaviour — visiting several vessels in sequence,
sitting alongside for hours, returning to the same one — is consistent with a bunkering
or supply vessel working a round, which is worth saying as context.

## Overlap with Scenario 3

Both demos centre on `265797830`, because it is the only vessel in this data with a
genuine repeat partner. Keep them distinct on three axes:

| | Scenario 3 | **Scenario 6** |
|---|---|---|
| Question | who will it meet **next**? | who has it met **before**, repeatedly? |
| Time direction | forward from a chosen instant | backward across five weeks |
| Method | trajectory prediction, ranked candidates | deviation scoring, proximity join, partner counts |
| Episode | the 27 March meeting only | 16 **and** 27 March, plus three others |
| The reveal | a partner 33 km away that proximity ranks 14th | a partner met twice, and three met once |

The 16 March episode is the natural hook: Scenario 3 never sees it, so this demo
opens by finding something the other one missed.

If you would rather the two share nothing, the alternative is `219003966`, which has
five distinct real partners — but each met only once, so `count > 1` returns nothing
and a repeat would have to be planted. A real repeat is stronger evidence than a
planted one, which is why this runbook uses it.

## Parameters

| Parameter | Value | Why |
|---|---|---|
| *no* `--bbox` | — | Whole region, so the only spatial edges are the data's own. |
| `--source-start` | `2019-01-01` | The population the route predictor trains on — the 2,556 vessels in the history portion. |
| `--split-at` | `2019-03-28T06:00:00Z` | Just after vessel X's last observation, so all five of its episodes sit in history. |
| `--source-end` | `2019-04-01` | Stops before the sparse remainder of the year. |
| *no* `--identities` | — | Real DMA MMSIs pass through; this runbook names specific vessels. |
| *no* feed | — | Retrospective. `publish-feed.sh` is not used, so the tail segment stays local. |

Agent-facing settings: `step_offset=6` and `sampling_interval_min=10` (1-hour steps),
`bandwidth_km=3`, `prediction_horizon_hours=2`, `eval_interval_hours=2`. The tool
defaults of 5 km and 6 hours are tuned for open ocean.

Proximity threshold for the join: **2 km**. Wide enough to catch a rendezvous whose
closest approach the 10-minute sampling may miss, tight enough to exclude ordinary lane
traffic. The genuine episodes close to 45 m and 44 m, so the threshold is not doing
delicate work.

## Substitutions to state on camera

- **Vessel and area are placeholders.** The capability is the reasoning chain.
- **The pattern is real, not planted.** Worth saying explicitly, because the ticket
  expected it would have to be planted and because the other demos in this suite do
  induce their signal.
- **The meetings are real; their purpose is not established.** Two vessels genuinely
  spent hours alongside in open water on two occasions. Whether cargo, fuel or people
  moved is not in AIS data and must not be claimed. "Consistent with a transfer" is as
  far as the evidence goes, and a bunkering vessel is a mundane explanation that fits.
- **"Deviation" is model-relative.** It means far from what a fleet-trained predictor
  expected, not far from a filed route. The two are easy to conflate.
- **The `> 1` threshold is a choice.** Two meetings is the minimum that can be called
  repeated. It is not a statistically principled cut-off and should not be presented
  as one.
- **Boundary and gap artefacts.** Both are unresolved: a vessel leaving the data
  extent, or resuming after a reporting gap, scores as having deviated. If a flagged
  episode is one of those, name it.
- **Time is shifted, not scaled.** The underlying data is early 2019.
- **Identity.** Runs as `admin`: `prepare-dataset.sh` registers the dataset as
  the `KEYCLOAK_USERNAME` user (default `admin`), and a workspace's data is
  readable only by its members, so sign in as that user and use a workspace it
  belongs to.

## Reference figures

Vessel X, `265797830`, January to March 2019:

- 316 observations, median 8.0 knots, under way 66% of the time
- Present 24 February to 28 March, in six separate appearances
- Range lat 56.86–57.72, lon 10.58–12.46
- 22 vessels came within 2 km of it at some point; 4 of those were sustained meetings

The repeat partner, `215058000`:

- 2,650 observations, median 0.2 knots — effectively stationary
- Two episodes with X: 16 March 16:20 onward, and 27 March 23:50 onward
- 48 ten-minute slots within 1 km across the two, closest approach 45 m

> These are the real DMA identifiers, because this scenario runs without an identity
> pool. Adding `--identities` would remap them and invalidate every figure here.

## Troubleshooting

### The answer is a list of the area's most anomalous vessels
That is the deviation scorer's aggregate output, not a list of occasions. The story
needs per-window events for vessel X with timestamps, then a join. A leaderboard of
other vessels means the wrong question was answered.

### Everything vessel X does looks like a deviation
The predictor was trained on X's own history rather than the fleet. Fleet-normal is the
baseline — that is the point of step 3's wording, and `BuildTransitionTable` rejects a
single-entity table for exactly this reason.

### A flagged episode is near the region edge
A vessel leaving the data extent scores as deviating. Vessel X's episodes are all
well inside the region; anything at the edge is an artefact.

### The contrast vessel gets flagged too
Then deviation is not actually being required — the query has collapsed into a
proximity search. `304146000` came within 518 m while X was under way at full speed; if
it appears in the answer, the deviation condition is not being applied.

### No data found
- Check `ais-danish-straits` is registered in the xylem catalogue
- Check S3: `aws s3 ls s3://$S3_BUCKET/<workspace-id>/replay/danish-straits-ais/`
  should show `000_head.parquet`

## Architecture

```
┌──────────────────────────────────────────────────────────────┐
│ prepare-dataset.sh              (step 2)                     │
│   DMA processed parquet, whole region, no bbox slice          │
│     -> shift timestamps, upload the history portion          │
└───────────────────────────┬──────────────────────────────────┘
                            │ DuckDB read_parquet(glob)
┌───────────────────────────▼──────────────────────────────────┐
│ Fangorn platform (k3s)                                       │
│                                                              │
│  RunSQLQuery ───────────→ area traffic + vessel X's track     │
│       ↓                                                      │
│  BuildTransitionTable ──→ fleet-normal movement model         │
│       ↓                                                      │
│  DetectRouteDeviations ─→ the occasions X left its route      │
│       ↓                   (needs timestamps, per window)      │
│  analytics.sql() ───────→ join those moments against every    │
│       ↓                   other vessel's position within 2 km │
│       ↓                   -> count partners -> filter > 1     │
│  named repeat partner, plus the close pass that is NOT it     │
└──────────────────────────────────────────────────────────────┘
```

No feed, no plan, no schedule, no alert. Like the coordinated-behaviour story this is
purely retrospective analysis, and the distinctive beat is the agent doing relational
reasoning over the output of its own analytical tool.
