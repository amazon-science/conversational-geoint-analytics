# Dark Vessel Monitoring Demo

Scenario 1. An analyst finds tanker vessels with AIS transmission gaps,
puts five of them on a watchlist, and is alerted when one goes dark again.

Uses OMTAD AIS data from the **Pilbara Coast of Western Australia**, a major LNG
and iron ore export corridor. Timestamps are shifted so the data reads as the last
28 days of live traffic, and the demo begins 3h55m into a real vessel outage — so
the 4-hour threshold is crossed 5 minutes in.

---

# Run the demo

Total: ~10 minutes. Everything below the horizontal rule is reference — you do not
need it to run this.

**Before you start:** cluster up (`make dev`), AWS credentials valid
(`make refresh-creds`), `S3_BUCKET` set in `.env`, and
`./packages/demos/scripts/fetch-data.sh` run once ever (see
[Prerequisites](#prerequisites)).

### 1. Create a fresh workspace

In the UI, create a workspace and note its name. Use a **new** one for each run —
datasets are workspace-scoped, so a workspace you have already demoed in holds that
run's derived datasets and the agent may answer from one of those. A new *chat* does
not help.

### 2. Prepare the data

Run this **immediately before presenting** — the alert fires 5 minutes after the
demo start, and timestamps anchor to "now" at build time.

```bash
./packages/demos/scripts/prepare-dataset.sh \
    --dataset-file packages/demos/datasets/ais-pilbara-tankers.json \
    --workspace <your-workspace-name> \
    --input data/omtad/processed \
    --identities packages/demos/identities/pilbara-tankers.json \
    --vessel-types tanker --years 2018 \
    --source-start 2018-11-01 --source-end 2018-12-01 \
    --split-at "2018-11-29T09:54:54Z" \
    --report-gap-hours 4
```

Note the printed **threshold crossed** wall-clock time — that is when the alert
fires. Trust it over any table in this document.

### 3. Start the feed

In a second terminal, leave it running for the whole demo:

```bash
./packages/demos/scripts/publish-feed.sh \
    --replay-dir data/replay/ais-pilbara-replay --rate 1
```

`--rate 1` is **required**: the alert fires on four hours of elapsed silence, so the
four hours have to be real.

### 4. Find vessels with AIS gaps

Open your workspace in the UI as `admin`, start a chat, and paste:

Show me all tanker vessels in the Pilbara Coast area (bounding box 113.5 to 116.5
longitude, -22.5 to -19.0 latitude) that had at least one gap in AIS data longer
than 4 hours while they were moving at speed. I want to see vessels from the last
two weeks.

Expect ~3–8 vessels with transit gaps, on the map with their tracks.

### 5. Set the watchlist and monitor

Next, paste:

I want to monitor these vessels: Stag (MMSI 503318394), Crosby (MMSI 503327737),
Wheatstone (MMSI 503910167), Wandoo (MMSI 503895595), and Athena (MMSI
503333885). Alert me whenever any of them goes dark — specifically if we haven't
received an AIS position update in more than 4 hours. Check every 2 minutes so we
catch it promptly.

**Stag (503318394) must be in the list** — it is the vessel that goes dark. Omit it
and no alert fires.

### 6. The alert fires

About 5 minutes after the demo start, Stag's gap crosses 4 hours and a notification
appears in the UI. Only Stag fires — the other watchlist vessels stay healthy, which
shows the alert is selective.

Optional follow-up:

What's the last known position and heading for Stag? Show me its track from the
past day.

### Reset for another run

Ctrl+C the feed, create a new workspace, and repeat from step 2. Preparation clears
its own S3 prefix and re-anchors timestamps to a fresh "now", so there is nothing
else to clean up.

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

## Three things that must be right

**The feed must run at real time (`--rate 1`).** This scenario's alert fires on
elapsed silence, so the four hours have to genuinely be four hours. Any faster
delivery rate makes the threshold unreachable — the vessel's next observation
arrives before the gap has had time to open.

**Prepare immediately before presenting.** Timestamps anchor to "now" at build
time, the demo starts 2 minutes after that, and the alert fires 5 minutes after the
demo start. Data prepared an hour ago has already
passed its moment.

**Stag must be on the watchlist.** It is the only vessel that goes dark during the
demo window. The others are real gap-havers found by step 4's query, but their
outages are in the historical portion.

## Query the gap relative to wall-clock now

Because the feed runs at real time, the data's clock and the wall clock agree. So
"no position report in the last 4 hours" is the right phrasing, and it is what the
step 5 prompt uses.

This is the opposite of the
[location-change demo](location-change-detection.md), whose feed runs at warp speed
and therefore has to anchor its window to the newest observation present. Same three
scripts; the difference is the `--rate`.

## Parameter reference

| Parameter | Value | Why |
|---|---|---|
| `--vessel-types` | `tanker` | The story is about tanker traffic. |
| `--source-start` / `--source-end` | `2018-11-01` / `2018-12-01` | November 2018, the month containing the chosen outage. |
| `--split-at` | `2018-11-29T09:54:54Z` | Positions the demo 3h55m into a real vessel outage, so the 4-hour threshold is crossed 5 minutes in. |
| `--report-gap-hours` | `4` | Makes the build locate the outage and print the exact wall-clock time the threshold is crossed. |
| `--rate` | `1` | Real time. Required — see above. |

Full argument list: `uv run python packages/demos/scripts/build_replay.py --help`;
see `packages/demos/scripts/README.md` for the toolchain.

## Timing

The build reports the exact wall-clock times on each run — trust that output over
this table.

| Event | Relative to demo start |
|-------|----------------------|
| 28 days of historical backfill available | immediately, all in the past |
| Demo start | t=0 (defaults to 2 min after preparation) |
| **Stag's gap crosses 4h — alert fires** | **+5:00** |

Stag last transmitted 3h55m before demo start, at 8.5 kts near -21.52, 115.05. Its
outage runs 26.2 hours, so it stays dark for the remainder of the demo.

**Only one alert fires.** Real vessels do not coordinate outages — no moment in the
dataset has two vessels crossing the 4h threshold within 20 minutes. One live alert
satisfies the scenario, and the healthy watchlist vessels usefully demonstrate
that the alert is selective rather than firing on everything.

**Tuning.** `--split-at` is the knob. It must land ~5 minutes before a vessel
crosses its threshold; move it later within the outage to shorten the wait:

```bash
--split-at "2018-11-29T09:57:00Z"   # alert ~2.5 min in
--split-at "2018-11-29T09:52:00Z"   # alert ~8 min in
```

The build warns if the chosen value has no qualifying outage nearby, so a bad one
fails loudly rather than producing a demo where nothing happens.

## What to watch for in each step

**Step 4 — discovery.** The agent should query the
`AISVesselPositionsPilbaraCoast` table via `RunSQLQuery`, find consecutive-ping
gaps over 4 hours where speed exceeded 3 knots, and put the tracks on the map with
gap events highlighted.

> **Presenter narrates:** "We can see several vessels that have gone dark while
> underway — not at port, not at anchor. Let me pick a few of interest."

**Step 5 — watchlist and plan.** The agent should derive the normal ping interval
for the watched vessels (~65 minutes), confirm 4 hours is comfortably outside that
variance, then author a plan that queries the latest observation per watched
vessel, computes `hours_since_last_ping`, and outputs a gap-analysis dataset. It
schedules that on the 2-minute cron, and — in the same script — declares the
monitor's own state: `alerts.alarm(...)` when a vessel's gap exceeds 4 hours,
`alerts.ok(...)` otherwise. There is no separate condition to configure and nothing
to subscribe to; the monitor card and feed follow the declared state.

The 2-minute cadence matters: the threshold is crossed 5 minutes in, so an hourly
schedule would land the alert up to 55 minutes late.

> **Presenter narrates:** "The agent has created a monitoring workflow, scheduled
> it to run periodically, and set up an alert. Now we wait."

**Step 6 — the alert.**

> **Presenter narrates:** "There it is — Stag has gone dark. Last known position was
> at 8.5 knots. It's been off the grid for over 4 hours. This could indicate AIS
> tampering, equipment failure, or intentional evasion."

## Substitutions to state on camera

Say these plainly. The demo is strong enough without overstating it.

- **Region and fleet.** The replay dataset is OMTAD off the Pilbara coast, not the
  Strait of Hormuz that the written story names. The query shape — flag, vessel
  type, transit window, gap duration — is what is being demonstrated, not the
  geography.
- **Time is shifted, not compressed.** A real historical outage is positioned so it
  crosses the threshold a few minutes into the demo. The four hours are real; only
  the calendar date has moved.
- **The outage is real.** Unlike the location-change demo, nothing here is induced —
  this is a genuine 26-hour AIS gap from the source data. Worth saying, because it
  is a stronger claim than that demo can make.
- **Schedule cadence.** Two minutes, where production would likely be hourly.
- **Identity.** Runs as `admin`: `prepare-dataset.sh` registers the dataset as
  the `KEYCLOAK_USERNAME` user (default `admin`), and a workspace's data is
  readable only by its members, so sign in as that user and use a workspace it
  belongs to.

## Known issues that affect the recording

The map is the weak area, and it lands squarely on step 4.

| Area | What a viewer would see |
|---|---|
| Map interaction | Points render but are inert — no hover, no click, no properties. "Click a vessel to see its details" is not available. |
| Map plotting | The agent can invent dataset IDs when plotting, and chat claims the data is on the map while the frontend 404s. |
| Map rendering | Agent-driven pan, zoom and plot are not applied until you physically click the map. |
| Script authoring | Deriving a baseline and then thresholding on it in one script — the natural shape for this analysis. |
| Script authoring | Nothing validates a script before it runs, so an authoring mistake costs a full author/run cycle. Rehearse step 5. |
| Session errors | Unrecoverable errors are not surfaced, so a mid-recording failure looks like a hang. |

Because of the three map limitations, the watchlist has to be named in chat rather
than selected by clicking the map — which is what the step 5 prompt does.

## Key vessels

**Fires the live alert:**

| MMSI | Name | Last ping | Outage | Speed when lost |
|------|------|-----------|--------|-----------------|
| 503318394 | Stag | 3h55m before demo start | 26.2 h | 8.5 kts |

**Found by step 4's historical query** (gaps >4h while underway, last 14 days) — any
of these make a credible watchlist:

| MMSI | Name | Gap | Speed |
|------|------|-----|-------|
| 503895595 | Wandoo | 117.8 h | 12.7 kts |
| 503104231 | Chandon | 77.8 h | 11.8 kts |
| 503327737 | Crosby | 40.5 h | 5.7 kts |
| 503082746 | Legendre | 28.1 h | 7.2 kts |
| 503333885 | Athena | 27.4 h | 4.2 kts |
| 503021002 | Southern Star | 26.2 h | 8.6 kts |
| 503624073 | Wanaea | 26.0 h | 8.4 kts |
| 503910167 | Wheatstone | 25.7 h | 8.2 kts |
| 503132582 | Balnaves | 24.3 h | 8.0 kts |

Normal fleet ping interval is ~65 minutes, so a 4-hour threshold is comfortably
outside normal variance.

> These MMSIs and names are derived by hashing the source vessel id against
> `identities/pilbara-tankers.json`. Editing that pool renames every vessel and
> invalidates this table.

## Troubleshooting

### "No data found" in step 4
- Check the dataset is registered: look for `ais-pilbara-replay` in the xylem
  catalogue
- Check S3: `aws s3 ls s3://$S3_BUCKET/<workspace-id>/replay/pilbara-ais/` should
  show `000_head.parquet`
- The registered location must be workspace-scoped and globbed —
  `s3://<bucket>/<workspace-id>/replay/pilbara-ais/**/*.parquet`. Xylem rejects a
  location outside the caller's workspace namespace, and the glob is what lets
  DuckDB pick up newly arriving batches. The resolved prefix is in
  `data/replay/ais-pilbara-replay/manifest.json`.

### The alert does not fire
- Check `publish-feed.sh` is still running and uploading batches
- Check `aws s3 ls s3://$S3_BUCKET/<workspace-id>/replay/pilbara-ais/` — numbered
  `1NN_batch.parquet` objects should be appearing
- Confirm the feed is at `--rate 1`. At any higher rate the 4-hour gap never opens
- Confirm the plan was scheduled and is executing — check execution history. A
  scheduled run that never fires is a known scheduler defect, not a data problem
- Confirm Stag (503318394) is on the watchlist
- If setup ran long, the alert may already have fired before the plan existed —
  re-run preparation and start over

### Adjust the timing
See **Tuning** under [Timing](#timing) — `--split-at` is the knob.

## Architecture

```
┌──────────────────────────────────────────────────────────────┐
│ prepare-dataset.sh              (step 2)                     │
│   OMTAD processed parquet (S3 cache)                         │
│     -> slice to tanker/Nov-2018, shift timestamps            │
│     -> upload the HISTORY only, register dataset             │
└───────────────────────────┬──────────────────────────────────┘
                            │
┌───────────────────────────▼──────────────────────────────────┐
│ publish-feed.sh                 (step 3, --rate 1)           │
│   appends observations as their timestamps pass, every 5s     │
└───────────────────────────┬──────────────────────────────────┘
                            │ S3 PutObject (new keys only)
┌───────────────────────────▼──────────────────────────────────┐
│ S3: s3://bucket/<workspace-id>/replay/pilbara-ais/           │
│   000_head.parquet    28 d of history, at prep                │
│   100_batch.parquet   appended by the feed                    │
│   101_batch.parquet   ...                                     │
└───────────────────────────┬──────────────────────────────────┘
                            │ DuckDB read_parquet(glob)
┌───────────────────────────▼──────────────────────────────────┐
│ Fangorn platform (k3s)                                       │
│                                                              │
│  RunSQLQuery ──────────→ gap analysis over the glob          │
│       ↓                                                      │
│  Scheduled plan (cron) → hours_since_last_ping per vessel    │
│       ↓                                                      │
│  alerts.alarm(...) declared when gap > 4h                    │
│       ↓                                                      │
│  In-app notification ──→ notification bell        (step 6)   │
└──────────────────────────────────────────────────────────────┘
```

Append-only: every batch is a new object, so the feed only ever adds observations.
No platform code, no new MCP server — the agent uses standard `RunSQLQuery` against
a registered dataset that happens to be growing.
