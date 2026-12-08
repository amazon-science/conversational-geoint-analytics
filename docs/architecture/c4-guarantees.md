# Component Guarantees

> **Audience:** Integrators and readers of the paper
> **Companion to:** [The Workspace as a Data Platform](workspace-data-platform.md)
> (the data lifecycle view). This document describes the system layout and *what
> each component does and promises* — not how it is built.
>
> **Building on Fangorn rather than integrating with it?** See the
> [Architecture overview](c4-model.md) — same components, but tracking what the code
> deploys today against what the ADRs commit to.

## How to read this document

Fangorn is an intelligence analytics platform: analysts state objectives in
natural language, and the platform decomposes them into governed tool executions
that produce catalogued, workspace-isolated data objects. Four components divide
that responsibility:

| Component | Role | One-line contract |
|-----------|------|-------------------|
| **Entmoot** | Agent orchestration | Turns objectives into executed work, observably and durably |
| **Xylem** | Data & tool coordination | Every tool call is resolved, routed, recorded, and governed by one coordinator |
| **Warden** | Authorization | Decides who may do what, in which workspace, and records every decision |
| **Roots** | Tool execution fleet | Executes domain work in isolated, credential-scoped, restart-safe workers |

A "guarantee" in this document is a specific claim with a specific strength. We
distinguish four tiers, because an unqualified "guaranteed" does not tell you
what enforces the claim or how it can fail:

| Tier | Meaning | How it can fail |
|------|---------|-----------------|
| **Structural** | Enforced by construction — the system cannot express the violating state. No code path exists around it. | Only by a platform defect |
| **Enforced** | Checked at runtime, fail-closed. The check exists and denial is the default on error. | By misconfiguration of the check itself |
| **Operational** | Holds under documented deployment configuration. | By deviating from the reference deployment |
| **Roadmap** | Designed, not implemented in this code. Explicitly **not a current guarantee**. | It doesn't exist |

Every claim below carries its tier. Anything not listed as guaranteed should be
assumed not guaranteed. Each component section ends with an explicit "what this
component does NOT guarantee" list, because knowing where a guarantee stops is
as important for integration planning as the guarantee itself.

## System layout

### Level 1 — the platform in context

```mermaid
graph TB
    analyst["👤 Analyst"]
    engineer["👤 Platform Engineer"]

    fangorn["🌳 Fangorn Platform<br/><i>Natural-language objectives →<br/>governed, workspace-isolated data</i>"]

    idp["Identity Provider<br/><i>Deployment OIDC<br/>(Keycloak / Cognito)</i>"]

    subgraph providers ["External Data Providers"]
        esri["ESRI ArcGIS<br/><i>Feature services,<br/>per-layer tools</i>"]
        ogc["OGC<br/><i>WFS feature services</i>"]
        other["Other sources<br/><i>Global events, geocoding,<br/>search, transit telemetry</i>"]
    end

    analyst -->|"HTTPS / SSE"| fangorn
    engineer -->|"HTTPS + Git"| fangorn
    fangorn -->|"OIDC / JWKS"| idp
    fangorn --> esri
    fangorn --> ogc
    fangorn --> other

    style fangorn fill:#DDD6FE,color:#000,stroke:#7C3AED
    style esri fill:#FED7AA,color:#000,stroke:#C2410C,stroke-width:2px
    style ogc fill:#FED7AA,color:#000,stroke:#C2410C,stroke-width:2px
    style other fill:#FFF7ED,color:#000
    style idp fill:#BFDBFE,color:#000
```

Only two things sit outside the platform boundary: the deployment's identity
provider, and the external data providers. Everything else — storage, catalogue,
LLM access, ML infrastructure — is platform-operated.

### Level 2 — the logical planes

The four components arrange into planes with one-directional dependencies:
the experience plane calls orchestration and coordination; orchestration calls
coordination; coordination calls execution; authorization is consulted by all of
them and depends on none of them.

