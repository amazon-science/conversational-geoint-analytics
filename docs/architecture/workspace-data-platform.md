# The Workspace as a Data Platform

> **Audience:** You've seen the demo. You watched an analyst ask a question in
> chat, data appeared on a map, and everything lived inside a *workspace*. This
> document is about what a workspace actually is underneath — and the data
> engineering guarantees that make it trustworthy.
> **Companion to:** [C4 Model & Component Guarantees](c4-guarantees.md) (system
> layout and per-component contracts).

## The central claim

The demo presents Fangorn as an AI chat interface over maps and data. Underneath,
it is a **data engineering platform operated by a governed agent** — and that
only works because the platform provides, by construction, the guarantees a data
engineering team would otherwise enforce by discipline: coordinated writes, a
consistent catalogue, complete lineage, accurate lifecycle status, schema
visibility, isolated storage, and managed table maintenance.

That ordering matters: the agent cannot produce ungoverned data, because every
write path routes through a coordinator that owns the commit, rather than relying
on the agent to follow conventions.

A note on how we state guarantees, carried over from the
[C4 Model & Component Guarantees](c4-guarantees.md) document:

| Tier | Meaning |
|------|---------|
| **Structural** | Enforced by construction — no code path exists around it |
| **Enforced** | Checked at runtime, fail-closed |
| **Operational** | Holds under the documented reference deployment |
| **Roadmap** | Designed and committed, explicitly not a current guarantee |

---

## What a workspace actually is

In the demo, a workspace looks like a project folder: a chat, some datasets, a
map. Underneath, a workspace is four things at once, and each is a hard boundary:

| The workspace is a… | Meaning | Tier |
|---------------------|---------|------|
| **Security boundary** | Membership and role decide every access; there is no cross-workspace read without an explicit, audited grant | Enforced |
| **Storage boundary** | Every object's storage path and every managed table's namespace is workspace-prefixed — the physical layout mirrors the logical boundary | Structural |
| **Catalogue boundary** | Every data object is keyed by workspace; every catalogue query, search, and tool-argument resolution is workspace-scoped | Enforced |
| **Lineage boundary** | Provenance — what produced what, from what — is contained *within* the workspace, so "where did this number come from" is answerable without leaving it | Enforced |

This is what was happening in the demo: when the analyst asked a question and a
dataset appeared, that dataset was already isolated, catalogued,
dimensioned, and lineage-tracked at the moment it appeared. There is no separate
registration step performed after the fact — registration is part of the write
path itself.

### The workspace object — the unit of everything

Everything in a workspace — a queried dataset, an uploaded file, a generated
report, a saved plan, a trained model — is the same thing: a **workspace object**
with one model, one lifecycle, and one governance surface. This is a deliberate
design decision: when each data type has its own handling path, each path needs
its own isolation, catalogue, and lineage code, and the paths drift apart over
time. A single object model means the guarantees below apply to everything in
the workspace uniformly.

Every object carries:

- **Structure** — structured (queryable tables), unstructured (documents), or
  blob (binaries), which determines what operations are valid
- **Dimensions** — a closed set of six correlation axes: tabular (column
  schema and row identity), spatial extent, temporal range, model identity,
  capability identity. Two datasets from completely unrelated sources can be
  cross-referenced because they both declare where and when they are —
  without any per-pair integration code
- **Annotations** — an open set of tags and labels for faceting and filtering
- **Status** — an explicit lifecycle: PENDING → COLLECTING → PROCESSING →
  COMPLETE / EMPTY / FAILED, plus EXPIRED for objects past retention
- **Provenance** — what produced it, from which parents, by which transformation,
  under which execution

The dimensional metadata is why the UI felt coherent in the demo: the map shows
objects that declare spatial extent, the timeline shows objects that declare time
ranges, and the agent plans analysis by reading dimensions — not by scanning data.

---

## The data lifecycle, and what each stage guarantees

