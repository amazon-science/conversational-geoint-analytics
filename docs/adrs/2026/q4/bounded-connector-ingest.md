# Connector ingest: size-capped pages, resumable results, hard limits

> **Status:** Draft
> **Component:** Roots (OGC, ESRI, STAC, `roots.common`), Xylem, eval harness
> **Author:** Platform Team
> **Created:** 2026-11-03

## Summary

Connectors are the Roots MCP servers that pull features from external map
services (WFS, ArcGIS, STAC) into Fangorn datasets. Today they have three
weaknesses:

- **They size pages by count, not bytes.** One page of 100 features can be
  0.1 MB or 22 MB, and parsing costs about 10× the page size in memory.
- **They stop silently at a cap.** A large answer is cut at 1,000 features and
  the agent has no way to get the rest.
- **They crash invisibly when overloaded.** An overloaded pod is killed with no
  log, and every layer above it hides the failure.

This ADR proposes five changes:

1. Cap every page by size, and re-request a smaller page when it is too big.
2. Return partial results the agent can continue with a cursor.
3. Put hard limits on how much data an agent can bring into the platform.
4. Make pods refuse work they cannot hold, instead of being killed.
5. Log, alert on and count every one of these events.

Out of scope: a cache shared across workspaces (data security), and background
or bulk pulls.

## Background

### Terms

| Term | Meaning here |
|---|---|
| Connector | A Roots MCP server for one external service, e.g. `ogc-server-noaa` |
| Feature | One map item (a point, a road, a storm-warning outline) with its attributes |
| Page | One batch of features from the external service; today 100 at a time |
| GeoJSON | The text format most services return features in |
| Arrow / Iceberg | The in-memory table format we build, and the table store datasets are written to |

### How a connector fetches data today

1. The agent calls a connector tool, e.g. "hazards within this area".
2. The connector asks the external service for 100 features at a time, up to
   1,000 (`max_output`).
3. Each page is downloaded whole, parsed into Python objects, converted to an
   Arrow table, and appended to the dataset.
4. At 1,000 features it stops. The reply says the result is capped and
   suggests narrowing the query. There is no way to ask for the next 1,000.

Nothing limits the size of a page, so on polygon-heavy layers one page can be
very large, and every request in the pod parses its pages at the same time.

### What went wrong on 2026-11-03

The scheduled eval sweep on integ asked the NOAA hazards connector for
whole-world results from several conversations at once. The NOAA pods (512 MB)
ran out of memory and were killed about 70 times in 90 minutes. Nobody
noticed:

- the kill leaves no log line;
- Xylem reported `Server unreachable … unhandled errors in a TaskGroup`, which
  hides the cause;
- the agent used other weather sources instead, the judge passed it, and the
  sweep's pass rate *rose* (92% → 96%) during the outage.

Reproduced against the live NOAA service:

| Measurement | Result |
|---|---|
| 1,000 hazard features | 3.0–3.6M coordinates, 50–100 MB of GeoJSON |
| One page of 100 features | 0.1 MB to 22 MB |
| Parsing one page into Arrow | about 10–12× the page size |
| Peak memory, 1 call / 3 calls at once | 640–750 MB / 1.3 GB |

NOAA now has 1 GB as an interim measure. The page cap in §1 is prototyped and
measured below.

## Proposal

### What the agent will see

An agent asks for weather hazards across the US:

1. **The tool counts first.** A cheap count request returns "1,312 features
   match".
