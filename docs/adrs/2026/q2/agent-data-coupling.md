# Why agents and data persistence are co-located

> **Status:** Discussion
> **Last updated:** May 2026

This document explains the mental model behind Fangorn's decision to keep tool invocation and data lifecycle management in the same process. It's written to be accessible without knowledge of Fangorn internals — the first half uses general distributed systems vocabulary, and the second half maps back to our specific architecture.

---

## Part 1: The general problem

### What does an "analytical data platform with agents" do?

Strip away all the domain specifics. An agent-driven analytics platform does three things:

1. **Acquires data** — connects to external sources, fetches records, writes them to storage
2. **Transforms data** — reads existing datasets, applies computation, writes derived datasets
3. **Tracks provenance** — records which datasets came from which sources, through which transformations, so analysts can trust and reproduce results

An agent adds a fourth concern:

4. **Plans adaptively** — decomposes a natural language question into a sequence of acquire/transform operations, observes intermediate results, and adjusts the plan

The question at hand: where in the system architecture should concerns 1-3 live relative to concern 4?

### The MapReduce pattern (and why it applies)

MapReduce is a simple idea: separate the **coordinator** (who decides what work to do and tracks what was produced) from the **workers** (who do the actual computation). This separation exists because:

- Workers should be stateless and horizontally scalable
- Coordination requires global state (the catalogue of what exists) that workers shouldn't manage
- Failures in one worker shouldn't corrupt the catalogue or affect other workers

Every successful large-scale data system applies this pattern, from Hadoop to Spark to Presto to Flink. The details differ, but the coordinator-worker split is universal.

In Fangorn's case:
- **Workers** = roots MCP servers (ESRI, OGC, geospatial, analytics)
- **Coordinator** = Xylem gateway
- **Agent** = the "driver program" that submits the DAG (Entmoot)

### What the coordinator must own

In every MapReduce-family system, the coordinator owns three things:

#### 1. The input manifest (what data exists and where)

Before dispatching work, the coordinator looks up what the input datasets are — their storage location, schema, shape. It hands workers a fully-resolved description: "read parquet at this S3 path, it has these columns in this projection."

Workers never query the catalogue themselves. This is load-bearing:
- Workers don't need catalogue credentials or connection state
- Input validation happens before expensive computation starts
- Access control is enforced at the coordinator, not distributed across workers

#### 2. The execution lifecycle (who's working on what)

The coordinator tracks which tasks are pending, running, or complete. It receives heartbeats/progress from workers. This lets clients observe the system without workers needing to know about clients.

#### 3. The output catalogue (what was produced from what)

When a worker finishes, the coordinator registers the output in the catalogue with provenance: which inputs were consumed, what operation ran, when it finished. This registration is the **commit point** — the moment an output becomes visible and referenceable by subsequent operations.

### Why these three must be co-located

These three concerns form a **transaction**. Consider a single tool invocation:

```
1. Read catalogue to resolve input references     (catalogue read)
2. Dispatch work to a stateless worker            (coordination)
3. Worker reads from storage, computes, writes    (data plane)
4. Register output in catalogue with lineage      (catalogue write)
```

The critical invariant is: **steps 1 and 4 happen against the same catalogue state, in the same process, without intervening failures that could leave the system inconsistent.**

If you separate the "dispatch work" process from the "register output" process:

| Failure mode | Consequence |
|---|---|
| Worker writes output → registration call times out | Orphaned data in storage; no catalogue entry; subsequent steps can't find it |
| Registration succeeds → status update fails | Catalogue says data exists but state machine says PENDING forever |
| Concurrent registration from retry → duplicate entries | Lineage graph forks unexpectedly |
| Network partition during registration | Agent sees success (worker returned) but catalogue never learns about the output |

These are the classic failure modes of distributed transactions. Systems that face them (microservices, event buses) solve them with sagas, outbox patterns, or eventual consistency + reconciliation. All add complexity and weaken the guarantee that "if the tool call returned, the output is registered."

### The EMR / Spark analogy in detail

If you've used EMR or Spark, the parallel is direct:

| Distributed compute concept | Role | Analogue in agent platform |
|---|---|---|
| **Driver program** | Decides what computation to run, in what order, based on intermediate results | The agent (Entmoot) |
| **Cluster manager** | Schedules tasks on workers, tracks their lifecycle, manages the metastore | The gateway (Xylem) |
| **Executors** | Stateless processes that receive a task description, read input data, compute, write output | Workers (roots servers) |
| **Metastore (Hive/Glue)** | Source of truth for what datasets exist, their schemas, locations | The workspace catalogue |
| **HDFS/S3** | Shared storage that workers read from and write to directly | S3 (same) |
| **DAG scheduler** | Determines which tasks can run next based on dependency graph | The plan executor (Entmoot planner) |

In Spark, the **driver + metastore interaction lives in the same JVM**. The driver doesn't call a separate "data registration service" over REST to record that a shuffle stage produced output — it updates the metastore directly as part of the stage lifecycle. Separating them would mean the driver can't guarantee that the next stage sees the output of the previous one.