The sections below cover the write path, catalogue, lineage, storage, query
path, and maintenance — in the order data moves through them.

### 1. Ingestion — how data enters a workspace

Three paths, one destination. Every path terminates in the same catalogue with
the same guarantees:

| Path | How it works | Status |
|------|-------------|--------|
| **Tool-produced** | An agent (or a scheduled script) invokes a tool — query a GIS service, pull global events, run a spatial join. The tool writes data to workspace-scoped storage and the coordinator registers the result | Live — this is the primary path |
| **User upload** | The object is registered first, as a PENDING workspace object, and the file then goes direct to storage via a scoped, presigned URL; completing the upload closes the object. The file never transits the application tier | Live |
| **Streaming** | Continuous sources (e.g., vessel positions) land as managed tables via exactly-once stream processing, appearing as ever-filling workspace objects | **Roadmap** — the architecture is built and validated; no production stream is live today |

On streaming specifically: the object model already supports it (a `STREAMING`
fill pattern exists — an object that fills continuously and never reaches
COMPLETE), and the ingest infrastructure (the Flink runtime with Kafka and
Iceberg connectors, the Kubernetes operator, exactly-once checkpoint
configuration) is built and was validated against a live feed. No streaming job
ships in the current release — the validation job was retired with its source,
and a production source brings its own job. If streaming ingest is central to
your evaluation, treat it as validated infrastructure awaiting a source, not
current capability.

### 2. The write path — the coordinated invocation contract

This is the platform's most important data engineering guarantee, so it gets
stated precisely.

When any tool produces data, one coordinator executes one sequence, in one
process, under one authority:

```
resolve input references → invoke the tool → persist the output → record lineage
```

```mermaid
graph LR
    subgraph sources ["Data enters via…"]
        conn["Connectors<br/><i>ESRI · OGC · STAC ·<br/>events · geocoding</i>"]
        compute["Compute tools<br/><i>SQL · geometry ·<br/>spatial statistics</i>"]
        upload["User upload<br/><i>presigned,<br/>workspace-scoped</i>"]
    end

    subgraph coordinator ["Coordinator — one process, one authority"]
        resolve["1 · Resolve<br/>input refs"] --> invoke["2 · Invoke<br/>tool"]
        invoke --> register["3 · Register<br/>output"]
        register --> lineage["4 · Record<br/>lineage"]
    end

    subgraph workspace ["Workspace"]
        object["Catalogued object<br/><i>schema · dimensions ·<br/>status · provenance</i>"]
        store[("Workspace-scoped<br/>storage")]
    end

    conn --> coordinator
    compute --> coordinator
    upload --> coordinator
    coordinator --> object
    coordinator --> store

    style coordinator fill:#BBF7D0,color:#000
    style conn fill:#FED7AA,color:#000
    style compute fill:#FED7AA,color:#000
    style upload fill:#FED7AA,color:#000
    style object fill:#DDD6FE,color:#000
```

Whatever the source — a standards-based geospatial connector (ESRI, OGC, STAC),
a compute tool, or a user upload — data reaches the workspace through the same
four-step path. The guarantees it provides, with their tiers:

- **No phantom entries** (Structural) — a failed invocation registers nothing.
  Registration is gated on tool success by construction; there is no code path
  that catalogues a failed call's output.
- **No orphaned tool output** (Enforced) — registration is not a separate step a
  tool author can forget; the coordinator performs it as part of completing the
  call. A registration failure is surfaced in the tool result rather than
  silently ignored.
- **No forked lineage** (Structural) — one coordinator owns the write path;
  lineage is *observed* by the component that dispatched the call, not
  *declared* by the tool. Two writers cannot record conflicting provenance for
  the same output because there is only one writer.

The precise limit of the guarantee: the four steps run sequentially in one
process, not as a database transaction spanning storage and catalogue. A crash
at exactly the wrong instant can leave an object registered with its lineage
edge not yet recorded — the object's own provenance fields (source, parents,
execution) are written with the registration itself, so origin is never lost,
but the graph edge can be. Making lineage recording structurally inseparable
from registration is on the roadmap.

