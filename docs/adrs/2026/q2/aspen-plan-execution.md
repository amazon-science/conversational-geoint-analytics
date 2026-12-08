# Aspen plan execution system

> **Status:** In Progress (Phases 1-5 complete, Phase 6-7 planned)
> **Author:** Platform Team
> **Created:** 2026-04-09
> **Last Updated:** 2026-04-24

## Overview

Aspen is a plan management MCP server in the roots layer. It enables users to create reusable execution workflows (plans) from chat conversations or natural language intent, and to schedule them for recurring execution. Plans are parameterized DAGs of tool invocations stored as workspace objects in the xylem catalogue.

## Motivation

Users often perform multi-step analytical workflows in chat that they want to:
1. **Save** — capture the workflow as a reusable artifact
2. **Parameterize** — make inputs flexible (dates, regions, filters)
3. **Share** — enable other users to run the same analysis
4. **Schedule** — execute workflows on a recurring basis
5. **Audit** — track execution history and outputs

Aspen provides the infrastructure to transform ad-hoc chat interactions into managed, executable plans.

---

## Architecture

### Design decisions

**Plan is a standalone model, not a WorkspaceObject subclass.** Plans are domain objects in heartwood (`heartwood.models.plan.Plan`). At the persistence boundary, `Plan.to_workspace_object(location=...)` builds a `WorkspaceObject` envelope for catalogue storage. This follows the composition pattern used by all roots servers — domain models are separate from storage concerns.

**Catalogue CRUD via xylem, not Aspen.** Plans are workspace objects with `mime_type: application/vnd.fangorn.plan+json`. Listing, retrieving, and deleting plans uses the existing xylem catalogue API (`/datasets/search`, `/datasets/{id}`). Aspen only handles LLM-powered generation and control commands.

**Chat history passed by caller, not fetched.** Aspen accepts raw `chat_history` objects from the calling agent rather than fetching conversations by ID from entmoot. Roots servers should not reach into other services' databases.

**Plan dimension, not content label.** Plans are workspace objects with a `PlanInfo` dimension — the same pattern as spatial/temporal dimensions. The gateway uses `ContentLabels.DATASET` for all workspace object registration; the plan dimension is how the catalogue distinguishes plans from datasets. This means a plan can also have spatial and temporal dimensions (e.g., a plan covering the Gulf of Aden for the past week), enabling dimension-based correlation queries.

**~~Unified execution via scheduler.~~** ~~Both immediate ("run now") and recurring (cron) execution flow through the same scheduler path. ExecutePlan sets a `run_once` flag on the plan; the scheduler picks it up on its next poll cycle.~~ **Superseded:** The unified execution API (`upstream!86`) provides `POST /executions` as the single entry point for all execution types. `ExecutePlan` submits directly via this API (no scheduler indirection). The scheduler uses the same API for cron-triggered execution with a service identity. See [scheduling and alerts design](aspen-scheduling-and-alerts.md) for details.

**Alerts and subscriptions are NOT dimensions.** They are separate workspace objects that reference plans, with their own spatial/temporal dimensions inherited from what they watch. Dimensions describe coverage along correlation axes; alerts describe reactive trigger rules.

### Component boundaries

```
┌─────────────────────────────────────────────────────────────┐
│ Entmoot (caller + scheduler)                                │
│   - Passes chat_history or intent to CreatePlan             │
│   - Receives plan workspace object via DATASET label        │
│   - Plans identified by plan dimension (is_plan)            │
│   - entmoot-scheduler CronJob polls for due plans           │
│   - Worker resolves DelegatedRequestContext at execution     │
└──────────────────────────┬──────────────────────────────────┘
                           │ MCP tool invocation (via gateway)
┌──────────────────────────▼──────────────────────────────────┐
│ Aspen (roots server)                                        │
│   - CreatePlan: LLM-powered plan generation (Bedrock)       │
│   - ExecutePlan: submits via POST /executions on entmoot    │
│   - SchedulePlan: creates delegation grant, sets cron       │
│   - ModifyPlan: LLM-powered plan modification               │
└──────────────────────────┬──────────────────────────────────┘
                           │ HTTP (tool discovery)
┌──────────────────────────▼──────────────────────────────────┐
│ Xylem (gateway + catalogue)                                 │
│   - Tool search API for plan generation context             │
│   - Workspace object registration (via DATASET label)       │
│   - Plans discoverable via plan dimension               │
│   - Plan retrieval, search, delete via REST API             │
└─────────────────────────────────────────────────────────────┘
```

