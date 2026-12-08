# Aspen plan-generation grounding

> **Status:** Accepted — grounded CreatePlan + runnability invariant + execution diagnostics ready (MR `upstream!358`, green + mergeable); cold-start grounding, plans-as-code, and fresh-workspace isolation deferred (see Shipped / Deferred below). Flip to Done on merge to mainline.
> **Author:** Platform Team
> **Created:** 2026-06-27
> **Investigation:** [Plan-generation reliability](../../../investigations/2026-06-27-plan-generation-reliability.md)
> (full method, T&E criterion, and per-cell results)
> **Related:** [Aspen plan execution](aspen-plan-execution.md) · tickets `upstream#507`, `upstream#508`

## Context

`CreatePlan` produces a plan the executor runs node by node. Generated plans fail **semantically** —
wrong tool, guessed bounding box, SQL against columns that do not exist — which static validation
cannot catch (`upstream#507`). The chat path is the one place the system already holds a correct answer (a
conversation where the tools ran and returned results), but the baseline re-generated the plan from
that conversation with an LLM, re-rolling every argument and the plan shape (the latter is the
same-SHA flakiness in `upstream#508`).

A measured T&E (see the investigation) crossed three levers — **schema grounding**, **plan
representation** (JSON DAG vs Python code), and a **retry loop** — over 6 held-out tasks. Findings:
schema grounding is the lever that matters (the failures are guessed tools/args/columns), retry helps,
and representation is a near-wash once those are present. Plans that knew the real tools and output
columns landed at ~90%; ungrounded generation at ~17–61%.

## Decision

1. **Ground `CreatePlan` in the verified conversation; accept `intent` and/or `chat_history`.** At
   least one is required; passing both is strongly preferred and is the grounded path. `CreatePlan`
   assembles a single grounded context — the intent, the tool calls
   and arguments that **succeeded** in the run, and the **observed output schemas** of the datasets
   they produced — and the Strands generator forms the plan from that. It is never guessing tool
   names, args, or columns: it is handed the ones that worked. One enforced path, no branching on
   which optional input was supplied. (`ModifyPlan` is unchanged; it already grounds via
   `fetch_node_schemas`.)

   This is grounding by *construction of the context*, not by mechanically freezing the trace: the
   generator still authors the plan, so it can parameterize and adapt, while the verified facts keep
   it from hallucinating. The trade vs a pure mechanical lift is determinism/latency (an LLM call
   remains) for generality; the T&E showed grounding — not representation or mechanism — is what moves
   reliability.

2. **The grounding source is the trace today; the catalogue is the generalization.** The observed
   output schema comes from the conversation's `GetDatasetSchema`/preview returns. The same schema is
   obtainable from the catalogue (`GetDatasetSchema` reads it live from the produced Iceberg tables)
   for any tool that has run — the path to grounding intent-only plans without a prior conversation.
   That, plus a retry loop, is the identified cold-start follow-up.

3. **A produced plan must be runnable as an object — runnability is a model invariant, not a
   downstream check.** A `PlanNode` carries the payload its type needs to execute: a TOOL node a
   `tool`, a REASONING node a `reasoning_prompt`, a CODE node `code`. This is enforced by a
   `model_validator` on `PlanNode` in heartwood, so any constructed node — LLM-generated, converted
   via `to_plan`, or read back via `from_arrow` — cannot represent a step the executor would reject.
   Previously the rule lived only as a runtime check in the executor (`TOOL node has no tool name`)
   and as partial generation-side checks; a cold-start intent could still produce a tool-less node
   that passed generation and failed at execution. Pushing the invariant into the model makes the
   generator's Strands retry loop catch it (it already retries on `ValidationError`), so a malformed
   plan is regenerated rather than persisted, and the executor's check becomes a backstop. We do not
   heal or back-fill previously persisted plans: a stored non-runnable plan now fails loudly on read,
   which is correct — it was never executable.

4. **Plans-as-code is deferred — and this ADR records why we are not going there yet.** Single-shot
   code authoring is *less* reliable than the JSON DAG; code only matches JSON once it has a retry
   loop, so it buys no reliability over grounding the JSON path. It also has two blocking gaps: the
   sandbox executor surfaces **no output reference**, so code-plan output is neither L2-measurable nor
   renderable as a UI object; and it leans on sandbox + tool-calls-as-tools capabilities that are
   still maturing. Revisit when code-plan output is observable and there is a demonstrated edge that
   justifies the cost.