2. **If that exceeds the dataset limit**, the status says so up front
   (`dataset_max_rows`), and the hint tells the agent that following the
   cursor cannot reach every match, so it should narrow the query if it needs
   all of them. The query is still continued like any other. (Two earlier
   drafts treated it specially: the first refused it outright, which also
   refused a plain 5-row sample of a large layer; the second answered one call
   and issued no cursor, which made a cliff, where 9,999 matches could fill a
   dataset but 10,001 stopped at one call's rows.)
3. **It fetches up to the per-call limit** and returns the dataset with a
   status block:

   ```json
   {"status": "partial", "rows": 412, "matched": 1312,
    "reason": "row_cap", "cursor": "<opaque>",
    "snapshot_at": "2026-11-03T07:16:10Z"}
   ```

4. **To get more, the agent calls again with the cursor.** The new rows are
   appended to the same dataset, so it ends with one table.
5. **If the pod is busy**, the agent gets what was fetched so far with
   `reason: busy` and a cursor, and can retry shortly.
6. **When a hard limit is reached**, the status is `limit_reached` with no
   cursor. The agent works with what it has or narrows the query.

A complete result returns `"status": "complete"`.

### 1. Cap every page by size

**Why:** memory follows the size of the largest page, not the number of
features or the total fetched. Capping the page caps the cost.

**What:**

- The HTTP client streams each response and abandons it once it passes the
  page cap (default 4 MB), before parsing anything.
- An abandoned page is re-requested with half the features, down to one. A
  single feature may use up to 8× the cap, since it cannot be split; beyond
  that the call fails with `UPSTREAM_TOO_LARGE` and advice to narrow the query.
- To avoid re-requests, pages start small (10 features) and the next page's
  size follows the coordinate count of the last one, at most doubling.
- One shared helper in `roots.common`, used by the OGC, ESRI and STAC
  connectors.

Measured on the prototype (OGC, live NOAA, whole-world query):

| | Before | After |
|---|---|---|
| Peak memory, 1 call | 616–749 MB | 382–414 MB |
| Peak memory, 3 calls at once | 1.3 GB | 467–485 MB |
| 3 calls under a 512 MB limit | killed | complete |
| Time for 1,000 features | 6–24 s | up to ~105 s (more, smaller requests) |

### 2. Partial results with a cursor

**Why:** today a capped answer is a dead end, and the agent can only tell
"capped" from "complete" by reading a sentence.

**What:**

- Every query tool returns the status block above.
- A count request runs first, so the agent knows the full size before anything
  is fetched. For WFS it is a results request with a page size of zero, not
  `resultType=hits`: GeoServer caps hits at its maximum-features setting (NOAA
  hazards: 2000 hits for ~43,000 matches), and a capped count would mark a
  truncated result complete. ESRI uses `returnCountOnly`.
- Tools take an optional `cursor`. Continuing appends to the dataset the first
  call created.
- Results are sorted so continuations neither skip nor repeat rows (WFS
  `sortBy`, ESRI `orderByFields`). Servers differ in what they can sort on:
  NOAA rejects `sortBy=id`, and a property the server accepts is not enough:
  sorting by one that repeats or is null leaves ties in an arbitrary order,
  worse than the server's own paging order. Measured on NOAA: `warnid` is
  always null and `cap_id` repeats, so sorting by either repeats rows across
  pages, while unsorted paging (GeoServer orders by primary key, given
  `startIndex`) is stable. So
  each layer's id-named candidates are probed, on its first query and cached,
  and one is used only if its values at both ends of the sort are present and
  distinct (the descending read catches nulls PostgreSQL sorts last). Without one
  — NOAA — the cursor is marked best-effort and relies on the server's order. `snapshot_at` shows when the first page was taken, for
  layers that change quickly.
- GeoServer orders by primary key only a request that carries `startIndex`;
  without it the answer is in table (heap) order. Measured on NOAA
  2026-11-19: `count=5` returned `hazards.761377273, 761390029, 761400867…`,
  `count=5&startIndex=0` returned `hazards.761373170, 761373171, 761373172…`.
  So every paged request sends `startIndex`, 0 included; a first page without
  it was read in a different order from the pages after it.
- A stable order is not enough on a live feed. NOAA hazards deletes and appends
  rows every two or three minutes (measured 2026-11-19: `numberMatched` fell
  59,459 → 58,658 in 15 minutes, in steps of 90–210). Any row removed ahead of an
  offset slides the rest back, so the offset lands past rows never read,
  whatever the sort. Measured: `[20, 40)` read before a change was
  `hazards.761371050…069`; after it, `startIndex=20` returned
  `hazards.761372120…139`, 1,070 ids on — the same shape as the failure in CI
  job 24331857. So every page after a call's first, and a cursor's first
  page, is requested one feature early and must start with the feature the
  previous page ended on (the cursor records it as `anchor`). If it does not,
  paging stops: the call keeps the consistent rows it read and returns
  `partial` (`source_changed`) with no cursor. A layer with neither feature
  ids nor a unique sort gets no cursor, since its resume cannot be checked.
  The check sees a shift at the page boundary, not a change elsewhere: rows
  appended at the end are fetched normally, and a row edited in place behind
  the offset keeps its old values.
- A cursor grants nothing. It records the layer, filter, sort, offset and
  target dataset, and every continuation re-checks workspace access and that
  the dataset belongs to the caller, like a new call.
- The argument is `ingest_cursor`, not `cursor`: the gateway checks every call
  carrying it, and a plain `cursor` is an ordinary pagination name on other
  tools.
- Two continuations of one dataset (a retry after a timeout, say) are
  serialized per dataset within one connector process: the offset check runs
  under the lock, so a second call with the same cursor is refused as stale
  rather than appending twice, and a failing call's rollback cannot remove rows
  another call committed. Replicas of one connector are not coordinated, so
  two pods can both append; each append's snapshot is tagged with its call,
  and a failed or cancelled call rolls back only if every snapshot since it
  started is its own. Otherwise it leaves the table alone (the extra rows make
  its cursor stale) rather than deleting rows another pod has reported.
- Both sides check it, because Xylem registers a result under the id the tool
  returns and only checks the write grant *after* the tool has written. So
  the cursor model lives in heartwood: Xylem decodes any `cursor` argument and
  refuses the call before dispatch if the workspace differs, the dataset is
  not catalogued, or the caller lacks the dataset's write grant. The
  connector then checks that the dataset exists and that the cursor's offset
  equals the rows it holds (a stale or edited cursor cannot skip or repeat
  rows). The cursor is not signed; nothing in it is trusted.
- The status block rides on the result's PREVIEW block, the one part of a
  dataset result Xylem keeps in the agent's context.

### 3. Hard limits on how much comes in

**Why:** Fangorn is an analysis platform, not a mirror of external services.
A cursor makes "fetch the rest" easy, so an agent must not be able to import
gigabytes by following it.

| Scope | Limit | Enforced by | When reached |
|---|---|---|---|
| One call | `max_output` rows and the page cap | Connector | `partial`, with a cursor |
| One dataset, across continuations | Total rows and bytes stored | Connector | `limit_reached`, no cursor |
| One execution | Total bytes ingested by all connector tools | Xylem, which sees every tool result | `limit_reached` on the next fetch |

- The count-first check warns rather than stops: a query matching more than a
  dataset may hold is continued until the dataset limit stops it, and its
  status says from the first call that it will not reach every match. The
  limit is the only cutoff, so the rows an agent can collect never drop as a
  query matches more.
- Limits are deployment settings (`ROOTS_*`, `XYLEM_*`). The agent cannot
  change them, and a cursor cannot reset them.

### 4. Pods refuse work instead of crashing

**Why:** the page cap bounds one page, but many requests at once can still add
up to more than the pod has. A pod that runs out of memory is killed
mid-request, and every request it was serving fails.

**What:**

- Each connector process keeps a budget for data in flight, by default 40% of
  its memory limit (read from the container, so it follows the Helm setting).
- Before fetching a page, a request books its worst case: the page cap times
  the measured parse cost, about 12×, so roughly 48 MB per page. A 1 GB pod
  with a 400 MB budget works on about 8 pages at once. The booking is released
  once the page is written, even on failure.
- If the budget is full, the request waits a few seconds, then returns what it
  has as `reason: busy` with a cursor, or a retryable `BUSY` error if it has
  nothing yet.
- This is an estimate, not a hard guarantee; the out-of-memory alert in §5
  stays as the safety net.

### 5. Make failures visible

**Why:** on 2026-11-03 the crash, the cause and the impact were each hidden at
a different layer.

**What:**

- **Connector logs and metrics:** an event for every partial, re-requested,
  busy or limit-reached result (`roots.ingest.partial`, `.refetch`, `.busy`,
  `.limit`), with reason, rows, matched, bytes, workspace and execution id; a
  histogram of page sizes.
- **Error codes:** add `UPSTREAM_TOO_LARGE` and `BUSY` (retryable).
- **Xylem:** report the real cause instead of `unhandled errors in a
  TaskGroup`; tell a restarting pod apart from an unreachable one; do not
  retry `BUSY` immediately.
- **Cluster:** alert when a container restarts because it ran out of memory
  (`OOMKilled`).
- **Evals:** record each tool result's status; the trend report counts partial,
  busy and limit-reached results per tool, next to "passed on a broken tool".

## Alternatives considered

| Option | Why not |
|---|---|
| Only raise memory limits | Cost grows with page size and concurrency; any limit can be exceeded |
| Smaller fixed pages | Feature size varies a thousandfold; a run of dense polygons still overflows |
| Cut queries off sooner (a coordinate budget) | Peak memory follows the largest page, not the total; it only loses data |
| Parse with GDAL (`pyogrio`) instead of Python | Measured on 1,000 NOAA features: with pages capped at 4 MB it saves only ~15% (worst page 43 → 36 MB). It is 3–4× cheaper only on inputs of 25 MB or more, and it changes date columns from text to timestamps. Revisit if we want larger pages for fewer requests |
| Cache responses across workspaces | Crosses workspace boundaries; rejected for data security |
| Background bulk pulls | Rejected; continuation covers the need within the conversation |
| Unlimited continuation | Lets an agent import arbitrarily large data; replaced by the hard limits |

## Impacted code

- `src/roots/roots/common/` — shared page-cap helper, append on continuation
- `src/roots/roots/ogc/` (`clients/`, `services/wfs/query.py`, `services/tool_manager.py`) — page cap (prototyped), count, cursor, sort
- `src/roots/roots/esri/`, `src/roots/roots/stac/tools/dynamic.py` — move to the shared page cap and status block
- `src/heartwood/` — new error codes, the cursor model (`models/ingest.py`),
  in-flight budget helper
- `src/roots/roots/common/ingest.py`, `ingest_status.py` — the
  connector-agnostic driver (`run_bounded_ingest`) and the status contract
- `src/xylem/xylem/domain/services/invocation.py` — refuse a cursor into a
  dataset the caller cannot write, before dispatch
- `src/xylem/xylem/infrastructure/mcp/connector.py` — real error causes; per-execution limit
- `packages/tests/eval/harness/`, `datasets/golden.yaml` — result status, trend counts, a continuation scenario
- `packages/infrastructure/helm/observability` — out-of-memory alert

## Delivery

1. Visibility: logs, error codes, Xylem error causes, out-of-memory alert
2. Page cap and adaptive page size for OGC (prototype exists), as a shared helper
3. Status block, count first, cursor, per-call and per-dataset limits for OGC; golden scenario
4. Per-execution limit in Xylem
5. In-flight budget in connector processes
6. ESRI and STAC onto the page cap and the status block
7. Evals: record status, trend report counts

## Decisions taken while building step 3

- Per-dataset defaults: 10,000 rows (`ROOTS_INGEST_DATASET_MAX_ROWS`) and
  200 MB stored (`ROOTS_INGEST_DATASET_MAX_BYTES`). The row limit is exact;
  the byte limit is measured from the Iceberg snapshot between calls, so one
  call can overshoot it by at most its own caps.
- Layers with no sortable property get a cursor marked `best_effort`, checked
  against its `anchor` on resume (see the live-feed note above).
- `busy` results are passed to the agent; Xylem does not retry them.

## Open questions

- Default for the per-execution limit, and whether a connector or layer may
  set a lower per-dataset one.
- Is a per-workspace quota over time (e.g. bytes per day) needed as well?
