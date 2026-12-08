# Xylem — Data Gateway

## Why Xylem exists

The platform has dozens of MCP servers producing data independently. Without a coordinator:

1. **Tool invocation has no atomicity** — an agent calls a tool, the tool writes data to S3, but the catalogue never records it. Or the catalogue records it but the write failed. Xylem guarantees: resolve arguments → invoke tool → register result, atomically.
2. **Agents don't know what tools exist** — MCP servers come and go, each exposing different tools. Without a registry, agents would need hardcoded knowledge of every server endpoint.
3. **Nobody tracks what was produced** — tools write files to S3 but there's no lineage. "Which tool produced this dataset? What were its inputs?" becomes unanswerable.
4. **Workspace isolation leaks** — without a central authority enforcing workspace scoping on every tool call and every object lookup, misconfigured servers silently leak data between teams.
5. **Large results overwhelm context** — a tool returns 500K rows of GeoJSON. Without smart result handling, that goes straight into the LLM context. Xylem persists large results to S3 and returns a compact summary.

Xylem is the coordinator in Fangorn's MapReduce-inspired architecture. Entmoot is the driver (decides what to do), Roots are the workers (execute compute), and Xylem is the coordinator (knows what exists, routes work, tracks outputs).

## Why tool catalogue and data catalogue are one service

A common architecture would split these: a "tool registry" service and a "data catalogue" service. Xylem deliberately co-locates them because their concerns are not independent — they create load-bearing synergies that would require complex distributed coordination if separated.

### 1. Argument resolution requires both catalogues

When an agent calls a tool with `dataset: "obj-123"`, Xylem resolves that string into the full workspace object metadata (S3 location, columns, dimensions, table format) and injects it into the tool arguments. This happens *at invocation time* — the tool catalogue (which tool is being called, on which server) and the data catalogue (what does obj-123 actually contain) must be consulted in a single operation. Splitting them means a network round-trip between services on every tool call.

### 2. The atomicity contract spans both

The guarantee "a successful tool call always produces a catalogued object" requires a single transaction that:

1. Resolves inputs from the data catalogue
2. Routes the call via the tool registry
3. Persists the output back to the data catalogue
4. Records lineage linking tool invocation → output object

If tool routing and data persistence are in different services, this atomicity requires distributed transactions or saga patterns — complexity that buys nothing when one process can do it in-memory.

### 3. Lineage is the join between tools and data

Lineage answers "which tool produced this object?" and "what objects did this tool invocation consume?" That's inherently a join between the tool call graph and the object graph. Co-location means lineage is a local query, not a cross-service correlation.

### 4. Tool discovery benefits from data context

When an agent searches for tools, Xylem can rank results by relevance to the workspace's existing data. A workspace full of spatial datasets makes spatial tools more relevant. This ranking requires simultaneous access to the tool registry (what exists) and the data catalogue (what the workspace contains). Separate services would need to fan out and merge.

### 5. Workspace-scoped tools are data-derived

Capabilities register as tools dynamically — when a model is trained and deployed, it becomes a callable tool. The tool definition references the workspace object (the model artifact). Tool lifecycle and data lifecycle are the same lifecycle for these objects. Separation would require event choreography to keep them in sync.

### The cost of co-location

The trade-off is that Xylem is the most complex service in the platform. It owns more domain logic than any other container. This is acceptable because:

- It scales horizontally (stateless — Postgres and S3 are the state)
- Its failure domain is bounded (tools are unavailable, but existing data remains queryable)
- The alternative (distributed coordination) would be more complex *and* more fragile

```mermaid
graph TB
    subgraph api_layer ["API Layer"]
        rest["REST API<br/><i>gateway, tools, objects,<br/>datasets, invoke, lineage</i>"]
        mcp_api["MCP API<br/><i>three in-process mounts</i>"]
    end

    subgraph tool_catalogue ["Tool Catalogue"]
        registry["RegistryService<br/><i>Server lifecycle, health,<br/>tool manifests</i>"]
        discovery["DiscoveryService<br/><i>Search + workspace-aware<br/>ranking</i>"]
        connector["MCPConnector<br/><i>HTTP+SSE transport</i>"]
    end

    subgraph data_catalogue ["Data Catalogue"]
        catalogue["ObjectCatalogueService<br/><i>Object CRUD, dimensions,<br/>argument resolution</i>"]
        lineage["LineageService<br/><i>Tool → Object DAG</i>"]
        query["Query Engine<br/><i>DuckDB + Iceberg</i>"]
        s3handler["S3Handler"]
    end

    invocation["InvocationService<br/><i>Atomic bridge:<br/>resolve → route → persist</i>"]

    rest --> discovery
    rest --> catalogue
    rest --> lineage
    rest --> query
    rest --> invocation

    invocation -->|"1. Resolve inputs"| catalogue
    invocation -->|"2. Route call"| connector
    invocation -->|"3. Persist output"| catalogue
    invocation -->|"4. Record lineage"| lineage
    connector -->|"MCP"| roots["Roots Servers"]

    catalogue --> metastore[("PostgreSQL")]
    catalogue --> s3handler
    registry --> metastore
    s3handler --> s3[("S3")]
    query -->|"iceberg_scan()"| s3

    style rest fill:#BBF7D0,color:#000
    style mcp_api fill:#BBF7D0,color:#000
    style registry fill:#BBF7D0,color:#000
    style discovery fill:#BBF7D0,color:#000
    style connector fill:#BBF7D0,color:#000
    style catalogue fill:#DDD6FE,color:#000
    style lineage fill:#DDD6FE,color:#000
    style query fill:#DDD6FE,color:#000
    style s3handler fill:#DDD6FE,color:#000
    style invocation fill:#FED7AA,color:#000,stroke:#E65100
    style roots fill:#BFDBFE,color:#000
    style metastore fill:#f5f5f5,color:#000
    style s3 fill:#f5f5f5,color:#000
```

