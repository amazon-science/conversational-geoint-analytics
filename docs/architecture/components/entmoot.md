# Entmoot — Agent Orchestration

## Why Entmoot exists

Users describe objectives in natural language. Turning that into executed work — tool sequences, ML pipelines, deterministic plans — requires an orchestration layer that:

1. **Decouples execution from the HTTP tier** — agent loops run for minutes; API requests must return immediately. Without a worker pool, long-running agents die on pod restarts or tie up request threads.
2. **Outlives a single exchange** — building an ML capability provisions a Kubernetes training Job that can run far longer than one turn. A chat sandbox keeps its variables across turns, so the agent holds the job handle and polls it later instead of the platform having to freeze and thaw an agent mid-flight.
3. **Manages tool scale** — the platform has hundreds of tools across dozens of MCP servers. An agent can't load them all into context. It needs lazy discovery and selective loading.
4. **Provides streaming observability** — analysts need to watch what the agent is doing in real-time (tool calls, reasoning, artifacts) without waiting for completion.
5. **Enables horizontal scaling** — multiple worker pods consume from a shared job queue. Adding capacity is a replica count change, not an architecture change.

Without Entmoot, there is no way to run an agent that survives pod restarts, scales horizontally, streams events, or carries state across the turns a long analysis takes.

```mermaid
graph TB
    subgraph api_layer ["API Layer"]
        api["FastAPI Routers<br/><i>execute, chat, agents, scripts,<br/>alerts, capabilities, history, workspace</i>"]
    end

    api -->|"XADD"| valkey[("Valkey<br/><i>entmoot:jobs</i>")]

    sched["script-scheduler<br/><i>CronJob, 60s</i>"] -->|"XADD"| valkey

    subgraph worker_layer ["Worker Pool"]
        worker["WorkerLoop<br/><i>Stream consumer</i>"]
        factory["create_executor()"]
        worker -->|"Route by mode"| factory
        factory --> chat["ChatExecutor<br/><i>Strands agent</i>"]
        factory --> script["ScriptExecutor<br/><i>Sandboxed script runner</i>"]
    end

    valkey -->|"XREADGROUP"| worker

    chat --> tools["Tool Discovery<br/><i>Gateway client</i>"]
    chat --> buffer["EventBuffer"]
    chat -->|"InvokeModel"| bedrock["Bedrock"]
    worker -->|"model_build job: train / deploy"| mlops["MLflow · K8s Jobs · KServe"]
    script -->|"SDK tool calls"| tools

    tools -->|"Search tools"| xylem["Xylem"]
    buffer -->|"PUBLISH"| valkey
    buffer --> persistence["EventPersistence"]
    persistence --> postgres[("PostgreSQL")]

    style api fill:#DDD6FE,color:#000
    style worker fill:#DDD6FE,color:#000
    style factory fill:#DDD6FE,color:#000
    style chat fill:#DDD6FE,color:#000
    style script fill:#DDD6FE,color:#000
    style tools fill:#BBF7D0,color:#000
    style buffer fill:#BBF7D0,color:#000
    style persistence fill:#BBF7D0,color:#000
    style valkey fill:#f5f5f5,color:#000
    style postgres fill:#f5f5f5,color:#000
    style bedrock fill:#BFDBFE,color:#000
    style xylem fill:#BFDBFE,color:#000
```

## Features

### Agent execution

| Feature | Description |
|---------|-------------|
| **Conversational chat** | Multi-turn Strands agent with streaming, tool access, and artifact generation |
| **On-demand skills** | Progressively-disclosed playbooks the agent activates mid-turn; only name + description sit in the system prompt. Platform-managed with the context blocks and base prompt, read from this service's schema per agent build; the built-ins ship with Entmoot and are seeded at startup ([Skills and Context](../../concepts/skills-and-context.md)) |
| **Capability building** | A chat turn activates the `automl` skill and hands the build to one `model-builder` worker, which submits a build spec. The worker loop then trains on a Kubernetes Job, checks the model beats random guessing, deploys to KServe and registers a callable tool, with no LLM |
| **Script execution** | Run an agent-authored script (plans-as-code) in the sandbox, with parameter overrides — scheduled or on demand |
| **Tool discovery at scale** | No meta-tool and no schema pre-load. The long tail is reached by introspecting live SDK objects inside `execute_python` — `dir(data.sources)` / `dir(capabilities)`, `help(X.<name>)`, then `X.<name>(...)` — with ranked `data.sources.search("earthquake")` for when the concept is known but not the name, and `tools.call` for a tool addressed by qualified name |
| **Artifact generation** | Detect MIME-typed content in tool results, emit as markdown/HTML/SVG/code artifacts |

### Workflow lifecycle

| Feature | Description |
|---------|-------------|
| **Async job dispatch** | Fire-and-forget via Valkey Streams; API returns 202 immediately with execution ID |
| **Real-time event streaming** | SSE stream per execution — tool calls, results, reasoning, artifacts, errors |
| **Workspace activity feed** | Long-lived SSE for ambient workspace events (scheduled job starts, alerts, lifecycle) |
| **Cancellation** | Cooperative cancellation via Valkey tokens; graceful shutdown with final error event |
| **Execution timeout** | Configurable per-mode (default 29 min); emits ErrorEvent + ResponseEndEvent on expiry |
| **Dead-lettering** | Poison messages auto-quarantined after 3 failed deliveries |
| **Auto-claim** | Reclaims stuck jobs from crashed workers after idle threshold |

### ML workflow support

A chat turn activates the `automl` skill and spawns a `model-builder` worker,
which designs the build in its own sandbox and submits it. The build then runs
after the turn as a `model_build` job (`application/builds/`): its own
execution, in the worker loop, with no LLM.

