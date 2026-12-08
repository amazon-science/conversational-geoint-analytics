# Performance tuning — return-volume knobs and what they actually buy

A handful of connector settings bound how many rows a tool call, and a dataset
built across calls, pulls back. This page documents them and, more importantly, what the benchmark evidence says about
them — so that if you ever reach for one, you tune from measured effect rather
than intuition.

## Why volume is not the knob to reach for

A `benchmark` eval sweep tested whether "more rows in" means "better answers out."
It does not: the pass-rate gains came from context framing and spatial-filter
correctness, while the row cap was a narrow lever. What did matter was a capped
result **declaring itself truncated** — that is what stops an agent re-fetching
sibling layers hunting for rows it already has, and it is now the default
behaviour at every cap rather than something you tune.

So the caps stay where they are. A higher cap puts more load on the third-party
services these connectors call for an effect the ablation did not measure, which
is the wrong trade to make by default. Raise one deliberately, for a deployment
whose sources are its own, if a legitimately large query is being truncated.
Dated evidence and the numbers:
[Return-volume ablation](../investigations/2026-09-24-return-volume-ablation.md).

## The knobs

All are environment variables: the `ROOTS_<CONNECTOR>_*` ones per connector,
the `ROOTS_INGEST_*` ones shared by every connector that continues by cursor.
The authoritative defaults live in the config models
(`packages/roots/geospatial/fangorn/roots/geospatial/ogc/models/config.py`,
`packages/roots/geospatial/fangorn/roots/geospatial/esri/models/server_settings.py`,
`packages/roots/connectors/fangorn/roots/connectors/opensearch/config.py` and `packages/roots/geospatial/fangorn/roots/geospatial/ogc/ingest.py`);
this table is the operator view.

| Env var | Default | What it does |
|---|---|---|
| `ROOTS_OGC_MAX_OUTPUT` | `1000` | Rows a single OGC/WFS query returns. The per-call `max_features` parameter defaults to it and is bounded by it, so a caller can fetch fewer but never more. |
| `ROOTS_OGC_MAX_PAGE_BYTES` | `4000000` | Hard cap on one WFS page's response body, enforced while it streams. An oversized page is abandoned before parsing and re-requested with half the features, so polygon-heavy layers (NOAA hazards) cannot OOM the pod on one page. |
| `ROOTS_OGC_PAGE_VERTEX_TARGET` | `100000` | Target geometry vertices per WFS page (~2 MB of GeoJSON). Pages start at 10 features and resize from the density just read, at most doubling. |
| `ROOTS_ESRI_MAX_OUTPUT` | `1000` | Rows a single ESRI Feature Server query returns; ESRI tools take no per-call override. |
| `ROOTS_INGEST_DATASET_MAX_ROWS` | `10000` | Rows one connector dataset may hold across a query and its cursor continuations (OGC today). A query whose count exceeds it is still continued, with `dataset_max_rows` on its status to say the cursor cannot reach every match; the call that reaches the limit returns `limit_reached` with no cursor. |
| `ROOTS_INGEST_DATASET_MAX_BYTES` | `200000000` | Stored bytes (Iceberg data files) one connector dataset may hold. Checked between calls, so one call can overshoot it by at most its own row and page caps. |
| `ROOTS_OPENSEARCH_MAX_RESULTS` | `1000` | Rows a single OpenSearch query returns, and — like OGC — the default and the upper bound of the per-call `max_results`. A `get_params` backend answers at most 2000 rows per request, so a ceiling above that is refused at startup rather than clamped silently. |

Page size is not an operator knob on ESRI: it fetches 100 rows per request,
fixed in code (`packages/roots/geospatial/fangorn/roots/geospatial/esri/services/query.py`). OGC pages are sized by
the two byte and vertex settings above, at most 100 features.

A capped OGC result is not final: it ends with an `Ingest status` line, and a
`partial` one carries a cursor the agent passes back to append the next rows to
the same dataset, within the `ROOTS_INGEST_*` limits. See
[the bounded connector ingest ADR](../adrs/2026/q4/bounded-connector-ingest.md).

## What raising one costs

Query results stream to storage and only a fixed-size handle summary is returned
to the agent, regardless of row count. So the cost of a larger cap is **time and
third-party load, not response size**: more pages fetched, parsed and written,
and more requests against someone else's service. It does not enlarge the agent's
context.

Peak connector memory does scale with the cap on the non-incremental storage
path, which collects every page before writing. A deployment raising its cap
materially should have an Iceberg catalogue configured (the incremental path
flushes as pages arrive) and should watch the connector pods' memory.

## Truncation is declared, not inferred

When a result lands exactly on its cap — whichever per-call bound the tool
actually fetched under — the connector appends a truncation notice telling the
agent the slice is incomplete and to narrow the query rather than re-run it, and
logs a `WARNING` carrying the workspace and dataset. That
makes cap-hit rate greppable *and attributable*, which is what deciding whether a
given deployment's cap is too low actually needs.

The wording is written once, in `src/heartwood/fangorn/heartwood/models/truncation.py`
(`CAP_TRUNCATION_NOTICE`, and `cap_note()` for the full line), so it reads the
same whichever tool produced the result. It reaches the agent in three places:
storage appends it to the tool's summary — the one layer every capped tool
writes through (`src/roots/fangorn/roots/core/truncation.py` decides when a result is
capped); Xylem's dataset receipt (`build_dataset_summary`) repeats it, because
the receipt replaces the tool's text for the chat agent; and the sandbox
`WorkspaceObject` handle prints it beside the dataset. The OpenSearch tools also
quote it in their cap parameter's description, so an agent reads the same
wording before it calls as it does in the answer.

OGC/WFS tools are the exception: a capped result there is not final. It ends
with an `Ingest status` line instead — `complete`, `partial` with a cursor the
agent passes back as `ingest_cursor`, or `limit_reached` — written once in
`packages/roots/geospatial/fangorn/roots/geospatial/ogc/ingest_status.py`, and the `max_features` description
points at it. A tool uses one contract or the other, never both.

## Related

- [Configuration reference](configuration-reference.md) — the deployment-config
  fields (a different layer; these connector env vars are set per server).
- [Roots component](../architecture/components/roots.md) — how connectors are
  built and where config lives.
