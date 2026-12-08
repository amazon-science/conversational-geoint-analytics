# Execution Flow

What happens when a user types "find vessels near Singapore" and presses enter? This page traces a request end-to-end through the system.

## The complete path

```mermaid
sequenceDiagram
    participant UI as Web UI
    participant GW as Envoy Gateway
    participant W as Warden
    participant E as Entmoot API
    participant V as Valkey
    participant WK as Entmoot Worker
    participant X as Xylem
    participant R as Roots Server
    participant S3 as S3
    participant B as Bedrock

    UI->>GW: POST /entmoot/api/v1/executions (Bearer token + message)
    GW->>E: Route (no edge authorization on platform routes)
    E->>W: Validate token + resolve workspace
    W-->>E: RequestContext (principal, workspace, scopes)
    E->>V: XADD entmoot:jobs (AgentJob)
    E-->>UI: 202 Accepted {execution_id}
    UI->>GW: GET /entmoot/api/v1/executions/{id}/events (SSE)

    WK->>V: XREADGROUP (claim job)
    WK->>X: GET /gateway/tools/search (discover tools)
    X-->>WK: Tool definitions
    WK->>B: InvokeModelWithResponseStream
    B-->>WK: "I'll search for vessels near Singapore"

    Note over WK: Agent decides to call roots-geospatial-esri

    WK->>X: POST /api/v1/gateway/tools/{server_id}/{tool}/invoke
    X->>X: Resolve dataset arguments
    X->>R: MCP tool call (workspace context)
    R->>S3: Write parquet results
    R-->>X: WorkspaceObject metadata
    X->>X: Register object in catalogue
    X-->>WK: Compact summary for LLM

    WK->>V: PUBLISH fangorn:response:{response_id} (ToolCallEvent, ToolReturnEvent)
    V-->>UI: SSE events

    WK->>B: InvokeModelWithResponseStream (with tool result)
    B-->>WK: "I found 247 vessels. Here's a summary..."
    WK->>V: PUBLISH fangorn:response:{response_id} (ContentEvent, ResponseEndEvent)
    V-->>UI: SSE events

    WK->>V: XACK (job complete)
```

## Phase 1: Authentication and dispatch

