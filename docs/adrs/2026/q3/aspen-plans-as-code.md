# Aspen plans-as-code (flat scripts)

> **Status:** Shipped (`upstream!431`, merged 2026-08-07) — partly superseded by
> [scripts-alerts-to-entmoot](./scripts-alerts-to-entmoot.md): the flat-script
> model stands, but the rows moved out of `xylem.scripts` into `entmoot.scripts`
> **Component:** Xylem, Entmoot, Roots (Aspen), Heartwood, UI
> **Author:** Platform Team
> **Created:** 2026-08-06
> **Issues:** `upstream#700`, `upstream#699` · **Follow-ups:** `upstream#780`, `upstream#776`, `upstream#777`, `upstream#778`, `upstream#784`, `upstream#792`, `upstream#706` · **Related:** `upstream!438` (alerts)
>
> **Partly superseded by [scripts-alerts-to-entmoot](./scripts-alerts-to-entmoot.md).**
> The flat-script model below still holds; what changed is *where it lives*. Read
> `xylem.scripts` as `entmoot.scripts` throughout, and treat the `roots-aspen`
> tool rows as in-process handlers — that server was deleted. The `#777` and
> `#784` review outcomes in §4 are partly resolved there.

## 1. What we are doing right now

A script is now a **flat row** — metadata plus a Python body plus an optional cron — in a dedicated `xylem.scripts` table, replacing the DAG-plan model that serialized a `Plan` to S3/Iceberg and registered it in the dataset catalogue. The agent authors and verifies code in the chat sandbox, then persists that same code verbatim via `SaveScript`; there is no separate plan-generation step, so what runs on a schedule is exactly what was proven interactively.

**Why now.** The old model had three defects that were structural rather than incidental, and all three were being paid on every run:

1. Plans lived in the dataset catalogue, so authoring polluted the analyst's data namespace and scheduler discovery meant a full catalogue scan (`upstream#699`, `upstream#700`).
2. A generated DAG was not the artifact the agent had verified — generation sat between "this code worked in chat" and "this runs at 3am", so the scheduled thing could differ from the proven thing.
3. Authoring was a create/execute/delete trial loop with no validation path (`upstream#706`), which cost ~45-60s per iteration and left orphaned artifacts.

**How we are measuring it.** Three gates, all live rather than asserted:

| Signal | Measurement | Result |
|---|---|---|
| Behaviour under adversarial use | `scripts_adversarial` eval dataset — 11 trap scenarios, live cluster, LLM judge | 100%, mean 4.45 (from 73% before four product fixes) |
| End-to-end correctness | `capabilities/aspen/` integration suites against a real review cluster, including a real 60s CronJob tick | green |
| Regression surface | 1743 entmoot + 3276 xylem/roots/heartwood unit tests | green |

The eval number is the one that governs: it is measured against a live cluster with a real LLM, so it reflects whether an agent can actually author, run, schedule, and repair a script — not whether the code paths are reachable.

## 2. What we plan to do next, and how we will measure it

The near-term work is about making scripts safe to **accumulate**, not adding authoring surface. The ordering below is deliberate: the safety items gate volume, and volume is what a schedulable primitive produces by design.

| # | Item | Measurement of done |
|---|---|---|
| 1 | **`upstream!438`** — alerts as declared state | Alert state is a column the UI reads directly; no dataset is written per evaluation (today: one per evaluation) |
| 2 | **`upstream#776`** — self-DDOS limits | A 5-minute cron on a 20-minute script never has two runs in flight; a workspace cannot exceed its scheduled-script cap |
| 3 | **`upstream#777`** — script health + SDK version gating | "Is script X failing every night?" answerable without knowing an execution id; a script authored against a removed verb is identifiable before it fires |
| 4 | **`upstream#780`** — script-invokes-script spike | A written recommendation on recursion, depth/fan-out bounds, sync-vs-async, scope inheritance, failure attribution |
| 5 | **`upstream#778`** — scheduler scopes at the gateway | Either writes are genuinely limited at the gateway, or the constant no longer implies a guarantee we lack |
| 6 | **`upstream#706`** — validate without executing | A malformed script is rejected with an actionable message and leaves no artifact |
| 7 | **`upstream#772`, `upstream#773`** — scheduler operability | Scheduler traces present in Tempo; IRSA trust names the dedicated ServiceAccounts |

