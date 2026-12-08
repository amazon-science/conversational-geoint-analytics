# Investigation: Plan-generation reliability

**Date**: 2026-06-27
**Subsystem**: `roots-aspen` (plan generation), `entmoot` (plan execution)
**Status**: Resolved — grounded CreatePlan shipped; cold-start direction identified
**Tickets**: `upstream#507` (unbounded/invalid generated queries), `upstream#508` (flaky LLM aspen gate)
**ADR**: [Aspen plan-generation grounding](../adrs/2026/q2/aspen-plan-generation-grounding.md)

## Problem

`CreatePlan` turns a request into a reusable plan that the executor runs node by node. A plan is
only as good as the arguments stored in it, and the failures are **semantic**: the generator picks
the wrong tool, guesses a bounding box, or writes SQL against columns that do not exist (`upstream#507`). These
pass static validation and fail at execution. The chat path is the one place the system already has
the right answer — a conversation where the tools ran and returned correct results — yet the baseline
re-generated the plan from that conversation with an LLM, re-rolling every argument and discarding the
grounding (also the source of the same-SHA flakiness in `upstream#508`).

## What we measured

All experiments run against the live local k3s cluster (real 128-tool catalogue, real Bedrock,
`CreatePlan`→`ExecutePlan`), 6 held-out analytic tasks × 3 reps. Eval scripts:
`packages/tests/eval/experiments/2026-06-27-plan-gen-cube/` (the consolidated harness; metric data is
gitignored and regenerated from the driver).

### T&E criterion: "did the plan run?"

Graded from the terminal execution events:

- **L0 created** — `CreatePlan` produced a plan.
- **L1 ran clean** — terminal status `completed`, no node/step failed, ≥1 node ran.
- **L2 produced output** — L1 **and** the plan emitted ≥1 real output dataset.

**L1 is the metric comparable across plan representations** (see the measurability note below); L2 is
the stricter bar where it can be observed. This is deliberately stricter than "terminal status ==
completed" alone, which can read completed while a node failed or while an empty plan passes vacuously.
It measures **executability, not output correctness** — a correctness judge is a follow-up.

### The cube: schema × representation × retry

We crossed three independent levers over the plan-generation path:

- **schema** {N,Y}: inject the tools' real output columns into generation, or let it guess.
- **representation** {json,code}: JSON DAG of tool nodes, vs a Python script run in the sandbox.
- **retry** {N,Y}: single-shot, or author → execute → feed-back-error → re-author (≤3 attempts).

L1 "ran clean", 18 runs per cell:

|            | json retry=N | json retry=Y | code retry=N | code retry=Y |
|------------|--------------|--------------|--------------|--------------|
| **schema=N** | 39% | 67% | 17% | 72% |
| **schema=Y** | 56% | 72% | 22% | **78%** |

Each lever isolated:

- **retry — biggest lever (~+30 pts).** Helps both representations; dramatic for code (17→72), solid
  for json (39→67). A one-shot generator cannot recover from its own mistakes; a loop can.
- **schema — steady second (~+9 pts).** Lifts every column. Confirms the PRISM finding that plans are
  best when the generator knows tool input **and** output schemas; the catalogue has inputs, not
  outputs, so ungrounded generation guesses columns.
- **representation — a near-wash once retry is on.** Single-shot, json beats code badly (code's raw
  script authoring is fragile); with retry they converge (json 67–72, code 72–78). Code is not more
  reliable — it ties, and only with retry.

### Grounding from the verified conversation

The strongest results come from giving the generator the verified facts rather than letting it guess:
on tasks where the real output columns were supplied, plans ran clean ~90% vs 39–61% guessing. The
SQL that works is SQL written against columns that exist — which the conversation already contains
(its `GetDatasetSchema`/preview returns), alongside the tool calls and arguments that succeeded.

## Decisions

1. **Ground `CreatePlan` in the verified conversation; accept `intent` and/or `chat_history`.** At
   least one input is required; passing both is strongly preferred and is the grounded path.
   `CreatePlan` assembles one grounded context — the intent, the tool calls and arguments that
   succeeded, and the observed output schemas of the datasets they produced — and the generator forms
   the plan from it. With a conversation it is handed the tools/args/columns that worked instead of
   guessing them, which addresses the `upstream#507` failures at the source. One path (no branching on which
   input was supplied). An LLM call remains in generation, so plans are not bit-for-bit
   deterministic — a deliberate trade, since the T&E found *grounding* (not representation or a
   mechanical lift) is what moves reliability, and grounded generation can still parameterize/adapt.
   (A separate runnability invariant on `PlanNode` keeps even an ungrounded intent-only plan from
   shipping a non-executable node — see the grounding ADR.)