```mermaid
graph TB
    user["👤 User"] -->|"HTTPS"| gw

    subgraph ingress ["Ingress"]
        gw["Gateway<br/><i>TLS, routing</i>"]
    end

    subgraph experience ["Experience Plane"]
        ui["Web UI<br/><i>Chat, map, timeline, scripts,<br/>alerts, capability building</i>"]
    end

    subgraph orchestration ["Orchestration Plane"]
        entmoot["Entmoot<br/><i>Agent execution: chat, scripts,<br/>capability builds, scheduling</i>"]
    end

    subgraph coordination ["Coordination Plane"]
        xylem["Xylem<br/><i>Tool catalogue · data catalogue ·<br/>coordinated invocation · lineage</i>"]
    end

    subgraph authz ["Authorization Plane"]
        warden["Warden<br/><i>Identity, workspaces,<br/>permissions, audit</i>"]
    end

    subgraph execution ["Execution Plane — Roots fleet"]
        subgraph connectors ["Data Connectors"]
            c_esri["ESRI"]
            c_ogc["OGC"]
            c_other["Events · Geocoding ·<br/>Search · Transit"]
        end
        compute["Compute & Analytics<br/><i>SQL, geometry,<br/>spatial statistics</i>"]
        ml["ML Lifecycle<br/><i>Training, serving,<br/>capability registry</i>"]
        util["Platform Utilities<br/><i>Document artifacts</i>"]
    end

    subgraph state ["State Plane"]
        catalogue[("Catalogue<br/><i>Objects, lineage,<br/>registry</i>")]
        storage[("Object Storage<br/><i>Managed tables,<br/>artifacts, models</i>")]
    end

    gw --> ui
    ui -->|"REST + SSE"| entmoot
    ui -->|"REST + Arrow"| xylem
    entmoot -->|"tool discovery<br/>+ invocation"| xylem
    xylem -->|"MCP"| execution
    xylem --> catalogue
    xylem --> storage
    execution --> storage
    connectors -->|"HTTPS"| ext["External<br/>Data Providers"]

    gw -.->|"authorize"| warden
    entmoot -.-> warden
    xylem -.-> warden

    style ui fill:#BFDBFE,color:#000
    style entmoot fill:#DDD6FE,color:#000
    style xylem fill:#BBF7D0,color:#000,stroke:#166534
    style warden fill:#FED7AA,color:#000
    style c_esri fill:#BBF7D0,color:#000,stroke:#C2410C,stroke-width:2px
    style c_ogc fill:#BBF7D0,color:#000,stroke:#C2410C,stroke-width:2px
    style c_other fill:#BBF7D0,color:#000
    style compute fill:#BBF7D0,color:#000
    style ml fill:#BBF7D0,color:#000
    style util fill:#BBF7D0,color:#000
    style ext fill:#FED7AA,color:#000
```

Two structural facts to read from this diagram:

- **All tool traffic converges on the coordination plane.** The orchestration
  plane does not reach the execution plane directly; the UI does not reach it at
  all. Every invocation passes through Xylem's coordinated invocation path, which
  is why governance holds without per-tool governance code.
- **The data connectors are peers of compute, not special cases.** An ESRI
  feature query, an OGC GetFeature call, a transit query, and a spatial join all
  enter the workspace through the same contract: workspace-scoped invocation,
  output registered in the catalogue, lineage recorded. Adding a connector adds
  capability without adding governance surface.

## The platform-wide invariants

Three guarantees span all components and define the trust model. Everything else
composes on top of them.

### 1. The workspace is the isolation boundary — everywhere

Every piece of data, every session, every execution, every trained model belongs
to exactly one workspace. Isolation is applied independently at four layers, so a
defect in one layer does not expose data through another:

| Layer | Mechanism | Tier |
|-------|-----------|------|
| Authorization | Warden resolves workspace membership before any request reaches application logic | Enforced |
| Catalogue | Every object is keyed by workspace; every catalogue query is workspace-scoped | Enforced |
| Storage | Object storage paths and table namespaces are workspace-prefixed | Structural |
| Tools | Workspace-produced capabilities (e.g., trained models) are visible and invokable only inside their workspace, checked fail-closed before any connection opens | Enforced |

