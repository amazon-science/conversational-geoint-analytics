---
name: entmoot-guide
description: Entmoot agent orchestration service — CHAT and SCRIPT execution modes; owns script/alert state and the discovered LLM model catalog.
---
# Entmoot

Agent orchestration service with two execution modes — CHAT (Strands agent) and SCRIPT (saved plans-as-code) — both executing agent-written Python in a sandbox. Also owns script and alert state and the discovered LLM model catalog (`infrastructure/llm/`).

## Directory Structure

```
entmoot/
├── domain/
│   ├── models/                   # agent, execution, execution_request, job, chat,
│   │                             # script, script_job, script_params, alert, llm,
│   │                             # sandbox, spawn, call_log, tool_spec,
│   │                             # tool_controls
│   ├── interfaces/               # protocols: llm_model_factory, tool_gateway,
│   │                             # agent_store, script_store, alert_store,
│   │                             # code_executor, sandbox_factory, session_store,
│   │                             # local_tools, kv_store, llm_settings_store,
│   │                             # model_catalog, model_registry, offload_storage,
│   │                             # tool_policy, tool_settings_store,
│   │                             # tool_call_counter
│   ├── local_tool_suites.py      # the ONE verb table for in-process tools
│   ├── model_governance.py       # model-id allow/deny policy
│   ├── script_graph.py           # steps/edges derived from script source
│   └── script_parameters.py
├── application/
│   ├── executors/
│   │   ├── factory.py            # create_executor() — THE source of truth for wiring
│   │   ├── chat/                 # ChatExecutor (Strands, streaming), spawn.py,
│   │   │                         # skills_util, context_util, prompts/
│   │   └── script/               # ScriptExecutor — runs a saved script in the sandbox
│   ├── local_tools/              # in-process tool handlers (scripts, alerts)
│   ├── lifecycle.py              # exec:{id} Valkey hash state machine
│   ├── persistence.py            # flushes messages + ExecutionRecord at completion
│   ├── llm_settings.py           # platform LLM routing policy + governance
│   ├── tool_controls.py          # platform tool rate limits: admin read/replace
│   ├── tool_policy.py            # ToolPolicyEnforcer: per-user rate windows
│   ├── skills.py, context_blocks.py, system_prompt.py, agent_context.py
│   │                             # platform skills, context and base prompt
│   └── worker.py                 # WorkerLoop — Valkey Stream consumer
├── infrastructure/
│   ├── sandbox/                  # interpreter, factory, and sdk/ namespaces
│   ├── clients/                  # bedrock_transcript, warden, xylem, valkey,
│   │                             # pool, event_store, tool_call_counter
│   ├── llm/                      # model catalog: LLMModelFactory, provider
│   │                             # adapters, discovery/routing, ValidatedBedrockModel
│   ├── persistence/              # postgres_store, postgres_scripts, postgres_alerts,
│   │                             # postgres_llm_settings, postgres_model_catalog,
│   │                             # postgres_skills, postgres_workspace_skills,
│   │                             # postgres_context_blocks,
│   │                             # postgres_system_prompts, postgres_tool_settings,
│   │                             # session_store, offload_store
│   └── observability/
├── api/
│   ├── main.py                   # FastAPI lifespan, store wiring (no executors)
│   ├── routes/                   # execute, chat, agents, scripts, alerts, history,
│   │                             # capabilities (rollback),
│   │                             # workspace, workspace_skills, health, admin_llm,
│   │                             # admin_tools, admin_skills, admin_context_blocks,
│   │                             # admin_system_prompt, streaming_contract
│   └── services/
├── skills/                       # built-in SKILL.md files (seeded at startup)
├── templates/                    # System agent templates (seeded at startup)
├── config.py                     # EntmootConfig
├── worker_main.py                # Worker entry point (separate deployment)
└── scheduler_main.py             # Script scheduler (CronJob)
```

## Execution Modes

`ExecutionMode` (`domain/models/agent.py`) has two values — dispatched in
`executors/factory.py`:

| Mode | How it works | Tool execution | When to use |
|------|-------------|----------------|-------------|
| CHAT | Strands agent; writes and runs Python in the sandbox, discovering tools by introspection | SDK namespaces in the sandbox, plus the gateway | Interactive queries, authoring, model building |
| SCRIPT | Runs a saved script's flat Python source | Same SDK, minus the saved-script deny-list | Scheduled and on-demand script runs |

There is no CEDAR mode. CEDAR is the name of the sandbox SDK surface, not an
executor. Building an ML capability is not a mode either. A CHAT turn activates
the `automl` skill and spawns a `model-builder` worker, which submits a build
spec with `automl.submit`. The worker loop then runs the spec as a `model_build`
job with no model call (`application/builds/`): it trains, evaluates, deploys and
registers the capability, and the lead follows it with `builds.status()`. A trained
model whose Job wrote a holdout is registered as a candidate with its provenance,
scored by roots on that holdout and published; a breaking interface change stops
the build at `publish` with the old version serving. Code-only builds, builds with
no holdout and dataset-handle inputs register directly.

Rolling a capability back is not a mode either. `POST /capabilities/{name}/rollback`
(workspace owners only: the `manage` scope in the workspace the request names,
never a delegated context) queues a `capability_rollback` job
(`application/capability_rollback/`), also with no model call. It rebuilds the
earlier version as a new one: deploys its exact model and digest-verified code,
registers a candidate with `rolled_back_from`, evaluates it on that version's
holdout and publishes it, deleting the new endpoint if any step fails.

### Chat Skills

Skills, always-on context blocks and the chat base prompt are platform-managed
data in this service's schema (`entmoot.skills`, `entmoot.context_blocks`,
`entmoot.system_prompts`), edited through `/admin/skills`,
`/admin/context-blocks` and `/admin/system-prompt` (`require_platform_admin`).
Workspace skills (`entmoot.workspace_skills`, PK `(workspace_id, name)`) are
saved by a workspace's owners through `/skills` (`routes/workspace_skills.py`:
reads need `read`, writes `manage`; platform skills listed without their
instructions). `SkillService.effective(workspace_id)` is the one merge point:
enabled platform skills, then the workspace's enabled skills whose names no
platform skill holds (a platform name is a 409 `SKILL_NAME_TAKEN` on save, and a
later platform skill shadows the workspace one). Workspace skills reach the
runtime as `custom` `Skill`s, so they never withhold a namespace; the cap is
`ENTMOOT_WORKSPACE_SKILLS_MAX`, enforced under a per-workspace advisory lock.
The chat executor resolves the workspace's effective skills and blocks once per
agent build through `IAgentContextProvider` (`AgentContextService`) and only
renders them: `skills_util.py` builds the `AgentSkills` plugin, `context_util.py`
appends the blocks to the lead's and every worker's system prompt. An executor
with no provider fails the build. Only an unmodified built-in's scopes leave the
always-on catalogue; a custom or admin-edited skill never withholds one. The base prompt is resolved at submission
(`SystemPromptService.render`): an admin override, rendered sandboxed with
strict variables, else the shipped `prompts/system.xml.j2`. Only each skill's
name and description sit in the system prompt; the body loads when the agent
calls the `skills` tool — progressive disclosure, so a long playbook costs
nothing on a turn that doesn't need it.

The built-ins ship in `skills/<name>/SKILL.md` and the API lifespan seeds them
(`SkillService.seed_builtins`, policy in `domain/skill_sync.py`) beside the
system templates, so every rollout converges them. Two failures are loud by
design: a shipped set that can't be seeded fails startup, and an override that
no longer renders (or renders blank) returns `503 SYSTEM_PROMPT_INVALID` at
submission. `GET /agents` never carries the override text: it lists the shipped
prompt with `base_prompt_state` (`shipped`, `overridden`, `invalid`):