---

## Current implementation

### Plan models (`heartwood/models/plan.py`)

Two models, two layers:

- **PlanContent** — LLM generation target. Contains only the DAG structure (nodes, edges, output_nodes, tags, cron_schedule). Used with Strands structured output. No system fields.
- **Plan** — full plan with system fields (id, workspace_id, version, provenance, timestamps). Created via `PlanContent.to_plan()`. Converted to `WorkspaceObject` via `to_workspace_object()` at the persistence boundary. `Plan.output_nodes: list[str]` supports multiple output nodes; a backward-compatible `output_node` property returns the first element.

```python
class PlanParameter(BaseModel):
    name: str
    param_type: str  # Free-form type hint (not an enum)
    resolution: ResolutionType  # STATIC | COMPUTED | DERIVED
    value: Any | None = None
    description: str | None = None


class PlanNode(BaseModel):
    id: str  # Unique node ID
    label: str  # PascalCase (e.g., "GetVessels")
    node_type: NodeType  # TOOL | REASONING
    tool: str | None  # Qualified tool name (TOOL nodes)
    reasoning_prompt: str | None  # Prompt template (REASONING nodes)
    description: str
    parameters: dict[str, PlanParameter]


class PlanEdge(BaseModel):
    from_node: str  # Source node label
    to_node: str  # Target node label
    output_accessor: str  # Path into source output
    input_param: str  # Target parameter name


class Plan(BaseModel):
    id: str  # plan-<uuid>
    workspace_id: str
    name: str
    description: str
    version: int
    nodes: list[PlanNode]
    edges: list[PlanEdge]
    output_nodes: list[
        str
    ]  # Multiple output nodes supported; output_node property returns first
    tags: list[str]
    cron_schedule: str | None
    schedule_timezone: str
    is_public: bool
    source_conversation_id: str | None
    source_trace_id: str | None
    provenance: ObjectProvenance
    created_at: datetime
    updated_at: datetime
```

### Plan dimension (`heartwood/models/dimensions/plan.py`)

Plans are identified in the catalogue by the `PlanInfo` dimension on their workspace object. This follows the same pattern as `SpatialInfo` and `TemporalInfo` — a subclass of `DimensionInfo` added to the `Dimensions` container.

```python
class PlanInfo(DimensionInfo):
    node_count: int = 0
    edge_count: int = 0
    output_node: str | None = None
    tool_names: list[str] = []  # Qualified tool names in the plan
    cron_schedule: str | None = None
    schedule_timezone: str = "UTC"
    schedule_enabled: bool = False
```

- `overlaps()` correlates plans by shared `tool_names` (plans using the same data sources)
- `summary` produces e.g. `plan(3 nodes, scheduled 0 8 * * MON-FRI UTC)`
- No `Hint`-annotated fields — plans are blobs, not tabular. `to_hint()` returns empty `PlanInfo`.
- `WorkspaceObject.is_plan` / `WorkspaceRef.is_plan` computed properties for discrimination

### MCP tools (`roots/aspen/server.py`)

| Tool | Description | Status |
|------|-------------|--------|
| `CreatePlan` | Generate plan from chat history or intent via Bedrock | Implemented |
| `ModifyPlan` | Refine an existing plan | Stub (`CAPABILITY_UNAVAILABLE`) |
| `ExecutePlan` | Queue plan for immediate execution via scheduler | Implemented (stub — awaits scheduler `upstream#137`) |
| `SchedulePlan` | Validate cron expression, return schedule metadata | Implemented (validates only) |

### Infrastructure

- Helm templates for deployment (hot reload enabled)
- HTTPRoute for gateway routing (`/roots/aspen/*`)
- Server registration with xylem (tools discoverable via tool search)
- Configuration via `ROOTS_ASPEN_*` environment variables
- `strands-agents` for Bedrock structured output

### Plan persistence

Plans are stored as workspace objects with a **plan dimension**. The plan dimension is what distinguishes a plan from a dataset — it only appears on plan objects, never on data-producing datasets.