| Color | What it represents |
|-------|-------------------|
| **Green** | Tool catalogue — knows what tools exist, where, and how to reach them |
| **Violet** | Data catalogue — knows what objects exist, their dimensions, and how to query them |
| **Orange** | InvocationService — the bridge that consumes both catalogues in a single atomic operation |
| **Blue** | External — Roots servers called via MCP |

The numbered edges on InvocationService show the atomic flow: resolve inputs from data catalogue → route via tool catalogue → persist output to data catalogue → record lineage. All in-process, no distributed coordination.

## Features

### Tool management

| Feature | Description |
|---------|-------------|
| **Server registry** | Register MCP servers by endpoint; auto-introspect tool manifests; periodic health checks with failure counting |
| **Tool discovery** | Full-text search across all registered tools; filter by server, keyword, tool group |
| **Health tracking** | Records a server unhealthy after consecutive failures and re-introspects on recovery. Recorded, not enforced — neither discovery nor invocation filters on it; a call that fails before the request is sent (connect or initialize) is retried with backoff and counts toward health. A timeout or upstream error after it is sent is surfaced with its own cause (timeout as 504) and never retried. Discovery flags the tools of an unhealthy server and lists unreachable servers (with the last error from the most recent failed registration, refresh, health check or call) at `/tools/unavailable-servers`. |
| **Tool invocation with atomicity** | Resolve dataset arguments → call MCP server → register result as workspace object. Never leaves partial state. |
| **Dataset argument resolution** | Tools declare `dataset` parameters; Xylem resolves string IDs to full object metadata (location, dimensions, columns) so tools read S3 directly |
| **Progress tracking** | Tools report progress mid-execution; Xylem updates object status (COLLECTING/PROCESSING) without false-completing |

### Workspace object catalogue

| Feature | Description |
|---------|-------------|
| **Object CRUD** | Create, read, update, delete workspace objects with dimensional metadata |
| **Two-phase result persistence** | Labeled outputs registered as metadata-only; large unlabeled responses persisted to S3 automatically |
| **Compact summaries for LLMs** | Persistence is decided by **label, not size**: a labelled WorkspaceObject is registered, a mime-typed result becomes a DOCUMENT blob, everything else is not persisted. The LLM receives a metadata summary; previews are capped at 4000 chars |
| **Dimension patching** | Update mutable dimension fields (temporal `timestamp_column`, which can also add the temporal axis); immutable fields reject changes with 422. See [Workspace Object](workspace-object.md#mutable-vs-immutable) |
| **Direct data access** | DuckDB query engine reads Iceberg tables from S3; returns Arrow IPC or GeoJSON |
| **Presigned upload** | Two-step flow: presign opens a PENDING workspace object and returns a scoped S3 PUT URL for its stored location; complete takes only the object's id and closes it once the bytes have landed |
| **Document storage** | Store markdown, code, HTML with MIME type and language tags; versioned content |

### Lineage and provenance

| Feature | Description |
|---------|-------------|
| **Invocation graph** | Bipartite DAG tracking which tools produced which objects, and which objects were inputs |
| **Ancestor/descendant traversal** | Navigate lineage with configurable depth |
| **Cross-execution tracing** | Answer "what tool produced this?" and "what data did this agent create?" |

### Query engine

| Feature | Description |
|---------|-------------|
| **DuckDB with extensions** | Spatial (ST_*), H3 hexagonal indexing, Iceberg scan, HTTPFS |
| **Workspace-scoped queries** | All queries filtered to requesting workspace — cannot escape isolation boundary |
| **Arrow IPC streaming** | Efficient transfer of large result sets without JSON serialization overhead |
| **CTE generation** | Multi-table queries with automatic dataset-to-CTE mapping |

### Dual transport

| Feature | Description |
|---------|-------------|
| **REST API** | For UI, CLI, external integrations — standard CRUD and query endpoints |
| **MCP endpoints** | For LLM agents — the same services as MCP tools, in-process. Three mounts: `/api/v1/datasets/mcp`, `/api/v1/gateway/mcp`, and a backwards-compatible combined `/mcp`. [Why the split](../c4-model.md). |

## The atomic invocation contract

This is Xylem's most important guarantee. When a tool is invoked:

```
1. Resolve dataset arguments → hydrate full metadata for each referenced object
2. Call MCP server with hydrated arguments + workspace context
3. On success:
   a. If result contains labeled WorkspaceObjects → register metadata only
   b. If result is large unlabeled data → persist to S3 → register with location
   c. Return compact summary to caller (for LLM context efficiency)
4. On failure: nothing registered, error propagated
```

This ensures: an object in the catalogue always has its data, and data in S3 is always catalogued. No half-states.

## The coordinator role

| Role | Service | Analogy |
|------|---------|---------|
| Driver | Entmoot | Decides what work to do (plans the execution) |
| **Coordinator** | **Xylem** | Knows what exists, routes work, tracks results |
| Workers | Roots | Execute compute, write data, return metadata |

Workers (roots) are stateless. The catalogue state (what objects exist, their lineage, dimensions) belongs to the coordinator. This separation enables independent scaling and fault isolation.