| Skill | SDK scopes | Purpose |
|-------|-----------|---------|
| `spatial-analytics` | `spatial` | Movement, concentration, dwell, deviation |
| `script-authoring` | `scripts` | Saving, running, and scheduling a script |
| `artifact-authoring` | `artifacts` | Authoring an HTML, SVG, markdown, or code artifact |
| `document-qa` | `documents` | Extracting an uploaded PDF/image, querying its chunk dataset with SQL, and citing blocks with `documents.cite` (lead-only) |
| `document-viewing` | `ui` | Showing extracted text on its source PDF/image page with `ui.open_document` |
| `automl` | `builds` | Handing a capability build to a model-builder and following it |
| `model-building` | `automl` | Designing one capability build and submitting it |

Two refinements over the vanilla Strands plugin, both in `skills_util.py`:

- **Skill-scoped SDK namespaces.** The scopes an offered skill names are
  deliberately absent from the always-on prompt catalogue — the executor
  subtracts `skill_scoped_namespaces(...)` from it — and their live signatures
  are appended to the skill's instructions at build time by
  `describe_scoped_catalog`, so the playbook and the API can never drift. Each
  skill carries its `sdk_scopes` and `lead_only` as data; both directions are
  read from it. One exception, `_ALWAYS_ON_SCOPES` (`ui`): a skill may name it
  to be offered only where `ui` exists, but its signatures stay in the prompt
  and are not appended to the playbook, since `ui.*` is used on nearly every
  turn. `document-viewing` is gated this way.
- **Availability filtering.** A skill is offered only when every scope it names is
  active in the session's sandbox, so the agent is never shown a playbook that
  would send it at a `NameError` — including a stored scope that names no real
  namespace.

`automl` is lead-only (spawned workers are not offered it). `model-building` reaches
only a worker spawned with the `model-builder` role, the one holder of the `automl`
scope (`application/executors/chat/roles.py`; `ROLE_ONLY_SCOPES` keeps it from the
lead, and `spawn` refuses a free-form task that asks for it, naming the role). When
`mlops_enabled` is false the sandbox withholds `MLOPS_SCOPES` (`ml`, `automl`,
`builds`, in `sdk_registry.py`), so availability filtering drops both skills with
them.
The lead activates `automl` when the user wants a **reusable, deployed
capability**, by one of two paths: (A) a model trained from labelled examples, or
(B) a deterministic computation shipped as code with no training Job (a `compute`
build). Either way the model-builder submits one build. For a one-off answer
it stays inactive, and Path A is a **last resort** even then: every cheaper route
must be ruled out first (an existing capability in `dir(capabilities)`, a SQL
aggregate, a stated threshold, the `spatial-analytics` skill). The geospatial
science library is not in the sandbox: the model-builder writes against it in
`training_code` and `predictor_code`, from the catalogue its skill lists. Training provisions a Kubernetes Job and a long-lived
serving pod, so a deterministic computation always wins.

## Critical Patterns

### Executor Factory is Source of Truth

All executor wiring lives in `application/executors/factory.py`. To add a tunable:

1. Add the field to `EntmootConfig` with a `Field()` default
2. Add the constructor parameter, defaulted from
   `EntmootConfig.model_fields["<field>"].default`
3. Pass `<param>=config.<field>` in `factory.py`'s executor call

An `SDKToolInvoker` setting skips steps 2 and 3: add
`"<invoker_kwarg>": "<config_field>"` to `SandboxFactory.OVERRIDABLE_KNOBS`, and
`SandboxFactory.knobs_from(config)` carries it to chat and saved-script runs alike.

Step 3 is the one that is easy to miss and impossible to notice: the constructor
default is the **static** value, so skipping the pass-through means every
deployment override is silently ignored while the tests (which run on defaults)
stay green. `tests/application/test_config_reaches_executor.py` fails on it.

The API never builds an executor; it only accepts work. `application/worker.py` is the single composition root.

### RequestContext Must Be Set Before Tool Invocation

All tool calls require `RequestContext` in heartwood's contextvar. Without it, `AuthenticationRequiredError` blocks execution.

- API layer: set by `AuthMiddleware` → `Depends(get_request_context)`
- Workers: must call `set_request_context()` before running executor

### The Model Path Is Strands, Not a Hand-Rolled Client

