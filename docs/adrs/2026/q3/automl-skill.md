# AutoML as a chat skill

> **Status:** Accepted
> **Component:** Entmoot, Roots, Heartwood, UI, Evals
> **Author:** Platform Team
> **Created:** 2026-08-19
> **Supersedes:** [SEADS](../q2/seads.md), [SEADS steward](../q2/seads-steward.md)
> **Related:** [Aspen plans-as-code](aspen-plans-as-code.md), [Scripts and alerts move to entmoot](scripts-alerts-to-entmoot.md)

## 1. What we are doing right now

Building an ML capability is now an **ordinary chat turn**. There is no third
executor, no capability request type, no build viewport, and no eval mode. The
chat agent activates a skill — `skills/automl/SKILL.md`, a 454-line playbook —
and runs the whole lifecycle in its own sandbox: profile the data, bake off 2–3
candidate approaches in parallel `spawn` workers, judge them on a held-out split,
then `ml.deploy` + `ml.register_endpoint` exactly once and pair the model with an
inference script. `ExecutionMode` is now `CHAT | SCRIPT`.

Two mechanisms make that collapse possible, and neither existed when SEADS was
designed:

- **Progressive disclosure.** Only the skill's name and description sit in the
  always-on system prompt; the body loads when the agent calls the `skills` tool.
  A capability build therefore costs a normal chat turn nothing until the agent
  decides it needs one.
- **A durable handle instead of a frozen agent.** `ml.train` waits inline up to
  `chat_train_max_wait_s` (300s) and past that returns `{job_id, status:
  "running"}`; the agent polls `ml.job_status`, which on `Succeeded` hands back
  the `model_uri` to deploy. That poll can happen on a *later turn*: the sandbox
  namespace is Valkey-backed and cross-replica, so a handle usually survives. But
  it is explicitly best-effort — an oversized slice is dropped wholesale and a
  spawned worker's namespace is never kept — so the skill requires the `job_id` to
  be written to the **notes board**, which is durable for the conversation. The
  handle, not the agent, is what persists.