Cross-workspace reads are never implicit: they require an explicit grant, carried
in the caller's token, resolved by Warden. There is no "admin sees everything"
data path in the application plane.

A deliberate, documented policy choice within this boundary: **platform tool
visibility is global**. Analysts in any workspace can discover the platform's
built-in tool catalogue (geocoding, spatial analysis, data connectors) —
discoverability of *capability* is a feature; isolation applies to *data* and to
*workspace-produced* capabilities. Deployments with stricter requirements (where
knowing a tool exists is itself sensitive) are supported through deployment-level
compartmentalization — separate platform deployments — rather than per-workspace
tool allowlists.

### 2. Governance is topological, not conventional

Every tool invocation routes through a single coordinator (Xylem) that owns the
commit: resolve inputs → invoke → register output → record lineage, as one
operation. This means governance properties — isolation checks, lineage,
auditability — hold **because of where the call travels**, not because every tool
author remembered to apply them. A new tool added to the platform inherits the
full governance surface with zero governance code of its own.

### 3. Execution is observable and attributable

Every execution — interactive, scheduled, or agent-initiated — carries an
execution identity that threads through authorization decisions, tool calls,
produced objects, and the audit log. "What produced this dataset, on whose
authority, when, from what inputs" is always answerable from platform records,
not from reconstruction.

---

## Entmoot — Agent Orchestration

### What it does

Entmoot receives objectives and runs the agent loops that accomplish them. It
provides two execution modes, one submission API, and one event stream — the
trigger (a user in chat, a cron schedule, an alert) never changes the execution
semantics.

| Mode | What it's for |
|------|---------------|
| **Chat** | Interactive analysis and authoring — the agent reasons, discovers tools, invokes them, and streams its work in real time |
| **Script** | Deterministic workflows — one saved Python program with explicit parameters and SDK scopes, executed without an LLM and optionally scheduled |

Capability building is not a third mode. "Train a model that predicts X" is a chat
turn in which the agent activates the `automl` skill and hands the build to a
model-builder worker. The worker designs one build and submits it, and the
platform runs it with no LLM (training → held-out evaluation against a
random-guess baseline → deployment → registration), ending with a new invokable
tool in the workspace. The skill is deliberately a last resort: training
provisions a Kubernetes Job and a long-lived serving pod, so the agent must first
rule out an existing capability, a SQL aggregate, a prebuilt scientific
primitive, and a stated threshold.

Functionality highlights:

- **Asynchronous by design** — submission returns immediately with an execution
  ID; work runs on a horizontally scaled worker pool. Long-running work (training
  and deploying a model) runs as its own durable execution rather than pinning a
  chat turn open. A capability build belongs to the conversation, so the agent
  checks back on it on a later turn without holding a handle.
- **Live event streaming** — every tool call, result, reasoning step, artifact,
  and error streams to the client in real time, with server-side replay so a
  client that connects late or reconnects sees the full history of the execution.
- **Scripts have one source of truth** — the saved Python is the executable
  workflow. Parameters and SDK scopes are explicit, while the human-readable
  steps and flow graph are derived from the code's AST, so a separately edited
  DAG cannot drift from what runs.
- **Scheduling with delegated authority** — scheduled scripts run as the owning
  user, authorized at run time against that user's live workspace membership and
  role. A schedule is never a service account acting anonymously; it is always
  attributable to a person, and it stops the moment that person loses access.

### What Entmoot guarantees

