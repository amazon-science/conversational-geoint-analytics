# Fangorn Architecture

**Start here.** This is the canonical description of what Fangorn is and what
actually runs: the system in context (C4 level 1) and the containers that deploy
(level 2). Everything else in this section is a deeper cut of something described
here.

| If you want… | Read |
|---|---|
| What each service *promises*, and how strongly | [Component Guarantees](c4-guarantees.md) |
| How data moves through a workspace, stage by stage | [Workspace Data Platform](workspace-data-platform.md) |
| What's inside one service | [Components](components/index.md) |
| How it's deployed and operated | [Infrastructure](containers/infrastructure.md) |

## How to read this

Every container below states three things separately, because conflating them is
how architecture documents start lying:

- **What actually deploys** — grounded in the helm chart and the code, with file
  paths you can check.
- **Aspirational state** — what the ADRs commit to, which is not always what
  exists.
- **Roadmap** — the delta between the two, sequenced.

Where an ADR claims something the code doesn't do, **the code wins and the gap is
named**. Two things that trip up new readers:

1. **The container diagram shows what deploys, not what we named.** One source
   package can be several deployables (`src/entmoot` ships as an API deployment, a
   worker deployment, and a CronJob), and several "services" can be one pod
   (Xylem's workspace and gateway MCP surfaces are mounts in a single deployment).
   Getting this wrong is how you misdiagnose an outage.
2. **Aspirational ≠ committed.** Where an end-state is measurement-gated (the
   invocation-topology question) or explicitly deferred, it is labeled as such.
   Draft ADRs are proposals, not ground truth — the quarterly ADR indexes carry a
   Claimed-vs-Actual column for this reason.

---

## Level 1 — System Context

```mermaid
graph TB
    subgraph actors ["Actors"]
        analyst["👤 Analyst<br/><i>Natural-language objectives,<br/>reviews results, runs scripts</i>"]
        engineer["👤 Platform Engineer<br/><i>Authors roots servers,<br/>operates the cluster</i>"]
        autonomous["🤖 Autonomous Agent (proposed)<br/><i>Draft design, not implemented</i>"]
    end

    fangorn["🌳 Fangorn Platform<br/><i>Objectives → tool sequences →<br/>governed workspace objects</i>"]

    subgraph providers ["External Data Providers"]
        rest["REST APIs<br/><i>ArcGIS, OGC WFS, STAC,<br/>MTA/GBFS</i>"]
        aws_svcs["AWS Services<br/><i>Bedrock, Location,<br/>S3 (data plane)</i>"]
        ext_mcp["External MCP Servers<br/><i>Register directly with<br/>the gateway</i>"]
        streaming["Streaming Sources<br/><i>Kafka → Flink → Iceberg<br/>(scaffolded, not live)</i>"]
    end

    idp["Identity Provider<br/><i>Keycloak (local) / Cognito (AWS)</i>"]

    analyst -->|"HTTPS / SSE"| fangorn
    engineer -->|"HTTPS + Git"| fangorn
    autonomous -->|"API + GitLab MRs"| fangorn
    fangorn -->|"HTTPS"| rest
    fangorn -->|"AWS SDK"| aws_svcs
    fangorn -.->|"MCP"| ext_mcp
    streaming -.->|"Kafka"| fangorn
    fangorn -->|"OIDC / JWKS"| idp

    style fangorn fill:#DDD6FE,color:#000,stroke:#7C3AED
    style rest fill:#FED7AA,color:#000
    style aws_svcs fill:#FED7AA,color:#000
    style ext_mcp fill:#FED7AA,color:#000
    style streaming fill:#FED7AA,color:#000
    style idp fill:#BFDBFE,color:#000
```

Dashed edges are designed-but-not-live paths. External MCP registration is a
supported code path (`RegistryService.register_server` reads tools from the endpoint);
no third-party server is registered in any environment config today. Streaming
ingest is scaffolded (the `fangorn-flink` image carries the connectors but no job)
and **no chart template consumes `flinkStreaming` at all** — there is nothing to
deploy regardless of the flag.

### Actors

| Actor | What they do | What they never do |
|-------|-------------|--------------------|
| **Analyst** | States objectives in chat, reviews streamed execution, saves and schedules scripts, asks for a model capability and gets one | Touch infrastructure, write SQL, know what an MCP server is |
| **Platform Engineer** | Authors roots servers against the MCP contract, operates k3s/EKS, extends the dimensional model | Own per-integration business logic — that lives in the roots contract |
| **Autonomous Agent** (proposed, not implemented) | Would monitor task queues, open MRs and promote through CI | Merge to protected paths (heartwood, warden, xylem API, AWS infra) — path constraint in [autonomous-platform-evolution](../adrs/2026/q2/autonomous-platform-evolution.md) |

### The system boundary, precisely

Only two things are truly external: the **identity provider** and the **data
providers**. Everything else that looks external — Bedrock, S3, Postgres, Valkey,
MLflow, KServe — is platform infrastructure: we configure it, our IAM roles scope
it, its failure is our failure.

That distinction is operational, not pedantic — it tells you what an outage costs:

| External system | Relationship | Failure impact |
|---|---|---|
| **Identity provider** (Keycloak / Cognito) | OIDC token issuance and JWKS validation | No new sessions; existing sessions run until their tokens expire |
| **Data providers** | Sources the platform queries on demand | The tools wrapping that source fail; every other tool and all already-catalogued data are unaffected |

### How external data gets in

Three mechanisms, all producing the same output — workspace objects with
dimensional metadata, catalogued by Xylem:

| Mechanism | How it works | Status |
|---|---|---|
| **REST API wrapper** | A roots server wraps an external HTTP API, translating it into MCP tools and persisting results | The normal path — ArcGIS, OGC WFS, STAC, Amazon Location, MTA |
| **External MCP server** | A third-party MCP server registers directly with the gateway; no wrapper needed | Supported code path (`RegistryService.register_server`); **no third-party server is registered in any environment today** |
| **Streaming ingest** | Flink consumes Kafka or an S3 drop zone and writes Iceberg tables | **Scaffolded, deployed nowhere** — no chart template consumes `flinkStreaming` |

Adding a source of the first kind never changes the platform — it adds a roots
server. That is the extensibility claim, and it is the only one of the three that
is currently exercised.

The separation of concerns at this level is the platform's core bet:

- **MCP is the universal tool contract.** Every capability — external API wrapper,
  spatial compute, a trained model — is an MCP tool behind the same discovery,
  invocation, and governance surface. Adding a data source never changes the
  platform; it adds a roots server.
- **The workspace is the isolation boundary at every layer.** Auth (Warden
  membership), catalogue (Postgres PK `(workspace_id, dataset_id)`), storage (S3
  key prefix, per-workspace Iceberg namespaces), tools (`mcp_tools.workspace_id`
  scoping). See [PDR-001](../pdrs/2026/q2/pdr-001-workspace-isolation-boundary.md)
  for the operative product policy: data access is always workspace-scoped; platform
  tool *visibility* is deliberately global.
- **Governance is topological, not conventional.** Every tool call routes through
  one coordinator that owns the commit — resolve inputs → invoke → register output
  → record lineage, atomically. This is the platform's irreducible coordination
  point, and defending it is the central architectural argument of
  [gateway-decomposition](../adrs/2026/q2/gateway-decomposition.md).

---

## Level 2 — Containers

This is what actually deploys, per the `fangorn` helm chart
(`packages/infrastructure/helm/fangorn/templates/`) — not a simplified five-box
view. Deployables that are easy to overlook are real and load-bearing:
entmoot-worker and script-scheduler both run in every environment (the chart
default for `scriptScheduler.enabled` is `false`; every `clusters/<env>/` overlay
turns it on). The ML plane is opt-in: `features.mlops` in
`packages/infrastructure/config/components.yaml` is the global default and it is
`false`, so MLflow, roots-mlops-training, roots-mlops-kserve and roots-mlops-capabilities render only
where a `clusters/<env>/values.yaml` overlay turns the feature back on. local,
integ and review all do — see
[ML and observability substrate](#ml-and-observability-substrate). The
OpenAI-compatible model path (LiteLLM proxy in front of Ollama) is also opt-in:
chart default off, enabled in review only, drawn dashed. Spark compaction is on
the diagram too but only runs on the AWS path.

```mermaid
graph TB
    user["👤 User"] -->|"HTTPS"| envoy

    subgraph ingress ["Ingress"]
        envoy["Envoy Gateway<br/><i>TLS, path routing,<br/>ext-authz (MLflow/Grafana)</i>"]
    end

    subgraph app ["Application Plane — fangorn-platform"]
        ui["Web UI<br/><i>Next.js 16 · deck.gl</i>"]
        warden["Warden :8010<br/><i>authz, tokens, workspaces</i>"]
        xylem["Xylem :8000<br/><i>coordinator: catalogue +<br/>registry + discovery + invocation</i>"]
        entmoot_api["Entmoot API :8020<br/><i>execution submission, SSE</i>"]
        entmoot_wkr["Entmoot Worker ×2<br/><i>execution: CHAT / SCRIPT</i>"]
        scheduler["Script Scheduler<br/><i>CronJob, every 60s</i>"]
        roots["Roots Fleet<br/><i>14 MCP server deployments,<br/>one image, per-domain config</i>"]
    end

    subgraph llm ["Self-hosted LLM path — optional"]
        litellm["LiteLLM :4000<br/><i>OpenAI-compatible proxy</i>"]
        ollama["Ollama :11434<br/><i>local model</i>"]
    end

    subgraph mlops ["ML Plane — fangorn-mlops"]
        mlflow["MLflow :5000"]
        kserve["KServe<br/><i>InferenceServices</i>"]
    end

    subgraph state ["State Plane"]
        pg[("PostgreSQL<br/><i>warden · xylem · entmoot ·<br/>capabilities schemas</i>")]
        valkey[("Valkey<br/><i>job streams, pub/sub,<br/>execution state</i>")]
        s3[("S3<br/><i>Iceberg warehouse, parquet,<br/>artifacts, models</i>")]
        spark["Spark Compaction<br/><i>ScheduledSparkApplication:<br/>6h full / hourly manifests</i>"]
    end

    bedrock["AWS Bedrock"]
    idp["Keycloak / Cognito"]
    ext["External Data APIs"]

    envoy --> ui
    envoy --> warden
    envoy --> xylem
    envoy --> entmoot_api
    envoy --> roots
    envoy --> mlflow
    envoy -.->|"ext-authz"| warden

    ui -->|"REST + Arrow IPC"| xylem
    ui -->|"REST + SSE"| entmoot_api
    ui --> warden

    entmoot_api -->|"XADD jobs"| valkey
    scheduler -->|"XADD jobs"| valkey
    scheduler -->|"reads cron schedules"| pg
    entmoot_wkr -->|"XREADGROUP"| valkey
    entmoot_wkr -->|"tool discovery + invoke"| xylem
    entmoot_wkr --> bedrock
    entmoot_wkr -.->|"openai_compatible"| litellm
    litellm -.-> ollama
    entmoot_wkr --> pg
    entmoot_api --> pg

    xylem -->|"MCP (HTTP+SSE)"| roots
    xylem --> pg
    xylem --> s3
    xylem -.->|"authorize"| warden

    warden --> pg
    warden -->|"JWKS"| idp

    roots --> s3
    roots --> ext
    roots --> mlflow
    roots --> kserve

    spark --> s3
    kserve --> s3

    style xylem fill:#BBF7D0,color:#000,stroke:#166534
    style warden fill:#FED7AA,color:#000
    style entmoot_api fill:#DDD6FE,color:#000
    style entmoot_wkr fill:#DDD6FE,color:#000
    style scheduler fill:#DDD6FE,color:#000
    style roots fill:#BBF7D0,color:#000
    style ui fill:#BFDBFE,color:#000
```

The runtime shape to hold in your head: **Entmoot decides, Xylem coordinates,
Roots execute, Warden guards, S3 holds the data, Postgres holds the truth about
the data.** It is deliberately MapReduce-shaped
([agent-data-coupling](../adrs/2026/q2/agent-data-coupling.md)): driver,
coordinator, stateless workers, with metadata flowing through the coordinator and
data flowing through storage.

### Communication patterns and why each exists

| Pattern | Where | The problem it contains |
|---------|-------|------------------------|
| Sync HTTP | UI → services, Entmoot → Xylem, Xylem → Roots | Request/response for anything that completes in seconds |
| Valkey Streams (`XADD`/`XREADGROUP`) | Entmoot API + scheduler → workers | Agent loops run minutes-to-hours; HTTP latency must not couple to execution time. Consumer groups give at-least-once delivery, dead-lettering after 3 failures, auto-claim from crashed workers. |
| Valkey pub/sub → SSE | Worker → Entmoot API → UI | Real-time execution observability without polling; replay-from-buffer handles the subscribe-before-publish race |
| MCP over HTTP+SSE | Xylem → Roots | The uniform tool contract; progress reporting mid-execution |
| Arrow IPC streaming | Xylem → UI (`/datasets/{id}/data/arrow`, 500K-row cap) | Map rendering needs columnar data without JSON serialization overhead |
| ext-authz | Envoy → Warden (`/api/v1/ext-authz`, or `/api/v1/ext-authz/platform-admin` for Grafana) | Third-party UIs (MLflow, Grafana) that can't do platform auth get it enforced at the edge — membership for MLflow, the platform-admin role for Grafana |

---

## Containers in depth

Each container below answers: what concern does it capture and contain, what is
its aspirational state, what is its current state (grounded, with file paths),
and what is its roadmap.

### Xylem — the coordinator

> Internals: [Xylem components](components/xylem.md)

**The concern it contains:** the irreducible coordination point. Twenty years of
data-ecosystem history (Hive Metastore → Iceberg → REST Catalog, argued in full in
[gateway-decomposition](../adrs/2026/q2/gateway-decomposition.md)) says that
authority over *what objects exist, what produced them, and who may touch them*
cannot be distributed to the writers without re-importing every consistency
problem the industry already paid for. Xylem is where that authority lives.

Its load-bearing guarantee is the **atomic invocation contract**: resolve dataset
arguments → route the call → persist the output → record lineage, in one process,
no distributed transaction. A successful tool call always produces a catalogued
object; a failed one produces nothing. This is why the tool catalogue and the data
catalogue are deliberately one service — argument resolution, atomicity, lineage,
and workspace-aware tool ranking all join across the two, and splitting them buys
a saga pattern for zero benefit ([agent-data-coupling](../adrs/2026/q2/agent-data-coupling.md)).

**What actually deploys:** one deployment on port 8000 — a single pod locally, 3 replicas in integ/template, 2 in review. Only warden and entmoot get an HPA.
(`helm/fangorn/templates/xylem.yaml` — single Deployment, uvicorn, 1 worker,
8Gi/4CPU). The "xylem-workspace" and "xylem-gateway" names you'll see in server
registrations are **MCP mounts inside that one pod**, not separate deployables:

| Internal component | Concern it captures | Where |
|-------------------|--------------------|-------|
| `ObjectCatalogueService` | Object lifecycle: PENDING→COLLECTING→PROCESSING→COMPLETE\|EMPTY\|FAILED (+EXPIRED), dimensional metadata, GC, documents | `xylem/domain/services/catalogue.py` |
| `RegistryService` | MCP server lifecycle: register, introspect, health-track, unregister | `domain/services/registry.py` |
| `DiscoveryService` | Tool search across the registry — tsvector full-text, blended with semantic ranking from Bedrock embeddings (on by default) | `domain/services/discovery.py` |
| `InvocationService` | The atomic bridge: consumes both catalogues in one operation | `domain/services/invocation.py` |
| `LineageService` | Bipartite tool-call ↔ object DAG | `domain/services/lineage.py` |
| `PassthroughToolManager` | Dynamic per-tool MCP handlers for every registered external tool; workspace-filtered `ListTools`; each list/call read-repairs the replica from the registry (the background timer is only a warmer) | `infrastructure/mcp/passthrough.py` |
| DuckDB query engine | Analytical reads: Arrow IPC + GeoJSON serving, schema introspection. **Embedded, not a service** — heartwood's `AsyncDuckDBPool` of in-memory connections reading S3 directly (spatial, h3, httpfs, iceberg extensions); with `FANGORN_STORAGE_SCOPED_CREDENTIALS` on, each query signs with the owning workspace's reader session. Heavy SQL was deliberately evicted to roots-platform-analytics for compute isolation. | `heartwood/duckdb/pool.py`, wired in `api/resources.py` |
| `IcebergCatalogReader` + `CatalogHydrationService` | The metadata split: **data** metadata (schema, size, snapshots) is authoritative in the PyIceberg SqlCatalog (a Postgres schema, no REST catalog server); **lifecycle** metadata (status, lineage, search) stays in Xylem's PG. Hydration is one-way, Iceberg → workspace metadata, through the single writer. | `infrastructure/iceberg.py`, `domain/services/catalog_hydration.py` |

Three MCP apps mount into the pod: `/api/v1/datasets/mcp` (workspace built-ins:
ListWorkspaceDatasets, GetDatasetSchema, SearchDatasets, SearchTools),
`/api/v1/gateway/mcp` (passthrough only), and a backwards-compat combined `/mcp`.
The mount split exists because the pre-split combined mount couldn't introspect at
19k+ tools ([xylem-gateway-refactor](../adrs/2026/q1/xylem-gateway-refactor.md)).

**Current state, honestly:**

- The service decomposition (option B in gateway-decomposition) is merged and live —
  the four focused services are the baseline. But `GatewayService` survives as a
  **deprecated facade that is still the primary object wired everywhere**
  (`api/resources.py`, `main.py`, all three MCP apps). The decomposition is real
  at the interface level, incomplete at the wiring level.
- Workspace isolation is **manual query-level scoping** — every store method takes
  `workspace_id` explicitly; there is no row-level security and no automatic
  filter. Missing a predicate breaks isolation silently. S3 keys and Iceberg
  namespaces are workspace-prefixed.
- Discovery scope resolution **fails closed** — a missing RequestContext raises
  rather than falling back to an all-workspaces admin view
  (`xylem/api/mcp/server.py`). Invocation re-enforces independently, with a Warden
  resource-permission check per call.
- Iceberg is real but partial: catalogue reader, hydration, and the DuckDB
  `iceberg_scan()` read path work; only roots-platform-analytics writes via
  `IcebergStorage`. Parquet and Iceberg coexist behind heartwood's
  `build_read_expr()` dispatcher.
- Semantic tool search is **on** by default (`tool_search_embeddings_enabled`);
  embeddings live in JSONB because stock postgres:17-alpine has no pgvector.

**Aspirational state:** the *platform API*. [agent-data-coupling](../adrs/2026/q2/agent-data-coupling.md)
Phases 3–4 describe the end-state: Xylem absorbs Entmoot's client-facing routes
(execute, chat, scripts, a unified `/api/v1/events` SSE stream), becomes the single
client-visible service next to Warden, and dispatches work to a stateless worker
fleet. That is also option D in gateway-decomposition — and it is **explicitly
measurement-gated, not committed**. The June ADR's recommendation is: hold at B,
mature the measurement systems, and treat any relocation of invocation/governance
cells as ADR-gated. The aspirational shape is deferred, not abandoned.

**Roadmap:**

1. Delete the `GatewayService` facade; wire the four services directly (cleanup
   debt from the decomposition).
2. Iceberg P1–P2: wire `IcebergStorage` into all roots servers, retire
   `DatasetStorage` and the `S3ObjectHandler` write path, catalogue hydration on
   read ([iceberg-native-storage](../adrs/2026/q2/iceberg-native-storage.md)).
4. Context partitioning on top of B (scoped tool subsets / SME-subagents) — the
   cheap discovery win that requires no topology change.
5. Gated: the /api + /worker split, only after the measurement systems below can
   detect a regression at the invocation layer.

### Entmoot — the driver

> Internals: [Entmoot components](components/entmoot.md)

**The concern it contains:** everything about *running an agent* that must survive
contact with reality — pod restarts, hour-long training jobs, hundreds of tools
that can't fit in context, users who need to watch execution live, horizontal
scale as a replica count. The separation inside Entmoot is API vs worker: the API
tier accepts work and streams events; the worker tier holds the stateful agent
loop. They are separate deployments precisely so execution lifetime never couples
to request lifetime.

**What actually deploys — three units from one package:**

| Deployable | What it is | Where |
|-----------|-----------|-------|
| `fangorn-entmoot` (API, :8020) | FastAPI: `POST /executions` → 202 + XADD to Valkey; SSE at `/executions/{id}/events` with replay-from-buffer + heartbeats; agent/session CRUD; script and alert CRUD | `entmoot/api/routes/` |
| `fangorn-entmoot-worker` (×2) | `WorkerLoop` consuming the `jobs` stream; `create_executor()` routes by mode; execution lifecycle state machine in Valkey hashes; cooperative cancellation; dead-lettering; auto-claim | `entmoot/application/worker.py` |
| `script-scheduler` (CronJob, 60s) | Reads script cron schedules **from its own store** (no HTTP hop, so an unreachable Xylem can't stop scheduled work) and writes execution jobs directly to the Valkey stream; idempotent via a workspace-scoped sorted-set ledger; runs act as the script's declared owner via a Warden token minted at run time from the owner's live membership (no stored grant) | `entmoot/scheduler.py` |

**Execution modes:** `ExecutionMode` is `CHAT | SCRIPT`
(`entmoot/domain/models/agent.py`). **CEDAR is not a mode** — it is the name of the
sandboxed-Python SDK (`entmoot/infrastructure/sandbox/`) that the executors run
code through: full Python semantics behind a guarded `__import__`, not
RestrictedPython, exposing scoped namespaces (`data.sources`, `workspace`,
`analytics`, `geo`, `spatial`, `scripts`, `alerts`, `builds`, `automl`, …).

| Mode | Executor | Concern |
|------|----------|---------|
| `CHAT` | Strands agent whose only native tools are `execute_python` and `spawn` — every other capability is reached code-natively through the sandbox SDK inside `execute_python`, so tool schemas never enter the context window — plus context-degradation hooks, and the platform-managed skills, context blocks and base prompt | Interactive analysis and authoring — including building a model capability |
| `SCRIPT` | `ScriptExecutor` runs an agent-authored script (plans-as-code) in the sandbox with no LLM; supports parameter overrides and schedules | Deterministic, repeatable workflows |

Building an ML capability is not a mode. A `CHAT` turn activates the `automl`
skill — an on-demand playbook that costs nothing on turns that don't need it, and
that gates itself as a last resort because training provisions a Kubernetes Job
and a long-lived serving pod. The lead hands the build to a `model-builder`
worker, which submits one build spec with `automl.submit`. The worker loop runs
that spec as a `model_build` job with no LLM: it trains, requires the model to
beat a random-guess baseline, deploys and registers. The build belongs to the
conversation, so the lead reports it running and checks back with
`builds.status()` on a later turn instead of the platform suspending and
resuming it.

A script raises alerts by declaring its own state during the run (the `alerts`
SDK namespace → an in-process `SetAlertState` handler → `entmoot.alerts`) — alerting is
embedded in the analysis that knows the answer, not a separate post-run
condition-evaluation pass. The user-facing feed is a derived view over that
state, not a dispatched event.

**Current state:** two executors implemented and deployed. A saved script is a
single unit of Python, not a graph: the chat agent authors code, a no-LLM
`SaveScript` persists exactly what ran, and the `SCRIPT` executor re-runs it.
That saved script carries an enforced deny-list
(`SCRIPT_DENIED_TOOL_PATTERNS` — no script-lifecycle or model-authoring verbs,
because a cron has nobody watching; invoking a deployed capability stays allowed).
Chat carries a narrower one (`CHAT_DENIED_TOOL_PATTERNS`): it may not train,
deploy or register a model, which only a build does.
Entmoot never talks to roots directly — every tool call goes through the gateway
(`XylemClient` implements `IToolGateway`; there is no `fangorn.roots` import anywhere in
the package).

**Aspirational state:** a headless, stateless worker. In the agent-data-coupling
end-state Entmoot loses its inbound API entirely (routes move to the platform),
keeps only the execution loop + MCP client pool + LLM client, and roots servers
and entmoot workers converge on one primitive: a stateless executor that takes a
typed job and returns a governed result. Same gate as Xylem's: measurement first.

**Roadmap:**

1. Cold-start script grounding: inject catalogue schemas (`GetDatasetSchema` on
   Iceberg tables) so scripts can be authored safely without a prior conversation
   (explicitly deferred in the grounding ADR).
2. Aspen Phase 7: whole-script execution caching via parameter hashing.
3. Steward scripts — model maintenance as an ordinary scheduled script (see Roots).
4. Alerts Phase 2: webhook retry with backoff, dead-letter stream, LLM-assisted
   condition authoring.
5. Gated: worker-fleet convergence (option D) — job-granularity (tool-call vs
   stateful agent turn) is the named unsolved design problem.

### Warden — the guardian

> Internals: [Warden components](components/warden.md)

**The concern it contains:** authorization as a single deterministic decision
point, deliberately outside the data plane. Every other boundary in the system
(catalogue scoping, S3 prefixes, tool visibility) *enforces* workspace isolation;
Warden is where it is *decided*. It is also deliberately **tenant-unaware** —
multi-tenancy is an infrastructure topology concern (cellular deployments), never
core authorization logic. And it is the one service every ADR agrees stays
separate forever: auth is a different consistency domain from data.

**Current state:** one deployment (:8010). Three-tier model from
[warden-authorization-enforcement](../adrs/2026/q1/warden-authorization-enforcement.md):

- **Tier 1 (live):** role-action gating (owner/member/viewer), token
  exchange — identity JWT (Keycloak/Cognito via JWKS) → Warden-signed ES256
  execution token, locally verifiable downstream, no per-request IdP round-trip.
  `warden/auth/signing.py`.
- **Tier 2:** `resource_permissions` schema and check path exist in
  code; **role-level wildcard grants are seeded by migration**. Per
  [PDR-001](../pdrs/2026/q2/pdr-001-workspace-isolation-boundary.md), global-tool
  invocation has no authorization gate today — workspace membership suffices, and
  that is the *operative product policy* (discoverability is a feature), not an
  oversight. Grants activate when capabilities become a Tier 2 resource type.
- **Delegation (live):** scheduled jobs and agents act with a user's authority
  without holding credentials — the schedule stores only its declared owner, and
  Warden mints an execution token at run time from that owner's live workspace
  membership (scopes ceilinged by the owner's role, no persisted grant to revoke
  or reap). This is what makes the script scheduler user-attributable.
- **ext-authz (live, scoped):** Envoy calls Warden for MLflow, Grafana, and the
  per-service API-docs routes (`/{service}/docs`, `/redoc`, `/openapi.json`),
  injecting identity headers. MLflow and the docs routes need only a workspace
  membership; **Grafana points at the `/api/v1/ext-authz/platform-admin` variant**,
  which requires the platform-admin role instead (traces are cross-workspace, so
  membership is the wrong authority). Platform services' own API routes validate
  execution tokens via middleware (`warden/client/fastapi.py`) rather than edge
  ext-authz — the older container doc overstated "every request passes through
  ext-authz."
- **Audit (live):** append-only decision log, non-blocking writes.

**The known hole, named:** the UI backend runs a **parallel credential system**
(better-auth sessions, its own token store, `POST /warden/api/v1/token/sessions`
for browser token vending). [token-boundary-and-partner-federation](../adrs/2026/q2/token-boundary-and-partner-federation.md)
documents this as Option A (accepted, with audit events and a 5-minute revocation
window) with a committed path to Option B — consolidating the OAuth code flow,
token store, and refresh into Warden — trigger-gated on the first
service-originated partner call or the first agent loop that outlives a user
session.

**Aspirational state:** the single credential authority. Execution tokens never
leave the platform; partner-facing identity travels as a parallel
`X-Fangorn-Idp-Token` lane validated via shared JWKS — two lanes because internal
authorization and external identity are different concerns with different
rotation and audit lifecycles.

**Roadmap:** (1) Tier 2 activation on capabilities (`platform_mleng` role, capability
grants — open-by-default flips to closed on first grant); (2) partner-federation
Phase 2 (`RequestContext.idp_token` plumbing and partner adapters);
(3) PKI: corporate-CA-backed signing cert, JWKS endpoint, dual-key rotation
([platform-pki](../adrs/2026/q1/platform-pki-signing-infrastructure.md) — only
ES256 signing exists today); (4) Option B consolidation when triggered; (5) Tier 3
policy engine — furthest out.

### Roots — the executor fleet

> Internals: [Roots components](components/roots.md)

**The concern it contains:** blast-radius isolation per integration domain. A
rate-limited ArcGIS upstream must not degrade spatial analytics; a KServe
credential must not live in a transit-telemetry pod; compute-heavy and IO-heavy workloads need
different resource profiles. The uniform MCP contract (stateless, workspace-scoped,
writes to S3, returns metadata for Xylem to catalogue, health-checked by the
registry) is also what makes the fleet autonomously extensible — the contract is
small enough that an agent can scaffold a conforming server from API docs.

**What actually deploys:** up to 15 Deployments from **one `fangorn-python` image**,
data-driven from `values.roots.*.servers[]` (`templates/mcp-servers.yaml`), gated
by `packages/infrastructure/config/components.yaml`. The same source package can ship as multiple
instances — `fangorn/roots/geospatial/esri` runs as roots-geospatial-esri-1 (services9.arcgis.com: seismic,
wildfire, hurricanes) and roots-geospatial-esri-2 (NOAA weather); `fangorn/roots/geospatial/ogc` as
roots-geospatial-ogc-usgs and roots-geospatial-ogc-noaa.

Enabled today: geospatial, analytics, artifacts, spatial-analytics, mlops,
kserve, capabilities, text-analysis, stac, openapi, esri ×2, ogc ×2 (14
Deployments). Three of them — mlops, kserve, capabilities — are additionally
AND-gated on `features.mlops`, which is off by default, so an environment whose
overlay doesn't opt in renders three fewer. local, integ and review all opt in, so
`make dev` renders all 15. Disabled: location
(temporarily). Script and alert tools are **not** a Roots server — they are served
in-process by Entmoot, so there is no aspen MCP server, no alerts server, and no
dispatch worker. AIS integrations do not exist in code — don't diagram them.

One server deserves architectural attention because it is a **named pattern
violation** ([agent-data-coupling](../adrs/2026/q2/agent-data-coupling.md)):
roots-platform-artifacts calls *back* into Xylem because its job *is* catalogue management
— "everything is a roots server" was too broad a heuristic. It remains a candidate
to fold into the coordinator in the end-state.

roots-aspen was the other, and the worse one: it called Xylem *and* the Entmoot
API. It was **deleted** rather than folded
([scripts-alerts-to-entmoot](../adrs/2026/q3/scripts-alerts-to-entmoot.md)) —
script and alert state are execution concerns, so they moved into Entmoot and the
verbs are served in-process there. A roots server needing to call Entmoot inverts
the dependency flow; needing to is the signal that the capability belongs in the
service that owns the state.

Dynamic tool surfaces are the fleet's signature move: esri/ogc crawl upstream
service directories at startup and mint one tool per layer; roots-mlops-capabilities
materializes each registered model as an MCP tool (`roots-mlops-capabilities_{name}`,
a thin shim to its KServe endpoint, fail-closed workspace guard before the
connector opens). The tool catalogue grows without deployments.

**Aspirational state:** in option D, roots servers and entmoot workers converge on
the same stateless-executor primitive pulling typed jobs. Independent of topology:
20+ servers, most generated and maintained by the evolution bot within its quality
gate.

**Roadmap:** (1) Iceberg P1 — `IcebergStorage` in every server (only analytics
writes Iceberg today); (2) Warden-gated capabilities as a Tier 2 resource type;
(3) steward scripts: **no steward code exists**. The earlier steward ADR assumed
a DAG executor and reasoning nodes that no longer exist; under the flat model a
steward must be an Aspen script on the existing scheduler, with explicit
code/configuration for drift decisions and retained MLflow/KServe primitives.
First deliverable is one hand-authored script for one
workspace. (4) roots-gitlab write server for the evolution bot; (5) resolve the
remaining roots-platform-artifacts circularity when the platform-API consolidation lands
(the aspen half is resolved — that server is gone).

### Envoy Gateway — the front door

**The concern it contains:** one place that terminates TLS, routes by path, and
decides what the outside world can reach. Every client request enters here.

**What actually deploys:** the Envoy Gateway controller in
`fangorn-gateway`, with routes from `helm/gateway/templates/httproutes.yaml`
— `/xylem`, `/entmoot`, `/warden`, `/mlflow`, `/grafana`, and `/` to the UI.
`/roots/<server>` per enabled server renders only with `roots.exposeDirectRoutes`,
off by default (why: `packages/infrastructure/AGENTS.md`); Xylem reaches roots
in-cluster. On AWS an NLB terminates TLS with an ACM
cert and forwards HTTP; locally it is a ClusterIP on port 3000.

It authorizes MLflow, Grafana, and the per-service API-docs routes
(`/{service}/docs`, `/redoc`, `/openapi.json`) via an ext-authz `SecurityPolicy`
that calls Warden — those endpoints have no auth of their own. MLflow and the docs
routes use the membership path (`/api/v1/ext-authz`); the Grafana policy uses the
`/api/v1/ext-authz/platform-admin` variant, so a 403 there means "not a platform
admin". Platform services' own API routes authorize in-process (see Warden, above).
Reading the gateway as the platform's authorization boundary is the most common
mistake made about this system.

### Heartwood — the contract (not a container)

> Internals: [Heartwood components](components/heartwood.md)

Not deployed; imported by every service (its logger alone is imported in ~230 files). It exists
to contain **drift**: five services must agree on what a WorkspaceObject is, what
the streaming event taxonomy looks like on the wire, how MCP auth middleware
injects `RequestContext`, and how a DuckDB connection acquires spatial/h3/iceberg
extensions. The dimensional model (tabular, spatial, temporal, imagery, model, capability — a
deliberately **closed** set, vs the open annotation set) is defined once here so
cross-dataset correlation needs no per-pair integration code.

Load-bearing and easy to miss: the delegation models that bind unattended work
to a specific owner, workspace, and resource; and the MCP framework every
Roots server and Xylem mount is built on.

Its roadmap is derivative: Iceberg P3 collapses `build_read_expr()` to a single
`iceberg_scan()`; the shared prometheus metrics module lands with observability
Phase 1; `RequestContext.idp_token` lands with federation Phase 2.

### Web UI — the workbench

**The concern it contains:** analysts don't read JSON. The UI's job is watching
agents work in real time and seeing data as maps, timelines, and tables — with a
plugin registry (viewports, event renderers, operators, keymaps) so new
visualizations ship as plugins, not releases.

**Current state:** Next.js 16 / React 19, deck.gl 9 + MapLibre for the map (Arrow
IPC from Xylem parsed straight to GPU-friendly binary columns —
`lib/map/arrow-to-binary.ts`), SSE directly from the Entmoot API for execution and
workspace event streams, `@fangorn/core` typed SDK underneath. Viewports: chat,
map, timeline, data table/viewer, script detail with an AST-derived flow graph,
lineage graph, alerts, capability list/detail + playground, artifacts, members,
properties, and Grafana/MLflow iframes.

One correction to stale mental models: **`fangorn-api` is not a service.** No helm
template, no route, no deployment — it survives only as an OAuth client name.
The BFF was absorbed into Next.js route handlers
(`app/api/auth/`, `app/api/workspace-state/`). The UI server
*is* the BFF, which is also why it currently holds the parallel credential store
that the token-boundary ADR wants consolidated into Warden.

**Roadmap:** alert management UI, a surface for the `notes` research board (today
backend-only), retiring the BFF token store with Option B, and the unified
`/api/v1/events` stream when the platform API consolidation lands.

### The state plane

| Store | Owner | What it holds | Why it's shaped this way |
|-------|-------|--------------|--------------------------|
| PostgreSQL | Warden, Xylem, Entmoot, Capabilities (schema per owner) | Workspaces/permissions/audit; object catalogue + registry + lineage; sessions/executions; Iceberg table metadata (PyIceberg SqlCatalog — deliberately **no REST catalog server**, the single-writer gateway is the arbiter) | One database, schema-per-owner: transactional truth stays where the writer is, without operating N databases |
| S3 | Xylem catalogues, Roots write | Iceberg warehouse (`s3://{bucket}/xylem/iceberg`, per-workspace namespaces), legacy parquet, artifacts, model archives, uploads | Data plane bypasses the coordinator — metadata through Xylem, bytes through storage |
| Valkey | Entmoot | Job streams, event pub/sub, execution lifecycle hashes, session-scoped `notes` research boards, cancellation tokens, scheduler ledger and last-tick marker, per-execution browser map state (`ui_state:{id}`) | Ephemeral coordination state; loss is recoverable (Postgres holds persisted events) |
| Spark compaction | ScheduledSparkApplications | 6h full maintenance + hourly manifest rewrite | Off by default; enabled on the AWS path only. The 5,278-manifest incident that crashed DuckDB workers is why any long-lived Iceberg environment needs it |
| Flink ingest | `packages/infrastructure/docker/flink` | Kafka → Iceberg exactly-once streaming | **Scaffolded, disabled everywhere.** The AIS cutover was superseded; the architecture is retained for future streaming sources. Diagram it dashed. |

### ML and observability substrate

MLflow (tracking + registry, workspace-prefixed experiments), native
Kubernetes `batch/v1` Jobs (training execution — there is no workflow engine),
KServe (InferenceServices — the serving target for model capabilities), all in
`fangorn-mlops`, reached only through roots-mlops-training /
roots-mlops-kserve / roots-mlops-capabilities.

**The whole plane is opt-in.** `features.mlops` defaults to `false` in
`packages/infrastructure/config/components.yaml`; an environment turns it on with

```yaml
features:
  mlops: {enabled: true}
```

in its `clusters/<env>/values.yaml`. local, integ and review all carry that block,
so `make dev` brings up the full ML plane — `make infrastructure` installs KServe
because the overlay asks for it, and the chart renders MLflow, roots-mlops-training,
roots-mlops-kserve, roots-mlops-capabilities and the mlops-reaper CronJob. An environment
without the block gets none of these and no KServe operator (`install-operators.sh`
reads the same feature map and skips it). With the plane off, entmoot sees
`ENTMOOT_MLOPS_ENABLED=false`, withholds the `ml`, `automl` and `builds` SDK
scopes, and never offers the `automl` or `model-building` skill — so the agent
cannot start a build it could not finish. Observability: OTEL collector + Tempo + Grafana
live (trace-correlated structured logs, `fangorn.execution_id` /
`fangorn.workspace_id` span attributes), canary CronJob live; the
[production-observability](../adrs/2026/q2/production-observability.md) Phase 1–3
program (per-service `/metrics`, SLO alerts, execution-analytics ETL into
agent-queryable datasets, continuous eval) is roadmap.

---

## Open work

The design records under `docs/adrs/` describe work that was proposed but is not
implemented in this code. Their status column (see each quarter's `index.md`) says
which: anything marked Draft, Proposed or Partial is a design, not a feature of
this release.

---

## Appendix — things that look like containers but aren't

Easy to over-read from names and older diagrams:

| Looks like | Actually |
|------------|----------|
| `/fangorn-api` as a service | Not deployed; absorbed into Next.js route handlers. Survives only as an OAuth client id |
| "Flink Ingest" as a live container | no chart template consumes `flinkStreaming`, so nothing deploys regardless of the flag; the `fangorn-flink` image carries no job |
| Xylem as separable "gateway" and "query" deployments | One deployment; workspace/gateway are MCP mounts in the same pod |
| `roots-connectors-opensearch` in the inventory | A real package, but example-only (`roots.opensearch.servers: []` everywhere). `roots-geospatial-location` is real and currently disabled. Check `packages/infrastructure/config/components.yaml` for what is on |
| ADR headers as status | Systemically stale in both directions — trust the quarterly index Claimed/Actual columns |
