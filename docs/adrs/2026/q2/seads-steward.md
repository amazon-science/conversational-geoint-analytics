# SEADS steward — model maintenance

> **Status:** Superseded by [AutoML as a chat skill](../q3/automl-skill.md)
>
> **Superseded by [AutoML as a chat skill](../q3/automl-skill.md).** Kept as the
> historical record; read nothing below as current. Two of its premises are gone:
> the DAG `PlanExecutor` and its REASONING nodes no longer exist (see
> [Aspen plans-as-code](../q3/aspen-plans-as-code.md)), and neither does the SEADS
> execution mode this complemented. The proposal's *shape* survives and is still
> the roadmap item — a steward is a scheduled script on the existing scheduler,
> with explicit code for the drift decision, over the retained MLflow/KServe
> primitives. No steward code exists.

Design document for the model-maintenance surface that complements
[SEADS — capability authoring and stewardship](./seads.md). The steward
is the thing that keeps capabilities healthy after they're built — it
watches, retrains, promotes, canaries, rolls back.

The recommendation here is a single concrete shape. The alternatives
are called out briefly so the reasoning is visible, but they're not
the proposal.

## The proposal in one sentence

**The steward is an Aspen plan.** It runs on a cron via the scheduler
[(`upstream#137`)](./aspen-plan-execution.md#phase-6-scheduler-infrastructure-planned-137),
executes through the existing [PlanExecutor](./aspen-plan-execution.md),
and uses the MLflow / Argo / KServe plumbing retained in MR 1
(`transition_model_version_stage`, `create_cron_workflow`, etc.) as
the primitives its nodes invoke.

No new executor. No new scheduler. No new service. The steward is a
user of systems that already exist or are on the imminent roadmap.

## Why this is the right shape

Three things align too well to ignore.

### 1. Aspen already runs scheduled LLM-reasoning workflows

That's `PlanExecutor`'s job description. Plans are DAGs of `TOOL` and
`REASONING` nodes, the latter running LLM inference inside the
executor against the same gateway SEADS uses. Cron scheduling is
uniformly handled by the `upstream#137` scheduler: plans with
`schedule:enabled=true` are scanned, evaluated against their cron
expression, and submitted as normal execution jobs.

Every property the steward needs is here:

- **Periodic execution** — `upstream#137` scheduler handles the cron.
- **Reasoning over observations** — `REASONING` nodes handle "is this
  drift significant?"
- **Tool dispatch** — `TOOL` nodes handle "retrain this capability,"
  "promote v3 to Production."
- **Retry, failure handling, parameter flow, auth propagation** —
  `PlanExecutor` already has all of these.

Building a new executor for the same shape is duplication.

### 2. The SEADS commitments already make this the answer

[SEADS — capability authoring and stewardship](./seads.md) commits
that scheduling is Aspen's job: if a capability should run on a cron
and materialize output, that's an Aspen plan invoking the capability
tool on schedule, not SEADS owning cron.

Maintenance is scheduled work over capabilities. Choosing a new
executor now would contradict a commitment we already made. The
steward is the commitment paying off.

### 3. Plans are inspectable, editable, and per-workspace by default

A steward that's an Aspen plan is:

- Visible in the workspace like any other plan — analysts can see what
  it does and when it runs.
- Editable without deploying code — change the policy, bump a
  threshold, add a capability to watch, via `ModifyPlan`.
- Composable — a workspace can have one steward plan or many (one per
  capability), with different cadences and thresholds.
- Version-controlled via the existing Iceberg snapshot mechanism Aspen
  plans use.

A resident executor would need to build each of these separately.

## What a steward plan looks like

Concrete example for a workspace with one anomaly-detection capability:

```text
Plan: steward-anomaly-detection
Schedule: 0 2 * * *        # 2 AM daily
Workspace: ws-42
Nodes:
  1. [TOOL]      ml.models()
                 → list registered models in workspace
  2. [TOOL]      ml.model(model_name="anomaly-detector")
                 → fetch versions and their run IDs
  3. [TOOL]      ml.predict(endpoint="capability_ws42_anomaly",
                            dataset_id="{recent_holdout}")
                 → score the last 24h of held-out traffic
  4. [TOOL]      analytics.summarize(dataset_id="{node_3.output}")
                 → compute metric over predictions
  5. [REASONING] "Given the baseline accuracy {baseline} and the
                 recent accuracy {node_4.accuracy}, decide: no_action,
                 retrain, or alert. Return one of these three."
  6. [TOOL]      conditional on {node_5.decision}:
                 - if retrain: ml.train_and_deploy(...)
                 - if alert:   warden.notify(...)
                 - if no_action: no-op
```

This is a vanilla Aspen plan. Every node type, parameter resolution,
and edge semantic already exists. The only new concept for the
steward is **which plumbing its TOOL nodes invoke** — and MR 1 keeps
all of that plumbing in tree.

## What MR 1 retained for the steward

Documented at the usage sites; grouped here for the planner:

| Primitive | Retained in MR 1 | Used for |
|---|---|---|
| `mlflow_client.transition_model_version_stage` | ✓ | Promotion, rollback |
| `argo_client.create_cron_workflow` | ✓ | Retraining schedules authored by the plan |
| `argo_client.get_cron_workflow` | ✓ | Observing cron-based retrains |
| `argo_client.delete_cron_workflow` | ✓ | Tearing down a schedule |
| `mlflow_client.list_registered_models` / `get_latest_versions` | ✓ | Discovering what to maintain |
| `ml.predict` / `ml.train_and_deploy` | ✓ | Evaluation + retraining from within a plan |

KServe canary (traffic splits / shadow deployment) was deleted in MR
1 and is **not** retained. When the steward needs A/B, that's a
separate MR to re-add the KServe-layer primitives — at which point
the plan's nodes call them like any other tool.

## What the steward does *not* need

Naming what's absent is part of the design:

- **No steward executor.** The work fits inside `PlanExecutor`.
- **No steward-specific scheduler.** The `upstream#137` scheduler handles all
  scheduled plans identically.
- **No steward service or dedicated pod.** Plans execute in the
  existing worker pool.
- **No dedicated data model.** Plans are `WorkspaceObject`s with the
  `PlanInfo` dimension; steward plans are just plans with particular
  node shapes.
- **No new auth surface.** The plan runs in its workspace's auth
  context; tools check workspace scoping as they already do. Under
  MR 4 the plan's author needs `write` on the target capabilities;
  invocation at tick time needs `execute`. Both are Tier 2
  `resource_permissions` — no steward-specific authz concepts.
- **No resident state.** Observations the steward needs across ticks
  (last retrain time, baseline metrics) live in MLflow tags / run
  metadata — already durable, already queryable through `ml.run()`.

## Open questions, answered

### "What about complex fleet-level policies that need state across ticks?"

Write a plan that reads state from MLflow tags and writes decisions
back to MLflow tags. The steward doesn't need in-process state
because MLflow is the system of record for every observation it
makes.

If this becomes genuinely hard — say, cross-workspace fleet analysis
over thousands of capabilities — that's a future concern. First-
principles, we haven't proven we need it.

### "What if drift detection needs per-second polling, not per-day?"

It doesn't. Drift is a per-day (or slower) concern. Alerts on realtime
degradation are a different system — Grafana + Prometheus — operating
on KServe metrics, outside the steward's shape.

### "What if a decision takes minutes to reason about (heavy RAG, etc.)?"

`REASONING` nodes call the same LLM executor SEADS uses. They block
the plan tick until they return, which is fine — ticks are hours
apart, not seconds. If a single tick genuinely needs to orchestrate
hundreds of reasoning calls, that's when we promote to a dedicated
executor. We haven't seen a case.

### "Why not a new executor anyway, for clarity?"

Because "reactive, scheduled orchestration with LLM reasoning" is
exactly what Aspen's plan + `PlanExecutor` + `upstream#137` scheduler are. A
"steward executor" would be a renamed copy.

The test: if in six months we find steward plans doing things no
other Aspen plan does, and the difference is structural not
domain-specific, we split. Until then, it's one system.

## MR sequencing

Not a near-term MR. Sequenced after the authz work that makes
capabilities a first-class Warden resource:

1. **MR 1** — MLOps cleanup (current branch, nearly done).
2. **MR 2** — Capabilities become real — agent-invokable tools.
3. **MR 3** — Templates + second topology — quality-of-life SEADS.
4. **MR 4** — Capability as a Warden resource. Introduces the
   permission model the steward needs: `execute` on capabilities,
   `platform_mleng` realm role, cross-workspace gating.
5. **MR 5 — Steward plan scaffolding.** One hand-authored plan for
   one workspace, proving the pattern end-to-end. No new executor,
   no new service — just a `CreatePlan` call that lands a maintenance
   plan in a workspace. Stresses the `upstream#137` scheduler and the retained
   MR 1 plumbing together for the first time, running under the MR 4
   permission model.
6. **MR 6+ (opportunistic)** — Plan-authoring helpers so users don't
   hand-write YAML; re-add KServe canary support if a steward plan
   needs traffic splits; policy helpers for common patterns (drift
   thresholds, retrain cadences).

Each step ships independently. MR 5 is the first one that proves
"the steward exists."

## Related documentation

- [SEADS — capability authoring and stewardship](./seads.md) — what
  the steward maintains. The "scheduling is Aspen's job" commitment
  is why this design looks the way it does.
- [Aspen plan execution](./aspen-plan-execution.md) — the
  `PlanExecutor` + `upstream#137` scheduler the steward rides on.
- [Autonomous platform evolution](./autonomous-platform-evolution.md) —
  the broader self-improvement loop the steward fits into.