The `ml` and `notes` SDK scopes moved into chat as **skill-scoped** namespaces:
their signatures stay out of the always-on prompt catalogue and are appended to
the skill's instructions at load time from the live objects, so the playbook and
the API cannot drift. `notes` is now conversation-scoped (Valkey key
`notes:{workspace_id}:{session_id}`, matching the two sibling session stores so a
client-supplied session id cannot reach another workspace's board), written by the
chat lead and its spawned workers and attributed by role — a parallel bake-off is how candidates report their holdout
metrics to the lead.

**Why now.** SEADS was a second orchestration stack maintained in parallel with
chat, and three of its defects were structural rather than incidental:

1. **A mode was the wrong boundary.** "Build me a model" is a request, not an
   execution framework. Routing it to its own executor meant the agent had to
   decide *before the conversation started* whether it needed one — so the cheap
   answer ("you already have this capability", "that is a SQL aggregate", "a
   `fangorn_science` primitive does this without training") was structurally
   unavailable on the path that could train. The last-resort gate that now sits in
   the skill's description had nowhere to live.
2. **Suspend/resume was a large, fragile mechanism solving a problem the sandbox
   had already solved.** A Valkey session snapshot, a callback endpoint, a callback
   token wired into every training Job manifest, an idempotent SETNX wake trigger,
   an MLflow pre-resume verification, and a background reconciler for callbacks
   that never arrived — all to carry an agent across a job it could simply poll.
3. **Duplicated surfaces drift.** Its own spawn implementation, its own worker
   prompts, its own structured-output extractor, its own build viewport and notes
   sidebar. Every improvement to chat's sandbox, context handling, or thrash
   guards had to be ported or was silently missed.

**How we are measuring it.** Three gates, all live rather than asserted:

| Signal | Measurement | Bar |
|---|---|---|
| Behaviour under real use | `automl` eval dataset — 5 live scenarios (classification, regression, anomaly), graded by `AutomlScorer` on step completion plus the honest `FANGORN_HOLDOUT_METRIC`, not on the build's own narration | 5/5 scenarios pass (`overall >= 3.0`), which the scorer grants only when every critical step — train/deploy/register, or deploy_code/register for the compute build — is evidenced by a call that ran **without error** and the tagged holdout metric clears its task-type floor. An absolute bar, not a delta: the scorer is deterministic, and `baselines/` holds one committed run (`benchmark-sonnet-46-chat-eks.json`) whose scenario ids belong to a different dataset, so there is nothing pre-cutover to diff against |
| End-to-end correctness | `capabilities/mlops/test_capability_*` against a real review cluster — build lifecycle, scale, workspace isolation | green |
| Regression surface | entmoot + xylem/roots/heartwood unit suites, UI jest, and `packages/tests/docs/` (which holds this doc set to the code) | green |

The eval number is the one that governs, for the same reason as in
[Aspen plans-as-code](aspen-plans-as-code.md): it is measured against a live
cluster with a real LLM, so it reflects whether an agent will actually decline to
train when it shouldn't and deliver a working capability when it should — not
whether the code paths are reachable.

## 2. What was deleted

Net **−16,951 lines against +3,981** across 316 files. The playbook that replaced
the stack is 454 lines of markdown.

| Deleted | Why it no longer exists |
|---|---|
| `ExecutionMode.SEADS`, `SeadsExecutor`, `executors/seads/` (agent factory, role agents, extractor, spawn, 5 worker prompt templates) — 2,501 lines | A build is a `CHAT` turn; chat already has `spawn`, prompts, and an output path |
| `CapabilityRequest` / build terminal metadata (`domain/models/capability.py`) | No separate request type — the request is a chat message |
| Suspend/resume: `snapshot_resume.py`, `suspend_tool.py`, the SETNX wake trigger (`seads_wake.py`), the `ResumeStrategy` protocol, and the worker's background suspend-reconciler sweep | Replaced by inline wait + `ml.job_status` polling over a sticky sandbox |
| `POST /api/v1/callbacks/training` (`api/routes/callbacks.py`) and the callback wiring in the training Job manifest (`FANGORN_CALLBACK_URL` / `_TOKEN`, the `urllib` POST in the wrapper) | Nothing is waiting to be woken. The Job's non-zero exit is still how failure is detected |
| The `capability` and `continuation` Valkey job types and their worker branches | The worker dispatches two types — `agent` (the default, and what a chat turn enqueues) and `script`. Both retired names are listed in `_RETIRED_JOB_TYPES` and failed on claim with an actionable message, so a job left in the stream by a rolling deploy is rejected rather than misrouted |
| `CHAT_DENIED_TOOL_PATTERNS` | Chat is the authoring path. The deny-list boundary moved (see §3) |
| UI: `ModeSwitcher`, build list, build detail, build stepper, subagent box, notes sidebar — 3,645 lines across 63 files | No mode to switch, no build entity to render. Viewport `seads` → `capabilities` (its label was already "Capabilities"); capability list, detail, and playground stay |
| Eval `--mode seads`; `judges/seads_scorer.py`; `datasets/golden-seads.yaml` | Modes are `chat` and `script`. The scorer became `AutomlScorer` in `judges/automl_scorer.py`; the dataset became `datasets/automl.yaml` |

`ExecutionStatus.AWAITING_TRAINING` survives as a **legacy read-compat value
only** — no execution enters it, and it is retained so an `execution_records` row
written before the cutover still deserializes and an operator can close it out.

Renames, for anyone following a path: integration tests `test_seads_*` →
`test_capability_*`, `build_helpers_seads.py` → `build_helpers_capability.py`,
`make seads-cleanup` → `make mlops-cleanup`.

**Unchanged:** capabilities as callable MCP tools, the `roots-mlops` /
`roots-kserve` / `roots-capabilities` servers, the `capabilities` table, MLflow,
KServe. This changed *who drives* the ML plane, not the ML plane.

## 3. The trade-offs we are accepting

Three, stated plainly because each is a real cost.

**A chat turn now carries a heavier playbook — but only when it asks for one.**
454 lines plus a live `ml.*`/`notes.*` signature catalogue enter context on
activation, and they stay for the rest of the session. The always-on prompt is
*unchanged*: name and description only, and the skill-scoped namespaces are
deliberately absent from the base SDK catalogue. So the cost is paid by turns that
build a model and by no others. That is also why the description is written as a
**last resort** rather than a capability advertisement: it must rule out an
existing capability in `dir(capabilities)`, a SQL aggregate, a `fangorn_science`
primitive, a threshold the user can argue with, and the `spatial-analytics` skill
before it activates, because training provisions a Kubernetes Job and a long-lived
serving pod. A skill that activates eagerly would spend that budget on questions a
`GROUP BY` answers.

**A multi-hour training job is pollable, but no longer resumable.** Suspend/resume
*restarted the agent* where it left off. Polling does not: it resumes the
**handle**, and the agent has to be told to pick it up again. Both mechanisms are
Valkey-backed and survive a worker restart, so the difference is not durability —
it is that resumption is now the agent's job rather than the platform's, and a
prompt is a weaker guarantee than a reconciler. Concretely: the namespace slice is
dropped whole if it exceeds `chat_session_namespace_max_bytes` (8 MiB — and the
skill's own flow builds DataFrames in the notebook), and a spawned bake-off
worker's namespace is never persisted at all. That is why the `job_id` belongs in
notes. What is never lost is the work: the Kubernetes Job runs to completion
regardless and the model lands in MLflow, so the worst case is a user who has to
ask again. We accept a weaker recovery story for deleting six coordinating
mechanisms — a snapshot, a callback endpoint, a callback token in every Job
manifest, a SETNX wake trigger, a pre-resume MLflow verification, and a
reconciler for callbacks that never arrived.

**The deny-list boundary moved, and it now means something different.** It used to
say *chat may not author models* — the asymmetry a July investigation flagged as
product intent expressed on the wrong substrate. It now says *a saved script may
not author models*, alongside the script-lifecycle verbs it already denied. The
axis is **interactive versus scheduled**: an interactive turn has a human watching
the endpoint appear, and a cron does not. A script may still *invoke* a deployed
capability — pairing a `<capability>-inference` script with a model is the point of
the pairing. The cost of the move is that chat now has no enforced *ceiling* on ML
spend. What exists is a cleanup backstop, not a budget: the `mlops-reaper` CronJob
sweeps unhealthy InferenceServices past a threshold and healthy orphans past a TTL,
and the skill's own budget rules (deploy once, delete what you don't keep, ~4 spawn
rounds / ~6 training jobs) are guidance a model can ignore. Naming that honestly:
this is the one place the new design is weaker, and a real per-workspace budget
belongs in Warden's Tier 2 grants, not in a prompt.

## 4. Most seriously impacted parts of the codebase

| Area | Impact |
|---|---|
| `executors/chat/skills/` + `skills_util.py` | The extension point. `_SKILL_SDK_SCOPES` names each skill's SDK scopes; a skill is offered only when **every** scope it names is active, and its live signatures are appended at load time by `describe_scoped_catalog`. Four skills now: `spatial-analytics`, `script-authoring`, `artifact-authoring`, `automl` |
| `executors/chat/executor.py` | The skill-scoped namespaces (`spatial`, `scripts`, `artifacts`, `ml`, `notes`) are subtracted from the always-on prompt catalogue via `skill_scoped_namespaces()`, derived from the same `_SKILL_SDK_SCOPES` table that gates the skills — so a new skill cannot be half-wired |
| `sandbox/sdk/notes.py` | Re-scoped from a build-team scratchpad to a conversation board. Keyed by `session_id`, immutable sequence-ordered entries, TTL'd. Backend-only — no UI |
| `sandbox/sdk/invoker.py` | `CHAT_DENIED_TOOL_PATTERNS` deleted; `SCRIPT_DENIED_TOOL_PATTERNS` gains the model-authoring patterns. Still enforced at the single chokepoint, so `tools.call` cannot route around it |
| `config.py` | `chat_train_max_wait_s` (300s, 1–1800) plus a startup validator asserting it clears BOTH sandbox step budgets (`chat_sandbox_timeout_ms` for the lead, `chat_worker_sandbox_timeout_ms` for a spawned trainer) by the submit-plus-poll overhead — otherwise the cell dies mid-poll and a healthy job looks like a failure |
| `application/worker.py`, `api/main.py` | Two job-type branches and the callbacks router removed; no suspend reconciler to start |
| `roots/mlops/services/job_manifest.py` | The training wrapper no longer POSTs a completion callback. Failure signalling is still the Job's non-zero exit |
| UI viewport registries | `seads` → `capabilities` in both the static registry and the core-viewports plugin; `ModeSwitcher` removed from the chat input |
| Eval harness | `--mode` choices are `chat`/`script`; `AutomlScorer` grades a build by detecting `skills(skill_name="automl")` activation plus the pipeline steps, and gates quality on the tagged holdout metric read from *successful* calls only |

## 5. What we plan to do next, and how we will measure it

The ordering is deliberate: the two items that constrain spend come before the one
that adds surface.

| # | Item | Measurement of done |
|---|---|---|
| 1 | **Capability grants as a Warden Tier 2 resource** | A workspace can be denied model authoring by policy rather than by prompt; `platform_mleng` carries the default grant. This is also the moment authorization stops being membership-only |
| 2 | **A real spend budget** | A workspace cannot exceed a stated pod-hour, endpoint, or training-Job count. The `mlops-reaper` CronJob is a cleanup backstop, not a ceiling — it deletes what already ran |
| 3 | **Paired inference scripts by default** | Every capability whose features are not raw columns has a green `<capability>-inference` dry run, so the raw → feature recipe is executable rather than prose in `instructions` |
| 4 | **A `notes` surface** | A reader can follow a bake-off's evidence without reading the transcript. Backend-only today, deliberately — the board earned its shape before it earns a viewport |
| 5 | **Steward scripts** | Model maintenance is a scheduled script on the existing scheduler, with explicit code for the drift decision — not a topology. First deliverable is one hand-authored script for one workspace |

Item 3 is the one worth stating as a principle rather than a task. A capability's
`input_schema` describes features *after* engineering, but every caller starts from
raw data, and the three kinds of transform belong in different places: **fitted**
transforms (scalers, encoders, imputers, PCA) belong baked INTO the logged
artifact, as an sklearn `Pipeline` or a pyfunc, so the fitted parameters travel
with the model and cannot drift; **row-local** derivations are fine there too; and
**cross-row or cross-dataset** derivations — rolling windows, lags, H3 or
time-bucket aggregation, joins, per-entity summaries — *cannot* live in the
artifact at all, because it sees one feature vector and not the rows around it.
Those belong in the paired inference script. Prose in `instructions` is
documentation for a human, never the only place a transform exists: it cannot be
executed and cannot be tested, and a caller who reimplements it slightly
differently gets silently wrong predictions.