| Step | Actor | What happens |
|------|-------|--------------|
| 1 | UI | Sends POST to `/entmoot/api/v1/executions` with Bearer token and message payload |
| 2 | Envoy | Routes to Entmoot (it does not authorize platform routes — see [Trust Boundaries](trust-boundaries.md)) |
| 3 | Entmoot middleware → Warden | Validates the token (fast path: ES256 execution token; slow path: IdP JWKS; fallback: session cookie), checks workspace membership, returns a [`RequestContext`](workspaces.md#requestcontext-how-workspace-flows-through-code). |
| 4 | Entmoot API | Receives validated RequestContext. Creates `AgentJob` payload with workspace + execution context. |
| 5 | Entmoot API | Enqueues job to Valkey Stream (`XADD entmoot:jobs`). Returns 202 immediately. |
| 6 | UI | Opens SSE connection to `/entmoot/api/v1/executions/{id}/events` |

The critical design: **the API never runs the agent**. It enqueues and returns. This means:
- API pods can restart without killing running agents
- Multiple workers compete for jobs (horizontal scaling)
- Job dispatch is sub-millisecond regardless of execution time

## Phase 2: Agent reasoning

| Step | Actor | What happens |
|------|-------|--------------|
| 7 | Worker | Claims job from Valkey consumer group (`XREADGROUP`) |
| 8 | Worker | Exposes tools from Xylem as introspectable SDK namespaces — `dir(data.sources)` / `dir(capabilities)`, enumerated per `tool_group` (`data-layers` / `capabilities`) from the gateway |
| 9 | Worker | Builds Strands Agent with model, system prompt, tools. Calls Bedrock. |
| 10 | Bedrock | Returns streaming response — model decides which tool to call |
| 11 | Worker | Emits `ToolCallEvent` to Valkey pub/sub → SSE → UI |

## Phase 3: Tool invocation (the atomic contract)

| Step | Actor | What happens |
|------|-------|--------------|
| 12 | Worker | Calls Xylem's invoke endpoint with tool name + arguments |
| 13 | Xylem | Resolves any `dataset` arguments — hydrates full metadata (location, dimensions, columns) |
| 14 | Xylem | Routes call to owning Roots server via MCPConnector (propagates [`RequestContext`](workspaces.md#requestcontext-how-workspace-flows-through-code) as headers) |
| 15 | Roots | Executes domain logic — calls external API, runs computation |
| 16 | Roots | Writes result data to S3 (workspace-scoped path) |
| 17 | Roots | Returns `WorkspaceObject` metadata to Xylem |
| 18 | Xylem | Registers object in catalogue (atomic: data exists iff catalogue entry exists) |
| 19 | Xylem | Returns compact summary to Worker (not raw data — keeps LLM context small) |
| 20 | Worker | Emits `ToolReturnEvent` to Valkey pub/sub → SSE → UI |

## Phase 4: Completion

| Step | Actor | What happens |
|------|-------|--------------|
| 21 | Worker | Feeds tool result back to Bedrock for final response |
| 22 | Bedrock | Generates natural language summary |
| 23 | Worker | Emits `ContentEvent` (streaming text) + `ResponseEndEvent` |
| 24 | Worker | ACKs job in Valkey Stream. Persists events to Postgres. |
| 25 | UI | Receives final events. Renders response. Shows new dataset in catalogue. |

## What makes this resilient

| Concern | Mechanism |
|---------|-----------|
| **Worker crash mid-execution** | Valkey auto-claims idle messages after 5 minutes. Another worker picks it up. |
| **Slow tool call** | 29-minute execution timeout. Worker emits ErrorEvent + ResponseEndEvent on expiry. |
| **Poison message** | Dead-lettered after 3 failed deliveries. Never blocks the queue. |
| **User cancels** | Cancellation token written to Valkey. Worker checks cooperatively between LLM iterations. |
| **API pod restarts** | Doesn't matter — execution is in the worker. SSE reconnects automatically. |
| **Roots server down** | Xylem records the server unhealthy but still lists its tools — discovery does not filter on health. The call fails and is retried with backoff. Agent gets error and retries with different approach. |

## Variations

### Script execution (plans-as-code)

Same dispatch path, but `ScriptExecutor` replaces the Strands agent:
- Runs an agent-authored script (the Python the chat agent already ran) in the
  sandbox — no LLM, deterministic
- Parameter overrides are merged over the script's saved defaults
- Schedulable via Entmoot's `script-scheduler` CronJob; a script IS the plan
  (there is no separate DAG generation or DAG walk)

### Capability build (the `automl` skill)

It starts as an ordinary chat turn in which the agent activates the `automl`
skill, and finishes as a separate `model_build` job:

1. The lead rules out the cheaper routes, then `spawn`s **one** `model-builder`
   worker with a self-contained goal
2. The worker inspects the data in its own sandbox, writes one build spec (the
   training or predictor code, the serving schemas, a sample input) and submits
   it with `automl.submit`. The spec is checked on submit, and a conversation
   has at most one build in flight
3. The worker loop runs the spec as a `model_build` job with no LLM: it trains on
   a Kubernetes Job (a compute build skips this), requires the holdout metric to
   beat a random-guess baseline, deploys to KServe and registers the capability
4. Where the features are not raw columns, the spec also carries a paired
   `<capability>-inference` script, saved once the capability registers, so the
   raw → feature recipe is executable and dry-run-testable rather than prose
5. The lead follows the build with `builds.status()`. A build takes minutes, so
   the lead reports it running and ends its turn; checking it again in the same
   turn raises, and checking once more ends the turn for it. On a **later
   turn** the same call reports the result, because the build belongs to the
   conversation

There is no suspension, no callback endpoint, and no wake trigger: the build is a
durable execution the lead can ask about at any time.

### Scheduled execution

Same as chat, but:
- Triggered by Entmoot's `script-scheduler` CronJob (not a user message)
- Uses delegated execution token (carries original user's permissions)
- Emits `ScheduledExecutionStartedEvent` / `CompletedEvent` on workspace activity stream