This is also why the platform can let an agent write data at all. The agent
never holds storage credentials, never sees storage paths, and never performs
registration — it references objects by ID, and the coordinator resolves those
references at execution time. An agent cannot hallucinate a data location into
existence, and it cannot produce an untracked byte.

### 3. Status — catalogue state always reflects data state

Long-running acquisition is normal in this domain — a large feature query may
collect for minutes. The lifecycle guarantee (Enforced):

- An object is **COMPLETE only when its data is fully present**. Mid-collection
  progress is reported as COLLECTING/PROCESSING with progress updates — a
  consumer (human, agent, or downstream plan) can always distinguish "still
  filling" from "done" from "failed."
- **EMPTY is a first-class outcome** — a query that legitimately matched nothing
  is distinguishable from a query that FAILED, which is the difference between
  "there are no vessels in this area" and "we don't know."
- **EXPIRED is the retention state** — objects past their time-to-live are marked
  rather than silently vanishing, so a downstream reference to expired data fails
  with a reason.
- A **partially failed pipeline run is a failure** for the run's own status. Scheduled plans that half-
  complete do not present half-results as results, and downstream consumers
  (like alerting) are suppressed rather than fired on partial data.

### 4. Lineage and provenance — every object can explain itself

Two complementary records, both written by the coordinator, never by the tool:

- **The lineage graph** (Enforced) — a queryable, bidirectional DAG linking tool
  invocations to the objects they consumed and produced. "What produced this
  dataset?" and "what has been derived from this dataset?" are graph traversals,
  not forensic reconstructions.
- **Per-object provenance** (Structural) — every object carries its origin
  (which tool, which upload, which pipeline), its parents, the transformation
  that connects them, and the execution identity — written as part of the
  object's registration itself, so it cannot be separated from the object. The
  execution identity threads through to the authorization audit log. From any
  number on any map, you can walk to *who ran what, when, on whose authority,
  from which sources*.

For an intelligence platform, provenance is a core requirement, not a compliance
add-on: an analytical conclusion whose derivation cannot be audited cannot be
acted on.

### 5. Storage — managed tables, workspace-physical layout

- **Layout mirrors governance** (Structural): storage keys are prefixed by
  workspace; managed table namespaces are per-workspace. Even a hypothetical
  component defect that skipped a catalogue check would find the physical layout
  itself partitioned along the same boundary.
- **Managed tables are Apache Iceberg** — ACID commits, snapshot isolation,
  schema evolution, and time travel on the datasets that use it. Incremental,
  paginated acquisition commits atomically: a reader never observes a
  half-written page.
- **Two formats today**: managed Iceberg tables and static Parquet snapshots
  coexist behind one read interface. Both carry identical *governance*
  (isolation, catalogue, lineage); Iceberg additionally carries the *table*
  guarantees (ACID, snapshots, evolution). Convergence on Iceberg for all
  datasets is **Roadmap**, in active delivery. If you need ACID and time travel
  on every dataset from day one, ask where the boundary currently sits.
- **Metadata has one authoritative home per kind** (Enforced): *data* metadata
  (schema, size, snapshots) is owned by the table format's own catalog; *lifecycle*
  metadata (status, lineage, search) is owned by the platform catalogue, and the
  reconciliation between them flows one-way through a single writer. This
  prevents the two stores from holding conflicting values for the same fact.

### 6. Query — workspace-scoped analytics, streamed efficiently

- Every analytical query is **scoped to the caller's workspace** plus explicitly
  granted read-workspaces — table resolution simply cannot bind an object the
  caller can't see (Enforced).
- Interactive results stream as **Arrow columnar data** — this is why the demo
  map rendered hundreds of thousands of points fluidly; data flows from storage
  to GPU without JSON in the middle. Interactive streaming is capped (500K rows)
  by design; unbounded computation runs in isolated compute tools, whose results
  land as new catalogued objects rather than as payloads.