| Guarantee | Tier |
|-----------|------|
| Accepted work is durable: once submission is acknowledged, the job survives API restarts and is delivered to a worker at least once | Enforced |
| A crashed worker's job is automatically reclaimed and re-delivered; a job that fails delivery repeatedly is removed from the queue after three attempts so it cannot block other work | Enforced |
| Every execution reaches a terminal state — completion, failure, cancellation, or timeout. No silent hangs: timeouts emit an explicit error event and end the stream | Enforced |
| Event streams are replayable: reconnecting clients receive the events they missed, in order | Enforced |
| A run's terminal event is stored before its terminal status is written, so a client that polls the status and then reads the replay finds the terminal event, unless the event write itself failed (the status is still written and the failure logged) | Enforced |
| Cancellation is honored at the next cooperative checkpoint and produces a final, explicit terminal event | Enforced |
| A chat and its turns are their owner's: within a workspace, another user's chat id reads, renames, deletes and takes a turn as a missing one does, and another user's turn is absent from execution history, status and events. Script runs are the exception: every role reads every script in its workspace, so every member reads its script runs. Only the user who started a run may cancel it, answer its map snapshot or report its map state. Running or changing a saved script, through the REST API or from a chat turn, needs that script's grant | Enforced |
| A saved script has one executable representation: its flat Python source. Displayed steps and graph edges are derived from that source and cannot become a second, conflicting workflow definition | Structural |
| A script run succeeds only when the whole program completes; an uncaught error or timeout marks the execution failed, and the run is marked failed. Note a monitor's state is written through as the script declares it, so a state declared before the failure persists | Enforced |
| Scheduled and agent-initiated executions carry the delegating user's identity and are authorized against that user's live workspace membership at run time — a user who loses access stops the schedule | Enforced |
| Agents never bypass governance: all tool access flows through the coordinated gateway — the execution layer holds no direct data-plane or tool credentials | Structural |
| A capability build ends in an outcome the agent can read: completed, with the registered capability, its holdout metric and the random-guess baseline it beat; failed, with the stage, the error and the training log tail; or cancelled. A failed or cancelled build removes the endpoint it deployed, and a build whose worker died is reported failed when next checked | Enforced |
| A chat session's sandbox keeps its variables across turns, so a value computed on one turn is usually still usable on the next. Best-effort by construction: when the slice serialises larger than `chat_session_namespace_max_bytes` (8 MiB default), the largest variables (and any that cannot be serialised) are left out, never replaced by older values, and the next turn's prompt names them for rebuild; and `chat_persist_session_namespace` turns persistence off entirely, so nothing durable depends on it: a capability build, for one, is found by its conversation rather than by a value in the sandbox | Operational |

### What Entmoot does NOT guarantee

- **Exactly-once execution.** Delivery is at-least-once; a worker crash at the
  wrong moment can re-run work. Tool effects are safe under retry within the
  platform (a retried call replaces its prior output rather than duplicating
  it), but if you integrate external side-effecting systems, design them
  idempotent.
- **Analytical correctness.** A script repeats its stored code without an LLM,
  but the platform does not prove that the code answers the intended analytical
  question. That remains the analyst's judgment, supported by inspectable code,
  lineage, and observability. Automated output-correctness judging is **Roadmap**.
- **Sub-second latency.** Agent loops call large language models; interactive
  responses are streamed to make latency observable, not eliminated.
- **In-flight stream continuity across a platform upgrade.** The execution
  survives and events are replayable on reconnect, but an open SSE connection may
  drop during a rolling upgrade.
- **Cross-conversation memory beyond the workspace.** Agents see the workspace
  catalogue and the session history — there is no ambient global memory.

---

## Xylem — Data & Tool Coordination

### What it does

Xylem is the coordinator: it is simultaneously the **tool catalogue** (what can
the platform do), the **data catalogue** (what exists in each workspace), and the
**invocation authority** (the only path from one to the other). These are one
component on purpose — resolving a tool's dataset arguments, executing the call,
registering the output, and recording lineage happen in one process, under one
authority, so no network partition or partial deployment can separate a tool
call from its registration.

Functionality highlights:

- **Tool registry & discovery** — MCP servers register with the platform; their
  tools are introspected, health-tracked, and searchable (full-text, with
  embedding-based semantic ranking blended in by default). Server health is
  monitored continuously and surfaced in the registry; calls to a briefly
  unavailable server are retried with backoff rather than failing the workflow.
  Dynamic tool surfaces (per-layer tools from GIS services, per-model tools from
  trained capabilities) appear in the catalogue without redeployment.