Entmoot never calls Bedrock directly. Executors receive an `ILLMModelFactory` from
the composition root and ask it for a model object to hand to `strands.Agent(model=...)`;
Strands owns the wire call. The concrete factory is `LLMModelFactory`
(`infrastructure/llm/model_factory.py`), which dispatches per provider behind
`LLMProviderAdapter` (`infrastructure/llm/base.py`) to the Bedrock adapters in
`infrastructure/llm/`. The runtime adapter resolves region, `bedrock_max_tokens`,
retries, and the long `bedrock_read_timeout` from `EntmootConfig`, and returns a
`ValidatedBedrockModel` (`infrastructure/llm/bedrock_runtime.py`) — a `BedrockModel`
subclass that repairs and then validates the tool-call transcript in `format_request`.
Discovered models are catalogued, routed, and persisted (`infrastructure/llm/`:
`catalog.py`, `routing.py`, `registry.py`). To support another provider, add a sibling
adapter behind the same port; no executor changes.

`OpenAICompatibleAdapter` (`infrastructure/llm/openai_compatible.py`) is that
sibling: it routes the agent to any OpenAI-spec gateway (a LiteLLM proxy, a
sanctioned enterprise endpoint) instead of Bedrock. It is off unless
`ENTMOOT_OPENAI_BASE_URL` is set or a `platform:admin` stores a gateway via
`PUT /admin/llm/settings`; review deploys it (local is opt-in) but keeps a
Bedrock primary by default. Every adapter subclasses `LLMProviderAdapter`, inheriting its no-op
optional hooks (`refresh_overrides`, `aclose`, `auth_warning`).

Transcript rules live in exactly one place, `infrastructure/clients/bedrock_transcript.py`,
reached only through that `format_request` boundary. Do not duplicate them upstream.

### Streaming Has Heartbeat Keepalive

SSE streaming emits HEARTBEAT events every 15s (`HEARTBEAT_INTERVAL`, defined separately in `api/routes/execute.py` and `api/routes/workspace.py`) during long LLM calls to keep the connection alive.

### The Sandbox Executes Real Tools

Sandboxed code is not mocked. Agent-written Python runs with full Python semantics
behind a guarded `__import__` (not RestrictedPython) and without `open`, `eval`,
`exec`, `compile`, `input` or `breakpoint`, and the SDK namespaces invoke
real tools — some through `IToolGateway`, some in-process via `LocalToolHandler`.
`ALL_SCOPES` in `infrastructure/sandbox/sdk_registry.py` is the namespace list
(`NAMESPACE_REGISTRY` plus the `notes` scratchpad); `help()` describes them in-sandbox.

A chat sandbox is **sticky across turns**: its variables survive until the session
ends. A capability build does not rely on that: it belongs to the conversation, so
`builds.status()` with no id finds the session's latest build on any later turn
(`application/builds/service.py`).

### Read-Only Is the List, Not Write

An identical repeat is served from a per-execution replay cache, and any dispatch
that is **not** declared read-only drops every other signature's cached result —
"identical arguments, identical result" stops being true the moment state changes.
The classification is inverted on purpose: `READ_ONLY_LOCAL_TOOLS` derives from a
`mutates` column on `LocalTool` (`domain/local_tool_suites.py`) and
`_GATEWAY_READ_ONLY_TOOLS` names the gateway reads, because writers cannot be
enumerated — `data.sources.<slug>()` builds its tool name from the catalogue at run
time and every such fetch persists a dataset. An omitted read costs one extra
dispatch; an omitted write would serve pre-write state and call it current.

Each guard field's own description in `config.py` is authoritative for what it does.
What is not derivable from there is **scope**. The guard settings reach every
invoker a chat turn or a saved-script run builds: `SandboxFactory.knobs_from` reads
the fields `SandboxFactory.OVERRIDABLE_KNOBS` names, for both paths. The build
runner's own invokers keep the invoker defaults. Only
`sandbox_catalog_description_max_chars` is chat-only: it reaches the chat lead and
the workers it spawns. A saved script renders no catalogue, and a skill's appended
scope catalogue and in-sandbox `help()` render at the renderer's default. A verb
whose docstring states a contract rather than guidance opts out of that budget with
`@catalog_full` (`invoker.py`) — a marker attribute, so no agent-facing surface
renders it.