- **Compute is isolated from coordination** (Structural): heavy SQL, spatial
  statistics, and ML scoring run in separate compute workers. A runaway analytical
  query can exhaust its own worker; it cannot degrade the catalogue, the write
  path, or another team's queries.
- **Raw dataset payloads never enter the agent's context**: every dataset a tool
  produces is persisted and replaced with a compact registration receipt before
  the language model sees the result — unconditionally, not only above a size
  threshold. Previews returned alongside are capped at a configurable size
  (Structural).

### 7. Maintenance

Managed tables under continuous small writes degrade: small files accumulate,
manifest counts grow, and query performance drops until queries fail outright.
The platform ships scheduled maintenance jobs — compaction and snapshot expiry
on a six-hour cycle, manifest rewriting hourly, plus orphan-file cleanup — as
platform infrastructure (Operational). Analysts and agents never interact with
this. It is listed as a guarantee rather than an implementation detail because
unmaintained tables are a common and serious operational failure in lakehouse
deployments. One operational note: the maintenance jobs run against a
configured table list; enrolling the tables a deployment produces is part of
deployment configuration, not yet automatic discovery.

---

## What the platform does NOT guarantee

- **Source data quality.** The platform guarantees faithful acquisition,
  registration, and provenance of what an external provider returned. If the
  provider returned bad data, the platform stores and tracks that bad data
  correctly — the provenance trail identifies the source, but nothing validates
  the content. Data quality contracts (expectation suites, anomaly detection on
  ingest) are not a current platform feature.
- **Exactly-once pipeline execution.** Scheduled plan delivery is
  at-least-once with idempotent scheduling (a missed tick cannot double-fire,
  but a crashed worker can re-run a step). Re-runs are safe within the platform
  — a retried tool call replaces its prior output rather than duplicating it;
  side effects in external systems you integrate are yours to make idempotent.
- **Schema enforcement on acquisition.** Objects carry schemas and managed
  tables evolve schemas safely, but the platform does not currently reject a
  source whose schema drifted from expectations — drift surfaces at query time
  rather than being gated at ingest. Contract-style ingest validation is a
  candidate roadmap item.
- **Row- and column-level access control.** The governed unit is the workspace
  object. Finer-grained policies are **Roadmap** under the authorization
  program.
- **Cross-workspace joins without grants.** This is deliberate: correlating two
  workspaces' data requires an explicit read grant, because implicit
  cross-workspace access would undermine the isolation boundary.
- **A BI-tool SQL endpoint.** Analytics are served through the platform's APIs
  (Arrow/GeoJSON) and tools, workspace-scoped. Directly attaching an external
  BI tool to the warehouse would bypass the governance boundary, so it is not
  offered; landed exports are the current pattern for downstream tooling.

---

## The workspace, restated

In most organizations, giving an analyst an isolated environment with real data
requires a data engineering team to provision storage, configure permissions,
set up a catalogue, define schemas, build ingestion, track lineage, and schedule
maintenance — per project, and maintained indefinitely. The workspace delivers
that checklist at creation time, enforced by the platform rather than by team
discipline:

| The data-team checklist | In Fangorn |
|-------------------------|------------|
| Provision isolated storage | Structural property of every workspace, at creation |
| Wire up permissions | Membership + roles + grants, decided centrally, audited |
| Stand up a catalogue | Every object is registered by the coordinator on the write path |
| Define and track schemas | Carried by every object; evolved safely on managed tables |
| Build ingestion | Every platform tool *is* ingestion; upload is governed by default |
| Track lineage | Recorded by the coordinator on every write — not a step a tool author performs |
| Schedule table maintenance | Platform-operated |
| Enforce all of the above | Enforced by the platform, not by team discipline |

The chat interface is how analysts drive the platform; the data engineering
guarantees above are what make the results trustworthy.
