# Location-Based Change Detection Demo

Scenario 2. An analyst profiles what normal traffic looks like in a port
area, asks for a report, then puts the area under a monitor and is alerted when the
pattern changes.

Uses OMTAD AIS data for the **Port of Fremantle, Western Australia** — the port the
scenario names, so no geographic substitution is needed. Six months of traffic
establishes the baseline; then a further month arrives in which **the Gage Roads
anchorage has gone quiet**, and the monitor catches it.

---

# Run the demo

Total: ~12 minutes. Everything below the horizontal rule is reference — you do not
need it to run this.

**Before you start:** cluster up (`make dev`), AWS credentials valid
(`make refresh-creds`), `S3_BUCKET` set in `.env`, and `./packages/demos/scripts/fetch-data.sh`
run once ever (see [Prerequisites](#prerequisites)).

### 1. Create a fresh workspace

In the UI, create a workspace and note its name. Use a **new** one for each run —
datasets are workspace-scoped, so a workspace you have already demoed in holds that
run's derived datasets and the agent may answer from one of those. A new *chat* does
not help.

### 2. Prepare the data

```bash
./packages/demos/scripts/prepare-dataset.sh \
    --dataset-file packages/demos/datasets/ais-fremantle-area.json \
    --workspace <your-workspace-name> \
    --input data/omtad/processed \
    --identities packages/demos/identities/fremantle-port.json \
    --bbox "-32.25,115.40,-31.85,115.85" \
    --source-start 2018-01-01 --source-end 2018-08-25 --split-at 2018-07-28 \
    --modify local_suppression \
    --modify-zone "-32.0196,115.6675" --modify-radius-km 5 --modify-fraction 0.9
```

Note the two numbers it prints — **natural drift ~40%** and **induced change ~92%**.
The alert threshold in step 4 sits between them.

### 3. Open the workspace and profile the area

Open your workspace in the UI as `admin`, start a chat, and paste:

Pull the AIS data for the Port of Fremantle area (use bounding box 115.4 to
115.85 longitude, -32.25 to -31.85 latitude) for the last six months. Then build
a profile of typical traffic behavior here - what are the common dwell times,
traffic density patterns, shipping schedules, departure angles, etc. Create an
exportable report with this information.

Expect ~5,600 position reports across ~650 vessels, then a report artifact covering
all four dimensions. See [what to watch for](#what-to-watch-for-in-the-profile).

### 4. Set up the monitor

Next, paste:

Now I want to keep an eye on this area. Let me know if the traffic pattern starts
looking meaningfully different from the normal behaviour you just described —
particularly if activity drops off somewhere in it. Check regularly; every couple
of minutes is fine for this session so I can watch it work.

Everything else the monitor needs — how long a window to compare, where to put the
threshold, and what to anchor the window to — the agent has to settle for itself. Each
has a measured right answer, so you can tell whether it got there:
[What the agent has to work out](#what-the-agent-has-to-work-out).

**Wait for one scheduled execution.** It should **not** alert — nothing has arrived
yet. Point that out; it shows the monitor is selective.

Say on camera: *"In production you would run this daily. I have set it to two
minutes so you can watch it fire."*

### 5. Start the feed

```bash
./packages/demos/scripts/publish-feed.sh \
    --replay-dir data/replay/ais-fremantle-area --duration 8
```

28 days of new observations append over 8 minutes in ~88 batches.

### 6. The alert fires

Roughly 2–3 minutes in, Gage Roads activity falls from ~7.5 to ~0.4
observations/day, the threshold is crossed, and a notification appears in the UI.

Narrate: *"The anchorage has emptied. Vessels are still transiting and still calling
at the inner harbour, but nobody is waiting at Gage Roads any more."*

Optional follow-up:

Where exactly did the activity drop, and which vessel types stopped showing up?

Ctrl+C the feed once the alert has fired. Observations already published stay
published.

### Reset for another run

Create a new workspace and repeat from step 1. Delete any scheduled plan left from
the previous run — a monitor that keeps succeeding against stale data is never
auto-suspended (auto-suspend only trips on failing runs), so delete the plan
manually. Re-run step 2 on the day you present —
timestamps anchor to "now" at build time.

---

# Reference

## Prerequisites

- Running k3s cluster with Fangorn deployed (`make dev`)
- AWS credentials valid (`make refresh-creds` if expired)
- `S3_BUCKET` set in `.env`
- `uv`, `aws` CLI, `jq`, `git` on PATH
- Source data fetched once, shared with every other story:

```bash
./packages/demos/scripts/fetch-data.sh
```

`--list-workspaces` on `prepare-dataset.sh` prints the workspace names and ids that
exist, if you need to check.

## What the agent has to work out

None of this is in the prompt, and none of it should be — an analyst would not know
any of it. Each has a measured right answer.

### Three things that must be right

**The prompt must say "the most recent 7 days *of data*", not "the last 7 days".**
The feed delivers 28 days of observations in 8 minutes, so the newest observations
carry timestamps ahead of the wall clock. A window anchored to wall-clock now never
takes the new data in and the alert never fires. Anchored to the newest observation
present, the window turns over as the feed runs — and that is the more robust
pattern in production anyway, since it tolerates ingest latency.

**Bandwidth must be derived, not defaulted.** The stock spatial kernel default of
80 km collapses this whole area into a single hotspot. `AnalyzeSignal` derives
0.216 km from the data, which is what resolves the three real facilities. If the
agent reaches the bandwidth from the data, say so out loud — that is the difference
between this and a dashboard with a hand-tuned threshold.

**Do not start the feed before step 4.** Steps 3 and 4 need to profile clean
history. There is no time pressure: the history is static until you start the feed.

### Cadence

The story says "check back once a day", and the user asked for a couple of minutes so
the recording does not wait a day. *Expected:* the plan carries the compressed
cadence; the presenter states on camera that production would be daily.

### How long a comparison window

Window length is in **source** days; turnover is in **wall-clock** minutes. They
are independent, which is what makes this work at all.

| Window | Observations | Turns over |
|---|---|---|
| 1 day | ~24, against a natural day-to-day range of 1–89 | instantly, but swamped by its own variance |
| **7 days** | **~166 — enough for a distributional comparison** | **~2 min into the feed** |
| 28 days | ~725 | the full 8 min |

### Where to put the threshold

The build prints two numbers, and neither means anything alone:

```
Alert metric: zone observations/day
  head 7.53   tail 4.52   tail+modified 0.37
  natural drift (head -> tail):      0.60x [40%]   <- false-positive floor
  induced change (tail -> modified): 0.08x [92%]
```

**Natural drift** is how much the metric moves between two real periods with
nothing induced — the false-positive floor. A threshold tighter than 40% fires on
an unchanged month. **Induced change** is 92%. 70% sits between them.

## What to watch for in the profile

| Dimension | Tools | What good looks like |
|---|---|---|
| Traffic density | `AnalyzeSignal` → `BuildKDE` → `FindHotspots` | ~10 hotspots resolving the inner harbour, Gage Roads, and Kwinana |
| Dwell times | `TagVisits` → `AnalyzeDwell` | A dwell distribution per hotspot, not one mean for the whole area |
| Departure angles | `ProfileRegion` | Bidirectional structure — modes near 120° and 300°, the inbound/outbound axis |
| Schedules | `DetectCycles` | A weak daily rhythm and **no** weekly one (see below) |

> **The schedule answer is a trap.** Fremantle runs continuously: hour-of-day
> varies only ~1.5x peak-to-trough and day-of-week is essentially flat. That is a
> real and useful finding. A flat series is now rejected before
> transforming, and each period keeps its own p-value, so a significant weekly cycle
> here would be a real finding rather than the artefact it used to be. If one appears,
> read it as real — "this port
> runs around the clock, so there is no weekly rhythm to find" is the better answer.

The report must visibly answer **all four** questions, not three and a paragraph.
Two known limits: maps and coastlines can be drawn from model memory rather than
from data, so do not present the map as geographically authoritative; and there is no
artifact versioning, so "make that chart bigger" mints a second artifact instead of
revising one.

## Rehearse step 4

It is the only step where the agent makes an analytical choice on camera, and it
is the step most likely to need a second attempt: the agent has to derive a
baseline and then threshold against it in one script, and nothing validates the
script before it runs, so a mistake costs a full author/run cycle.

The notification should name **which** dimension moved and **where**. If it reports
only a scalar, say so on camera rather than talking over it — that is a known
cross-cutting weakness, not something to hide.

## Substitutions to state on camera

Say these plainly. The demo is strong enough without overstating it.

- **The change is induced.** Real AIS data does not contain a legible regime change
  on demand at a chosen location, so the anchorage suppression is manufactured —
  90% of observations within 5 km of Gage Roads are removed from the period the
  feed delivers. The *detection* is real; the change is not.
- **The schedule cadence is compressed** — two minutes, where production would be
  daily.
- **The feed runs faster than real time.** 28 days of observations arrive over 8
  minutes. Their timestamps are real — an hour in the data is an hour — but they
  are *delivered* at roughly 5,000x, which is why the window is expressed relative
  to the newest observation rather than to the wall clock.
- **Timestamps are shifted, not scaled.** The underlying data is 2018 OMTAD,
  shifted so the history ends now. Shifted rather than compressed because
  hour-of-day and day-of-week structure is part of what the baseline profiles.
- **Baseline conditioning is hour-of-day only.** 208 days at ~27 observations/day
  leaves ~230 observations per hour-of-day cell but only ~33 per hour ×
  day-of-week cell. Conditioning on both would compute a baseline from near-empty
  cells. That is a narrower answer than the user asked for.
- **Identity.** Runs as `admin`: `prepare-dataset.sh` registers the dataset as
  the `KEYCLOAK_USERNAME` user (default `admin`), and a workspace's data is
  readable only by its members, so sign in as that user and use a workspace it
  belongs to.

## Variants

**The null case** — prove the monitor does not fire on an unchanged period. Repeat
step 2 with `--modify none`, everything else identical. The feed then delivers 28
days of genuinely unchanged traffic and the monitor should stay quiet throughout.
This is the assertion the dark-vessel demo has no equivalent of.

**Other changes.** `--modify` selects what changes:

| Mode | Metric | Natural floor | Induced | Margin |
|---|---|---:|---:|---:|
| `volume` | area observations/day | 5% | 91% | 18x |
| `speed` | median speed | 7% | 46% | 6.5x |
| `local_suppression` (default) | zone observations/day | 40% | 92% | 2.3x |
| `bearing` | mean bearing | 63° | 40° | **unusable** |

`volume` separates best but is area-wide, so it cannot answer "where". The default
is `local_suppression` because the "where" is what makes the alert actionable.

`bearing` does not work, and it is worth knowing why: the area's *mean* bearing
naturally swings 63° between periods as the inbound/outbound mix shifts, which
swamps a 40° rotation. A mean is the wrong statistic for bidirectional flow — it
sits between the two modes and moves whenever their relative weight does.

**A different area.** Fremantle is not load-bearing — change `--bbox`. OMTAD covers
lat -36..-15, lon 105..116 for 2018–2020. Use `--suggest` to find well-covered
dates for a new area, and check the printed drift and induced change before relying
on it: a sparser area has a higher noise floor, and the build warns when the
induced change does not clear it.

## Parameter reference

| Parameter | Value | Why |
|---|---|---|
| `--bbox` | `-32.25,115.40,-31.85,115.85` | Fremantle: inner harbour, Gage Roads anchorage, Kwinana. ~44 × 42 km. Kept tight — widening it to the open approach blends three behaviour regimes into one profile. |
| `--source-start` / `--split-at` | `2018-01-01` / `2018-07-28` | 208 days of history (~5,600 observations) ending at the demo start. This is what step 3 profiles. |
| `--source-end` | `2018-08-25` | 28 days after the split — what the feed delivers. |
| `--modify-zone` | `-32.0196,115.6675` | Gage Roads outer anchorage, the second-strongest density peak in the box. Emptying it is a legible change with a legible cause. |
| `--modify-fraction` | `0.9` | Yields the 92% drop against the 40% drift floor. |
| `--duration` | `8` (minutes) | Delivers 28 days of observations over 8 minutes, so a 7-day window turns over ~2 minutes in. |

Full argument list: `uv run python packages/demos/scripts/build_replay.py --help`;
see `packages/demos/scripts/README.md` for the toolchain.

## How this differs from the dark-vessel demo

The dark-vessel alert fires when a threshold **elapses** — a vessel has not been
seen for four hours — so its feed must run at real time and stay alive for the whole
demo.

This alert fires when an **aggregate over a window** diverges from a baseline. The
feed can therefore run at warp speed, and the window is anchored to the newest
observation rather than to the wall clock. Same three scripts, different arguments.

## Troubleshooting

### "No data found" in step 3
- Check the dataset is registered: look for `ais-fremantle-area` in the xylem
  catalogue
- Check S3: `aws s3 ls s3://$S3_BUCKET/<workspace-id>/replay/fremantle-ais/` should
  show `000_head.parquet`
- The registered location must be workspace-scoped and globbed —
  `s3://<bucket>/<workspace-id>/replay/fremantle-ais/**/*.parquet`. Xylem rejects a
  location outside the caller's workspace namespace, and the glob is what picks up
  the feed's batches. The resolved prefix is in
  `data/replay/ais-fremantle-area/manifest.json`.

### Only one hotspot, covering the whole area
Bandwidth is at its 80 km default instead of being derived. Ask the agent to run
`AnalyzeSignal` first and use the bandwidth it reports (~0.216 km).

### The alert does not fire
- **Most likely:** the window is anchored to the clock, not the data. The feed runs
  ahead of wall-clock time, so "the last 7 days" relative to *now* never takes the
  new observations in. It must be "the most recent 7 days **of data**".
- Confirm batches are landing: `aws s3 ls s3://$S3_BUCKET/<workspace-id>/replay/fremantle-ais/`
  should show `1NN_batch.parquet` objects appearing
- Confirm the plan is executing — check execution history. A scheduled run that
  never fires is a known scheduler defect, not a data problem
- Check the threshold. Above 92% never fires; below 40% would have fired on the
  history already
- Confirm the plan compares against the **persisted** baseline rather than
  rebuilding it each run. Rebuilding satisfies the wording and destroys the meaning:
  a baseline rebuilt from the new period cannot diverge from it

### The alert fires before the feed starts
The threshold is inside the natural drift floor. Raise it above the printed drift.

## Architecture

```
┌──────────────────────────────────────────────────────────────┐
│ prepare-dataset.sh              (step 2)                     │
│   OMTAD processed parquet (S3 cache)                         │
│     -> slice to bbox, shift timestamps, modify the tail      │
│     -> upload the HISTORY only, register dataset             │
└───────────────────────────┬──────────────────────────────────┘
                            │
┌───────────────────────────▼──────────────────────────────────┐
│ publish-feed.sh                 (step 5, --duration 8)       │
│   appends the following 28 days as ~88 batches               │
└───────────────────────────┬──────────────────────────────────┘
                            │ S3 PutObject (new keys only)
┌───────────────────────────▼──────────────────────────────────┐
│ S3: s3://bucket/<workspace-id>/replay/fremantle-ais/         │
│   000_head.parquet    208 d of history, at prep              │
│   100_batch.parquet   appended by the feed                   │
│   101_batch.parquet   ...                                    │
└───────────────────────────┬──────────────────────────────────┘
                            │ DuckDB read_parquet(glob)
┌───────────────────────────▼──────────────────────────────────┐
│ Fangorn platform (k3s)                                       │
│                                                              │
│  AnalyzeSignal -> BuildKDE -> FindHotspots     (density)     │
│  TagVisits -> AnalyzeDwell                     (dwell)       │
│  ProfileRegion                                 (bearings)    │
│  DetectCycles                                  (schedules)   │
│       ↓                                                      │
│  Report artifact                               (step 3)      │
│       ↓                                                      │
│  Scheduled plan -> compare newest 7 d vs baseline            │
│       ↓                                                      │
│  Alert (threshold) -> in-app notification      (step 6)      │
└──────────────────────────────────────────────────────────────┘
```

Append-only: every batch is a new object covering a period after the history, so
the feed only ever adds observations. It never rewrites a period the dataset has
already reported. No platform code, no new MCP server.