- **Workspace object catalogue** — every dataset, document, model, and
  capability is a catalogued object carrying dimensional metadata (spatial extent,
  temporal range, schema) that lets agents and the UI reason about data without
  reading it.
- **Argument resolution** — agents reference data by ID; Xylem resolves IDs to
  full metadata (location, schema, format) at invocation time, so tools read
  storage directly and models never handle raw storage paths. Re-resolution at
  execution time also means an agent cannot hallucinate a data location.
- **Query & serving** — an embedded analytical engine (DuckDB with spatial, H3,
  and Iceberg extensions) serves workspace data as Arrow streams or GeoJSON,
  scoped to the requesting workspace.
- **Context protection** — dataset results are always persisted to storage and
  replaced with a compact registration receipt before reaching the language
  model; previews included alongside are capped at a configurable size. The
  model reasons over schema, dimensions, and a bounded preview, never the raw
  payload.
- **Lineage** — a queryable graph of which tool invocation produced which object
  from which inputs, traversable in both directions.

### What Xylem guarantees

| Guarantee | Tier |
|-----------|------|
| A failed tool call registers nothing — no orphaned data, no phantom catalogue entries. Registration is gated on tool success by construction | Structural |
| A successful tool call's output is registered in the catalogue with lineage recorded by the coordinator that dispatched it — the tool itself performs no registration and cannot skip it. A persistence failure is surfaced in the result rather than silently ignored | Enforced |
| Every catalogued object is workspace-owned; catalogue reads are scoped to the caller's workspace plus explicitly granted read workspaces — nothing else | Enforced |
| Storage locations are never exposed to agents or the model — object references carry identity, schema, and dimensions; transport is the platform's concern | Structural |
| Tool invocation is authorized per call, fail-closed: workspace scope is checked before any connection to the executing server opens | Enforced |
| Analytical queries cannot escape the workspace boundary — table resolution only binds workspace-visible objects | Enforced |
| Server health is tracked continuously (degraded after repeated failures, recovered on success); transient connection failures during rolling upgrades are retried with backoff rather than failing the call or blacklisting the server | Enforced |
| Object lifecycle is explicit: PENDING → COLLECTING → PROCESSING → COMPLETE / EMPTY / FAILED (plus EXPIRED for retention), with progress updates mid-execution — a still-collecting dataset is never presented as complete, and an empty result is distinguishable from a failed one | Enforced |
| Lineage answers "what produced this?" and "what did this produce?" — recorded by the coordinator on invocation, traversable in both directions and per execution | Enforced |
| Data and metadata cannot drift: object metadata for managed (Iceberg) tables is hydrated from the table's own authoritative catalog, one-way, through a single writer | Enforced |
| Uploads are governed like tool outputs: presigned, workspace-scoped, and registered — user-supplied data enters the same catalogue with the same isolation | Enforced |

### What Xylem does NOT guarantee

- **Tool result quality.** Xylem guarantees the call reached the right tool with
  correctly resolved arguments and the result was faithfully recorded. Whether an
  external data source returned good data is the source's contract, surfaced via
  lineage and provenance.
- **A single storage format today.** Managed Iceberg tables (ACID, snapshots,
  time travel, compaction) and static Parquet snapshots coexist; convergence on
  Iceberg-everywhere is **Roadmap**. Both formats carry identical governance.
- **Unlimited result sizes.** Interactive Arrow streaming is capped (500K rows
  per request) by design; larger analysis belongs in tool-executed compute, which
  is unbounded.
- **Universal lineage coverage.** Lineage is recorded on the standard invocation
  path; a lineage-recording failure is logged and does not fail the tool call,
  so an object can exist with its provenance fields populated but a lineage edge
  missing. Making lineage recording structurally inseparable from registration
  is **Roadmap**.
- **Row- or column-level access control.** The governed unit is the workspace
  object. Finer-grained policies (row filters, column masking) are **Roadmap**,
  tracked under the authorization program.

---

## Warden — Authorization

### What it does