2. **Cold-start (intent-only) reliability is a schema-grounding problem, not a representation
   problem.** The cube shows the lever is retry + schema, not json-vs-code. The path forward for
   intent-born plans (no prior conversation) is to feed the generator real output schema from the
   catalogue (`GetDatasetSchema` reads it live from the produced Iceberg tables; `ModifyPlan` already
   does this via `fetch_node_schemas`) plus a retry loop — **not** to switch to plans-as-code.
3. **Plans-as-code is deferred.** Single-shot code is worse than json; code only matches json with a
   retry loop, and the code executor surfaces no output reference (see below), so its results are not
   even L2-measurable and it cannot be rendered in the UI. Revisit as a future optimization when the
   sandbox + tool-calls-as-tools mature and code-plan output becomes observable.

## Measurability note (why L1, not L2, compares representations)

The two executors expose output differently. The DAG executor (json plans) emits
`output_refs`/`node_outputs`, so L2 is directly measurable — and on every json cell here L2 == L1
(a DAG plan that completes with no failed node has produced its datasets). The `TemplateExecutor`
(code plans) surfaces **no output reference** on success; the script persists datasets inside the
sandbox but the executor does not report them, so L2 is unobservable and code is graded at L1 only.
This same opacity is why code plans cannot currently be rendered as UI objects — a prerequisite for
ever shipping them.

## Honest limits

- **n = 6 tasks × 3 reps per cell.** Trends across the cube are consistent; individual rates are
  noisy. No significance claim beyond the direction of each axis.
- **Executability, not correctness.** L1/L2 confirm the plan ran (and, for json, emitted a dataset);
  neither checks the output values are right. Correctness judge = follow-up.
- One generation model, one workspace, one catalogue.
- Operational: Bedrock credentials expire ~daily; a mid-run expiry silently zeroed one experiment half
  before it was caught and re-run. Long eval runs must refresh credentials first and verify no
  `ExpiredTokenException` contamination.

## Addendum (2026-06-30): direct four-way ablation, n=14×8

The cube above measured generation *levers* on the intent path; it never put the **shipped grounded
generation** head-to-head with `upstream!356`'s **mechanical trace-freeze** on one metric, and a first
shipped-config check was only n=6. The review of MR `upstream!358` asked for exactly that comparison. This
addendum runs it: four configs, one harness, one L0/L1/L2 grader, the same 14 held-out traces × 8 reps
(448 runs). 8 reps is chosen to separate a *structural* 0/8 failure from stochastic noise.

Harness + reproduction: `packages/tests/eval/experiments/2026-06-27-plan-gen-cube/ablation.py`
(README "Reproduce" section). `freeze` runs `upstream!356`'s `freeze_plan_from_trace` restored verbatim
(`_trace_freeze_356.py`, commit `6be54fdb`) — measured on *this* branch's executor and graded on
L1/L2, so it is a fair re-measurement, not `upstream!356`'s looser `terminal_status=="completed"` number.

**Configs.** `freeze` = mechanical lift, no LLM. `grounded` = shipped `CreatePlan(intent,
chat_history)` → reconcile → execute. `grounded-retry` = grounded + author→execute→repair (K=3).
`hybrid` = freeze when the trace has a freezable call, else grounded fallback (the implementation
candidate).

### Headline (L2 "produced output")

| config | L0 created | L1 ran clean | L2 produced |
|--------|-----------|--------------|-------------|
| freeze | 104/112 | 96/112 | **86%** |
| grounded (shipped) | 112/112 | 70/112 | **62%** |
| grounded-retry | 112/112 | 73/112 | **65%** |
| **hybrid** | 112/112 | 98/112 | **88%** |

### L2 by stratum (where the gap lives)