| Object type | `mime_type` | Dimensions | How they're linked |
|-------------|-------------|------------|-------------------|
| **Plan** | `application/vnd.fangorn.plan+json` | `plan` (+ optional `spatial`, `temporal` for scope) | — |
| **Dataset produced by plan** | `application/vnd.apache.parquet` | `spatial`, `temporal` (as applicable) | `provenance.parent_ids → [plan-id]` |

The `mime_type` describes the serialization format of the blob (plan JSON vs parquet). The plan dimension describes the semantic capability (DAG structure, scheduling, tool names). These are orthogonal concerns.

Plan JSON blobs are written to S3 via `BlobStorage` (`roots/common/storage/blob.py`) — a dedicated storage type for unstructured content, separate from `DatasetStorage` (parquet) and `IcebergStorage` (tables).

| Field | Value |
|-------|-------|
| `mime_type` | `application/vnd.fangorn.plan+json` |
| `structure` | `UNSTRUCTURED` |
| `status` | `COMPLETE` |
| `dimensions.plan` | `PlanInfo(node_count, edge_count, output_node, tool_names, cron_schedule, ...)` |
| Annotations | `type=plan`, `tag=<value>` (per tag), `schedule:cron`, `schedule:timezone`, `schedule:enabled` |
| S3 path | `s3://{bucket}/{prefix}/{workspace_id}/roots-aspen/{plan_id}.json` |

### Tests

| Layer | Location | Coverage |
|-------|----------|----------|
| Unit (heartwood) | `src/heartwood/tests/models/test_plan.py` | Plan creation, WorkspaceObject conversion, annotations, serialization |
| Unit (roots) | `src/roots/tests/aspen/test_models.py` | Model validation, DAG structure, edge cases |
| Unit (config) | `src/roots/tests/aspen/test_config.py` | Config defaults, env overrides, validation |
| Integration (canary) | `packages/tests/integration/canary/test_integrations.py` | MCP endpoint health check |
| Integration (component) | `packages/tests/integration/components/roots/aspen/test_plan_catalogue.py` | Tool registration, MCP session |
| Integration (LLM) | Same file, `@pytest.mark.llm` | CreatePlan from intent, catalogue round-trip, retrieval by ID |

---

## Implementation status

### Phase 1: Execution models -- completed (`!48`, `!74`)

Execution tracking models shipped in heartwood and entmoot:

- `ExecutionStatus` -- PENDING, RUNNING, COMPLETE, FAILED, CANCELLED (+ QUEUED, CANCELLING in `upstream!86`)
- `NodeStatus` -- PENDING, READY, RUNNING, COMPLETE, FAILED, SKIPPED
- `ExecutionNode` -- resolved parameters, status, output, timing
- `Execution` -- full execution record with DAG state

### Phase 2: ModifyPlan -- completed (`!71`)

Plan modification via Bedrock, with Iceberg-aware storage:

1. Fetch existing plan from xylem via Iceberg-aware read
2. Call Bedrock with plan JSON + modification instructions
3. Overwrite in-place using Iceberg snapshot versioning
4. `Mutable` field marker on `PlanInfo` schedule fields (`cron_schedule`, `schedule_timezone`, `schedule_enabled`)

### Phase 3: Parameter resolution -- completed (`!74`)

Resolution logic implemented in `PlanExecutor`:

| Resolution | Logic |
|------------|-------|
| `STATIC` | Use value directly from plan |
| `COMPUTED` | Evaluate expression at runtime (e.g., `now - 7d`) |
| `DERIVED` | Extract from upstream node output via accessor path |

### Phase 4: Execution engine -- completed (`!74`)

`PlanExecutor` in entmoot with unified `run(request, buffer)` contract (`upstream#131`):

1. Initialize execution from plan with pending nodes
2. Topological sort to determine execution order
3. Resolve parameters for ready nodes
4. Invoke tools via xylem gateway with `asyncio.Semaphore` for `max_parallel` concurrency
5. Propagate outputs to downstream nodes via edges
6. Update status and persist execution state via `EventPersistence`
7. Handle failures with skip propagation

### Phase 5: Annotation mutation -- completed (`!71`)

Unified mutable/immutable PATCH for dimensions and annotations (`upstream#136`):

