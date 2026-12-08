# PDR-001: Workspace isolation boundary

> **Status:** Proposed
> **Date:** 2026-06-16
> **Triggered by:** `upstream#446`, `upstream#447`, team confusion during June 8–11 incident

## Context

The team lacked a clear answer to: "When should a tool or dataset be workspace-scoped vs. globally available?" This surfaced as a blocker when platform tools became accidentally pinned to a single workspace (heartbeat re-introspection bug, fixed in `upstream!302`). The fix made all platform servers global, but the team wasn't sure if that was a stopgap or the intended design.

Two product goals are in tension:

- **Workspace Isolation** (security pillar) — data compartmentalization, per-mission boundaries, auditability
- **Knowledge Discovery** (capability pillar) — agentic search across disparate sources, maximum tool availability

## Decision

There are three separate access concerns. The workspace boundary governs one of them.

### The three axes

| Concern | What it controls | Governed by | Workspace-scoped? | Enforced today? |
|---------|-----------------|-------------|:------------------:|:---------------:|
| **Data access** | Who can read/write workspace objects, sessions, memory, audit | Workspace membership (viewer/member/owner) | **Yes** — always | Yes |
| **Tool visibility** | Which tools appear in an agent's tool menu | Tool registry scope (`mcp_tools.workspace_id`) | **No** — platform tools are globally visible | Yes |
| **Tool access** | Who is authorized to invoke a specific tool | Workspace scope check + Warden resource grants (future) | Workspace scope: yes. Per-tool grants: not yet. | Partial — scope check only |

These are orthogonal in the end-state. Today, visibility and access are effectively the same thing: if you can see it, you can invoke it. The separation becomes real when per-tool grants activate.

### Data access: workspace-scoped, always

| Resource | Scoped to workspace | Rationale |
|----------|:-------------------:|-----------|
| Datasets / workspace objects | Yes | Data belongs to a team or mission |
| Chat sessions and execution history | Yes | Conversations are private to the workspace |
| Agent memory | Yes | Context is workspace-specific |
| Audit log entries | Yes | Accountability per boundary |
| S3 data paths | Yes | Physical isolation of artifacts |
| Model capabilities (trained models) | Yes | Model is derived from workspace data — leaking it leaks the training data |

### Tool visibility: global by default

| Resource | Scoped to workspace | Rationale |
|----------|:-------------------:|-----------|
| Platform tools (ESRI, OGC, analytics, geospatial, etc.) | **No** | Infrastructure capabilities, not workspace artifacts |
| Roots servers | **No** | Shared compute workers |
| System agents | **No** | Platform defaults available everywhere |
| Model capabilities | **Yes** | Workspace-produced artifact — visibility implies the capability exists, which leaks information about the training data |

A tool is workspace-scoped in the visibility sense **only** when it is a workspace-produced artifact (today: model capabilities). Everything else is globally discoverable.

### Tool access: two enforcement layers

Tool invocation has two gates, enforced in order:

| Gate | What it checks | Enforced today? |
|------|---------------|:---------------:|
| **Workspace scope** | Tool's `workspace_id` matches caller's workspace | **Yes** — `WorkspaceAccessDeniedError` before connector opens |
| **Warden resource grant** | Caller holds `execute` grant on `tool:{server_id}.{tool_name}` | **No** — schema and check path exist but no grants are seeded; all tools are implicitly accessible to workspace members |

**Today's actual behavior:** If you're a member of the workspace and the tool is visible to you (global or workspace-scoped to yours), you can invoke it. There is no per-tool authorization. The workspace boundary is the only invocation gate that fires.

**Planned:** Warden resource grants on capabilities as a Tier 2 resource type. The `resource_permissions` table, `check_resource_permission()` call path, and `has_any_permissions()` backward-compatibility gate are already in code but dormant. When activated, this introduces:

- Per-tool `execute` grants (workspace-scoped or principal-scoped)
- `platform_mleng` realm role carrying default ML tool grants across workspaces
- Backward-compat gate: if no grants exist for a resource type, enforcement is skipped (open by default → closed once first grant is created)

The workspace boundary **does not** gate tool access for platform tools. Today nothing else does either — all visible tools are invokable by all workspace members.

### What this means in practice

- All platform roots servers register with `metadata.global=true`
- `mcp_tools.workspace_id` is `NULL` for infrastructure tools (globally visible)
- `mcp_tools.workspace_id` is set only by `roots-mlops-capabilities` for trained model capabilities
- Tool *discovery* is unrestricted — agents see all global tools plus workspace-scoped capabilities they own
- Tool *invocation* of workspace-scoped tools enforces workspace ownership (`WorkspaceAccessDeniedError` before connector session opens)
- Tool *invocation* of global tools has **no authorization gate today** — workspace membership is sufficient

## Non-goals (things we're explicitly not doing)

1. **Per-workspace tool allowlists** — No mechanism to restrict which global tools a workspace can see. Discoverability is a feature, not a risk. If a tool shouldn't exist in a deployment, don't deploy the server.
2. **Tool-level RBAC beyond workspace scope** — Within a workspace, all members can invoke all visible tools today. Per-tool authorization (Warden Tier 2 resource grants) is architecturally present but dormant — deferred to capability-grant activation.
3. **Workspace-scoped server registration** — No "private MCP server visible only to my workspace" concept today. The `default_workspace_id` stamping mechanism exists in code but has no UX path and no product requirement driving it.

## Consequences

- The Knowledge Discovery pillar is unblocked — agents can always discover and use all platform tools regardless of workspace
- Deployments that need tool compartmentalization must do so at the **deployment level** (don't deploy the server) rather than the workspace level
- If a future deployment requires workspace-level tool restriction (e.g., classification boundaries where even *knowing* a tool exists is sensitive), this decision needs revisiting — file as a PDR amendment, not a feature request

## How to revisit

If you think this decision is wrong for a specific scenario, open a new PDR that cites this one. Don't re-litigate in Slack — write the counter-argument and the specific customer/compliance requirement that drives it.