Warden is the decision point for every question of the form *may this principal
do this action in this workspace*. It deliberately does nothing else — it holds
no data-plane responsibilities, so its consistency, availability, and audit story
are independent of analytics load.

Functionality highlights:

- **Identity federation** — validates tokens from the deployment's identity
  provider (Keycloak on-prem, Cognito on AWS) and exchanges them for
  short-lived, platform-signed execution tokens (ES256, self-contained), so
  authorization decisions do not require a per-request identity-provider
  round-trip. In-cluster services can also obtain identity via Kubernetes
  token review, with no client secret involved.
- **Workspace lifecycle** — create, share, archive; personal and team
  workspace types; role-based membership (owner / member / viewer) with
  last-owner protection. There are no public workspaces: a workspace's data is
  readable only by its members.
- **Delegation** — a scheduled job or an agent acts within a scope the owning
  user themselves holds, authorized at run time against that user's live
  workspace membership rather than a stored credential. This is how automation
  stays attributable to people.
- **Audit** — every authorization decision on the central decision endpoint
  (allow and deny) is recorded append-only with principal, action, resource,
  and reason, without adding latency to the decision path.
- **Edge enforcement for embedded tools** — third-party UIs surfaced inside the
  platform (experiment tracking, dashboards) are protected at the ingress layer
  by Warden's external-authorization hook, so they inherit platform identity
  without native integration.

### What Warden guarantees

| Guarantee | Tier |
|-----------|------|
| No unauthenticated request reaches platform functionality: every service validates the caller through Warden before acting (health and readiness endpoints excepted; API docs are authenticated at the gateway via Warden ext_authz) | Enforced |
| Execution tokens are short-lived (1-hour default, 4-hour cap), workspace-bound, and self-contained (ES256 signatures) — Warden verifies them without contacting the identity provider | Structural |
| Workspace membership is required for workspace access, reads included — there is no bypass role and no public workspace in the application plane. Membership is re-checked on every authorization, so removal takes effect immediately, not at token expiry | Enforced |
| Role determines capability: viewers cannot mutate, members cannot administer, and role checks precede action execution | Enforced |
| Privilege cannot be escalated through delegation: a scheduled run's scopes are ceilinged by its owner's current role at mint time | Enforced |
| A scheduled, delegated or service token does only what its scopes name. A scheduled run holds `read` and `execute`, so `/authorize`, every mutating route and Entmoot's in-process verbs refuse it a person's change (`write`). The exception is revising an object through `write_output` (a tool output written over an existing dataset id, `UpdateArtifact`): that needs the object's `write` grant and only the `execute` scope, and does not yet check that the run produced the object | Enforced |
| Delegated executions are authorized against the owner's live workspace membership — removing the owner (or archiving the workspace) stops future executions immediately | Enforced |
| Central authorization decisions are audited: append-only at the application layer, allow and deny alike, queryable by workspace, principal, and outcome | Enforced |
| User identity-provider credentials (passwords, refresh tokens) are never forwarded to tools; tools receive only the platform's short-lived execution context | Structural |
| Identity-provider outage degrades gracefully: existing sessions continue until token expiry; only new session establishment is affected | Operational |

### What Warden does NOT guarantee

- **Per-tool permission grants today.** The resource-grant machinery is live and
  fail-closed, but the grants seeded today are role-level wildcards — so the
  effective gate for platform tools is workspace membership plus role, not
  per-tool policy. Granting or denying an individual tool or capability to an
  individual user arrives with the capability-governance release — **Roadmap**.
  Workspace-produced capabilities are additionally workspace-scoped,
  fail-closed, today.
- **Instant browser-session revocation.** Browser sessions are managed by the UI
  tier and exchanged for short-lived execution tokens; revocation propagates
  within the token lifetime (minutes), not instantly. Consolidation of all
  credential handling into Warden is **Roadmap**, with a committed trigger.
- **Attribute-based policy conditions.** Time-of-day, data-classification, or
  environment-conditional policies (a policy-engine tier) are **Roadmap**.
