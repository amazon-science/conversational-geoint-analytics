# SEADS — capability authoring and stewardship

> **Status:** Superseded by [AutoML as a chat skill](../q3/automl-skill.md)
> **Component:** Entmoot, Roots, Xylem, Warden
> **Last updated:** May 12, 2026
>
> **Superseded by [AutoML as a chat skill](../q3/automl-skill.md).** Kept as the
> historical record of the design that shipped; read nothing below as current.
> What survived: capabilities as callable MCP tools, the `roots-mlops` /
> `roots-kserve` / `roots-capabilities` servers, MLflow, KServe. What did not: the
> SEADS execution mode, its lead-plus-role-workers topology, its suspend/resume
> mechanism, and its build viewport. A capability build is now an ordinary chat
> turn in which the agent activates the `automl` skill.

SEADS is the half of Fangorn that turns an analyst's ML-shaped question
into a long-lived, invokable capability — and then keeps that
capability healthy without the analyst rebuilding it.

This doc describes what SEADS is once the end-state lands. Delivery is
phased; current progress and the phase boundary live in the
[delivery appendix](#delivery-appendix) at the end.

## Shape of the system

```text
analyst intent
   ↓
  SEADS build (code-writing agent, workspace-scoped tools)
   ├─ writes training code → Argo → MLflow → KServe endpoint
   └─ registers the endpoint with roots-capabilities → MCP tool surfaced
      in Xylem as roots-capabilities_<name>
   ↓
  invokable capability
   ├─ appears in the authoring workspace's tool menu (workspace-scoped
      via the mcp_tools.workspace_id column)
   ├─ subject to Warden resource permissions (read/execute/write/manage)
   └─ shareable across workspaces via explicit grant
   ↓
  steward (Aspen plan, scheduled)
   ├─ watches: drift, freshness, errors
   ├─ retrains: submits a new SEADS build, compares to incumbent
   ├─ promotes / rolls back: MLflow stage transitions, KServe traffic
   └─ reports: structured results into workspace memory
```

Two agent-facing primitives drive the build side; everything else is
either agent-observable state (MLflow, endpoints) or the Aspen plan
substrate on the steward side.

## The commitments

Each commitment is what makes SEADS an *automated data scientist*
rather than a templated pipeline tool.

### The agent owns the training code

No pipeline templates. No server-side model factory. The agent writes
a Python training script that calls `mlflow.autolog`, logs a model
with an explicit signature, and prints `run_id=<...>` so the
`TrainAndDeploy` tool can fetch `fangorn.*` MLflow tags and propagate
them to KServe annotations. Four write primitives span the capability
lifecycle:

- **`ml.train_and_deploy(code, *, capability_name, dataset_id, resources?, framework?)`** —
  submit the agent-written code, wait for Argo, deploy to KServe.
  `capability_name` is the single handle from which every structural
  identifier (KServe ISVC, MLflow experiment, registered-model name)
  deterministically derives. Retraining under the same
  `capability_name` overwrites the endpoint in place.
- **`ml.register_endpoint(deployment, *, description, instructions, input_schema?)`** —
  register the deployed endpoint as an MCP tool
  `roots-capabilities_{capability_name}`. The server runs a
  register-time smoke test (one predict call with a synthesized
  sample); if KServe rejects it, registration fails loudly instead of
  shipping a broken capability.
- **`ml.delete_capability(name)`** — tear down the MCP tool
  registration (leaves the KServe endpoint intact; use
  `ml.endpoints()` + server-side `DeleteEndpoint` to free serving).
- **`ml.invoke_capability(name, payload)`** — call a registered
  capability for register-time smoke tests and post-registration
  holdout evaluation. Big-batch scoring belongs in Spark via Aspen,
  following the capability's `instructions`.

The agent never calls `ml.deploy` directly; every SEADS build goes
through `train_and_deploy` so deployments always carry fresh training
provenance. Redeploys of already-registered versions are the
steward's job (drift retrain, rollback); the `roots-mlops`
`DeployRegisteredModel` tool exists for that path but isn't surfaced
in the agent's `ml.*` namespace.

Read-only MLflow accessors (`ml.experiments`, `ml.experiment`,
`ml.runs`, `ml.run`, `ml.models`, `ml.model`) plus
`ml.endpoints()` and `ml.job_status(job_id)` let the agent see what
already exists before training something new and follow a running
training job.

### Capabilities are MCP tools

A SEADS build's terminal act is **registering** the endpoint with a
description, instructions, and input / output schemas. The
`roots-capabilities` server materialises the registration as an MCP
tool named `roots-capabilities_{name}` whose handler is a thin HTTP
call to the KServe predictor. The tool surfaces through Xylem's
gateway in the authoring workspace's tool menu immediately — scoped
so it's visible only to callers in that workspace (see below).

There is no separate "capability invocation" surface. If you have the
tool, you call it like any other MCP tool. The input shape is
SageMaker-style: features in, predictions out — no dataset IDs at the
invocation boundary.

### The three-part caller contract

A capability advertises three things, and together they are enough for
any Fangorn-aware consumer — realtime chat agent, Aspen plan author,
or the future steward — to use it correctly:

1. **`input_schema`** — the *shape* of the payload. JSON Schema derived
   from the MLflow signature; per-field `description` strings the agent
   adds during registration.
2. **`dataset_ids`** — *which workspace objects supplied the training
   data*. A caller resolves them through `workspace.datasets()` to get
   schemas, S3 locations, and provenance.
3. **`instructions`** — the *bridge* between the two: how to get from
   the registered datasets to a valid payload.

`instructions` stays plain text — no separate structured field — but
follows a canonical H2-markdown convention so parsing is trivial.
Four required sections:

- `## Data sources` — which dataset column feeds which feature.
- `## Preprocessing` — per-feature transforms (NULL handling, encoding,
  scaling). Declarative enough that a Spark job author can translate
  each line to a DataFrame op and a chat agent can translate each line
  to a DuckDB expression.
- `## Invocation` — realtime-first vs. batch-first, row-level vs. batch
  concerns, Spark UDF pattern suggestion for batch.
- `## Caveats` — training window, input-value expectations, known
  failure modes.

This structure is deliberately readable-as-text: a human scanning the
capability tool description sees exactly what they need. It's also
deliberately parseable: `CapabilityInfo.instructions_sections` returns
a dict keyed by heading, so Aspen plans can extract the `Preprocessing`
block to drive Spark SQL generation without regex-wrangling free-form
text.

The registration handler emits a soft warning (in the response payload)
if any canonical section is missing — nudging agents toward the
structure without blocking shipment. A sloppy capability still lives in
the catalogue; it just registers with `instruction_warnings` attached,
which the building agent sees and can fix on the next iteration.

Why not a separate `PreprocessingRecipe` field? Preprocessing must
bridge two execution substrates that a single serialized recipe can't
capture: a sklearn `Pipeline` optimized for row-by-row scoring doesn't
translate cleanly to Spark's DataFrame model, and vice versa.
Plain-text instructions inside a known section structure let each
consumer emit the right execution for its substrate.

### Workspace isolation is structural

Capabilities are intrinsically workspace-specific: `ws1`'s
`predict_trajectory` is a materially different tool from `ws2`'s
`predict_trajectory`. The `mcp_tools` registry carries a nullable
`workspace_id` column; `NULL` means globally visible (every roots
server outside of capabilities leaves it `NULL`), a populated value
means visible only to callers in that workspace. Xylem's `list_tools`
MCP response filters by `RequestContext.workspace_id`, and its
`invoke_tool` path fails closed with `WORKSPACE_ACCESS_DENIED` —
**before** opening the connector session — when the scopes don't
match.

On the MLflow side, every experiment and registered model is
prefixed with `{workspace_id}/` or `{workspace_id}__`; read paths
enforce the prefix. That's belt-and-suspenders over the tool
registry check, and it survives into MR4 / MR5 where the steward
needs lineage queries that span model versions but not workspaces.

### Warden gates cross-workspace use

`capability` is a Tier 2 Warden resource type, alongside `dataset`,
`workflow`, `model`, `server`. The existing four-action framework
covers every SEADS operation:

| SEADS operation | Action | Resource |
|---|---|---|
| Browse the capability registry | `read` | `capability` (workspace-scoped) |
| Invoke a deployed capability | `execute` | specific `capability` ID |
| Create / deploy a capability | `write` (composed with tool grants on the referenced tools) | `capability` + tool grants |
| Lifecycle mutation (stage transitions, retirement) | `manage` | `capability` |
| Define a new topology | `platform_admin` | platform-level |

No new action types. No SEADS-specific authz surface. Cross-workspace
invocation requires an explicit `execute` grant or a
`GraphAccessPolicy` permitting it.

#### Persona-to-role mapping

Personas map onto Fangorn's existing workspace roles (`viewer`,
`member`, `owner`) plus one new **platform-scoped** realm role for ML
power users:

| Persona | Role | Scope | SEADS capability |
|---|---|---|---|
| Analyst | `viewer` | Workspace | Browse registry, see deployed capabilities |
| Power user | `member` | Workspace | Build + invoke capabilities within their tool grants |
| Workspace admin | `owner` | Workspace | `member` actions + capability lifecycle management |
| **ML Engineer** | `platform_mleng` *(new)* | **Platform (Keycloak realm role)** | Inherits workspace membership; carries default tool grants on ML/training servers (KServe, MLflow, training orchestrators) that follow the principal across workspaces |
| Platform admin | `platform_admin` | Platform realm role | Define topologies, register servers |

**Why `platform_mleng` is platform-scoped.** It's a property of the
*person* ("this principal is an ML engineer"), the same way
`platform_admin` is. ML tool grants should travel with the principal
across any workspace they work in; they shouldn't need to be
re-granted per workspace. This matches Warden's existing realm-role
pattern and leaves workspace roles unchanged.

**What the role actually does.** `platform_mleng` does not expand
Warden's action set — no new actions on top of `member`. Its entire
power is on the **tool-grant side**: members with `platform_mleng`
get default grants to the ML/training tool surface that standard
members don't. A principal still needs `member`-or-better workspace
membership to do anything; the realm role just extends *which tools*
they can invoke while there.

