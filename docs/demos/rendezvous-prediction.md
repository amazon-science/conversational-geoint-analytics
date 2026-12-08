# Predict Rendezvous Candidates Demo

Scenario 3. An analyst names one vessel of interest and suspects it is
heading to meet another to exchange cargo or personnel — but has no idea which.
The agent learns movement patterns from historical data, projects the vessel's
route forward, and ranks which other vessels it is most likely to meet.

Uses **DMA AIS data for the Danish Straits** (Kattegat, Øresund, Great Belt). The
rendezvous is **real**: on 27 March 2019, vessel `265797830` transited ~33 km west
across the Kattegat and spent nearly four hours alongside `215058000`, which had
been lying stopped in open water. Nothing about the meeting is constructed.

---

# Run the demo

Total: ~10 minutes.

**Before you start:** cluster up (`make dev`), AWS credentials valid
(`make refresh-creds`), `S3_BUCKET` set in `.env`, and the source data fetched once —
this story uses the DMA source rather than the builder's default, so run it even if
you have already prepared another demo:

```bash
./packages/demos/scripts/fetch-data.sh --source dma
```

49 MB from a public repository, about five seconds, no credentials needed. See
[Prerequisites](#prerequisites) if you want the alternatives.

### 1. Create a fresh workspace

In the UI, create a workspace and note its name. Use a new one per run — datasets
are workspace-scoped, so a workspace you have already demoed in holds that run's
derived datasets.

### 2. Prepare the data

```bash
./packages/demos/scripts/prepare-dataset.sh \
    --dataset-file packages/demos/datasets/ais-danish-straits.json \
    --workspace <your-workspace-name> \
    --input data/dma/processed \
    --source-start 2019-01-01 --source-end "2019-03-28T06:00:00Z" \
    --split-at "2019-03-27T18:10:00Z"
```

No `--identities`: the real DMA identifiers pass through, so the MMSIs on screen are
the genuine ones this runbook names. The two OMTAD demos
([dark-vessel](dark-vessel-monitoring.md), [location-change](location-change-detection.md))
synthesise identities instead, because their source ids are not public vessel
identifiers.

The history ends at the demo instant; the 12 hours after it — during which the
meeting happens — stay on disk until step 5.

### 3. Ask the question

Open your workspace in the UI as `admin`, start a chat, and paste:

I'm watching vessel 265797830 in the Danish Straits. I think it may be planning to
rendezvous with another vessel in order to exchange cargo, personnel, or something
else, but I have no idea which vessel it might want to rendezvous with. Can you
predict the route of this vessel and others in the area to determine which other
vessels may be rendezvous candidates for a meeting within the next few hours?

### 4. What the answer should be

The agent should return **215058000** as the top candidate — a vessel lying stopped
at (57.5768, 11.0492), 33 km west-south-west of the vessel of interest and directly
along its projected course.

The check that matters: **215058000 is only the 14th-closest of the 25 vessels
within 60 km.** Thirteen are nearer, and three of the six *stationary* vessels in
the pool are much nearer — 5–6 km against 33. So neither "what is close" nor "what
is stopped and close" finds it. Only the projected route does. Say this out loud; it
is what separates the capability from a distance query.

### 5. Confirm it happened (optional)

```bash
./packages/demos/scripts/publish-feed.sh \
    --replay-dir data/replay/ais-danish-straits --duration 3
```

Delivers the following 12 hours over ~3 minutes. Then ask:

Did the rendezvous happen? Show me both vessels' actual tracks since we last
looked.

They close to within 1 km about two hours in, reach **45 metres** at closest, and
stay alongside for nearly four hours. The vessel of interest slows from 8.6 knots to
a stop.

### Reset for another run

Create a new workspace and repeat from step 2.

---

# Reference

## Prerequisites

- Running k3s cluster with Fangorn deployed (`make dev`)
- AWS credentials valid (`make refresh-creds` if expired)
- `S3_BUCKET` set in `.env`
- `uv`, `aws` CLI, `jq`, `curl` on PATH

This story uses **DMA** rather than the OMTAD data the builder defaults to, so it
needs its own source. Run this once:

```bash
./packages/demos/scripts/fetch-data.sh --source dma
```

**That is the recommended route and the only one you normally need.** It downloads
49 MB of already-processed data from a public repository in about five seconds, needs
no credentials, and works from a clean checkout with no access to anything private.

It skips the download if the data is already built locally, or if it finds our S3
cache. You do not need to know which happened.

The data is the TrAISformer processed extract of the Danish Maritime Authority's open
AIS archive, from
[their public repository](https://github.com/CIA-Oceanix/TrAISformer/tree/main/data/ct_dma).
Verified byte-identical to the copies every measurement in this runbook was taken on,
so an external run reproduces the same numbers: 1,008,117 observations across 2,875
vessels.

### Building from the DMA archives instead

Only if you specifically need to avoid the third-party mirror, or want ship types and
vessel names, which the processed extract does not carry:

```bash
./packages/demos/scripts/fetch-data.sh --source dma --from-archives \
    --months 3 --days 2019-03-24,2019-03-25,2019-03-26,2019-03-27,2019-03-28
```

This goes to the Danish Maritime Authority's
[own published archives](https://dma.dk/safety-at-sea/navigational-information/ais-data).
Expect **16–18 GB** and a long wait: the 2019 monthly archives are that size, and the
DMA publishes no daily archives for that year, so a whole month must come down even
for a few days. `--days` limits what is decompressed and parsed, not what is
downloaded.

It also **will not reproduce this runbook's numbers.** The processed extract is a
curated subset — voyages meeting a length threshold — while the archives carry every
report from every vessel in the region. The archive route yields a larger population,
so the candidate-pool sizes and the fixture's ranking will differ from the tables
below. The fixture vessels and their meeting are in both.

### Why both routes resample to 10 minutes

A transition table's step is `step_offset × sampling interval`, so the observation
cadence sets the shortest usable prediction horizon. Raw DMA reports every few
seconds; left at that cadence a `step_offset` of 6 spans half a minute rather than an
hour, and every horizon and bandwidth below becomes wrong. Both routes resample, so
the documented settings hold either way.

## Why DMA and not OMTAD

The story asks the agent to consider "all other vessels within a reasonable spatial
distance" of the vessel of interest. That set has to be non-trivial or the ranking
is theatre. Measured on both sources:

| | DMA Danish Straits | OMTAD West Grid |
|---|---|---|
| Median observation interval | **10 min** | 65 min |
| Vessels present per instant | 80 (max 104) | 50 (max 71) |
| **Candidates within 60 km of a moving vessel** | **median 22** | **median 0** |
| Instants with ≥5 candidates | 98% | 1% |

OMTAD spreads ~50 vessels across 11° × 21° of ocean, so they are almost never near
each other — there is nothing to rank. DMA is a confined, busy waterway where a
vessel typically has ~22 neighbours.

The sampling rate compounds it. Transition steps are `step_offset × sampling
interval`, so OMTAD's 65-minute cadence makes the shortest usable prediction horizon
6.5 hours. DMA's 10-minute cadence gives 1-hour steps, and a 2-hour horizon where
median prediction error is 2.4 km:

| Horizon | Median error | p95 | Separation |
|---|---:|---:|---:|
| 1 h | 1.5 km | 12.6 km | 8.3x |
| **2 h** | **2.4 km** | **20.6 km** | **8.4x** |
| 3 h | 3.7 km | 29.8 km | 8.1x |
| 6 h | 10.5 km | 44.2 km | 5.6x |

Measured at bandwidth 3 km on a table trained from 1 Jan – 20 Mar 2019. A 2-hour horizon
covers the 33 km to the meeting point at the vessel's 8.6 knots, with error well
inside the spacing between candidates.

## How the fixture was found

Passing within a couple of kilometres is ordinary traffic in the Danish Straits —
62,648 such events occur in an 11-day window, involving 990 of 1,006 vessels. That
is not a rendezvous.

A genuine meeting was defined as: both vessels under 2 knots, within 1 km, sustained
30 minutes or more, more than 15 km from the two dominant anchorages (Skagen Reden
and Vinga, which produce most slow co-locations), and with no more than four other
vessels within 5 km — so it is a pair, not a crowd. **Six pairs** in the window
qualify. This is the strongest of them:

- Both vessels have continuous 10-minute coverage in the hours before the demo
  instant, so the predictor has a real track to extrapolate from
- Both appear in the training period, so neither is a cold start
- The partner is 33 km away at the demo instant — far enough to be non-obvious
- The contact holds under 1 km for nearly four hours, closing to 45 m, so it is
  unambiguous

`265797830` meets a *second* vessel (`248863000`) later the same night, which is
consistent with a bunkering or supply vessel working a round. Worth mentioning as
context, but the demo only claims the one meeting.

## Parameters

| Parameter | Value | Why |
|---|---|---|
| `--source-start` | `2019-01-01` | ~590k observations across Jan–Mar, the dense part of the DMA year. Plenty for a population transition table. |
| `--split-at` | `2019-03-27T18:10:00Z` | The demo instant. Two hours before first contact, with the vessel of interest already turned onto its westerly heading. |
| `--source-end` | `2019-03-28T06:00:00Z` | 12 hours past the split, so the meeting plays out for the optional confirmation. |
| `--duration` | `3` (minutes) | Only used in step 5. The prediction itself needs no feed — everything it reads is history. |
| *no* `--modify` | — | The rendezvous is real. Nothing is induced. |
| *no* `--speed` | — | Timestamps shifted only. |

## What the agent has to work out

None of these settings is in the prompt, and none should be — an analyst would not
know them. Each has a measured right answer, so you can judge whether the agent got
there.

| Step | Tool | What it should reach |
|---|---|---|
| Query the area's recent history | `RunSQLQuery` | The whole ROI, not just near the vessel — the transition table is a population model |
| Learn movement patterns | `BuildTransitionTable` | `step_offset=6`, `sampling_interval_min=10` (→ 1-hour steps), `bandwidth_km=3` |
| Project the vessel forward | `PredictTrajectory` | `prediction_horizon_hours=2`, `mode=diverse`, `n_branches=8` |
| Rank the candidates | — | Select vessels within ~60 km, project each, score route intersection |

`BuildTransitionTable` rejects a table built from a single entity, which is correct
here — the agent must train on the population and then predict the individual. If it
tries to train on `265797830` alone it will be refused, and that refusal is worth
showing rather than editing out.

The stock defaults are 5 km bandwidth and a 6-hour horizon, both tuned for open
ocean. This is a confined strait, and at 6 hours median prediction error passes 10 km
— wide enough that the ranking stops meaning anything. *Expected:* the agent derives
the bandwidth from the data and picks a horizon that matches the question ("the next
few hours"), rather than accepting the defaults. If the predicted routes come out wide
and mushy, that is what happened.

## Substitutions to state on camera

- **Region.** The Danish Straits, not any named operational area. The story's shape —
  one vessel of interest, an unknown partner, a ranked prediction — is what is being
  demonstrated.
- **The meeting is real, but its purpose is not established.** Two vessels genuinely
  spent nearly four hours alongside in open water. Whether cargo or personnel moved is not
  in AIS data and must not be claimed. "Consistent with a transfer" is as far as the
  evidence goes.
- **Time is shifted, not compressed.** The underlying data is March 2019, shifted so
  the demo instant is now.
- **Identity.** Runs as `admin`: `prepare-dataset.sh` registers the dataset as
  the `KEYCLOAK_USERNAME` user (default `admin`), and a workspace's data is
  readable only by its members, so sign in as that user and use a workspace it
  belongs to.

## The candidate pool at the demo instant

25 vessels reporting within 60 km of `265797830`, nearest first, from the built
artifact. The vessel of interest is at (57.6110, 11.6025) doing 8.6 knots on 261°;
its last report is 8 minutes before the demo instant, so a query has to take each
vessel's latest observation rather than a single timestamp. The correct answer is
bolded:

| MMSI | Distance | SOG | COG |
|---|---:|---:|---:|
| 266258000 | 5.1 km | 0.3 | 144 |
| 219775000 | 5.5 km | 0.0 | 287 |
| 266476000 | 6.3 km | 0.1 | 1 |
| 636011640 | 18.4 km | 10.6 | 161 |
| 309146000 | 18.5 km | 15.4 | 319 |
| 219015298 | 19.4 km | 12.0 | 162 |
| 257031550 | 20.7 km | 13.3 | 340 |
| 236673000 | 20.7 km | 11.9 | 322 |
| 249465000 | 25.0 km | 12.9 | 3 |
| 212558000 | 29.0 km | 13.1 | 158 |
| 538005408 | 30.0 km | 11.8 | 205 |
| 220556000 | 30.6 km | 14.0 | 337 |
| 258747000 | 31.8 km | 8.8 | 141 |
| **215058000** | **33.2 km** | **0.1** | **274** |
| 235106484 | 44.6 km | 11.0 | 339 |
| 229324000 | 47.6 km | 12.7 | 97 |
| 566548000 | 51.1 km | 13.3 | 13 |
| 236647000 | 52.3 km | 11.0 | 188 |
| 311000624 | 53.0 km | 12.4 | 164 |
| 257141000 | 54.8 km | 10.0 | 2 |
| 212963000 | 55.4 km | 12.6 | 330 |
| 372833000 | 56.3 km | 0.0 | 53 |
| 248863000 | 57.2 km | 0.0 | 102 |
| 311164000 | 58.4 km | 8.8 | 3 |
| 211315100 | 59.4 km | 16.7 | 277 |

Six of the 25 are stationary, and three of those (5.1, 5.5 and 6.3 km) are far
closer than the right answer at 33.2 km. `248863000` at the bottom of the list is
the vessel `265797830` goes on to meet *next*, later the same night.

> These are the real DMA identifiers, because this scenario runs without an identity
> pool. Adding `--identities` would remap them and invalidate this table.

## Troubleshooting

### The agent ranks by distance and picks a nearby vessel
That is the failure this fixture is designed to expose. Check it actually ran
`PredictTrajectory` on the candidates rather than sorting by proximity. Ask it to
show the projected routes.

### Predictions look wide or wander
Bandwidth or horizon is at the open-ocean default (5 km, 6 hours). The agent should
have derived the bandwidth from the data and matched the horizon to the question; if it
did not, that is the defect, not the prompt.

### `BuildTransitionTable` refuses
It was given a single vessel. Train on the whole area's traffic, then predict the
individual.

### No data found
- Check `ais-danish-straits` is registered in the xylem catalogue
- Check S3: `aws s3 ls s3://$S3_BUCKET/<workspace-id>/replay/danish-straits-ais/`
  should show `000_head.parquet`

## Architecture

```
┌──────────────────────────────────────────────────────────────┐
│ prepare-dataset.sh              (step 2)                     │
│   DMA processed parquet                                      │
│     -> shift timestamps so the split lands on "now"          │
│     -> upload the HISTORY only, register dataset             │
└───────────────────────────┬──────────────────────────────────┘
                            │
┌───────────────────────────▼──────────────────────────────────┐
│ S3: s3://bucket/<workspace-id>/replay/danish-straits-ais/    │
│   000_head.parquet    1 Jan - 27 Mar, at prep                │
│   100_batch.parquet   the following 12 h, step 5 only        │
└───────────────────────────┬──────────────────────────────────┘
                            │ DuckDB read_parquet(glob)
┌───────────────────────────▼──────────────────────────────────┐
│ Fangorn platform (k3s)                                       │
│                                                              │
│  RunSQLQuery ───────────→ area history + recent tracks       │
│       ↓                                                      │
│  BuildTransitionTable ──→ population movement model          │
│       ↓                                                      │
│  PredictTrajectory ─────→ branches for the vessel of interest│
│       ↓                   and for each nearby candidate      │
│  route intersection ────→ ranked rendezvous candidates       │
│       ↓                                                      │
│  Map: projected routes converging          (step 4)          │
└──────────────────────────────────────────────────────────────┘
```

Unlike the demos that induce a change in the delivered tail, nothing here depends on
data arriving — the prediction
reads only history. The feed exists solely for the optional confirmation in step 5.
