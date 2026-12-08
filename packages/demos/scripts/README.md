# Demo replay toolchain

Three scripts, shared by every user story. Nothing here knows a story's name —
scenarios differ only in the arguments passed, and each story's markdown in
`docs/demos/` lists the exact arguments to use.

| Script | Role |
|--------|------|
| `fetch-data.sh` | Download and preprocess a source dataset. Cache-first; run once per source. |
| `prepare-dataset.sh` | Build the scenario's segments, upload the history, register the dataset. |
| `publish-feed.sh` | Drip new observations in as a live feed. |

`build_replay.py` is the builder `prepare-dataset.sh` delegates to. Run
`uv run python packages/demos/scripts/build_replay.py --help` for the full
argument list. `process_omtad.py` and `process_dma.py` are the per-source
preprocessors `fetch-data.sh` calls.

## Sources

Both land in the same hive-partitioned shape, so a scenario names its source only
through `--input`. Fetch each once:

```bash
./fetch-data.sh                  # omtad — clones a public repo, ~136 MB
./fetch-data.sh --source dma     # dma   — public download, 49 MB
```

Those are the recommended routes. Both obtain their data from public sources with no
access to anything private, so an external clone can build either from scratch. Each
is cache-first: local parquet, then the S3 cache, then the fetch.

| Source | Region | Cadence | Carries |
|--------|--------|---------|---------|
| `omtad` (default) | Western Australia, 2018–2020 | 65 min | 4 vessel types |
| `dma` | Danish Straits, 2019 | 10 min | no vessel type |

Which one a scenario needs is a data question, not a preference. A scenario that
ranks vessels near each other needs vessels near each other: OMTAD's ~50 vessels
spread over 11° × 21° give a median of **0** neighbours within 60 km, against DMA's
**22**. A scenario that predicts trajectories needs a fine cadence: OMTAD's
65-minute interval forces a 6.5-hour minimum prediction horizon, DMA's 10-minute
allows 2 hours. Conversely OMTAD carries vessel types and three years, which DMA
does not.

### Rarely needed

```bash
./fetch-data.sh --source dma --pkl-dir /path/to/pkls    # pickles already on disk
./fetch-data.sh --source dma --from-archives --months 3 --days 2019-03-27,2019-03-28
./fetch-data.sh --refresh-cache                         # rebuild from source
```

`--from-archives` builds from the Danish Maritime Authority's own archives rather
than the third-party processed extract. It adds ship types and names, but costs
16–18 GB per month and produces a **larger population** than the extract, so any
runbook figure derived from the default will not match. See
[the rendezvous runbook](../../../docs/demos/rendezvous-prediction.md#building-from-the-dma-archives-instead).

## Starting a fresh run

Create a workspace in the UI, then pass its name:

```bash
./prepare-dataset.sh --workspace my-run-2 --dataset-file ... [args]
```

`--workspace` accepts a name or an id, and names resolve against every workspace
you can see — not just public ones — so a workspace created in the UI works by
name. It fails if the name does not exist or is ambiguous, rather than creating
something beside it.

**Use a new workspace for each run.** Datasets are workspace-scoped, so a
workspace that has already hosted a demo holds that run's derived datasets, and
the agent may answer from one of those instead of querying the source. Starting a
new chat does not help: chats do not scope datasets.

`prepare-dataset.sh` clears its own S3 prefix before uploading, so re-running in
the *same* workspace is safe as far as the replay data goes — it is the datasets
the agent created last time that are the problem.

## Two knobs, and why they are separate

**`--speed` on the builder compresses timestamps.** Leave it at 1. Compressing
timestamps breaks anything expressed in real-world units: a four-hour gap stops
being four hours, and hour-of-day structure stops being hour-of-day — which is
fatal if the scenario profiles temporal rhythms.

**`--rate` (or `--duration`) on the feed compresses *delivery*.** The timestamps
stay real; the observations simply arrive faster than real time. This is what lets
a scenario whose alert depends on an aggregate over a long window fire inside a
demo: 28 days of data can be delivered in 8 minutes.

The consequence of `--rate` above 1 is that the newest delivered observations
carry timestamps ahead of the wall clock, because the data's clock outruns it. So:

| Scenario shape | Feed rate | Query the window as |
|---|---|---|
| Alert on elapsed time (e.g. "silent for 4 hours") | `--rate 1` | wall-clock relative |
| Alert on an aggregate over a window | `--rate N` / `--duration` | relative to the newest observation present |

The second is a defensible query pattern in its own right — it tolerates ingest
latency — but it has to be written that way or the window will not turn over.

## Choosing time bounds for a new scenario

`--suggest` scans the source for the best-covered placement of a head and tail of
given lengths, so the dates come from evidence rather than guesswork:

```bash
uv run python packages/demos/scripts/build_replay.py \
    --input data/omtad/processed --bbox "-32.25,115.40,-31.85,115.85" \
    --suggest --suggest-head-days 208 --suggest-tail-days 28
```

Take the printed values and write them into the story's markdown as fixed
arguments. Do not re-derive them at run time — a scenario that picks its own
window silently changes when the source data changes.

## Modifications

`--modify` induces a known change in the tail, because real data does not contain
a legible regime change on demand at a chosen place and time, and a demo needs the
expected movement to be derivable rather than hoped for.

| Mode | Effect | Physically consistent? |
|------|--------|------------------------|
| `none` | tail is unchanged — the null case | — |
| `local_suppression` | drops observations within a radius of a point | yes |
| `volume` | drops observations across the whole area | yes |
| `bearing` | rotates course over ground | no — course stops matching track |
| `speed` | scales speed over ground | no — speed stops matching displacement |

The builder reports two numbers together, and neither means anything alone:

- **natural drift** — head vs unmodified tail, with nothing induced. The
  false-positive floor: a threshold tighter than this fires on the null case.
- **induced change** — unmodified vs modified tail. Like-for-like on period.

It warns when the induced change does not clear the drift floor, which is how the
`bearing` mode was found to be unusable at Fremantle: the area's mean bearing
swings further between periods than the rotation moves it.

## Identity pools

`--identities` selects the synthetic name and destination pool. The mapping from
source id to MMSI and name is a pure hash, so it is stable across runs and
machines — but **changing a pool changes every MMSI and name it produces**, which
will invalidate any runbook that names a specific vessel.
