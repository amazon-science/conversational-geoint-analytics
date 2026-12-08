# Workspaces

A workspace is the fundamental isolation boundary in Fangorn. Everything — datasets, agents, sessions, tool calls, permissions, audit entries — belongs to exactly one workspace. There is no global namespace for user data.

The workspace is fully exposed as a UI primitive (workspace switcher, member management, sharing) but it is **not a UI concept** — it's an API-level isolation boundary that any client (CLI, SDK, external integration, autonomous agent) interacts with identically. The UI is one consumer of the workspace model, not its owner.

## Why workspaces exist

Fangorn is multi-tenant. Different analysts, teams, and projects need to:

- **Work in isolation** — my data, my agents, my experiments don't interfere with yours
- **Share selectively** — I can add you to my workspace, as a viewer if you should only read it
- **Audit independently** — who did what, within which boundary, is answerable per-workspace
- **Scope tool access** — workspace-scoped tools (like trained model capabilities) are only visible within their workspace

Without workspaces, every query would need manual access-control filtering, cross-team data leaks would be configuration bugs away, and audit becomes an unsorted global log.

## Workspace types

| Type | Behavior | Use case |
|------|----------|----------|
| **Personal** | Created on first browser login or by `POST /workspaces/personal`, single owner, private, cannot be deleted | Individual exploration, scratch work |
| **Team** | Invite-only, multiple members with roles | Project collaboration, shared analysis |

There are no public workspaces. A workspace's data is readable only by its members; to share data with people outside a workspace, add them as members or copy the data into a workspace they belong to.

## Membership and roles

Every workspace has members with roles that determine what they can do:

| Role | Can read | Can write | Can manage members | Can delete workspace |
|------|----------|-----------|-------------------|---------------------|
| **Viewer** | Yes | No | No | No |
| **Member** | Yes | Yes | No | No |
| **Owner** | Yes | Yes | Yes | Yes |

- A workspace must always have at least one owner (last-owner protection)
- Owner role can only be set at creation time or via direct promotion — prevents accidental privilege escalation
- A non-member has no role: they cannot list, open or read the workspace

## How workspace scoping flows through the system

```mermaid
graph LR
    user["User Request<br/><i>Bearer token</i>"] --> gateway["Envoy Gateway<br/><i>routes only</i>"]
    gateway --> service["Service<br/><i>validates in-process</i>"]
    service -->|"validate + resolve"| warden["Warden<br/><i>Resolves workspace</i>"]
    warden -->|"X-Fangorn-Workspace"| service
    service -->|"WHERE workspace_id = ?"| db[("Data Store")]

    style warden fill:#FED7AA,color:#000
    style service fill:#BBF7D0,color:#000
    style gateway fill:#f5f5f5,color:#000
    style db fill:#f5f5f5,color:#000
    style user fill:#f5f5f5,color:#000
```

1. **User sends request** with a Bearer token and the target workspace in `X-Fangorn-Workspace` (execution tokens carry it in their claims instead); an identity token without the header is refused with `WORKSPACE_REQUIRED`
2. **The service calls Warden** through its own client middleware — Warden validates the token, confirms workspace membership, and returns a `RequestContext` the service stores in a ContextVar
3. **Service resolves the workspace itself** through its Warden middleware — nothing downstream trusts a caller-supplied workspace header
4. **Every data operation** filters by `workspace_id` — queries, writes, tool calls, object lookups

So every service resolves the workspace the same way, from one authority — but enforcement is **not** free. Isolation is manual, query-level scoping: each store method takes `workspace_id` explicitly, there is no row-level security and no automatic filter, and **a missing predicate leaks data silently**. See [Trust Boundaries](trust-boundaries.md) for where that responsibility sits.

## What is scoped to a workspace

| Resource | Service | How workspace is enforced |
|----------|---------|--------------------------|
| **Workspace objects** (datasets, documents, models) | Xylem | Composite key: `(workspace_id, object_id)` |
| **Tool calls and lineage** | Xylem | Invocation records carry workspace_id |
| **Agent definitions** | Entmoot | workspace_id field on AgentDefinition (null = system agent) |
| **Chat sessions** | Entmoot | Sessions belong to workspace + user |
| **Execution history** | Entmoot | All executions carry workspace context |
| **Workspace-scoped tools** | Xylem/Roots | Tools with workspace_id only visible within that workspace |
| **S3 data paths** | Roots/Xylem | `s3://bucket/{workspace_id}/{source}/{object_id}.parquet` |
| **Grants and permissions** | Warden | Grants are per-workspace per-user |
| **Audit log** | Warden | Entries tagged with workspace_id |
| **Agent memory** | Entmoot | Valkey keys: `agent:memory:{agent_id}:{workspace_id}` |

## Cross-workspace access

A user can be a member of several workspaces, but a request reads and writes exactly one: the **active workspace** (`workspace_id`). There are no public, reference or readable workspaces. Every read — catalogue listing and search, dataset data and schema, map layers, downloads, lineage, and tool arguments — is scoped to the active workspace:

- A dataset id from another workspace is simply not found, even one the caller is a member of. To use it, switch to that workspace.
- Lineage elides dataset nodes with no record in the active workspace, deleted ones included.
- Data crosses workspaces only by copy into the active workspace.

Warden issues no readable set: a client-sent `X-Fangorn-Readable-Workspaces` header is ignored, and a `warden:readable_workspace_ids` claim on a token is not read.

