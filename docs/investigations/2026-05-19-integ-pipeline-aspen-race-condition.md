# Investigation: Integ Pipeline Failure — Aspen Race Condition

**Date**: 2026-05-19
**Pipeline**: 1418511
**Trigger**: a merge to mainline that consolidated the agent skills
**Environment**: the integ environment

---

## What Failed

Mainline pipeline **1418511** (triggered by MR `upstream!223` merge) failed in the `verify` stage against `the integ environment`. Three jobs:

1. **UI E2E** — `ENABLE_TEST_SEED=true` not set on integ UI deployment (config gap, unrelated)
2. **Capabilities LLM Aspen** — `test_plan_execution_fires_alert`: plan execution failed instantly with "Server disconnected without sending a response"
3. **Capabilities** — `test_workspace_refs_no_match_skips_rule`: `CreatePlan` failed 3 times with same disconnect error

---

## Root Cause

**httpx keep-alive race condition** in aspen's connection to xylem. Aspen creates a bare `httpx.AsyncClient` (default 5s keepalive expiry) talking to xylem's uvicorn (default 5s `timeout-keep-alive`). When a pooled connection hits the expiry boundary, the TCP FIN and the next request cross in flight → immediate disconnect, no server-side error logged.

The error originates from `httpcore/_async/http11.py:230`: "Server disconnected without sending a response." This is a TCP-level race, not an application error — xylem never receives the request, so there's no error on the server side.

---

## Evidence Chain

### Timeline of the failing plan execution (`Ztn_tnIERlOKuThiqQL4p`)

| Time (UTC) | Component | Event |
|------------|-----------|-------|
| 23:21:50.305 | roots-aspen (nrmkw) | CreatePlan begins (test fixture) |
| 23:21:59.607 | xylem (s4prj) | Plan `plan-b7781a7a` registered in catalogue |
| 23:21:59.629 | roots-aspen (nrmkw) | MCP session terminated ("Terminating session: None") |
| 23:22:00.471 | entmoot API (t4vcb) | Execution `Ztn_tnIERlOKuThiqQL4p` submitted |
| 23:22:00.472 | entmoot-worker (4q5ph) | Worker picks up job (1ms from submission) |
| 23:22:00.480 | warden (ffgxp) | Auth check for worker → ALLOWED |
| 23:22:00.552 | xylem (w6blf) | Retrieved dataset metadata for `plan-b7781a7a` |
| 23:22:00.606 | entmoot-worker (4q5ph) | **"Server disconnected without sending a response"** — 54ms after metadata lookup, before Arrow data served |
| 23:22:00.638 | xylem (w6blf) | Passthrough tool refresh triggered (unrelated background task) |
| 23:22:03.743 | roots-aspen (rr7gh) | A *different* CreatePlan completes successfully |

### Key observations

- Xylem successfully retrieved the metadata at `.552` but never logged the subsequent DuckDB/Arrow query — the connection died before the response could be sent
- The worker failure at `.606` is 54ms after metadata — too fast for a timeout, consistent with a TCP connection reset
- No OOMKill, no pod restart, no crash anywhere in the cluster
- The same error pattern recurs at **16:58, 17:18, 17:22, 22:13, and 23:22** — always "Server disconnected without sending a response"
- Multiple services affected: `xylem-workspace_GetDatasetSchema`, `roots-analytics_RunSQLQuery`, `roots-analytics_PreviewDataset` — all going through the same httpx connection pool

### CloudWatch trace correlation

- Trace `cf6b1ffd` shows the full request path for the failing fetch: warden auth (2 calls, both 200) → metadata retrieval (success) → then silence. Xylem had the data but the TCP connection was closed before the Arrow response could be sent.
- The xylem pod `w6blf` was simultaneously handling passthrough tool refreshes, but these completed in ~50ms and are non-blocking.

---

## Why It's Systemic (Not a Fluke)

The race is a symptom of a deeper architectural issue: **aspen's plan write-then-read path has too many indirection hops**.

### Current data flow for plan creation + execution

```
CreatePlan:   entmoot → xylem → aspen → xylem (tool catalogue fetch, 189 tools, 2 paginated requests)
                                       → S3/Iceberg (persist plan directly)
                                       → xylem (register metadata in catalogue)

ExecutePlan:  entmoot → xylem → aspen → entmoot (submits execution back to caller)

Plan fetch:   entmoot worker → xylem → DuckDB → S3 (re-reads what was just written)
```

### The race window

The plan goes through this path between "written" and "read back":

1. Aspen writes plan to Iceberg (S3) — **direct write, no xylem**
2. Aspen registers metadata in xylem catalogue — **HTTP call, best-effort** (comment in code: "redundant when called through gateway")
3. `ExecutePlan` or test submits to entmoot — **another HTTP hop**
4. Entmoot worker picks up the job from Valkey — **<1ms latency**
5. Worker asks xylem to read the plan via `GET /datasets/{id}/data/arrow` — **yet another HTTP hop**
6. Xylem opens DuckDB, loads Iceberg metadata from S3, reads the table — **cold read against a table created seconds ago**

Four network hops and two S3 round-trips between "I wrote this" and "I need to read it back." The race at step 4→5 is almost guaranteed — the Valkey consumer picks up the job in 1ms, but the re-read path involves auth, metadata lookup, and a DuckDB/Iceberg cold read. Any keep-alive hiccup kills the execution instantly with no retry.