### Two Deny-Lists: Saved Scripts and Chat

`SCRIPT_DENIED_TOOL_PATTERNS` (`infrastructure/sandbox/sdk/invoker.py`) bounds a
**saved script**. A script may not reach script-lifecycle verbs (`SaveScript`,
`ExecuteScript`, `ScheduleScript`, `UnscheduleScript`, `DeleteScript` — nothing
guards recursion, and a script that mints scheduled work on every run self-DDOSes)
or model-authoring verbs (`roots-mlops-training_*`, `roots-mlops-kserve_*`, `RegisterCapability`,
`EvaluateCapabilityVersion`, `PublishCapabilityVersion`, `DeleteCapability`, `DeleteEndpoint` — a cron has nobody watching to notice a leaked
endpoint). Read
verbs stay allowed, and a script MAY still *invoke* a deployed capability: pairing a
`<capability>-inference` script with a model is the point.

`CHAT_DENIED_TOOL_PATTERNS` bounds chat, the lead and every worker it spawns: no
`roots-mlops-training_*`, `roots-mlops-kserve_*`, `RegisterCapability`, `EvaluateCapabilityVersion`,
`PublishCapabilityVersion` or `DeleteEndpoint`, because only a build trains, deploys,
evaluates, registers and publishes a model. `SandboxFactory.build_namespaces` also
denies `entmoot-local_SubmitBuild` to any agent without the `automl` scope, so only
the model-builder submits a build, even through `tools.call`. The build and rollback
runners' own invokers carry no deny-list. `DeleteCapability` stays allowed, so a user can remove
a capability from a conversation. Both lists are enforced at the invoker — the
single chokepoint every sandbox call funnels through, so the generic `tools.call`
bridge cannot route around them.

### Platform Tool Rate Limits

A `platform:admin` sets per-user **calls-per-minute** ceilings through
`/admin/tools/settings` (`api/routes/admin_tools.py`; also `…/settings/history`, a
read-only audit trail). The MCP server explorer is the UI: a per-tool and a
per-server limit field beside "Hide from agents". The global ceiling has no UI and
is set through the API. One revisioned row (`entmoot.tool_settings`, plus
`tool_settings_history`) on the process's shared pool.

There is no server-level or tool-level *hide* here. Withholding tools from agents
is Xylem's `ToolOverride.hidden`, which is filtered at the registry and refused at
invoke for every gateway caller; the explorer's "Hide all tools from agents" is a
bulk of that same override. Do not add a second, Entmoot-only switch.

Enforced in `SDKToolInvoker` (`application/tool_policy.py`, injected as
`tool_policy` through `create_executor` → executors → `SandboxFactory`), so the
generic `tools.call` bridge cannot route around it, and the lead and every worker
share it. The window is a fixed minute counted in Valkey per principal across all
replicas. **Every** call is charged to all three scopes — the tool's, its server's
and the global ceiling — most specific first; the first one exhausted refuses the
call, so a call refused by a narrow limit does not spend the broad one. A scope with
no stored limit uses its default, so the per-tool and per-server limits always
apply:

| Scope | Default | Source |
|-------|---------|--------|
| Global | 100,000/min | `DEFAULT_TOOL_CALLS_PER_MINUTE` (domain constant) |
| Per tool | 400/min | `ENTMOOT_TOOL_RATE_LIMIT_DEFAULT_PER_MINUTE` |
| Per server | 100,000/min | `ENTMOOT_SERVER_RATE_LIMIT_DEFAULT_PER_MINUTE` |

The per-tool and per-server defaults are `EntmootConfig` fields injected into the
store, so `rate_limit_defaults` in the API response is what is actually in force.
They follow the `sandbox_max_total_calls` doctrine (set far above any working
limit) but are per minute and per *user*, shared across that user's chats,
scheduled scripts and spawned workers, so keep them generous.