## Workspace lifecycle

```
Create → Active → (Archive)
```

| State | Behavior |
|-------|----------|
| **Active** | Normal operation — all reads and writes |
| **Archived** | Soft-deleted — data preserved but workspace hidden from lists and inaccessible via API |

Workspaces are never hard-deleted. Archival preserves the audit trail and allows recovery.

## The system workspace

A reserved sentinel workspace id (the bare string `"system"`, which deliberately does not match the `ws-` id pattern) exists for platform-level resources:

- System agent definitions (default agents available to all workspaces)
- Platform-wide tool registrations
- Reference datasets seeded during bootstrap

Users have read-only access to the system workspace. Only service accounts can write to it.

## Delegation and scheduled execution

When a scheduled job or autonomous agent runs, it needs workspace context without an interactive user session. This is handled via **derived authority** — the schedule stores no persisted credential:

1. A schedule records only its declared owner (`principal_id`) and workspace in its `schedule_context`
2. At run time, the worker asks Warden's `POST /api/v1/executions/scheduled` to mint an execution token that acts *as* that owner — but only while the owner is still a member of the (active) workspace; a removed owner or an archived workspace yields no token
3. The scheduled job uses this token — it reads the workspace its owner reads, and downstream `/authorize` re-checks membership on every tool call
4. The minted token holds `read` and `execute` only, and never more than the owner's role allows: a scheduled run reads and runs code as its owner but cannot make a person's change (`write`), such as editing a script

Authority is derived live, not stored: there is no grant to mint, revoke, or reap, so a schedule whose owner lost access or whose workspace was archived stops executing with nothing to clean up — each subsequent tick still enqueues a run, which then fails at the mint, until the auto-suspend threshold retires the schedule. No agent has implicit access to any workspace — every run is re-authorized against the owner's current membership.

## RequestContext — how workspace flows through code

The `RequestContext` object is the runtime carrier of workspace identity. Every authenticated operation — whether triggered by the UI, a CLI, an SDK call, or an autonomous agent — produces a RequestContext that threads through the entire call chain.

```python
class RequestContext(BaseModel):
    principal_id: str  # Who: "user-123" or "service:entmoot"
    principal_type: PrincipalType  # "user" | "service" | "execution"
    workspace_id: str  # The active workspace: every read and write
    execution_id: str | None  # Audit trail anchor (minted by Warden)
    scopes: list[str]  # Granted permission scopes
    auth_token: str  # Original token for downstream propagation
    delegate_id: str | None  # Agent acting on behalf of principal
    is_delegated: bool  # True = scheduled/autonomous execution
    platform_role: PlatformRole  # Platform-wide role: "none" | "admin"
```

### How it's created

RequestContext is not constructed by application code — it is **returned by Warden** during authorization. The flow:

1. A request arrives with a Bearer token
2. The `MCPHttpAuthMiddleware` extracts the token and calls Warden's `/authorize` endpoint
3. Warden validates the token, resolves workspace membership, mints an `execution_id`, and returns a complete `RequestContext`
4. The middleware stores it in a Python `ContextVar` — available to all code in that request without explicit threading

```python
# Middleware does this automatically:
context = await warden_resolver(token, workspace_id)
set_request_context(context)

# Any downstream code retrieves it:
ctx = get_request_context()
```

### How it propagates

When service A calls service B, the context travels as HTTP headers:

```python
headers = context.to_headers()
# Produces:
# {
#   "Authorization": "Bearer <token>",
#   "X-Fangorn-Workspace": "ws-123",
#   "X-Fangorn-Execution": "exec-abc"
# }
```

Service B's middleware re-validates with Warden (zero-trust — every hop is authenticated) and produces a fresh RequestContext. The `execution_id` is preserved across hops, creating a single audit trail for the entire operation.

### How it's used

Every service uses RequestContext identically regardless of who initiated the request:

| Consumer | How they get it | What they use |
|----------|----------------|---------------|
| **Xylem** (tool invocation) | Middleware → ContextVar | `ctx.workspace_id` for persistence, catalogue reads and dataset resolution |
| **Entmoot** (worker) | Extracted from job payload | `ctx.workspace_id` for session scoping, `ctx.auth_token` for Xylem calls |
| **Roots** (MCP tools) | Middleware on MCP transport | `ctx.workspace_id` for S3 path scoping |
| **Warden** (audit) | Self-minted during authz | `ctx.execution_id` + `ctx.principal_id` for audit entries |

### UI is one client, not the authority

The UI uses the same token exchange and workspace selection as any other client:

```
UI:  POST /warden/api/v1/token/exchange  → gets execution token for workspace ws-123
CLI: POST /warden/api/v1/token/exchange  → gets execution token for workspace ws-123
SDK: POST /warden/api/v1/token/exchange  → gets execution token for workspace ws-123
```

All three produce identical RequestContexts. The platform cannot distinguish a request from the UI vs. a request from a Python script vs. a request from an autonomous agent — by design. Workspace isolation is a property of the token, not of the client.

### Why this matters

This design means:

- **No UI lock-in** — every platform capability is accessible without the UI
- **Testable in isolation** — integration tests authenticate exactly like users do
- **Autonomous agents are first-class** — a scheduled job acting as its owner gets the same RequestContext as an interactive user
- **Audit is complete** — every operation, regardless of source, has an `execution_id` linking it to a principal + workspace + timestamp