| Feature | Description |
|---------|-------------|
| **One build per conversation** | `automl.submit` checks the spec (dataset, target, metric, serving schemas) and queues it; a session lock refuses a second build while one is in flight |
| **Followed, not awaited** | `builds.status()` waits 10s by default (240s at most) and reports where the build stands. The lead tells the user it is running and ends its turn, then reports the result on a later turn |
| **Baseline gate** | A classification or regression build completes only if its holdout metric beats a random-guess baseline logged by the same training run; the result carries both |
| **Compute builds** | A deterministic computation ships as code, with no training Job |
| **Inference script** | A build whose features are derived from raw data saves a `<name>-inference` script that derives them and scores the capability |
| **Retrain in place** | Rebuilding under an existing name keeps the capability's id; the old endpoint serves until the new one is registered, keeps answering calls already made for a drain period, then the endpoint reaper deletes it |
| **Cancel and clean-up** | `builds.cancel()` stops a build, and a failed or cancelled build removes what it deployed |
| **Rollback** | `POST /api/v1/capabilities/{name}/rollback` (`{to_version, reason}`, or `make capability-rollback`) restores an earlier version as a new one: a `capability_rollback` job redeploys that version's exact model and its predictor code (refused unless the stored code still hashes to the recorded digest), registers a candidate naming the version it restores and why, evaluates it on that version's holdout and publishes it. Only a workspace owner acting directly may start one. A version that never served, has no evaluation, serves only code, or serves a bare model without its recorded framework is refused, and so is one whose interface is a breaking change from the active version's (stopped once its candidate is registered, before the evaluation); anything deployed before a failure is deleted. Followed with `GET /executions/{id}/status`, whose `output_summary` is the result |
| **Cluster failures** | A build the cluster could not run (no room or time to train, an endpoint that never became ready without its code crashing, an endpoint that went missing, provenance the platform did not record for publishing, a lost worker) fails with `cluster` set. Only a predictor that runs and crash-loops is the spec's failure. The lead reports it, and `spawn` refuses a model-builder for the rest of that turn, so only the user starts another build |

### Agent management

| Feature | Description |
|---------|-------------|
| **Agent definitions** | CRUD for persistent agent configs: model, system prompt, tool groups, execution mode |
| **Chat sessions** | Create, list, soft-delete sessions with full message history |
| **Execution history** | Query past executions from Postgres + Valkey; filter by status, user, time range |
| **Workspace isolation** | All agents, sessions, executions scoped by workspace ID |
| **Delegated execution** | Scheduled jobs run acting as their owner via a Warden token minted from the owner's live membership (no stored grant) |

## Request lifecycle

```
1. UI POST /entmoot/api/v1/executions → API layer creates AgentJob → enqueues to Valkey Stream
2. WorkerLoop claims job from consumer group
3. create_executor() inspects ExecutionMode → builds the executor
4. Executor runs (ChatExecutor shown):
   a. Builds a Strands Agent whose only tools are `execute_python` and `spawn` —
      not one tool per MCP tool. It reaches the real gateway tools by writing
      Python against the sandbox SDK inside `execute_python`.
   b. The SDK namespaces come from the mode's scope list, so each execution mode
      exposes a different SDK surface
   c. Iterates: LLM → tool call → result → LLM → ...
   d. Each event → EventBuffer → Valkey pub/sub (SSE) + Postgres (persistence)
5. ResponseEndEvent signals completion
6. WorkerLoop ACKs the job
```

## Bedrock transcript integrity

Bedrock requires an assistant turn containing `toolUse` blocks to be followed
immediately by one user `toolResult` for every emitted ID. Entmoot enforces this
at its single provider boundary — `ValidatedBedrockModel.format_request()`, the
`BedrockModel` subclass the Bedrock adapter under `LLMModelFactory` returns. It repairs
the transcript on the way in, then validates again after Strands formats the
request, covering filtering and prompt-cache injection.

When a known tool-use ID has no result, Entmoot inserts a deterministic result
stating that the tool cycle was interrupted, no output is available, and the
execution status is unknown. It never executes the tool or invents successful
output during repair. Wrong, orphaned, duplicate, malformed, or non-adjacent
result IDs are rejected before network I/O because correcting them would
require guessing. Structured logs record the boundary and repair count, or the
rejection reason and message index, without logging tool inputs or outputs.

Tool executors remain responsible for recording one terminal result per call,
including failures and cancellation. Boundary repair is recovery for interrupted
history, not normal execution; a non-zero repair rate indicates a producer that
must be fixed.

## Execution modes

| Mode | Executor | When to use |
|------|----------|-------------|
| `CHAT` | `ChatExecutor` | Interactive analysis and authoring — the user asks, the agent reasons, writes Python, and calls tools. A CHAT turn that activated the `automl` skill hands a model capability build to a model-builder worker |
| `SCRIPT` | `ScriptExecutor` | Runs saved agent-authored scripts with parameter overrides, on demand or on a schedule |

A **saved script** carries an enforced tool deny-list
(`SCRIPT_DENIED_TOOL_PATTERNS`, applied at the SDK invoker): it may not reach
script-lifecycle verbs or model-authoring verbs, because a cron has nobody
watching to notice a leaked endpoint or a recursive run. It may still *invoke* a
deployed capability — pairing a `<capability>-inference` script with a model is the
point. Chat carries a narrower one (`CHAT_DENIED_TOOL_PATTERNS`): the lead and its
workers may not train, deploy or register a model, because only a build does, and
only the model-builder, which holds the `automl` scope, may submit a build.
Deleting a capability stays allowed.