- **Multi-tenancy inside one deployment.** Warden is deliberately tenant-unaware.
  Tenant separation is delivered by deployment topology (dedicated platform
  instances), which is a stronger boundary than any policy rule.
- **Identity lifecycle.** Password policy, MFA, and account recovery belong to
  the deployment's identity provider. Warden consumes identity; it does not mint it.
- **A fully secret-free service plane today.** Kubernetes token review provides
  secret-free service identity and the scheduler uses it; some service paths
  still hold an identity-provider client secret pending migration to that
  mechanism.

---

## Roots — Tool Execution Fleet

### What it does

Every domain capability — querying a GIS service, running spatial statistics,
training a model, generating a report — is a tool hosted by
a Roots server. Each server is an independently deployed worker for one domain,
all speaking the same contract. The fleet currently spans four families:

| Family | Servers | Capabilities |
|--------|---------|--------------|
| **External data acquisition** | Standards-based geospatial connectors — **ESRI ArcGIS** (per-layer tools, auto-discovered from the service directory) and **OGC** (WFS feature services) — plus real-time transit telemetry. STAC imagery catalogues are enabled today; geocoding/routing (Amazon Location) is in the codebase but currently disabled | Bring external data into the workspace as governed, dimensioned objects |
| **Compute & analytics** | SQL analytics (DuckDB over workspace data), geometry operations (buffer, intersect, union…), advanced spatial statistics (density, trajectories, anomaly detection, corroboration) | Heavy computation isolated from the coordination plane — a runaway query cannot degrade the catalogue |
| **ML lifecycle** | Training & deployment orchestration (MLflow + Kubernetes Jobs + KServe), endpoint inspection, capability registry | The machinery behind capability building |
| **Platform utilities** | Document artifacts (validate and persist agent-authored reports) | A cross-cutting analyst feature delivered through the same tool contract |

The signature property is **uniform extensibility**: a new integration is a new
server against a small contract, and it inherits discovery, invocation,
governance, lineage, health monitoring, and workspace isolation from the platform
with zero integration-specific governance code. This is also what makes the fleet
a target for agent-authored extension — the contract is small enough to generate.

### What Roots guarantees

| Guarantee | Tier |
|-----------|------|
| **Failure isolation**: each domain runs in its own process and deployment — a crashing, hanging, or rate-limited integration affects only its own tools, never another domain and never the platform | Structural |
| **Upstream credential scoping**: third-party credentials (API keys, upstream service secrets) are injected only into the server for that integration — no server holds another integration's upstream credentials | Enforced |
| Tools execute with the calling workspace's context; outputs land workspace-scoped and are registered through the coordinator — a tool cannot write into another workspace | Enforced |
| Restart safety: scaling, restarting, or replacing a server loses no data — durable state lives in object storage, the catalogue, or the server's own database (capability registry), never in process memory | Enforced |
| Every tool result is either registered as a governed object or returned as a labeled, summarized payload — tools cannot produce untracked data | Structural |
| Tool interfaces are typed and introspectable: schemas, descriptions, and (where applicable) output schemas are published to the catalogue and kept current by re-introspection | Enforced |
| Long-running tools report progress; intermediate status is reflected accurately rather than reported as complete | Enforced |
| Independent scaling: compute-heavy and IO-heavy domains scale separately by replica count, with per-domain resource profiles | Operational |
| Workspace-produced capabilities (trained models exposed as tools) are smoke-tested at registration — a capability that cannot serve is rejected with an explicit error, not registered silently | Enforced |

### What Roots does NOT guarantee

- **Upstream availability or data quality.** If an external provider is down,
  rate-limited, or returns bad data, the corresponding tools fail or degrade —
  visibly, with typed errors, and without affecting other tools. The platform
  guarantees that failures are surfaced, not that external providers stay up.
- **A fixed tool inventory.** Dynamic surfaces (GIS layers, registered
  capabilities) grow and shrink with upstream reality. Consumers should discover
  tools, not hardcode them.
- **Uniform latency.** A geocoding call and a density estimation over millions of
  rows have different cost profiles; the platform streams progress rather than
  promising bounds.