---

## Cyclic Dependencies

The investigation revealed three cyclic call patterns:

### 1. Tool discovery cycle

```
entmoot → xylem (gateway) → aspen (CreatePlan) → xylem (GET /gateway/tools/search)
```

Aspen fetches the full 189-tool catalogue from xylem on every `CreatePlan` and `ModifyPlan` call. It does this to brute-force match tool names already present in the chat history (`extract_tool_names_from_chat` serializes the chat to JSON and does substring search for each tool's qualified name).

The chat history already contains the tool names from prior tool calls. The gateway already resolves `WorkspaceObject` references for dataset arguments — it could do the same for tool schemas.

### 2. Execution cycle

```
entmoot → xylem (gateway) → aspen (ExecutePlan) → entmoot (POST /executions)
```

Aspen's `ExecutePlan` tool is a thin HTTP proxy that POSTs to entmoot's `/executions` endpoint and polls for status. The caller (the agent, through entmoot) already has direct access to entmoot's execution API.

### 3. Status polling cycle

```
entmoot → xylem (gateway) → aspen (GetExecutionStatus) → entmoot (GET /executions/{id})
```

Same as above — proxying a read back to the caller's own service.

---

## Roots → Xylem Dependency Map

| Server | What it calls on Xylem | Purpose |
|--------|----------------------|---------|
| **aspen** | `GET /gateway/tools/search` (paginated, 189 tools) | Tool catalogue for LLM plan generation |
| **aspen** | `POST /datasets/register` | Register persisted plan in catalogue |
| **aspen** | `DELETE /datasets/{id}` | DeletePlan |
| **aspen** | `GET /datasets/{id}` | SchedulePlan (read current dimensions) |
| **aspen** | `PATCH /datasets/{id}/dimensions` | SchedulePlan (write schedule metadata) |
| **aspen** | `GET /datasets/{id}/schema` | Fetch output column schemas for ModifyPlan |
| **artifacts** | `GET /datasets/{id}` | Get/Update/Delete artifact metadata |
| **artifacts** | `DELETE /datasets/{id}` | Delete artifact |
| **artifacts** | `GET /datasets?...` | List artifacts |
| **capabilities** | `POST /gateway/servers/{id}/refresh` | Ask xylem to re-introspect after tool register/delete |

---

## What Aspen *Should* Be

A focused **plan builder** that:

- Receives tool refs and build context as input (not self-discovers the tool catalogue)
- Creates/modifies/deletes plans in Iceberg
- Registers metadata in xylem catalogue
- Attaches schedule metadata (cron dimension)

### Legitimate aspen scope

| Tool | Belongs | Reason |
|------|---------|--------|
| **CreatePlan** | Yes | Core purpose — but should receive tool schemas as input, not fetch them |
| **ModifyPlan** | Yes | Core purpose — same input issue as CreatePlan |
| **DeletePlan** | Yes | Plan lifecycle |
| **SchedulePlan** | Yes | Plan lifecycle (schedule is a plan dimension) |
| **ExecutePlan** | No | Proxies back into entmoot — the caller already has direct access |
| **GetExecutionStatus** | No | Same — proxies back into entmoot |

---

## Possible Fixes

### Immediate (unblock pipeline)

Add transport-level retries to aspen's xylem client in `src/roots/roots/aspen/app.py`:

```python
xylem_client = httpx.AsyncClient(
    base_url=config.xylem_url,
    timeout=30.0,
    transport=httpx.AsyncHTTPTransport(retries=1),
)
```

Safe for idempotent reads (tool search, dataset metadata). Stops the keep-alive race from failing requests. Same fix needed for `roots/artifacts/app.py`.

### Medium term

1. **Pass resolved tool schemas into CreatePlan/ModifyPlan as arguments** — the gateway already resolves `WorkspaceObject` for dataset arguments; it could resolve tool schemas the same way. This eliminates the tool catalogue fetch entirely and breaks the `aspen → xylem` tool discovery cycle.

2. **Remove `ExecutePlan` and `GetExecutionStatus` from aspen** — callers use entmoot's execution API directly. Breaks the `aspen → entmoot` cycle.

3. **Entmoot worker reads plan directly from S3** using the location in the job payload (already available from the catalogue entry at submission time) instead of re-reading through xylem → DuckDB → S3. Eliminates the write-then-read race window entirely.

### Long term

- Aspen becomes a pure plan builder with no outbound service dependencies beyond S3 (for persistence) and Bedrock (for LLM generation)
- Tool schemas passed in as arguments; plan location returned as output
- Xylem catalogue registration handled by the gateway on response (which it already does)
- Execution and scheduling handled by entmoot/xylem directly based on the plan's catalogue entry

---

## Cluster State at Time of Investigation

- All pods healthy (Running, 0 restarts, 8h uptime)
- roots-aspen: 3 replicas, 500m CPU / 512Mi memory limits
- xylem: 3 replicas, 16 CPU / 40Gi memory, `--workers 2` uvicorn
- entmoot-worker: 2 replicas
- No OOMKill events, no CrashLoopBackOff
- AWS credentials valid (no `ExpiredTokenException`)