The same logic applies here. The gateway resolves inputs and registers outputs in a single request path because that's the stage lifecycle.

### Where the analogy breaks (and that's fine)

| Spark assumption | How agents differ |
|---|---|
| Complete DAG known before execution | Agent discovers the plan incrementally based on intermediate results |
| Deterministic computation | LLM-driven planning is non-deterministic |
| Shuffle redistributes data across executors | Each tool call operates on complete datasets (no partitioning yet) |
| Parallelism within stages | Tool calls are sequential today (LLM is single-threaded) |

These differences don't change the coordinator pattern. They actually make co-location *more* important: because the agent's plan is adaptive, any tool call might depend on the output of a call that just finished moments ago. If registration has latency or failure modes, the adaptive plan breaks because the agent references data that doesn't exist in the catalogue yet.

### Why isn't the LLM itself the coordinator?

This is the core question. In a tool-calling agent, the LLM already decides *what* to call and in *what order*. Isn't that coordination? Why does a separate system-level coordinator exist at all?

The answer is that "coordination" conflates two very different responsibilities:

| Responsibility | What it means | Who should own it |
|---|---|---|
| **Planning** | Deciding what operations to perform, in what order, to answer a question | The LLM (it reasons about intent, relevance, dependencies) |
| **Execution management** | Resolving references, enforcing access control, tracking lifecycle state, registering outputs, maintaining provenance | The system (deterministic, transactional, must not fail silently) |

The LLM is the **planner** — it plays the role of the driver program in Spark, or the user writing a SQL query. It decides the logical plan. But it does not and should not:

1. **Resolve dataset references** — The LLM says "buffer dataset X." It doesn't look up X's S3 location, schema, CRS, and column bindings. That's a catalogue read that must respect workspace isolation, cross-workspace grants, and access control. Doing this in the LLM would mean serializing the full catalogue into context (expensive, stale) or giving the LLM direct database access (security boundary violation).

2. **Track execution state** — The LLM doesn't maintain a reliable record of which datasets exist, their status (PENDING/COMPLETE/FAILED), or their provenance. It has a context window — a lossy, size-limited text buffer. If you persist state only in the LLM's context, a long-running plan that exceeds context limits loses track of its working set. A system-level coordinator maintains durable state outside the context window.

3. **Enforce transactional guarantees** — "Tool call succeeds → output is registered" must be deterministic and atomic. LLMs are probabilistic and stateless between turns. They can't guarantee they'll always register output after a tool succeeds — they might hallucinate that they already did, get distracted by the result content, or hit a context limit before the registration turn.

4. **Own the security boundary** — Workspace isolation, cross-workspace read grants, and tool access control must be enforced by a deterministic system with access to the authorization model. The LLM should never be the component deciding whether a dataset reference is resolvable given the current user's permissions.

Think of it this way: in a SQL database, the user writes the query (the plan), but the query engine handles parsing, optimization, permission checks, storage access, and result materialization. The user doesn't coordinate those steps — they're below the planning abstraction. Similarly, the LLM plans the analytical workflow, but the coordinator handles everything below that abstraction: reference resolution, dispatch, lifecycle tracking, provenance recording.

**The coordinator exists because there are execution guarantees that must hold regardless of what the planner decides to do.** Those guarantees (every output is catalogued, every reference is resolved against the access model, every provenance chain is complete) are system invariants, not planning decisions. The LLM doesn't even know they exist — and that's correct.

---

## Part 2: What "EMR + agents + data provenance" means in practice

A reviewer asked what it means when we describe Fangorn as "EMR + agents + data provenance." Here's what each piece contributes:

### EMR: push computation to the edges, keep metadata central

Like EMR, Fangorn never moves data through the coordinator. The data plane is **storage-direct**: workers read from S3 and write to S3. The coordinator only touches metadata — locations, schemas, provenance, status. This is what makes it scalable:

```
Wrong (data through coordinator):
  Worker A → Coordinator → Worker B
  (coordinator becomes bottleneck, all data transits its memory)

Right (metadata through coordinator, data through storage):
  Worker A → S3 ← Worker B
              ↑
  Coordinator tracks who wrote what where
```

Concretely: when a tool call references a dataset ID, the coordinator looks up its S3 location, schema, and dimensions, then passes that metadata to the worker. The worker reads directly from S3, never from the coordinator. The output follows the same path in reverse: worker writes to S3, returns metadata to the coordinator, coordinator registers it.

### Agents: adaptive planning over a growing working set

Traditional ETL has a fixed DAG. An agent's plan *emerges* through interaction with data. The agent might:

1. Search for vessel data sources
2. Query vessel positions for a region
3. Look at the result and decide it needs a buffer operation
4. Buffer the positions, look at the result
5. Decide it needs port data for an intersection
6. Query ports, intersect with buffered positions
7. Return the final result

Each step depends on the *metadata* of previous steps (how many rows? what columns? what extent?). The coordinator provides this by registering each output immediately — making it available as input to the next step without the agent needing to re-read the full dataset.

This is why co-location matters more for agents than for fixed DAGs: the feedback loop is tight. Each step completes → registers → the agent sees the metadata → decides next step → coordinator resolves inputs → dispatches. If registration is asynchronous or eventually consistent, the feedback loop has gaps and the agent can't reason about its working set.