## Consequences

- `CreatePlan` is grounded and has one path: `intent` and/or `chat_history` (at least one), no
  branching on which was supplied. With a conversation, plans are built from the tools/args/columns
  that actually worked, so the guessed-argument failures of `upstream#507` are addressed at the source.
- An LLM call remains in generation (the generator forms the plan from the context), so plans are not
  bit-for-bit deterministic the way a mechanical lift would be. The T&E judged grounding the dominant
  lever, so this is the deliberate trade: generality + adaptation over strict determinism.
- The cold-start path (intent without a prior conversation) now **generates** — the both-required
  guard no longer blocks it, and the runnability invariant keeps it from emitting a non-executable
  plan (a tool-less node is regenerated, not shipped). It is not yet *grounded*: without a trace the
  generator has no observed schemas, so argument/column quality is weaker than the grounded path.
  Grounding intent-only plans from the catalogue's observed schemas remains the scoped follow-up.
- No code-plan generation ships. The decision and its rationale are documented here so the deferral is
  a recorded choice, not an open question.

## Shipped

What landed in mainline under this decision:

- **Grounded `CreatePlan(intent and/or chat_history)`** — single path; assembles intent + verified
  tool calls/args + observed output schemas; the Strands generator forms the plan from that
  (`plan_context.py`, `tools/create_plan.py`).
- **Hybrid edge reconciliation** — `reconcile_dataset_edges` grafts the verified trace's data-flow
  edges onto the generated plan (DERIVED dataset params + correctly-shaped `PlanEdge`s), fixing
  multi-step wiring. Lifted shipped L2 from 17% → 58% on the held-out set.
- **`PlanNode` runnability invariant** — a model-level `model_validator` makes a non-runnable node
  unconstructable (TOOL→`tool`, REASONING→`reasoning_prompt`, CODE→`code`); the generator's retry
  loop regenerates instead of persisting a bad plan. Null `sdk_scopes`/`parameters` coerced to empty.
- **Partial-run failure semantics** — `is_failure_status` treats `partial` as a failure, so a
  half-failed plan is recorded failed and does not fire alerts.
- **Plan execution diagnostics** — the terminal event now carries `failed_step` + a descriptive
  `Node 'X' failed: <error>` (was a bare "Execution failed"), so `ModifyPlan` and the repair-loop
  agent have something actionable to fix against.
- **Test tiers** — deterministic execution/alert capability tests (no-LLM, registered known-good
  plan), a grounded multi-step capability test (reconciler regression guard), and a judged flow
  proving the create→execute→repair loop converges on a runnable plan.

## Deferred (future work)

Out of scope here; recorded so each is a tracked choice, not a gap:

- **Cold-start grounding** — intent-only (no prior conversation) generates but is *ungrounded*, so
  arg/column quality is weaker. Fix: inject observed output schema from the catalogue
  (`GetDatasetSchema` on produced Iceberg tables), the same grounding the trace gives the chat path.
- **Plans-as-code** — deferred per Decision 4 until code-plan output is observable (L2-measurable /
  UI-renderable) and there is a demonstrated reliability edge over grounded JSON.
- **Output-correctness judging** — the metric here is executability (the plan runs, produces a
  dataset), not that the dataset has the right rows. A correctness judge is a separate follow-up.
- **Fresh-workspace test isolation** — a newly-created Warden workspace cannot run plans (no
  provisioned Iceberg namespace: register succeeds, execute fails with "Failed to get dataset data").
  Per-test workspace isolation needs Iceberg-namespace provisioning on workspace create; until then
  plan-execution tests isolate by precise dataset cleanup.

## Why this ADR is "Accepted" (Done on merge)

The architectural decision — ground generation in the verified trace, enforce runnability on the
model, defer plans-as-code — is settled and will not be relitigated. The Shipped work above is on
MR `upstream!358`, which is green and mergeable; Status flips to `Done` when it lands in mainline. The Deferred
items are tracked follow-ups, not a reopening of this decision.