## 3. End-state design

**For scripts.** A script becomes the unit of repeatable analysis: authored conversationally, stored flat, versioned, schedulable, shareable, and invocable by both a human and an agent. Two properties are load-bearing at that end state and only partially built today.

*Versioning and compatibility.* This is the concern Mike raised in review, and it is the sharpest one: once scripts are schedulable, the platform commits to running yesterday's code tomorrow. A script that called `analytics.preview(...)` keeps firing on a cron long after that verb is removed, and the only symptom is a 3am failure nobody watches. Three distinct versions are involved and must not be conflated:

- **script content version** (`Script.version`) — increments when the body is edited;
- **SDK surface version** (`provenance.sdk_version`) — the sandbox API the code was authored against, stamped at save time;
- **service API versions** — xylem's REST contract and entmoot's execution contract, which evolve independently of each other.

Today only the first two exist, and nothing *consumes* either. The end state needs the scheduler to refuse or quarantine a script whose SDK version is incompatible rather than letting it fail opaquely, and a stated compatibility window **per axis** — a stored script is affected by all three, so "how many majors back still runs?" needs one answer each, not one overall. Review also argued the SDK constant should not live in heartwood, on the grounds that xylem and entmoot will each need their own evolving versions: that is a real requirement about the *third* row, which does not exist yet, and is separate from where the sandbox-SDK constant belongs today (see §4). All of this is tracked in `upstream#777`.

*Composition.* Scripts calling scripts is the natural shape of analytical work — a daily brief that invokes three narrower scripts beats one that duplicates their bodies. It is withheld today only because nothing guards recursion (`upstream#780`).

**Platform-wide.** The same primitive generalizes: a durable, versioned, user-authored code artifact that the platform executes on the user's behalf under a delegated grant. Alerts are the first consumer (`upstream!438` — a script declares its own state rather than a server re-deriving it), and SEADS model-training is the obvious second, which is why the unused SEADS template viewport was removed rather than maintained in parallel. The end state is one execution and one authorization path for all of them, not a per-feature pipeline: a script id on a Valkey stream, a worker that claims it, and a grant that scopes it.

## 4. Most seriously impacted parts of the codebase

| Area | Impact |
|---|---|
| `xylem.scripts` table + `PostgresScriptStore` | New durable store and the system of record. Replaces plan-as-dataset entirely; `list()` ordering (`last_run_at DESC NULLS LAST, name ASC`) is the viewport contract |
| `entmoot` script executor + worker | New `job_type="script"` branch; the executor runs the body in the sandbox and harvests output datasets from the call log |
| `entmoot` scheduler | Discovery becomes an indexed `WHERE schedule_enabled` query; adds an atomic Valkey `zadd(nx=True)` idempotency ledger claimed **before** enqueue |
| Warden delegation grants | `delegation_grants` gains `resource_type`/`resource_id` so a scheduled grant authorizes exactly one script; resource-less grants from before the cutover are revoked rather than carried forward |
| Sandbox SDK invoker | `SCRIPT_DENIED_TOOL_PATTERNS` enforced at the single chokepoint every call funnels through, so the generic `tools.call` bridge cannot route around it |
| `roots-aspen` tools | Plan verbs replaced by Save/Execute/Schedule/Unschedule/Delete/List/GetScript |
| UI scripts viewport | Pure renderer — ordering, next-run computation, and schedule state are all server-authoritative |
| Alerts subsystem | Not changed here, but its rework (`upstream!438`) is only coherent once scripts hold the rows and can declare their own state |

**Review outcomes, recorded rather than lost.** Three came out of review; one was resolved in this MR, two are deferred to their own tickets:

1. *One sandbox for both paths* (**`upstream#792`**, resolved here). This MR originally shipped a script-only process sandbox (spawned child, hard kill, rlimits, credential wipe, import audit) while chat's `execute_python` stayed in-process — which meant the *interactive* path an agent drives every turn was the less contained one. Review rejected shipping a divergent, script-only lifecycle: a saved script is a persisted `execute_python` cell, so its execution semantics must not fork on whether the code was typed or loaded from a row. The process executor was removed and scripts now use the same in-process sandbox as chat, with the same enforcement boundary (`SCRIPT_DENIED_TOOL_PATTERNS` at the invoker plus the run-level timeout). Rebuilding process isolation *once, for both paths* — so hard kill, rlimits, and credential wipe apply uniformly before scheduled scripts run production workloads — is `upstream#792`.
2. *Script dispatch* (**`upstream#784`**). The position raised in review is that script runs should not create a sandbox in the executor — ids should go onto the Valkey executor for sandbox workers to pick up. The submission half already works that way (the scheduler enqueues a `ScriptJobPayload` carrying only `script_id`, claims it atomically, and a worker routes on `job_type="script"`); what is at issue is the executor's in-process `ThreadPoolExecutor(max_workers=1)`, which exists because the sandbox's relay is synchronous while the SDK invoker bridges tool calls back to the worker's event loop. Moving to a dedicated sandbox-worker fleet is a real simplification — it also decouples sandbox capacity from agent-orchestration capacity — and is *not* done here, because it touches the interactive path. `upstream#784` and `upstream#792` likely converge: a fleet of process-isolated sandboxes is the union.
3. *Version constants* (**`upstream#777`**, the placement half now resolved). `SANDBOX_SDK_VERSION` originally sat in heartwood because `roots` stamped it while `entmoot` owned the SDK namespaces, and roots has no dependency on entmoot — so heartwood was the only place the string could be authoritative rather than duplicated. The review objection was that a service's contract version does not belong in the shared foundation. Moving scripts into entmoot removed the constraint that forced it there: the stamping side and the SDK-owning side are now the same package, so the constant lives in `entmoot/infrastructure/sandbox/sdk_version.py`, beside the namespace registry whose surface it versions, and heartwood no longer carries it. What remains under `upstream#777` is the other half — per-service contracts that version against each other, and actually *consuming* the stamp (gating, health surfacing). xylem still does not participate at all: it no longer stores scripts.

## 5. Build plan and functionality per story

Each row is independently shippable and leaves the system in a usable state.

| Story | Ships | Functionality gained |
|---|---|---|
| **A — flat store + CRUD** (this MR) | `xylem.scripts`, `PostgresScriptStore`, `/scripts` REST, Save/Get/List/Delete tools | An agent can persist and retrieve the code it verified. Scripts leave the dataset catalogue |
| **B — execution** (this MR) | `job_type="script"`, `ScriptExecutor`, `$params` substitution, output-dataset harvesting | A stored script runs on demand and its outputs are observable |
| **C — scheduling** (this MR) | cron on the row, indexed discovery, resource-bound delegation grants, CAS idempotency ledger | A script runs unattended under a revocable, script-scoped grant |
| **D — viewport** (this MR) | Scripts list + detail, schedule controls, run history | A human can see, run, schedule, and delete scripts without the agent |
| **E — alerts on scripts** (`upstream!438`) | `alerts` SDK namespace, `xylem.alerts`, derived feed | A script declares its own state; monitoring stops needing a separate inference engine |
| **F — safety limits** (`upstream#776`) | Overlap guard, minimum interval, volume cap | Scheduled scripts can accumulate without self-DDOS |
| **G — health + gating** (`upstream#777`) | Failure aggregation per script, SDK version gate | A silently failing 3am script is findable; incompatible scripts are identified before they fire |
| **H — dry run** (`upstream#706`) | Side-effect-free validation | Authoring stops being create/execute/delete |
| **I — composition** (`upstream#780` → impl) | Guarded `scripts.invoke` | Scripts compose instead of duplicating each other's bodies |

A–D are this MR and are mutually dependent: the store without execution is inert, and execution without a scoped grant is not safely schedulable. E onward are independent of each other.