### Data provenance: lineage as a side effect of execution

Every output dataset records:
- **Who created it** — the tool and its parameters
- **From what** — parent dataset IDs (extracted from the tool call's arguments before dispatch)
- **When** — timestamp of completion
- **In what context** — the execution session, the agent that planned it, the step in the plan

This lineage is built *atomically with the execution*. The coordinator knows both sides: it resolved the inputs (so it knows the parents) and it registered the output (so it writes the provenance). If these lived in different processes, you'd need to correlate execution logs with catalogue entries after the fact — lineage becomes a reconciliation job rather than a side effect.

The practical value: an analyst can trace any result back through its derivation chain to raw sources. "This buffer result came from this ESRI query which came from this search" is a DAG built automatically by the coordinator as a side effect of normal operation. No separate lineage service, no event bus, no log correlation.

---

## Part 3: The coupling that exists and where friction lives

### What works (stateless workers)

The ideal roots server follows this contract:

1. Receive resolved inputs (S3 paths, schemas, parameters)
2. Read from S3
3. Compute
4. Write to S3
5. Return metadata (WorkspaceObject) to the coordinator

These servers are stateless, horizontally scalable, and composable. ESRI, OGC, geospatial, and analytics servers follow this pattern cleanly. They have zero coupling back to the coordinator — they receive everything they need upfront and produce everything that needs registering in their return value.

### Where friction exists (servers that call back)

Some roots servers violate the stateless pattern by making HTTP calls back to Xylem:

| Server | Why it calls back | What it needs |
|---|---|---|
| **Artifacts** | CRUD on workspace objects (get, update, delete, list) | Catalogue queries for artifact metadata |
| **Aspen (plans)** | Tool discovery for plan generation, plan registration, schedule metadata updates | Tool catalogue + object lifecycle operations |

These callbacks create the circular dependency that the team struggles with:

```
Xylem Gateway → Roots Artifacts → (HTTP call back to) Xylem API
```

This is architecturally wrong — it violates the "workers are stateless" principle and creates the exact distributed state problem we're arguing against. **I agree this is a real problem** and a valid source of pain.

### Why these servers need callbacks (the root cause)

Artifacts and Aspen aren't pure compute workers. They manage **lifecycle operations on workspace objects** — operations that require reading and writing the catalogue. They were implemented as roots servers because "everything should be a roots server" was the design heuristic, but they don't fit the stateless-worker pattern because their job *is* catalogue management, not data transformation.

The tension is: the coordinator-worker split works beautifully when workers are pure functions (data in → data out). It breaks down when the "work" itself is "read and modify the catalogue."

### The right fix (and where I agree with the team)

The fix isn't to split the coordinator into two services (gateway + separate catalogue service). That takes a thing that works (in-process lifecycle) and makes it distributed. The fix is:

1. **Extract a CatalogueService** — a well-defined internal service class that encapsulates all workspace object operations (CRUD, status transitions, lineage, resolution)
2. **Expose it as REST routes on Xylem** — for clients (UI, external tools) that need direct access to workspace objects without going through MCP
3. **Eliminate the callback pattern** — Artifacts and Aspen shouldn't be roots servers at all. Their operations are catalogue operations that should be:
   - Thin REST endpoints on Xylem (backed by CatalogueService), or
   - MCP tools mounted on Xylem's workspace endpoint (not passthrough to separate servers)

This meets the reviewer's goal (clear contracts, clean API surface, `POST /object {"provenance": ...}`) without splitting the transactional boundary. The UI can call REST endpoints directly. Agents can call MCP tools. Both hit the same CatalogueService in-process.

---

## Part 4: Addressing specific counterarguments

### "The current path isn't atomic — we already go xylem → S3 → pg insert → valkey publish"

True, but these are all **within the same process's control flow**. If S3 write fails, we don't register in PG. If PG insert fails, we know it immediately and can clean up. The process owns the retry/rollback decision because it observes all failures synchronously.

Adding a network boundary between "tool dispatch" and "catalogue registration" means the dispatch process can't observe registration failures. It fires and forgets, or it needs a confirmation protocol — which is a distributed transaction.

The distinction: "multiple I/O calls within one process" vs "one process calling another process to do part of the work" is the difference between error handling and distributed consensus.

### "I want to scale the catalogue API separately from the MCP gateway"

This is a deployment concern, not an architecture concern. At current scale (single-digit replicas), co-location has zero cost. If we needed independent scaling in the future, the right pattern is:

- Extract CatalogueService as a library/module
- Deploy it in two contexts: embedded in the gateway process (for tool lifecycle) AND as a standalone REST service (for UI/external traffic)
- Share the same backing store (Postgres, S3)

This is how Spark handles it: the metastore is a library that can be embedded or standalone, depending on deployment needs.

### "The proposed pattern makes lineage easier — explicit contract vs. side effect"

I agree the current code buries lineage tracking across multiple internal methods. That's a refactoring problem, not a service boundary problem. A `CatalogueService.complete_tool_call(result, meta, parent_ids)` method is just as explicit as `POST /object {"provenance": ...}` — it's the same contract expressed as a function signature rather than an HTTP endpoint.

The advantage of the function signature: you can't forget to call it (the compiler/type system catches it), it runs in the same transaction, and testing is simpler (mock one dependency, not a network service).

### "Everything should be a roots server — but that creates circular deps"

Agreed. Not everything should be a roots server. The design heuristic was too broad. Things that should be roots servers:

- **Data acquisition** — connects to external source, writes to S3, returns metadata (ESRI, OGC, GDELT, AIS DK, Location)
- **Data transformation** — reads from S3, computes, writes to S3, returns metadata (geospatial, analytics)

Things that should NOT be roots servers:

- **Catalogue operations** — CRUD on workspace objects, artifact management, search
- **Plan management** — create/modify plans, tool discovery for plan generation
- **Internal lifecycle** — schedule management, status transitions

These are coordinator concerns. They belong on the coordinator (Xylem) as direct routes or workspace MCP tools, not as separate stateless workers.

---

## Part 5: Proposed sequencing

### Phase 1: Internal service structure (MR `!245`)

Land the CatalogueService extraction and clean internal interfaces within Xylem. This is the foundation everything else builds on.

| Step | What | Outcome |
|---|---|---|
| 1a | Extract `ObjectCatalogueService` from AgentDataStore + gateway lifecycle | Clean internal interface for all workspace object operations |
| 1b | Mount REST routes backed by CatalogueService (`/object`, `/object/query`, `/upload`) | UI and external clients get direct access |
| 1c | Separate MCP mount points (workspace tools vs. passthrough gateway) | Clean introspection, proper tool discovery |

### Phase 2: Deprecate old APIs

Sunset the fragmented endpoints that the new routes replace. Mark old paths as deprecated with forward pointers, then remove after one release cycle.

| Step | What | Outcome |
|---|---|---|
| 2a | Deprecate old dataset CRUD routes in favor of `/object` routes | Single source of truth for object operations |
| 2b | Deprecate Entmoot's direct client-facing routes (`/execute`, `/plans`, `/stream`) | Clients migrate to platform routes |
| 2c | Remove roots-artifacts and roots-aspen callback patterns | Eliminate circular dependencies |

### Phase 3: Move Entmoot APIs into the platform service

The platform service (Xylem) owns all external routes. Execution, plans, streaming — these are coordinator concerns, not worker concerns.

| Step | What | Outcome |
|---|---|---|
| 3a | Move execution routes (`/execute`, `/stream`) into the platform service | One API surface for all external consumers |
| 3b | Move plan management routes (`/plans`) into the platform service | Plans are workspace objects managed by the catalogue |
| 3c | Platform owns session state, working set, and SSE event streaming | Clients talk to one service |

### Phase 4: Entmoot becomes a worker

The key inversion. Entmoot stops being a service with its own API surface and becomes a **compute worker** — stateless from the platform's perspective. It does LLM interaction (prompt assembly, tool selection, adaptive reasoning). The platform dispatches to it the same way it dispatches to roots.

| Step | What | Outcome |
|---|---|---|
| 4a | Define Entmoot's worker interface (receives: plan context, working set summary, tool catalogue; returns: next tool calls or final answer) | Clean contract between coordinator and planning worker |
| 4b | Platform dispatches planning work to Entmoot worker | Same coordinator→worker pattern as roots |
| 4c | Remove Entmoot's direct dependencies on Xylem HTTP APIs | Entmoot receives resolved context, doesn't query for it |

After phase 4:

```
Platform service (coordinator)
├── CatalogueService      — object lifecycle, resolution, lineage
├── InvocationService     — dispatches to roots AND entmoot workers
├── ExecutionService      — session state, streaming, plan lifecycle
├── RegistryService       — server registration, health
├── DiscoveryService      — tool search, listing
└── API layer
    ├── REST routes        — /api/v1/objects, /api/v1/plans, /api/v1/execute, ...
    └── MCP endpoints      — /mcp/workspace (built-in), /mcp/gateway (passthrough)

Workers (all stateless, all dispatched the same way):
├── roots-esri            — data acquisition
├── roots-ogc             — data acquisition
├── roots-geospatial      — data transformation
├── roots-analytics       — data transformation
└── entmoot               — planning/reasoning (LLM compute)
```

The coordinator-worker boundary is universal. The platform owns all lifecycle, state, and client-facing APIs. Workers (including entmoot) own their compute domain and nothing else.

---

## Part 6: When separation becomes correct

The instinct to separate the catalogue is not wrong — it's the direction every data system eventually moves. The question is *when* and *what triggers it*.

### The historical arc

Every generation of data infrastructure re-learns the same lesson:

| System | Started with | Separated because | Result |
|---|---|---|---|
| HDFS | NameNode = filesystem + metadata | Multiple compute engines needed the same metadata | Hive Metastore (external catalogue) |
| Hive Metastore | Schema-on-read for one engine | Spark, Presto, Flink all needed ACID semantics the metastore couldn't provide | Iceberg/Delta table formats |
| Iceberg | Metadata in manifest files (S3) | Concurrency, access control, cross-engine discovery needed a coordination point | REST Catalog (Nessie, Polaris, Unity) |
| Iceberg REST Catalog | Coordination for multi-writer | ... and the cycle continues |

Each step was "the metadata outgrew its host." Iceberg tried to push metadata back into the data layer (manifest lists in S3), but the needs of concurrent writers, access control, and multi-engine discovery forced the REST catalog right back into existence. The catalogue is an irreducible coordination point — you can move it, but you can't eliminate it.

### Why we are NOT at that separation point yet

The separation pressure comes from **multiple independent coordinators needing to share the catalogue**. That's what pushed Hadoop from NameNode to Hive Metastore — Spark and Presto couldn't embed the NameNode's catalogue the way MapReduce did.

Today, Fangorn has exactly one coordinator (Xylem gateway) that drives the catalogue. The agent (Entmoot) doesn't write to the catalogue directly — it asks the gateway to invoke tools, and the gateway handles the lifecycle. There's no second writer competing for the same coordination point.

The trigger for separation would be:
- A second orchestrator (e.g., a batch pipeline, a scheduled execution engine, or a partner system) that needs to register outputs independently
- External systems that need to discover and resolve dataset references without going through our tool invocation path
- Scale where the catalogue's read/write load needs independent resource allocation from the MCP gateway

### The risk we're already exposed to: multiple distribution points

We already have a distributed catalogue: Iceberg REST Catalog tracks table metadata (schemas, snapshots, partition specs) for managed datasets. Xylem's metadata store (Postgres) tracks workspace object metadata (provenance, status, dimensions, annotations). These are two views of overlapping truth.

Today they're reconciled by a single writer (the gateway) that keeps both in sync — CatalogHydrationService merges Iceberg catalog data into workspace metadata on read. If we introduce a third distribution point (a separate catalogue service with its own state), we multiply the reconciliation surface:

```
Current (manageable):
  Iceberg Catalog ←→ Xylem Postgres
  (one writer keeps them consistent)

Risk (if we split prematurely):
  Iceberg Catalog ←→ Catalogue Service DB ←→ Gateway state
  (who reconciles what? who is source of truth for status? for lineage?)
```

The CatalogueService-as-internal-module approach avoids this: one process, one write path, one reconciliation point with Iceberg. If we later need to extract it, the interface is clean and the backing store is already Postgres — promoting it to a standalone service is mechanical, not architectural.

### Design the seam now, cut later

The correct posture is:

1. **CatalogueService must have a clean interface** — no leaking of gateway internals, no implicit coupling to the invocation path. It should be extractable.
2. **All catalogue access (from gateway, from REST routes, from workspace MCP tools) flows through the same service interface** — no direct Postgres queries scattered across the codebase.
3. **The backing store (Postgres) should be shared but access-controlled** — if we later deploy CatalogueService standalone, it brings its own connection pool, not a shared one.
4. **Iceberg remains the source of truth for table-level metadata** — the workspace catalogue is a coordination layer on top, not a replacement. Hydration flows one way: Iceberg → workspace catalogue, never the reverse.

This gives us the separation option without paying the distributed consistency cost today. When a second coordinator appears (and it will — scheduled execution, partner federation, or external pipeline integration are all plausible triggers), we cut along the seam that already exists.

---

## Part 7: The convergence question — Entmoot and Xylem

The discussion surfaced a deeper question: if the coordinator (Xylem) and the planner (Entmoot) are this tightly coupled — the planner needs immediate access to the working set, the coordinator needs to know what the planner decided — why are they separate services at all?

### What each service actually does today

| Concern | Currently lives in | Needs to know |
|---|---|---|
| Plan decomposition (intent → tool sequence) | Entmoot | Tool catalogue, dataset summaries, intermediate results |
| Tool dispatch + lifecycle | Xylem | Tool registry, dataset locations, workspace grants |
| Working set management (what exists in this session) | Xylem (AgentDataStore) | Every output from every tool call |
| Execution context (what plan, what step, what agent) | Entmoot | ToolCallMeta hierarchy |
| Progress/status tracking | Xylem | Dataset status state machine |
| Lineage recording | Xylem | Parent IDs from arguments, output registration |

The coupling is obvious: Entmoot needs to know what datasets exist (to plan next steps), and Xylem needs to know what Entmoot decided (to set ToolCallMeta, track execution context). Today they communicate over HTTP — Entmoot calls Xylem's tool invocation API for every step. That's one network hop per tool call that's really a function call between two tightly bound concerns.

### Why they were separate in the first place

Historical reasons, not architectural ones:

1. **Different deployment cadences** — Entmoot changes when we update agent prompts or planning logic. Xylem changes when we modify the data layer or add integrations.
2. **Different scaling axes** — Entmoot's bottleneck is LLM API latency. Xylem's bottleneck is S3/Postgres I/O.
3. **Concern separation** — "agent logic" felt categorically different from "data transport."

These made sense when Entmoot was thin (just a prompt + tool loop) and Xylem was thick (gateway + catalogue + query engine). But the services have grown toward each other. Entmoot now manages execution plans, step state, streaming events, and working set summaries. Xylem provides tool discovery, dataset context, and the full metadata view that Entmoot's planner consumes.

### What consolidation looks like

Two deployable components: **/api** (the application) and **/worker** (the executor). The API is promoted from Xylem — it owns the catalogue, registry, client-facing routes, and SSE streaming. The worker is promoted from Entmoot — it owns the execution loop and calls roots servers directly via MCP.

```mermaid
graph TB
    subgraph clients ["Clients"]
        ui["👤 UI"]
        ext["🔌 External Agents"]
    end

    subgraph application ["/api (the application)"]
        direction TB
        routes["REST + SSE<br/><i>client-facing surface</i>"]

        subgraph services ["Internal Services"]
            cat["CatalogueService<br/><i>object lifecycle, lineage,<br/>iceberg hydration</i>"]
            reg["RegistryService<br/><i>server registry</i>"]
            disc["DiscoveryService<br/><i>tool search</i>"]
            chat["ChatService<br/><i>sessions</i>"]
            dispatch["DispatchService<br/><i>job scheduling</i>"]
        end
    end

    subgraph executor ["Workers (no inbound route)"]
        loop["Execution Loop<br/><i>LLM plan → MCP tool calls → observe → repeat</i>"]
        mcp_clients["MCP Clients<br/><i>direct connections to roots</i>"]
    end

    subgraph roots ["Roots Servers (no external route)"]
        esri["🌱 roots-esri"]
        ogc["🌱 roots-ogc"]
        geo["🌱 roots-geospatial"]
        analytics["🌱 roots-analytics"]
    end

    subgraph auth ["Warden"]
        warden["🛡️ Warden<br/><i>Authorization</i>"]
    end

    subgraph infra ["Shared Infrastructure"]
        pg[("PostgreSQL<br/><i>workspace metadata +<br/>iceberg catalog schema +<br/>agents/chat/warden</i>")]
        valkey[("Valkey<br/><i>jobs, events,<br/>execution state</i>")]
        s3[("S3<br/><i>parquet/iceberg data</i>")]
        bedrock["Bedrock LLM"]
    end

    ui --> routes
    ext --> routes
    routes --> cat
    routes --> chat
    routes --> dispatch

    cat --> pg
    dispatch --> valkey
    cat -->|"hydrate dimensions,<br/>schema, row count"| pg

    valkey --> loop
    loop -->|"resolve, register,<br/>discover tools"| routes
    loop --> bedrock
    loop -->|"publish events"| valkey

    loop --> mcp_clients
    mcp_clients --> esri
    mcp_clients --> ogc
    mcp_clients --> geo
    mcp_clients --> analytics

    esri -->|"write data"| s3
    esri -->|"write table metadata"| pg
    ogc --> s3
    ogc --> pg
    geo --> s3
    geo --> pg
    analytics --> s3

    routes -.->|"grant check"| warden
    ui --> warden
    warden --> pg

    style application fill:#BBF7D0,color:#000
    style executor fill:#DDD6FE,color:#000
    style roots fill:#FED7AA,color:#000
    style auth fill:#BFDBFE,color:#000
    style clients fill:#FFEDD5,color:#000
    style infra fill:#F3F4F6,color:#000
```

The Iceberg catalog is not a separate service — it's a **schema within PostgreSQL**. Roots write both data (S3) and table metadata (Postgres iceberg schema) directly. The API hydrates workspace object metadata by reading from the same Postgres schema. There is no REST catalog server.

```
PostgreSQL (single database):
├── workspace metadata    ← API writes (object registration, status, provenance)
│                         ← API reads (list, resolve, hydrate from iceberg schema)
├── iceberg catalog       ← Roots write (create_table, append, update properties)
│                         ← API reads (schema, dimensions, row count via PyIceberg)
│                         ← Spark reads/writes (compaction jobs)
├── agents, chat, history ← API reads/writes
└── warden tables         ← Warden reads/writes
```

**The execution loop** (owned by the worker, not the API):

```mermaid
sequenceDiagram
    participant Client as 👤 Client
    participant API as 🪵 /api
    participant Valkey as Valkey
    participant Worker as 🌳 /worker
    participant Roots as 🌱 Roots (MCP)
    participant S3 as S3
    participant LLM as Bedrock

    Client->>API: POST /executions {query}
    API->>Valkey: enqueue job
    API-->>Client: 202 {execution_id}
    Client->>API: GET /events?execution_id=...

    Valkey->>Worker: job payload

    Worker->>API: GET /gateway/tools/search
    Worker->>LLM: plan (context + available tools)
    LLM-->>Worker: {tool_calls: [...]}

    loop For each tool call
        Worker->>API: GET /objects/{id} (resolve inputs)
        Worker->>Roots: MCP call_tool (direct)
        Roots->>S3: write output
        Roots-->>Worker: WorkspaceObject metadata
        Worker->>API: POST /objects/register (register output)
        Worker->>Valkey: publish progress event
        API-->>Client: SSE: dataset_ready
    end

    Worker->>LLM: plan (updated context + new results)
    LLM-->>Worker: {final_answer}
    Worker->>API: POST /executions/{id}/complete
    Worker->>Valkey: publish completion event
    API-->>Client: SSE: execution_complete
```

**Key properties of this design:**

1. **The worker owns the execution loop** — it receives a job, runs the full plan-execute-observe cycle autonomously, calling LLM and roots servers directly. The API doesn't mediate individual tool calls.
2. **The worker builds MCP clients directly to roots** — no gateway proxy per tool call. The worker holds MCP sessions open, streams progress from roots, sequences calls based on LLM decisions. This removes the bottleneck where every tool call routed through the API.
3. **The API is the application** — it owns the catalogue, the registry, the client-facing surface, and event streaming. Workers are its execution backend. It doesn't need to understand MCP tool protocols or LLM interaction — it just schedules jobs and serves state.
4. **Workers call the API for metadata** — resolve dataset references, discover tools, register outputs. The API is the source of truth. Workers are clients of the API, just like the UI. Clean contract, same REST interface.
5. **Workers are stateless and scalable** — any worker instance can pick up any job. They build ephemeral MCP clients per execution. No session affinity required. Scale by adding worker pods.

```
/api (promoted from xylem)
├── CatalogueService      — object lifecycle, resolution, lineage
├── RegistryService       — server registration, health, tool definitions
├── DiscoveryService      — tool search
├── ChatService           — chat session management
├── DispatchService       — job scheduling, execution state
└── API layer
    ├── REST routes        — unified surface (objects, agents, executions, chat, gateway)
    ├── SSE                — GET /events (unified stream)
    └── MCP endpoints      — /mcp/workspace (built-in tools only, e.g. ListObjects)

/worker (promoted from entmoot)
├── Execution loop        — LLM planning + tool invocation cycle
├── MCP client pool       — direct connections to roots servers
├── LLM client            — Bedrock/model interaction
└── API client            — calls /api for resolve, register, discover
```

### The role reversal

This inverts the current relationship:

| | Current | Proposed |
|---|---|---|
| **Who calls roots?** | Xylem gateway (proxies every MCP call) | Worker (direct MCP connections) |
| **Who owns the execution loop?** | Entmoot (calls Xylem per tool) | Worker (calls roots directly, reports back to API) |
| **What does the API do?** | Proxy MCP calls, persist results, resolve arguments | Serve catalogue, schedule jobs, stream events |
| **Where does MCP protocol live?** | In the API (gateway) | In the worker (client-side) |

The API becomes simpler — it's a CRUD + scheduling service. The worker becomes more capable — it's an autonomous executor. The contract between them is REST (the same API the UI uses).

### What stays separate

**Roots servers** remain independent MCP servers — stateless, horizontally scalable, disposable. They don't know or care whether they're called by a worker or directly by a client. MCP is the contract.

**Warden** remains an independent service. Auth is a different domain with its own consistency boundary. The API calls Warden for grant checks. The UI calls Warden for workspace management.

**Warden** remains an independent service. It's a different domain: authorization, workspace identity, delegation grants, audit. It has its own Postgres schema, its own security posture (token signing, JWKS validation), and its own consistency boundary. The platform calls Warden internally for grant checks and token exchange. The UI calls Warden directly for workspace/member management. This is correct — auth is not a coordinator concern.

### Consolidated API surface

The platform service exposes one REST API and two MCP endpoints. The UI and external clients talk to exactly two services: the platform (for all data/execution/agent operations) and Warden (for all auth/workspace operations).

**REST routes (platform service):**

```
/api/v1/objects/*             — workspace object lifecycle (CatalogueService)
  GET    /                      list objects (pagination, filtering)
  POST   /                      create object
  POST   /register              register external S3 object
  POST   /search                full-text search
  GET    /{id}                  get object metadata
  GET    /{id}/data             get object data (GeoJSON/records)
  GET    /{id}/data/arrow       get data as Arrow IPC stream
  GET    /{id}/schema           get object schema
  PATCH  /{id}                  update annotations/dimensions/status
  DELETE /{id}                  soft delete

/api/v1/upload/*              — presigned upload flow (CatalogueService)
  POST   /presign               generate scoped presigned PUT URL
  POST   /complete              register uploaded object

/api/v1/executions/*          — execution lifecycle (ExecutionService)
  POST   /                      submit execution (agent, GRAFT, CEDAR, plan)
  GET    /                      list execution history
  GET    /{id}                  get execution details
  GET    /{id}/status           poll execution state
  POST   /{id}/cancel           request cancellation

/api/v1/agents/*              — agent definitions (PlanningService)
  POST   /                      create agent definition
  GET    /                      list agents
  GET    /{id}                  get agent
  PUT    /{id}                  update agent
  DELETE /{id}                  delete agent

/api/v1/chat/*                — chat sessions (ChatService)
  POST   /                      create session
  GET    /                      list sessions
  GET    /{id}                  get session (optionally with messages)
  PUT    /{id}                  update session
  DELETE /{id}                  soft delete

/api/v1/gateway/servers/*     — server registry (RegistryService)
  POST   /                      register MCP server
  GET    /                      list servers
  GET    /{id}                  get server details
  DELETE /{id}                  unregister
  POST   /{id}/refresh          refresh tool definitions
  GET    /{id}/health           check server health

/api/v1/gateway/tools/*       — tool discovery + invocation (DiscoveryService + InvocationService)
  GET    /search                search tools
  POST   /{server}/{tool}/invoke         invoke tool (sync)
  POST   /{server}/{tool}/invoke/stream  invoke tool (SSE progress)

/api/v1/events                — unified SSE stream (ExecutionService)
  GET    ?workspace_id=&execution_id=&types=
```

**MCP endpoints (platform service):**

```
/mcp/workspace    — built-in workspace tools (list datasets, get schema, search, UI actions)
/mcp/gateway      — passthrough to registered roots workers
```

**Deprecated (removed after migration):**

```
/api/v1/datasets/*            — replaced by /api/v1/objects/*
/mcp (combined endpoint)      — replaced by /mcp/workspace + /mcp/gateway
```

### The unified events endpoint

Today Entmoot exposes two separate SSE streams:
- `/executions/{id}/events` — execution-scoped (progress, tool calls, results, completion)
- `/workspace/{id}/events` — workspace-scoped (scheduled execution lifecycle, alerts)

These merge into a single `GET /api/v1/events` endpoint:

```
GET /api/v1/events?workspace_id=ws-1&execution_id=exec-1&types=progress,alert,dataset_ready
```

| Filter | Behavior |
|---|---|
| `workspace_id` only | All events for the workspace (ambient: alerts, scheduled completions, dataset changes) |
| `workspace_id` + `execution_id` | Scoped to one execution's lifecycle (progress, tool calls, result) |
| `types` | Client-side filtering (progress, alert, dataset_ready, execution_complete, tool_call, error) |

The client opens one `EventSource` connection per workspace session. The UI routes events internally to the appropriate handler (notification bell, execution panel, dataset list refresh). One connection replaces two.

Event format:

```
event: progress
data: {"execution_id": "exec-1", "step": "Buffer", "progress": 0.75, "message": "Writing output"}

event: dataset_ready
data: {"execution_id": "exec-1", "object_id": "ds-12345", "title": "Buffered Positions", "type": "structured"}

event: alert
data: {"alert_id": "alert-1", "condition": "threshold_exceeded", "message": "AIS count > 1000", "severity": "warning"}
```

### What this means for the catalogue discussion

This reframes the original debate. The question was "should the object catalogue be a separate service from the MCP gateway?" The answer we're converging on is broader: **the right decomposition isn't "catalogue vs. gateway" — it's "coordinator vs. workers."** Everything that's coordinator (planning, invocation, catalogue, lifecycle, discovery) belongs in one process with clean internal service boundaries. Everything that's a worker (ESRI queries, geospatial transforms, analytics compute, LLM planning) stays external and stateless.

The routes the reviewer proposed (`/object`, `/object/query`, `/upload`) land on the unified platform service backed by CatalogueService, alongside execution routes, agent routes, and the single events stream. One service, one API surface, clear internal ownership.

---

## Summary for the team

**The mental model:**
Fangorn is a MapReduce system where the agent planner + coordinator + metastore form one logical unit (the "driver"), and roots servers are stateless executors (the "workers"). Data flows through storage (S3), metadata and coordination happen in-process, and the coordinator's job is to maintain the invariant that "every tool output is catalogued with full provenance as a side effect of execution."

**Service topology:**
Two services from the client's perspective — the platform (data + execution + agents) and Warden (auth + workspaces). Roots workers are internal to the platform, not client-visible. Warden stays separate because auth is a different domain with its own consistency boundary.

**Why co-location:**
The tool lifecycle (resolve inputs → dispatch → register output) is transactional. Splitting it across a network boundary introduces distributed state problems that currently don't exist. The planner-coordinator coupling is equally tight — the planner needs the working set to reason, and the coordinator needs the plan context for lineage.

**Where the pain is real:**
Some servers (artifacts, aspen) violate the stateless-worker pattern. The current service split (Entmoot vs. Xylem) creates a false boundary between tightly coupled concerns. The dual SSE streams fragment the client experience. The `/datasets` routes duplicate `/objects`. All addressed by consolidation.

**What we're building:**
A single platform service with clean internal modules (CatalogueService, InvocationService, PlanningService, ExecutionService, ChatService) and a unified REST + MCP API surface. One events stream, one set of object routes, one set of execution routes. Clean contracts *within* the service, clean separation *from* workers. Warden remains independent. Design internal seams so we can cut later if scale demands it.

**Sequencing:**
1. MR `upstream!245` — CatalogueService extraction, `/objects` routes, MCP mount split
2. Deprecate `/datasets` routes, old MCP combined endpoint
3. Move execution/agent/chat routes into platform service
4. Entmoot becomes a worker; single `/events` stream replaces dual SSE endpoints

---

## Related documentation

- [Xylem gateway refactor](../q1/xylem-gateway-refactor.md)
- Distributed compute model
- Dataset lifecycle
- API protocol strategy
- Compounding platform
