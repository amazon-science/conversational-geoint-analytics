# Connector ingest: how much data a query brings in

When the agent queries an external map service (NOAA, USGS, any WFS layer),
the connector saves the features it gets back as a dataset in the workspace.
This page explains how much it fetches, when it stops, and how the agent gets
the rest. For the reasoning behind the design, see the
[ADR](../adrs/2026/q4/bounded-connector-ingest.md).

Today this applies to the **OGC/WFS tools only**. ESRI, STAC and OpenSearch
still use the older "truncated, narrow your query" notice.

## The short version

- One call fetches at most **1,000 features**.
- If more match, the result usually comes with a **cursor** (see Live feeds
  for when it doesn't). Passing it back fetches the next batch **into the
  same dataset**.
- One dataset holds at most **10,000 features or 200 MB**. After that there is
  no cursor, and the agent has to narrow the query.
- Every result ends with an `Ingest status:` line saying which of these
  happened.

## The limits

| Limit | Default | Setting | What happens when it's hit |
|---|---|---|---|
| Features per call | 1,000 | `ROOTS_OGC_MAX_OUTPUT` (the agent can ask for fewer with `max_features`) | `partial`, with a cursor |
| Bytes per page | 4 MB | `ROOTS_OGC_MAX_PAGE_BYTES` | The page is dropped mid-download and fetched again with half the features |
| Bytes for one feature | 32 MB (8× the page cap) | follows the page cap | The call fails with `UPSTREAM_TOO_LARGE` |
| Features per dataset | 10,000 | `ROOTS_INGEST_DATASET_MAX_ROWS` | `limit_reached`, no cursor |
| Bytes per dataset | 200 MB stored | `ROOTS_INGEST_DATASET_MAX_BYTES` | `limit_reached`, no cursor |

These are deployment settings, so the agent can't change them. A cursor can't
get around them either, because every call reads the dataset's current row
and byte totals from storage, not from the cursor.

## What one call does

```mermaid
flowchart TD
    A[Agent calls a layer tool] --> B{ingest_cursor passed?}
    B -- no --> C[Count matching features]
    B -- yes --> D[Xylem checks the cursor:<br/>own workspace, catalogued dataset,<br/>write access]
    D --> E[Connector checks it against storage:<br/>right tool, rows held = cursor offset,<br/>dataset not full]
    C --> F[Fetch pages, up to this call's budget]
    E --> F
    F --> G[Write: a new dataset, or append to the cursor's dataset]
    G --> S{Source changed<br/>while reading?}
    S -- yes --> T[partial, source_changed, no cursor]
    S -- no --> H{More rows match?}
    H -- no --> I[complete]
    H -- yes --> J{Dataset at 10,000 rows or 200 MB?}
    J -- yes --> K[limit_reached, no cursor]
    J -- no --> L[partial, with a cursor]
```

- **Counting.** The connector asks the server how many features match, and
  asks in two ways because some servers undercount. It keeps the larger
  answer. That costs two small extra requests per query.
- **Budget.** A call fetches `max_features` (at most 1,000), or whatever room
  the dataset has left if that's less.
- **Pages.** Pages start at 10 features and at most double each time,
  depending on how complex the geometry is. A page that grows past 4 MB while
  downloading is dropped and requested again with half as many features, so
  memory stays flat however large the polygons are.
- **Order.** To resume without skipping or repeating rows, the connector sorts
  by an id-named property (`objectid`, `warnid`, …) whose values look unique.
  It tests up to 3 candidates per layer, once per pod, reading 50 values from
  each end of the sort, so nulls a PostgreSQL server sorts last are seen. If
  none qualifies (NOAA hazards has none), it uses the server's own order and
  marks the cursor `best_effort`.
- **Live feeds.** A sorted order still shifts when features ahead of the
  offset are added or removed, and NOAA hazards does that every few minutes.
  So each page is requested one feature early and must start with the feature
  the previous page (or call) ended on. If it doesn't, the source changed:
  the call stops, keeps what it read, and returns `partial`
  (`source_changed`) with no cursor, rather than skip or repeat features. A
  layer with no feature ids and no unique sort gets no cursor at all. A
  sorted layer without feature ids still gets a cursor, but its resume is
  not checked, so churn there can still skip features.

## Scenarios

The examples use the default limits.

| Query matches | Call 1 | Following the cursor | What the agent ends up with |
|---|---|---|---|
| 0 features | `complete`, empty dataset | — | 0 features |
| 595 features | `complete` | — | All 595 in one dataset |
| 1,000 exactly | `complete` | — | All 1,000 |
| 1,312 | `partial` (1,000 of 1,312) + cursor | Call 2: `complete` (1,312 of 1,312) | All 1,312 in one dataset |
| 9,999 | `partial` + cursor | Calls 2–9: `partial`; call 10: `complete` | All 9,999 |
| 43,000 (e.g. every NOAA hazard) | `partial` (1,000 of 43,000) + cursor, **plus a warning that the cursor can't reach all of them** | Calls 2–9: `partial`; call 10: `limit_reached` (10,000 of 43,000) | 10,000, in the server's order, not a representative sample. The agent should narrow the query if it needs every match. |
| Server can't count | `partial` + cursor whenever the call filled its budget | Continues until a call comes back short (`complete`) or the limit is hit | Up to 10,000 |
| Server stops short of its own count (data changed, or it caps offsets) | — | The call that gets nothing more: `partial` (`source_ended`), no cursor | What was fetched, reported as partial, never as complete |
| Features added or removed ahead of the offset mid-read (a live feed) | `partial` (`source_changed`), no cursor | The call that sees it: `partial` (`source_changed`), no cursor | The rows read before the change, none skipped or repeated. Re-run the query, narrower if it needs many calls. |
| Very large polygons (e.g. 2 MB each) | Pages shrink to fit 4 MB; the call keeps going up to its budget | Same | Up to 10,000, or `limit_reached` at 200 MB stored |
| One feature over 32 MB | Error: `UPSTREAM_TOO_LARGE` | — | Nothing. The agent needs a tighter location or filter. |

There's no cliff: the number of features an agent can collect never drops as
a query matches more.

## What the agent sees

Each result's preview ends with a hint when the result isn't complete, then
the status line:

```text
Partial result (1,000 of 43,000 matching features held). To fetch more, call
this tool again with only the ingest_cursor below; the features are appended
to this dataset. One dataset holds at most 10,000 features, so the cursor
cannot reach all of them: narrow the query (a tighter location or filter) if
you need every match.
Ingest status: {"status":"partial","rows":1000,"total_rows":1000,"matched":43000,"dataset_max_rows":10000,"reason":"row_cap","cursor":"…","ordering":"best_effort","snapshot_at":"…"}
```

| Field | Meaning |
|---|---|
| `status` | `complete`, `partial` or `limit_reached` |
| `rows` / `total_rows` | Added by this call / now in the dataset |
| `matched` | The server's count, if it gave one |
| `dataset_max_rows` | Present only when `matched` is over the dataset limit |
| `reason` | `row_cap` (per-call limit), `dataset_rows` or `dataset_bytes` (dataset limit), `source_ended` (the server ran out before its own count), `source_changed` (features moved ahead of the offset, so no cursor) |
| `cursor` | Pass it back as `ingest_cursor` to continue |
| `ordering` | `stable` (sorted on a unique property) or `best_effort` (server order). A resume is checked against the last feature read only when features have ids |

## Cursor rules

- Pass `ingest_cursor` **on its own**. The cursor already holds the layer,
  location and filter, so supplying a location or filter as well is refused.
  On the search-mode `GetFeatures` tool, `typename` can be left out; if given,
  it must match the cursor's layer.
- Use the cursor from the **most recent** result. An older one no longer
  matches the dataset's row count and is refused as stale, so it can't skip
  or repeat rows.
- Cursors only work in **your own workspace**, on a dataset that still exists
  and that you can write to. Xylem refuses anything else before it reaches the
  connector.
- Two calls with the same cursor at the same time take turns. The second one
  is refused as stale rather than appending twice. This only holds within one
  pod; replicas don't coordinate, so two pods can both append.
- If a write fails or is cancelled partway (an error, a timeout, a
  disconnect), its own appends are rolled back and the cursor stays valid. If
  another pod appended to the same dataset in the meantime, nothing is rolled
  back, because that would delete the other pod's rows. The extra rows then
  make the cursor stale, and it is refused.
- A cursor that records neither a sort nor the last feature read (issued
  before anchors, on an unsorted layer) is refused. Re-run the query.

## Not covered yet

- **Total per execution.** Several narrowed queries make several datasets, and
  there's no overall cap across them yet.
- **Other connectors.** ESRI, STAC and OpenSearch haven't moved to the cursor
  contract.
- **Empty results.** A query that matches nothing still creates a dataset with
  no columns, so a tool handed it is refused with a "dataset is empty" error
  (`DATASET_EMPTY`) rather than reading an empty table. A zero-row result that
  knows its columns (a SQL result, say) is stored as a zero-row table and reads
  normally.