| stratum | freeze | grounded | grounded-retry | hybrid |
|---------|--------|----------|----------------|--------|
| A-fetch (1 node) | 40/40 | 39/40 | 40/40 | 40/40 |
| **B-sql (2 node)** | **40/40** | **23/40** | 24/40 | **40/40** |
| C-geom (3+ node) | 16/24 | 5/24 | 6/24 | 16/24 |
| D-coldstart | 0/8 | 3/8 | 3/8 | 2/8 |

Hybrid branch split: **104 freeze / 8 grounded-fallback** — freeze served 93% of tasks.

### Findings

1. **The gap is multi-step DAG wiring, and it is structural — not n=6 noise.** A-fetch is a wash
   (~100% everywhere). On 2-node SQL plans freeze/hybrid are 40/40 while grounded is 23/40, with three
   tasks (`nws_texas_bytype`, `wildfire_states`, `pnw_seismic_artifact`) failing **0/8** under grounded
   and **8/8** under freeze. Grounded's dominant failure categories are SQL (16) and dropped
   edge/dataset wiring (13). The LLM re-roll reliably mis-wires the fetch→transform edge a mechanical
   lift gets right by construction.

2. **Retry barely moves it (62% → 65%).** These are structural, not stochastic, failures:
   regenerating from the same grounded context reproduces the same broken shape, for ~3× the latency.
   Confirms the cube's retry write-up on the shipped json/DAG path.

3. **Hybrid dominates (88%) and is the implementation answer.** It inherits freeze's reliability on
   everything freezable and only pays the LLM on the cold-start tasks freeze cannot lift. It does not
   *win* on those (2/8) — it degrades gracefully.

4. **Two honest negatives.** (a) C-geom is hard for everyone — freeze only 16/24; the richest
   multi-step plans (`Buffer`/`CreateArtifact` validation) fail regardless of generation mechanism, so
   hybrid does not rescue them. `quake_buffer_warn` is 0/8 across *all four* configs. (b) Cold-start
   (D) is weak for all approaches (≤3/8); freeze is 0/8 by construction (no trace to lift). ~7% of
   these tasks were non-freezable — the real-world rate is unmeasured and depends on how often analysts
   ask trace-less questions.

### Consequence for MR `!358`

The shipped grounded-only path is ~24 points behind freeze on executability, concentrated entirely in
multi-step plans. MR `upstream!358` therefore needs rework before it is the right mechanism: **adopt hybrid**
(freeze-first, grounded only for cold-start). The parts of `upstream!358` that stand independent of the
generation mechanism — the `PlanNode` runnability invariant, the partial-run alert fix, execution
diagnostics, and the test tiers — are unaffected by this finding.

## Honest limits

- **n = 6 tasks × 3 reps per cell** (cube); the addendum is **14 tasks × 8 reps** (448 runs). Trends are
  consistent and the structural failures are reproducible (0/8 vs 8/8); absolute rates within a stratum
  (esp. C-geom, n=3 tasks; D, n=1 task) remain noisy. No significance test.
- **Executability, not correctness.** L1/L2 confirm the plan ran (and, for json, emitted a dataset);
  neither checks the output values are right. Correctness judge = follow-up.
- One generation model, one workspace, one catalogue.
- Operational: Bedrock credentials expire ~daily; a mid-run expiry silently zeroed one experiment half
  before it was caught and re-run. The ablation harness flushes after every run and resumes on restart;
  the Keycloak token (3600s TTL) is refreshed per-run after an expiry truncated the first attempt at
  226/448. Long eval runs must refresh credentials first and verify no `ExpiredTokenException`
  contamination.

## Follow-ups

1. Rework `CreatePlan` to the **hybrid** contract (freeze-first, grounded fallback for cold-start), per
   the addendum — the freeze and grounded paths both already exist; the work is dispatch.
2. Wire output-schema resolution into `CreatePlan`'s intent path (mirror `ModifyPlan`'s
   `fetch_node_schemas`) and add a retry loop; measure the cold-start lift (D stratum, where all
   approaches are ≤3/8).
3. Add a correctness judge to the eval; make a measured success-rate threshold the gate replacing the
   flaky `verify: capabilities llm aspen` reruns (`upstream#508`).
4. Investigate the C-geom ceiling (`Buffer`/`CreateArtifact` validation failures) — orthogonal to
   generation mechanism; affects freeze and grounded alike.
5. Revisit plans-as-code once code-plan output is observable (UI + L2).