- **Pure statelessness across the whole fleet.** Most servers hold no durable
  state. Named exception: the document-artifact server coordinates with the catalogue as
  part of its function, and the
  capability-registry server owns dedicated database tables (registered
  capabilities). Script and monitor state is not a server concern at all — it
  lives in Entmoot's own schema, where the components that read it run. All of
  this state is durable and
  survives restarts; none of it lives in process memory. Consolidating the
  catalogue-coupled servers into the coordination plane is **Roadmap**.
- **Shared platform-side credentials are per-fleet, not per-server.** Upstream
  third-party credentials are scoped per integration, but platform-side access
  (object storage, table catalog) runs under a consolidated platform role shared
  across the fleet. Workspace isolation on that shared access is enforced in the
  write paths, not by per-server IAM.
- **Cross-integration transactions.** Each tool call is atomic; a sequence of
  calls across servers is orchestrated (and made repeatable) by scripts, not by
  a distributed transaction.

---

## Guarantee composition — worked examples

Guarantees matter at the seams. Three end-to-end scenarios showing how the
component contracts compose:

**"An analyst asks a question in chat."**
Warden authenticates the session and binds the workspace (Enforced) → Entmoot
accepts the job durably and streams every step (Enforced) → each tool call is
authorized fail-closed, its arguments resolved from the catalogue, and its
output registered with lineage by the coordinator (Enforced) → the analyst
watches it happen live and can trace every produced object back to the call
that made it. If the worker dies mid-execution, the job is reclaimed and re-run;
if a data provider is down, that tool fails visibly and the agent adapts.

**"A script runs every night at 02:00."**
The schedule stores only its owner and workspace; each run mints a just-in-time
token that acts as that owner, authorized against their live membership —
attributable, with no stored credential to go stale (Enforced) → the scheduler
submits with those credentials; a run whose tick was missed fires late, within
the catch-up window (15 minutes by default), and never twice (Enforced) — one
older than the window, or missed while the scheduler had no record of its last
tick, is dropped →
one stored program is the complete workflow definition (Structural) → an uncaught
error or timeout fails the run, and the run is marked failed (Enforced) — a state
the script already declared stays declared. Removing the owner from the workspace
(or archiving it) stops tomorrow's run.

**"A team trains a model and a colleague in another workspace tries to use it."**
A training job that outlives the inline wait comes back as a running handle the
agent polls to a terminal status (Enforced) → the capability registers as a tool
only after a passing smoke test (Enforced) → the colleague's workspace cannot see it, and a direct
invocation attempt is denied before any connection opens (Enforced) — because a
trained model leaks its training data, capabilities inherit *data* isolation, not
tool visibility. Sharing it is an explicit workspace-membership or grant
decision, audited (Enforced).

---

## Future work — not implemented

The guarantees in tier **Roadmap** are designs only; none is implemented in this
code:

1. **Broader imagery acquisition** — extending the governed catalogue-and-download connector for
   satellite imagery to more providers than the STAC catalogues enabled today.
2. **Iceberg-everywhere** — single managed storage format: ACID everywhere,
   time travel, schema evolution on every dataset.
3. **Per-capability authorization grants** — activate the resource-grant tier;
   capability sharing becomes an explicit granted permission rather than
   workspace membership.
4. **Alert delivery hardening** — webhook retries with backoff and dead-letter
   capture for undeliverable notifications.
5. **Partner identity federation** — partner-hosted tools receive the caller's
   federated identity through a dedicated, audited lane; internal platform
   tokens never cross the boundary.
6. **Consolidated credential authority** — all session and token custody in
   Warden; sub-minute revocation everywhere.
7. **Model stewardship** — deployed capabilities monitored, retrained, and
   promoted by scheduled, inspectable scripts with explicit drift criteria.
8. **Output-correctness evaluation** — automated judging of analytical result
   quality, continuously, against curated baselines.
9. **Policy conditions** — attribute-based authorization (classification levels,
   environmental conditions) atop the existing role and grant model.

The designs are in the architecture decision records under `docs/adrs/`.