`server_rate_limits` / `tool_rate_limits` are retain-on-omit in the PUT (an
explicit `{}` clears); keys are validated with heartwood's `validate_server_id` /
`decode_qualified_name` + `validate_tool_name`. A cached replay and the
`_POLL_EXEMPT_TOOLS` pollers are not charged. Settings are cached 5s, so a change
reaches a running execution within seconds. Both failure modes are fail-open
(settings unreadable → last known/configured defaults; counter down → allow). The
settings read has a 2s deadline (it holds the lock every call queues on, and the
pool sets no `command_timeout`). The counter charge has a 2s deadline for all of a
call's scopes together, because
`ValkeyClient` retries a hung command far longer than the invoker waits and the
invoker's own timeout would otherwise refuse the call; the outage is logged once per
cache TTL. A refusal is `ToolRateLimitedError`, a `FangornError` with
`ErrorCode.RATE_LIMITED` (and `retry_after_s`), logged by the invoker with the
execution, workspace and principal ids. The build and rollback runners' own
invokers carry no policy.

### The Agent Sees the Map Through the Browser

Only the browser knows what the map drew. It sends its maps with each chat turn
(`params.ui_state`, rendered onto the live turn text only when a map shows a
layer, never persisted) and
reports them after applying the turn's UI actions (`PUT
/executions/{id}/ui-state`, Valkey `ui_state:{id}`); `ui.state()` reads them
back. The agent is offered `ui.state()` and the `<map_state_rules>` prompt
guidance only when the client declares the `map_state` capability (the
workbench does) and the state store is wired; see `client_capabilities` in
`domain/models/client_capability.py`. The flow and how to add a layer field:
`domain/models/map_state.py`.

### Scripts and Alerts Are Entmoot-Owned

Script rows and the monitor state their runs declare live in this service's schema
(`postgres_scripts.py`, `postgres_alerts.py`), and their agent-facing verbs are
served **in-process** by `application/local_tools/` — not by a roots MCP server.
Tool names resolve from `domain/local_tool_suites.py` via `tool_for(...)`, so the
SDK cannot drift from the handler that serves the call.

### Who May Do What

Every route is authenticated by Warden. What it then allows is decided per route,
and the decision lives in the route or the store, not in the caller:

| Routes | Who |
|---|---|
| `/chat`, `/chat/{id}` | The `read` scope, and the chat's owner in the chat's workspace. Another user's chat answers 404, as a missing one does (`session_store.py` WHERE clauses) |
| `POST /executions` (turn) | The `read` scope (`ExecutionType.required_scope`). A turn claims its `session_id` for the caller once it validates; another user's or workspace's chat answers 404 (`claim_chat`) |
| `POST /executions` (script run) | The `execute` scope (`ExecutionType.required_scope`) and the script's `execute` grant (`check_script_grant`) |
| `GET /executions`, `/{id}`, `/status`, `/events` | The caller's own executions, and every script run in the workspace (`domain/execution_access.py`) |
| `/cancel`, `/ui-state`, map-snapshot reply | The `read` scope, and only the user who started the execution (`_load_own_lifecycle`) |
| `/scripts`, `/alerts`, local script verbs | The route's or verb's declared scope (`require_scope`, `LocalTool.scope`): `write` to save, schedule or delete a script or delete a monitor, `execute` to run a script or declare or clear monitor state. Then the script's grant for the action (`application/resource_grants.py`) |
| `/agents` | Reads: any member of the workspace. Writes: the `write` scope |
| `/skills` (workspace skills) | Reads: `read` scope. Changes: `manage` scope |
| `POST /capabilities/{name}/rollback` | A workspace owner (`manage` scope), acting directly in the workspace it names in `X-Fangorn-Workspace`; a delegated execution is refused (`require_direct_request`) |
| `/admin/*` | A platform administrator (`require_platform_admin`) |
| `/workspace/{id}/events` | Any member of that workspace; it carries shared activity (scheduled runs, alerts), never a chat's content |
| `/streaming/taxonomy` | Any authenticated caller; it is the static event contract |

A chat's carried sandbox state is keyed by workspace, owner and session id
(`SessionKey`), so it can only ever load into its owner's turns.

### Execution Records: Postgres at the Edges, Valkey in Between

ExecutionRecord is written to Postgres at three points:
1. At submit (QUEUED, by the API in `api/routes/execute.py`)
2. After model routing (attempted chain and bound model, patched by the worker)
3. At completion (terminal status, full state — upserted by `application/persistence.py`)

RUNNING and other live state lives in the `exec:{id}` Valkey hash
(`application/lifecycle.py`), not in Postgres.

### Models Are `ModelRef`s Resolved From the Routing Policy

A model is a provider-qualified `ModelRef` (`domain/models/llm.py`: provider,
`model_id`, region), not a bare string. Bedrock `model_id`s are inference-profile
IDs like `us.anthropic.claude-sonnet-5-5`, not short names. Executions get their
candidates from the platform LLM routing policy (`application/llm_settings.py`);
with none configured, submission fails closed with `503 LLM_NOT_CONFIGURED`.

## Configuration

Key fields in `EntmootConfig` (`config.py`):

| Field | Default | Effect |
|-------|---------|--------|
| `sandbox_max_identical_calls` | 3 | Times one (tool, arguments) pair may be invoked per execution before the invoker refuses it |
| `sandbox_max_total_calls` | 400 | Runaway backstop on total in-sandbox SDK calls per execution; exceeding it hard-stops the run |
| `execution_timeout` | 1740 | Max wall-clock time for a single execution (seconds, 29min) |
| `worker_job_timeout` | 1800 | Max time the worker allows a job to run (seconds, 30min) |

The per-agent iteration budget is `max_iterations` on the agent definition
(`domain/models/agent.py`), not an `EntmootConfig` field; in-sandbox SDK calls
don't count against it, which is why the two sandbox guards above exist.

## Domain Interface Contracts

| Interface | Implemented by | Purpose |
|-----------|---------------|---------|
| `ILLMModelFactory` | `LLMModelFactory` | `create_model()` — the model object handed to `strands.Agent` |
| `IToolGateway` | `XylemClient` | `invoke_tool()`, `search_tools()`, streaming |
| `IAgentStore` | `PostgresAgentStore` | Agent CRUD, execution logging |
| `ScriptStore` / `AlertStore` | `PostgresScriptStore` / `PostgresAlertStore` | Script rows; declared alert state |
| `ISessionStore` | `PostgresSessionStore` | Chat sessions and messages |
| `ISandboxFactory` | `SandboxFactory` | Builds a sandbox with its SDK namespaces |
| `ILocalToolHandler` | `LocalToolHandler` | Serves in-process verbs (the suites in `domain/local_tool_suites.py`: scripts, alerts, builds, `GetMapState`) |
| `IKeyValueStore` | `ValkeyClient` | Execution lifecycle hash, streams, per-execution browser map state (`ui_state:{id}`) |

The rest (`ICodeExecutor`, `IOffloadStorage`, `ILLMSettingsStore`, model catalog
and registry) are in `domain/interfaces/`.

Every Postgres store takes one `asyncpg.Pool` and never opens or closes it. Each
process (`api/main.py`, `worker_main.py`, `scheduler_main.py`) builds exactly one
pool with `fangorn.heartwood.db.build_pool` and closes it last. The API is sized by
`ENTMOOT_DB_POOL_SIZE` (default 10); the worker by `ENTMOOT_DB_WORKER_POOL_SIZE`,
which unset derives from `ENTMOOT_WORKER_CONCURRENCY` (× 2 + 2, so 18 at the
default 8); the scheduler uses a fixed 1..2. `ENTMOOT_DB_POOL_MIN_SIZE` is the
floor for the API and worker. `tests/test_single_pool.py`
fails if a store calls `create_pool`.

## Test Helpers

Executor tests live in `tests/frameworks/{chat,script}/`. The rest mirror the package (`tests/{api,application,domain,executors,infrastructure,sandbox,sdk,templates}/`).
Unit tests never need a database: Postgres stores are tested over fakes of the asyncpg
pool/connection (SQL text, bound parameters, transaction use, row mapping); behaviour
that is the database's own belongs in `packages/tests/integration/`, and an uncovered
one is named as a known gap in the unit test module's docstring.