1. `PATCH /datasets/{id}/dimensions` -- typed mutable field updates
2. `PATCH /datasets/{id}/annotations` -- annotation list updates
3. `SchedulePlan` updates plan dimension directly (mutable `schedule_enabled`, `cron_schedule`, `schedule_timezone`)
4. Plans queryable by dimension filters (e.g., `dimensions.plan.schedule_enabled=true`)

### Phase 6: Scheduler infrastructure -- planned (`#137`)

See [scheduling and alerts design](aspen-scheduling-and-alerts.md) for the full proposal:

1. Stateless K8s CronJob polling xylem for due plans
2. Evaluate cron expressions against current time
3. Submit via unified execution API (`POST /executions`) with service identity
4. Idempotency via Valkey sorted set ledger

### Phase 7: Caching -- planned

Implement execution caching to avoid redundant tool calls:

1. Hash resolved parameters per node
2. Check cache against execution history
3. Reuse output on cache hit, mark `cache_hit: true`

---

## Tool schemas

### CreatePlan

```json
{
  "chat_history": "list[dict] (preferred) - Conversation history with tool calls",
  "intent": "string (alternative) - Natural language goal description",
  "cron_schedule": "string (optional) - Cron expression override"
}
```

**Returns:** DATASET-labeled WorkspaceObject with plan dimension and annotations.

### ExecutePlan

```json
{
  "plan_id": "string (required) - Plan ID to execute",
  "wait_for_completion": "bool (default: true) - Block until execution completes (polls every 3s, max 5min)"
}
```

**Returns:** When `wait_for_completion=true` (default), blocks and returns the final execution result. When `false`, returns immediately with `execution_id`, `plan_id`, `status: queued`.

### SchedulePlan

```json
{
  "plan_id": "string (required) - Plan ID to schedule",
  "cron_schedule": "string (required) - 5-field cron expression",
  "schedule_timezone": "string (default: UTC) - IANA timezone"
}
```

**Returns:** Validated schedule metadata. Will update annotations directly when `upstream#136` lands.

---

## Data flow example

```
Chat History:
  User: "Find tankers in the Gulf of Aden"
  Assistant: [calls roots-esri_GetFeatures with bbox, type=Tanker]
  User: "Get their tracks for the past week"
  Assistant: [calls roots-esri_GetFeatures with mmsi_list, start/end dates]
  User: "Save this as a plan"

CreatePlan (chat_history mode):
  1. Serialize chat history, search for known tool names via xylem
  2. Match roots-esri_GetFeatures
  3. Call Bedrock with chat + matched tools → PlanContent
  4. PlanContent.to_plan() → Plan with system fields
  5. BlobStorage.write() → plan JSON blob persisted to S3
  6. Plan.to_workspace_object(location=s3_uri) → WorkspaceObject with plan dimension
  7. Return DATASET-labeled response → gateway registers in catalogue

Generated Plan:
  nodes:
    - GetVessels: bbox=STATIC, type=STATIC
    - GetTracks: mmsi_list=DERIVED, start=COMPUTED("now-7d"), end=COMPUTED("now")
  edges:
    - GetVessels → GetTracks (mmsi_list)
  output_node: GetTracks
```

---

## Open questions

1. ~~LLM for plan generation?~~ **Resolved:** Yes, Bedrock via Strands structured output.
2. ~~Execution model~~ **Resolved:** Unified execution API (`upstream!86`) -- both immediate and cron execution submit via `POST /executions`. See [scheduling and alerts design](aspen-scheduling-and-alerts.md).
3. **Partial execution** — support starting from a specific node for debugging?
4. **Versioning strategy** — copy-on-write via `provenance.parent_ids` linking plan versions.
5. ~~Scheduling~~ **Resolved:** Built-in cron via annotations + future scheduler service (`upstream#137`).

---

## References

- `src/heartwood/heartwood/models/aspen/plan.py`
- `src/heartwood/heartwood/models/dimensions/plan.py`
- `src/roots/roots/common/storage/blob.py`
- `src/roots/roots/aspen/server.py`
- `src/roots/roots/aspen/prompts.py`
- Component tests: `packages/tests/integration/components/roots/aspen/` (removed with roots-aspen)
- `packages/tests/integration/capabilities/test_plan_lifecycle.py`