This composes cleanly with the rest of the design:

- **Tool-grant intersection on build.** A user can only `write` a
  capability whose topology references tools they already have grants
  for. Falls out of composing two Tier 2 evaluations.
- **Cross-workspace visibility** (observing another team's
  capabilities) is a `GraphAccessPolicy` over the workspace graph —
  not a SEADS-specific mechanism.
- **No `RequestContext` changes.** Existing `require_scope` +
  workspace-scoped resource-permission evaluation covers it.

**Governance decisions carried over from design spike:**

1. **No approval workflow** for capability creation — self-serve,
   with budgets providing economic backpressure.
2. **Quotas / rate limiting** will live in Tier 3 ABAC conditions
   via per-principal budgets (separate follow-up design).
3. Topology authoring stays `platform_admin`-only; `platform_mleng`
   does not gain topology-authoring authority.

### The steward is an Aspen plan

Model maintenance — promotion, scheduled retraining, drift detection,
rollback — is not a new executor. It's an Aspen plan:

- **Periodic execution** via the Aspen scheduler.
- **Reasoning over observations** via `REASONING` nodes ("is this
  drift significant?").
- **Tool dispatch** via `TOOL` nodes (`transition_model_version_stage`,
  `create_cron_workflow`, KServe traffic-split re-adds).
- **Retry, failure handling, parameter flow, auth propagation** —
  inherited from `PlanExecutor`.

The plumbing the steward needs (`transition_model_version_stage`, the
Argo cron methods) lives in the tool surface from day one, marked as
steward plumbing, so there's no scramble when steward plans ship.

See [SEADS steward](./seads-steward.md) for the full argument on why
it's a plan, not an executor.

## What this replaces

The previous SEADS surface was 18 pipeline-template tools backed by
five service classes (`PipelineService`, `ServingService`,
`RegistryService`, `TuningService`, `ExperimentService`) plus domain
models for pipeline and tuning specs. All of it is gone. The agent
writes code; the gateway hands the code to Argo; MLflow and KServe do
what they do. The service layer that tried to abstract ML into opaque
templates was the thing holding the agent back.

## Structural consequences

### `WorkspaceObject` is the catalogue anchor

A trained capability is a `WorkspaceObject` with multiple dimensions:

- `ModelInfo` — framework, registered model name, MLflow run_id,
  experiment_id, schemas, metrics. Structural identifiers are
  queryable through Xylem JSONB; schemas and metrics are sourced on
  demand from MLflow.
- `CapabilityInfo` — endpoint name, description, instructions, input /
  output schemas, associated capability MCP tool name.
- Optional `SpatialInfo` / `TemporalInfo` describing the model's
  training or output space.

Correlation works on two axes:

- **Lineage (same axis).** Two `ModelInfo` instances correlate when
  they share a `registered_model_name` — so "show me every run of
  the ship-type classifier" walks the catalogue and picks up every
  retraining, each catalogued as its own `WorkspaceObject`.
  `CapabilityInfo.overlaps` mirrors this pattern on the capability's
  registered `name`, so "show me every version of
  `classify_ship_type`" walks the re-registration chain the same way.
- **Reach (cross axis).** A model's spatial or temporal reach is
  carried by companion dimensions: a model trained over California
  has a `SpatialInfo` with that extent, and a spatial query over the
  Bay Area overlaps via `SpatialInfo.overlaps`. `ModelInfo` stays
  domain-agnostic.

Same catalogue, same query surface, same Xylem iceberg tooling. A
capability and a dataset are queried the same way.

### Timeouts are one knob, not two

Training takes minutes, not seconds. The Entmoot → Xylem HTTP timeout
is derived from the gateway's own MCP invocation timeout plus a
roundtrip buffer; both sides are configured from a single
`tool_invocation_timeout` with the gateway timing out first so callers
see a structured `ToolTimeoutError` instead of an httpx read timeout.

A later `SubmitTraining` + `TrainingJob`-handle split will dissolve the
long hold entirely (deferred out of MR2 — worker-handoff work that
fits more naturally alongside the steward); until then, the single
timeout knob is the whole story.

### SEADS executor still owns the build loop

The code-writing agent runs in the CEDAR sandbox but is managed by the
SEADS executor, which owns:

- Topology selection (`single-ml` today; `reflection-ml` planned).
- Endpoint observation (scoped to `TrainAndDeploy` tool returns so
  pre-existing endpoints aren't mistaken for the build's output).
- Structured-output extraction of the build result
  (`SEADSBuildOutput` with `model_ref`, `endpoint_ref`,
  `capability_ref`).
- Cleanup of stale partial endpoints.

The executor is the thing that stops the build cleanly whether it
succeeds, fails, or is cancelled mid-stream.

## What an analyst actually does

1. Opens a SEADS build. Says "I want a capability that predicts
   wildfire risk from weather + land-cover tiles."
2. SEADS picks the `single-ml` topology and writes the training code.
3. Training runs in Argo. MLflow shows the run with metrics,
   classification report, signature.
4. KServe deploys the registered model. The endpoint is named
   `mlops-serve-{capability_name}` (kebab-cased, max 39 chars — the
   `capability_name` the agent passed in). Re-training under the same
   `capability_name` overwrites the ISVC in place.
5. SEADS registers the capability. `roots-capabilities` persists the
   row, materialises the MCP tool `roots-capabilities_wildfire_risk`,
   and prompts Xylem to re-introspect — the tool is workspace-scoped
   so only callers in this workspace see it in `list_tools`.
6. Analyst invokes `roots-capabilities_wildfire_risk(tile_id=…)`
   in their next conversation. Same tool menu, same reference
   resolution, same result flow as any other MCP tool.
7. The steward plan for this workspace picks up the new capability on
   its next scheduled run, adds it to its watch list, and starts
   evaluating drift on a cadence.

The analyst never writes YAML and never picks a pipeline template.

---

## Delivery appendix

The end-state above is delivered in phases. Each phase ships something
usable on its own; no phase leaves a "you'll see the value next time"
debt.

| Phase | Focus | State |
|---|---|---|
| **P1 — MLOps cleanup** | 2 primitives replace 18 pipeline tools; MLflow workspace isolation; DS-grade training template | In flight (`upstream!92` on `feat/seads_improvements`) |
| **P2 — Capabilities become invokable** | `roots-capabilities` MCP server owning `RegisterCapability` / `DeleteCapability` + dynamic per-capability tools; `CapabilityInfo` dimension; `workspace_id` column on `mcp_tools` with discovery filter + fail-closed invocation guard; `train_and_deploy` returns MLflow-derived JSON schemas. Tool names stay `roots-capabilities_{name}` (the column carries workspace scope) rather than double-prefixing into `roots-capabilities_capability_{workspace}_{name}` — the latter mangles the LLM's tool menu and fights the naming convention every other roots server follows. The `SubmitTraining` + `TrainingJob`-handle split for long-running training was deferred to a follow-up; MR2's `train_and_deploy` stays synchronous behind the `tool_invocation_timeout` knob. SageMaker-style transport kinds (`tabular`, `tensor`, `text`, `bytes`) sit behind a `CapabilityKind` enum + `CapabilityTransport` registry so the smoke test and invocation handler stay framework-agnostic; training-time column order is pinned in an `x-fangorn-feature-order` JSON Schema extension to survive PostgreSQL JSONB key normalisation. | Shipped |
| **P3 — Templates and a second topology** | Template library under `cedar/sdk/templates/`, `reflection-ml` topology, framework-agnostic recipes | Queued |
| **P4 — Capability as a Warden resource** | `capability` as Tier 2 resource type; `platform_mleng` realm role; tool-grant intersection on build | Parallelizable with P3 |
| **P5 — Steward plans** | Aspen plan template for promotion, retraining, drift, rollback; KServe canary re-add as needed | After P4 |

Dependencies are linear across P1 → P2 → P5. P3 and P4 can run in
parallel once P2 is done. Aspen's scheduler is independent and lands
outside this sequence.

### Deferred past P5

Tracked so they aren't forgotten:

- LLM-driven topology coordinator (when topology count ≥ 5).
- Iceberg topology catalogue (per-workspace topology customization).
- Auto-registration of Aspen plans as tools (after usage stabilizes).
- Distributed batch scoring primitive (lives in the orchestration
  layer, not SEADS).
- Cross-workspace fleet analysis (steward in-process state for
  workspaces-of-workspaces).

## Related documentation

- [SEADS steward](./seads-steward.md) — why model maintenance is an
  Aspen plan, not a new executor.
- [Aspen plan execution](./aspen-plan-execution.md) — the execution
  substrate the steward runs on.
- [Warden authorization enforcement](../q1/warden-authorization-enforcement.md)
  — the resource / action framework capabilities plug into.
- Warden workspace graph — cross-
  workspace capability reach.
- [Autonomous platform evolution](./autonomous-platform-evolution.md)
  — broader framing: SEADS as the continuous-model-refinement half of
  the platform's self-improvement loop.
