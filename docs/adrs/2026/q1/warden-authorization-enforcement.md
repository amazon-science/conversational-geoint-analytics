# Warden authorization enforcement

> **Status:** Implemented
> **Component:** Warden
> **Last updated:** March 2026

> **Superseded in part (2026-11-03):** public workspaces are removed (`upstream#1189`).
> The `public` type, its implicit non-member `viewer` role and open question 6
> no longer apply: a workspace's data is readable only by its members, and data
> is shared by copying it into another workspace.
>
> **Superseded in part (2026-11-03, WS1b D9):** readable workspaces are retired.
> The `X-Fangorn-Readable-Workspaces` header, `RequestContext.readable_workspace_ids`
> and the `warden:readable_workspace_ids` claim below are gone; a request reads
> only its own workspace, and Tier 2's graph-derived readable set will not be
> built. Data crosses workspaces only by copy (`upstream#1189`).

## Overview

Warden's authorization surface has the machinery for access control — workspace membership, execution tokens, role assignments — but doesn't enforce most of it. The `authorize` endpoint checks workspace membership and ignores the `action` and `resource` fields. Token exchange mints execution tokens with any requested scope without validation. Execution tokens carry scopes that no downstream service inspects.

This design introduces enforcement in three tiers, each building on the last. Tier 1 activates what already exists. Tier 2 adds resource-scoped permissions. Tier 3 introduces attribute-based conditions for complex policies.

### Current state

```mermaid
graph LR
    subgraph current ["Current authorization flow"]
        req["Request"] --> extauthz["ext_authz<br/><i>Token validation only</i>"]
        extauthz --> service["Service"]
        service --> authorize["POST /authorize<br/><i>Membership check only</i>"]
        authorize --> warden["Warden"]
    end
    style extauthz fill:#BFDBFE,color:#000
    style authorize fill:#BFDBFE,color:#000
    style warden fill:#BFDBFE,color:#000
```

| Component | What it does today | What it ignores |
|---|---|---|
| `ext_authz` | Validates identity JWT, sets `X-Fangorn-User-*` headers | No workspace context, no permission check |
| `POST /authorize` | Checks workspace membership, auto-provisions personal workspace | `action`, `resource`, `context` fields in AuthzRequest |
| `POST /token/exchange` | Mints execution token with requested scopes | No scope validation, no workspace membership check |
| Execution tokens | Carry `warden:scopes` claim | No service checks the scopes |

---

## Execution workspace vs readable workspaces

The platform already has a two-axis workspace model that predates this design:

| Axis | Header | Field | Access | Validated by |
|---|---|---|---|---|
| Execution workspace | `X-Fangorn-Workspace` | `RequestContext.workspace_id` | Read + write | Membership with `owner` or `editor` role |
| Readable workspaces | `X-Fangorn-Readable-Workspaces` | `RequestContext.readable_workspace_ids` | Read only | Membership with any role |

This two-axis model is the data isolation boundary. Xylem scopes all S3 paths and dataset operations to `workspace_id`. The `readable_workspace_ids` field exists on `RequestContext` and propagates through headers, but Xylem doesn't consume it yet — it's plumbing built for cross-workspace reads that hasn't been connected.

### How the axes flow through the system

```mermaid
graph LR
    subgraph client ["Client"]
        ui["UI / Agent"]
    end
    subgraph warden ["Warden authorize"]
        validate["Validate membership<br/><i>write: owner|editor<br/>read: any role</i>"]
    end
    subgraph context ["RequestContext"]
        wsid["workspace_id<br/><i>write target</i>"]
        readable["readable_workspace_ids<br/><i>read-only set</i>"]
    end
    subgraph xylem ["Xylem"]
        store["S3 / datasets<br/><i>scoped to workspace_id</i>"]
    end
    ui -->|"X-Fangorn-Workspace<br/>X-Fangorn-Readable-Workspaces"| validate
    validate --> wsid
    validate --> readable
    wsid --> store
    readable -.->|"not yet consumed"| store
    style validate fill:#BFDBFE,color:#000
    style wsid fill:#BBF7D0,color:#000
    style readable fill:#FED7AA,color:#000
    style store fill:#BBF7D0,color:#000
```

### How each tier interacts with workspace axes

**Tier 1** preserves the two-axis model unchanged. Role-action gating adds a third dimension — the action being performed — but workspace access validation stays exactly as-is. A `viewer` in workspace A can `read` but not `write`, because they lack `owner`/`editor` membership. The role-action map and the workspace write/read split reinforce each other:

| Role | Write workspace | Read workspace | Allowed actions |
|---|---|---|---|
| `viewer` | No | Yes | `read` |
| `member` | No | Yes | `read`, `write`, `execute` |
| `editor` | Yes | Yes | `read`, `write`, `execute` |
| `owner` | Yes | Yes | `read`, `write`, `execute`, `manage` |
| `admin` | Yes | Yes | All actions (wildcard) |

A `member` role with `write` action permission still can't write to a workspace they aren't `owner`/`editor` of — the workspace axis check happens first (line 223 of `authorize.py`), before the action check.

**Tier 2** replaces client-enumerated `readable_workspace_ids` with graph-derived access. Today the UI sends `X-Fangorn-Readable-Workspaces: ws-123,ws-456` and Warden validates each against membership. With the workspace graph, Warden resolves readable workspaces from graph traversal instead:

1. Client sends `X-Fangorn-Workspace: analyst-ws` (execution workspace, write target)
2. Warden checks write membership (existing)
3. Warden traverses the graph from `analyst-ws` via relevant policies (`derived_from`, `monitors`) to resolve readable workspaces
4. `RequestContext.readable_workspace_ids` is populated from graph traversal, not client headers
5. Xylem uses the full set (`workspace_id` + `readable_workspace_ids`) for query scoping

This means a supervisor workspace with `monitors` edges automatically gets read access to monitored workspaces — no header enumeration needed at scale.

**Execution tokens** already carry `warden:readable_workspace_ids` in JWT claims (see `_authorize_execution_token` in `authorize.py:57-68`). When Entmoot delegates execution, it can mint tokens with readable workspace IDs pre-resolved from the graph — same pattern as the `GraphScopedGrant` in the workspace graph design. The resolved set is frozen at mint time for O(1) validation during execution.

---

## Tier 1: enforce existing roles and scopes

Tier 1 makes the authorization system do what it already claims to do. No new tables, no new APIs — just wiring enforcement into existing code paths.

### 1.1 Role-based action gating in authorize

The `AuthzRequest` already accepts `action` and `resource` fields. Warden already stores a `role` on each `user_workspace_membership` row. Connect them.

Define a static role-action map over four actions:

| Action | What it gates |
|---|---|
| `read` | View, list, query, discover, describe — all non-mutating access to data and capabilities |
| `write` | Create or update data (datasets, records, uploads) |
| `execute` | Invoke MCP tools, run agent queries, start workflows — triggers computation with side effects |
| `manage` | Workspace administration: invite/remove members, change roles, update settings, delete workspace. Also controls tool and server visibility within Xylem — which tools are available, which servers are registered, discovery policies |

The action set is intentionally small. `read` collapses list/discover/query into a single non-mutating action. `manage` covers the control plane for both workspace membership and Xylem's tool/data surface. New actions can be added later without schema changes — the role map is a dict, not a migration.

```python
ROLE_PERMISSIONS: dict[str, set[str]] = {
    "viewer": {"read"},
    "member": {"read", "write", "execute"},
    "owner": {"read", "write", "execute", "manage"},
    "admin": {"*"},  # Wildcard — all actions
}
```

In `authorize.py`, after the membership lookup succeeds:

```python
membership = await workspace_store.get_membership(user_id, workspace_id)
if membership is None:
    raise HTTPException(403, "Not a member of this workspace")

if authz_request.action and authz_request.action != "*":
    allowed_actions = ROLE_PERMISSIONS.get(membership.role, set())
    if "*" not in allowed_actions and authz_request.action not in allowed_actions:
        raise HTTPException(
            403, f"Role '{membership.role}' cannot perform '{authz_request.action}'"
        )
```

Callers that don't send `action` get the current behavior (membership check only). This preserves backward compatibility while enabling progressive enforcement.

**Files**: `src/warden/warden/api/routes/authorize.py`, new `src/warden/warden/auth/permissions.py`

### 1.2 Scope and workspace validation on token exchange

`POST /token/exchange` currently accepts any valid identity JWT and mints an execution token with whatever scopes and workspace the caller requests. Add two checks:

1. **Workspace membership**: Before minting, verify the caller is a member of the requested workspace
2. **Scope ceiling**: Define allowed scopes per role, reject requests that exceed the caller's role

```python
# In token_exchange.py, before minting:
membership = await workspace_store.get_membership(user_id, request.workspace_id)
if membership is None:
    raise HTTPException(403, "Not a member of requested workspace")

max_scopes = ROLE_SCOPES.get(membership.role, set())
requested = set(request.scopes)
if not requested.issubset(max_scopes):
    excess = requested - max_scopes
    raise HTTPException(
        403, f"Role '{membership.role}' cannot request scopes: {excess}"
    )
```

Map roles to allowed token scopes (mirrors the action set, plus `platform_admin` for platform-level operations):

```python
ROLE_SCOPES: dict[str, set[str]] = {
    "viewer": {"read"},
    "member": {"read", "write", "execute"},
    "owner": {"read", "write", "execute", "manage"},
    "admin": {"*"},  # Includes platform_admin
}
```

**Files**: `src/warden/warden/api/routes/token_exchange.py`, `src/warden/warden/auth/permissions.py`

### 1.3 Scope checking in downstream services

Execution tokens already carry `warden:scopes`. Add a FastAPI dependency that checks scopes:

```python
# In warden client library
def require_scope(scope: str):
    """FastAPI dependency that validates execution token scopes."""

    async def check(request_context: RequestContext = Depends(get_request_context)):
        if scope not in request_context.scopes:
            raise HTTPException(403, f"Missing required scope: {scope}")

    return Depends(check)
```

Services annotate routes:

```python
@router.post("/datasets", dependencies=[require_scope("write")])
async def create_dataset(...): ...

@router.get("/datasets", dependencies=[require_scope("read")])
async def list_datasets(...): ...
```

Rollout strategy: add `require_scope` to new endpoints first, then progressively add to existing endpoints. Map to the four actions:

- `require_scope("read")` — dataset list/get/query, tool discovery, workspace details
- `require_scope("write")` — dataset create/update, data uploads
- `require_scope("execute")` — tool invocation, agent queries, workflow triggers
- `require_scope("manage")` — member management, workspace settings, tool/server visibility configuration

**Files**: `src/warden/warden/client/dependencies.py`, service route files

### 1.4 Service-to-service token exchange restriction

Token exchange should only be available to service principals (Entmoot delegating to execution workers), not directly to user-facing API calls. Gate by caller type:

```python
if token_claims.get("token_use") == "access":
    # This is a direct user token from Cognito/Keycloak
    # Only allow if the service is acting on behalf of a user (delegation flow)
    if not request.delegate_id:
        raise HTTPException(
            403, "Direct user tokens must use authorize, not token exchange"
        )
```

This ensures users authenticate through the normal `authorize` flow, and only services mint execution tokens for delegated operations.

**Files**: `src/warden/warden/api/routes/token_exchange.py`

### Tier 1 rollout

```mermaid
graph TB
    subgraph tier1 ["Tier 1 enforcement"]
        authorize["POST /authorize<br/><i>+ Role-action check</i>"]
        exchange["POST /token/exchange<br/><i>+ Membership + scope ceiling</i>"]
        service["Service routes<br/><i>+ require_scope()</i>"]
    end
    style authorize fill:#BFDBFE,color:#000
    style exchange fill:#BFDBFE,color:#000
    style service fill:#BBF7D0,color:#000
```

1. Deploy `permissions.py` with role maps
2. Add action gating to `authorize` (backward-compatible — only enforces when `action` is sent)
3. Add workspace + scope validation to `token/exchange`
4. Add `require_scope("read")` to read-only endpoints across services
5. Add `require_scope("write")` to mutating endpoints
6. Add `require_scope("execute")` to agent execution endpoints

### 1.5 ext_authz workspace membership check

`ext_authz.py` currently validates token authenticity but performs zero authorization. Any authenticated user reaches MLflow, Argo, and Grafana. Add a workspace membership check:

```python
# After token validation, check the user has at least one active workspace
memberships = await workspace_store.get_user_memberships(principal_id)
if not memberships:
    return Response(status_code=403, content='{"error": "No workspace access"}')
```

This gates third-party UIs to users who have been provisioned into the platform, not just anyone with a valid Cognito/Keycloak JWT. The ext_authz path doesn't need action gating (these UIs have their own internal authorization), but it should verify the principal is a known platform user.

**Files**: `src/warden/warden/api/routes/ext_authz.py`

### 1.6 Execution token hardening

Three changes to execution token issuance and verification:

**Add `aud` claim** — scope tokens to their intended consumer:

```python
# In signing.py sign():
claims["aud"] = audience or "fangorn-platform"

# In signing.py verify():
jwt.decode(
    token,
    self._public_key,
    algorithms=["ES256"],
    issuer="warden",
    audience="fangorn-platform",
)
```

**Reduce default TTL** — 1 hour instead of 24 hours. Long-running agent executions can request longer TTL explicitly, capped at 4 hours:

```python
MAX_TTL = 14400  # 4 hours
ttl = min(requested_ttl, MAX_TTL)
```

**Re-validate membership on execution token authorize** — add a lightweight membership check in `_authorize_execution_token` to catch revoked access:

```python
# In _authorize_execution_token, after extracting claims:
if workspace_store is not None:
    role = await workspace_store.get_user_role(workspace_id, claims["sub"])
    if role is None:
        return AuthzResponse(authorized=False, reason="Membership revoked", ...)
```

This adds one DB query per execution token validation but provides real-time revocation. Cache-friendly since membership changes are infrequent.

**Files**: `src/warden/warden/auth/signing.py`, `src/warden/warden/api/routes/authorize.py`, `src/warden/warden/api/routes/token_exchange.py`

### 1.7 MCP auth middleware: enforce fail-closed

Audit all `MCPHttpAuthMiddleware` instantiations and ensure `fail_on_auth_error=True`. The `heartwood/mcp/server.py` default is already True, but any custom instantiation that overrides to False is a fail-open bypass. Add a startup warning if `fail_on_auth_error=False` is used outside of test environments.

**Files**: audit `src/roots/`, `src/xylem/` for middleware instantiations

### 1.8 Warden management routes: add manage action check

Warden's workspace CRUD and member management routes use `require_workspace_owner` but don't go through the authorize flow. Wire `manage` action enforcement into these routes by checking the role-action map in the existing dependencies:

```python
async def require_workspace_manager(
    workspace_id: str,
    user_id: str = Depends(get_current_user),
    store: PostgresWorkspaceStore = Depends(get_workspace_store),
) -> str:
    """Verify user has manage action permission on the workspace."""
    role = await require_workspace_member(workspace_id, user_id, store)
    allowed = ROLE_PERMISSIONS.get(role, set())
    if "*" not in allowed and "manage" not in allowed:
        raise HTTPException(403, "Manage access required")
    return role
```

Replace `require_workspace_owner` with `require_workspace_manager` on workspace update, delete, member add, member remove, and member role update routes. This means `admin` role (wildcard) can also manage, not just `owner`.

**Files**: `src/warden/warden/api/dependencies.py`, `src/warden/warden/api/routes/workspaces.py`, `src/warden/warden/api/routes/members.py`

### 1.9 Signing key persistence requirement

Document as a deployment prerequisite: the ES256 signing key must be persisted in an ExternalSecret (AWS) or Kubernetes Secret (local). Ephemeral key generation is acceptable only for local dev. Add a startup log warning when using ephemeral keys:

```python
if private_key_pem is None:
    logger.warning("Using ephemeral signing key — tokens will not survive restarts")
    self._private_key = ec.generate_private_key(ec.SECP256R1())
```

**Files**: `src/warden/warden/auth/signing.py`, `packages/infrastructure/CLAUDE.md` (document requirement)

---

## Tool and server access control

Tool access is a cross-cutting concern that spans Xylem (registry + invocation), Entmoot (agent tool discovery), and Warden (authorization). Today, tool access is completely ungated — any authenticated user can discover all registered tools and invoke any of them. The `tool_group` field on `ServerRegistration` was designed for access control but is only used as an agent configuration hint, not an enforcement boundary.

### Current state

```
User → Xylem → Tool Registry (global, no scoping)
                    ↓
              All servers, all tools visible
                    ↓
              POST /tools/{server}/{tool}/invoke → No authz check beyond authn
```

The `manage` action (defined in Tier 1) was designed to cover tool/server visibility, but Tier 1 only enforces actions at the workspace level. Tool access needs its own authorization surface.

### Tools and workspaces are independent access dimensions

A principal has two independent sets of grants:

- **Workspace grants**: which workspaces the principal can read/write (membership + role)
- **Tool grants**: which servers/tools the principal can discover/invoke

These are **not coupled**. A user with access to ESRI tools has that access regardless of which workspace they're operating in. The workspace determines where data goes (S3 prefix, dataset scoping). The tool grant determines what capabilities the user has. The invocation combines both: "invoke tool X, write results to workspace Y" requires both a tool grant for X and a write workspace grant for Y.

```
Principal
├── Workspace grants          ← "where can I put data?"
│   ├── ws-analyst (owner)
│   └── ws-fleet-review (viewer)
└── Tool grants               ← "what capabilities do I have?"
    ├── esri-server-1 (full)
    ├── ogc-server-noaa (full)
    └── roots-analytics (read_only)
```

### Platform-level: server registration

Server registration, deregistration, and configuration changes are platform administration. These operations change the global tool surface. Gate with a `platform_admin` scope that only the `admin` role receives (via wildcard):

```python
@router.post("/servers", dependencies=[require_scope("platform_admin")])
async def register_server(...): ...

@router.delete("/servers/{server_id}", dependencies=[require_scope("platform_admin")])
async def deregister_server(...): ...
```

Tool search and invocation require `read` and `execute` scopes respectively — already covered by the Tier 1 scope rollout, plus tool grant checks (below).

**Files**: `src/xylem/xylem/api/rest/routes/gateway.py`

### Principal-level: tool grants

Tool access is a principal-level grant, stored in the Tier 2 `resource_permissions` table with `workspace_id = NULL` (workspace-independent):

```sql
-- User can invoke tools on esri-server-1
INSERT INTO resource_permissions
    (workspace_id, principal_id, principal_type, resource_type, resource_id, actions)
VALUES
    (NULL, 'user-123', 'user', 'server', 'esri-server-1', '{read, execute}');

-- All members can discover all servers by default (role-level grant)
INSERT INTO resource_permissions
    (workspace_id, principal_id, principal_type, resource_type, resource_id, actions)
VALUES
    (NULL, 'member', 'role', 'server', NULL, '{read}');

-- Specific tool restriction: user can only invoke QueryFeatures on esri-server-1
INSERT INTO resource_permissions
    (workspace_id, principal_id, principal_type, resource_type, resource_id, actions)
VALUES
    (NULL, 'user-456', 'user', 'tool', 'esri-server-1.QueryFeatures', '{read, execute}');
```

The `resource_type` field distinguishes server-level grants (`server`) from tool-level grants (`tool`). Server-level grants apply to all tools on the server. Tool-level grants override when present, allowing fine-grained control.

### Enforcement points

**Tool search** (`GET /tools/search`, MCP `tools/list`): Xylem checks the principal's tool grants and filters results:

```python
async def search_tools(self, query, context: RequestContext, ...):
    # Get principal's server/tool grants (workspace-independent)
    grants = await self.authz.get_tool_grants(context.principal_id)

    results = await self.registry.search_tools(query, ...)
    return [r for r in results if self._principal_can_discover(r, grants)]
```

**Tool invocation** (`POST /tools/{server}/{tool}/invoke`): Xylem checks the principal's tool grant (can they use this tool?) independently of workspace access (can they write to this workspace?):

```python
async def invoke_tool(self, qualified_name, context: RequestContext, ...):
    server_id, tool_name = decode_qualified_name(qualified_name)

    # Check 1: Does the principal have a tool grant for this server/tool?
    if not await self.authz.can_invoke_tool(context.principal_id, server_id, tool_name):
        raise ToolNotFoundError(tool_name)  # Don't reveal server exists

    # Check 2: Does the principal have write access to the workspace?
    # (Already validated by Warden authorize — workspace_id in context is pre-validated)

    # Both checks pass → invoke
    ...
```

**Agent tool discovery** (Entmoot): Agents discover tools based on the intersection of the principal's tool grants and the agent's `tool_groups` config. An agent can only use tools the principal has access to — the agent definition filters further, but can't expand beyond the principal's grants.

### Default behavior and migration

Before Tier 2 resource permissions are implemented, **all tools are accessible to all authenticated users** (current behavior). Tier 1 scope checks (`require_scope("execute")` on invoke) provide basic gating. Full tool grant enforcement activates when the `resource_permissions` table is deployed (Tier 2).

Default role-level grants ensure backward compatibility:

| Role | Default tool grant |
|---|---|
| `viewer` | `{read}` on all servers (discover only) |
| `member` | `{read, execute}` on all servers |
| `owner` | `{read, execute}` on all servers |
| `admin` | Wildcard (all servers, all tools) |

Admins can then restrict specific users or roles by adding deny grants or narrower tool-level grants that override the defaults.

### Tool grant management

Tool grants are managed through the same Tier 2 resource permissions API, with `resource_type = 'server'` or `resource_type = 'tool'`:

```
POST /api/v1/permissions                    # Grant tool access (admin)
DELETE /api/v1/permissions/{perm_id}        # Revoke tool access (admin)
GET /api/v1/permissions?resource_type=server # List tool grants
```

Platform-level tool grants (`workspace_id = NULL`) require `platform_admin` scope. This is how admins onboard tools for specific users or roles.

### Hydrated workspaces with inaccessible tools

When a workspace contains data created by a tool the current user doesn't have access to:

- **The data is readable** — workspace grant controls data access, not tool grants
- **The tool is not invocable** — the user can see the dataset, its provenance, and its schema, but can't re-run the tool that created it
- **Agent planning should be aware** — when Entmoot plans execution, it should filter available tools by the principal's tool grants *before* planning. A plan that references tool X when the principal can't invoke it will fail at execution. Entmoot's tool discovery already does this filtering via `search_tools`, which will respect grants once enforcement is active

This is the correct security posture: data access and tool access are independent. A supervisor can read fleet analysis results without having access to the fleet analysis tools. An analyst can see MLOps model outputs without being able to retrain models.

---

## Tier 2: resource-scoped permissions

Tier 1 answers "can this role do this action?" Tier 2 answers "can this principal do this action on this specific resource?"

### 2.1 Resource permission table

```sql
CREATE TABLE resource_permissions (
    id              TEXT PRIMARY KEY DEFAULT gen_random_uuid()::text,
    workspace_id    TEXT NOT NULL REFERENCES workspaces(id),
    principal_id    TEXT NOT NULL,           -- user ID or service principal
    principal_type  TEXT NOT NULL,           -- 'user', 'service', 'role'
    resource_type   TEXT NOT NULL,           -- 'dataset', 'workflow', 'model', 'server'
    resource_id     TEXT,                    -- NULL = all resources of this type
    actions         TEXT[] NOT NULL,         -- {'read', 'write', 'execute', 'manage'}
    created_at      TIMESTAMPTZ DEFAULT now(),
    expires_at      TIMESTAMPTZ,            -- NULL = no expiry
    created_by      TEXT NOT NULL
);

CREATE INDEX idx_rp_lookup ON resource_permissions
    (workspace_id, principal_id, resource_type);
CREATE INDEX idx_rp_resource ON resource_permissions
    (workspace_id, resource_type, resource_id);
```

### 2.2 Permission evaluation

Extend `authorize` to check resource permissions when `resource` is provided:

```
1. Check workspace membership (existing)
2. Check role-action permission (Tier 1)
3. If resource specified:
   a. Check resource_permissions for (workspace, principal, resource_type, resource_id, action)
   b. Fall back to wildcard (resource_id = NULL) for type-level grants
   c. Fall back to role-level grant (principal_type = 'role', principal_id = membership.role)
```

The evaluation order means role-based access (Tier 1) is the floor — resource permissions can only further restrict or grant access to specific resources beyond what the role provides.

### 2.3 Cross-workspace read via workspace graph

Integrate with the workspace relationship graph to replace client-enumerated `X-Fangorn-Readable-Workspaces` with graph-derived access. See "How each tier interacts with workspace axes" above for the full flow.

The authorize endpoint changes from validating a client-supplied list to resolving the list itself:

```python
# Before (Tier 1): client enumerates, Warden validates
requested_readable = parse_header(x_fangorn_readable_workspaces)
invalid = set(requested_readable) - read_workspaces
if invalid:
    return denied()

# After (Tier 2): Warden resolves from graph
graph_readable = await workspace_store.get_reachable_workspaces(
    workspace_id=workspace_id,
    policies=["data_flow", "monitors", "derived_from"],
    access_level="read",
)
# Client can still request a subset (for performance), but can't exceed graph-derived set
if requested_readable:
    readable = set(requested_readable) & graph_readable
else:
    readable = graph_readable
```

Xylem then uses the full set for cross-workspace queries — `workspace_id` for writes, `readable_workspace_ids` for reads. This is where the currently unconnected `readable_workspace_ids` plumbing gets activated: Xylem's dataset list and query operations scope to `{workspace_id} ∪ readable_workspace_ids` for reads, and `workspace_id` only for writes.

### 2.4 Delegation grants

When Entmoot delegates execution to a worker, it mints an execution token scoped to specific resources:

```python
class DelegationGrant(BaseModel):
    delegate_id: str  # The worker/agent receiving the grant
    workspace_id: str
    resource_permissions: list[ResourceScope]
    ttl_seconds: int = 300  # 5-minute default


class ResourceScope(BaseModel):
    resource_type: str  # 'dataset', 'tool', 'server'
    resource_id: str | None  # NULL = all of type
    actions: list[str]  # ['read', 'execute']
```

The execution token's `warden:scopes` claim becomes a list of `ResourceScope` objects rather than flat strings. Downstream services validate against these structured scopes.

### 2.5 Permission management API

```
POST   /api/v1/workspaces/{id}/permissions          # Grant permission
DELETE /api/v1/workspaces/{id}/permissions/{perm_id} # Revoke permission
GET    /api/v1/workspaces/{id}/permissions           # List permissions
GET    /api/v1/workspaces/{id}/permissions/check     # Check specific permission
```

Only `owner` and `admin` roles can manage permissions. The `check` endpoint supports dry-run authorization queries from the UI ("can I do X?").

**Files**: new `src/warden/warden/api/routes/permissions.py`, `src/warden/warden/domain/models/permission.py`, `src/warden/warden/infrastructure/persistence/permission_store.py`

---

## Tier 3: attribute-based conditions

Tier 2 answers "can this principal do this action on this resource?" Tier 3 adds "...under these conditions?"

### 3.1 Condition expressions

Attach conditions to resource permissions:

```sql
ALTER TABLE resource_permissions
    ADD COLUMN conditions JSONB DEFAULT '{}';
```

Conditions are evaluated at authorization time against request context:

```json
{
    "time_window": {"after": "08:00", "before": "18:00", "timezone": "UTC"},
    "ip_range": ["10.0.0.0/8"],
    "classification": {"max_level": "SECRET"},
    "mfa_required": true
}
```

### 3.2 Policy engine integration

For complex policies that exceed what JSON conditions can express, integrate an external policy engine. Two candidates:

| Engine | Pros | Cons |
|---|---|---|
| **OPA (Rego)** | Mature, widely adopted, good k8s integration | Rego learning curve, separate sidecar |
| **Cedar (AWS)** | Purpose-built for authorization, Rust performance, formal verification | Newer ecosystem, AWS-aligned |

The integration point is a policy evaluation hook in the authorize flow:

```python
async def evaluate_policy(
    principal: str,
    action: str,
    resource: str,
    context: dict,
) -> PolicyDecision:
    """Delegate to external policy engine for complex conditions."""
```

Warden remains the authorization decision point. The policy engine provides additional condition evaluation — Warden combines its own role/resource checks with the engine's decision.

### 3.3 Audit log

Every authorization decision (permit or deny) gets logged:

```sql
CREATE TABLE authorization_audit (
    id              TEXT PRIMARY KEY DEFAULT gen_random_uuid()::text,
    timestamp       TIMESTAMPTZ DEFAULT now(),
    principal_id    TEXT NOT NULL,
    workspace_id    TEXT,
    action          TEXT NOT NULL,
    resource_type   TEXT,
    resource_id     TEXT,
    decision        TEXT NOT NULL,       -- 'permit', 'deny'
    reason          TEXT,                -- 'role_insufficient', 'scope_missing', etc.
    policy_chain    JSONB DEFAULT '[]',  -- Which checks ran and their results
    request_context JSONB DEFAULT '{}'   -- IP, user-agent, etc.
);
```

This provides the compliance trail needed for regulated environments and the data needed to tune policies.

---

## Authorization flow after all tiers

```mermaid
graph TB
    subgraph request ["Inbound request"]
        client["Client<br/><i>JWT + workspace header</i>"]
    end
    subgraph gateway ["Envoy Gateway"]
        extauthz["ext_authz<br/><i>Token validation</i>"]
    end
    subgraph warden ["Warden authorization"]
        membership["Membership check"]
        role["Role-action gate<br/><i>Tier 1</i>"]
        resource["Resource permission<br/><i>Tier 2</i>"]
        conditions["Condition evaluation<br/><i>Tier 3</i>"]
        audit["Audit log"]
    end
    subgraph service ["Service"]
        scope["Scope check<br/><i>require_scope()</i>"]
        handler["Request handler"]
    end
    client --> extauthz
    extauthz --> membership
    membership --> role
    role --> resource
    resource --> conditions
    conditions --> audit
    audit --> scope
    scope --> handler
    style extauthz fill:#BFDBFE,color:#000
    style membership fill:#BFDBFE,color:#000
    style role fill:#BFDBFE,color:#000
    style resource fill:#BBF7D0,color:#000
    style conditions fill:#FED7AA,color:#000
    style audit fill:#FED7AA,color:#000
    style scope fill:#DDD6FE,color:#000
    style handler fill:#DDD6FE,color:#000
```

---

## Implementation order

| Phase | Tier | Work | Estimated scope |
|---|---|---|---|
| 1 | 1.1 | Role-action map + authorize enforcement | 1 file new, 1 file modified |
| 2 | 1.2 | Token exchange validation | 1 file modified |
| 3 | 1.4 | Service-to-service restriction on exchange | 1 file modified |
| 4 | 1.6 | Execution token hardening (`aud`, TTL, re-validation) | 3 files modified |
| 5 | 1.5 | ext_authz workspace membership check | 1 file modified |
| 6 | 1.8 | Warden management routes `manage` action check | 3 files modified |
| 7 | 1.3 | `require_scope` dependency + initial route annotations | 1 file modified, N route files |
| 8 | 1.7 | MCP fail-closed audit | Audit + fix instantiations |
| 9 | 1.9 | Signing key persistence + startup warning | 2 files modified |
| 10 | T1 | Server registration gating (`require_scope("platform_admin")`) | 1 file modified |
| 11 | 2.1-2.2 | Resource permission table + evaluation | 3 new files, 1 migration |
| 12 | 2.2 | Tool grant enforcement in Xylem (search + invoke filtering) | 2 files modified |
| 13 | 2.3 | Workspace graph integration | Depends on workspace graph |
| 14 | 2.4-2.5 | Delegation grants + permission API | 2 new files |
| 15 | 3.1-3.3 | Conditions, policy engine, audit | 2 new files, 1 migration |

Phases 1-4 close both critical and all high-severity vulnerabilities. Phases 5-9 complete Tier 1 hardening. Phase 10 gates server registration as platform admin. Phases 11-12 deploy resource permissions and tool grant enforcement. Phases 13-15 add graph integration, delegation, and attribute-based policies.

Tier 1 is the immediate priority. It closes the enforcement gap with no schema changes and preserves backward compatibility for callers that don't send `action` fields.

The four-action model (`read`, `write`, `execute`, `manage`) plus `platform_admin` for platform-level operations applies across all tiers. Tier 1 uses actions for role gating and scope ceilings. Tier 2 uses them in resource permission grants (including tool grants). Tier 3 uses them as inputs to condition evaluation.

## Workspace types and tenancy boundaries

### Current workspace types

Warden enforces three workspace types today via a CHECK constraint:

| Type | Semantics | Behavior |
|---|---|---|
| `personal` | Single-user, auto-provisioned on first login | Cannot add members, cannot delete |
| `team` | Shared workspace with explicit membership | Owner can invite members, assign roles |
| `public` | Discoverable by all users in the deployment | Listed for all users; non-members get implicit `viewer` role |

These types drive behavioral constraints (can you add members? can you delete it?) but not authorization policy. A `viewer` in a `team` workspace and a `viewer` in a `public` workspace have identical permissions. The type is a UX and lifecycle concern, not a security boundary.

### What workspace types don't do (and shouldn't)

Workspace types are **not** an organizational hierarchy. They don't express "this team workspace belongs to org X" or "this public workspace is visible only within division Y." Introducing org-scoped visibility or hierarchical team nesting into workspace types would couple tenancy topology to the authorization model — the wrong place to put it.

### Design constraints for multi-tenancy

The authorization tiers in this design are scoped to a **single deployment** (one Fangorn cluster, one Warden database, one set of workspaces). This is intentional. Multi-organization tenancy introduces questions that cut deeper than authorization:

- **Data residency**: Which S3 bucket, which RDS instance, which region?
- **Cost attribution**: Per-org billing for compute, storage, Bedrock invocations
- **Blast radius**: A bad deployment or noisy neighbor in one org shouldn't affect another
- **Compliance boundaries**: Different orgs may require different classification levels

These are infrastructure topology decisions, not authorization policy decisions. Two plausible paths:

**Cellular architecture** — each org gets its own Fangorn deployment (EKS cluster, RDS, S3 bucket). Authorization stays single-tenant per cell. Cross-org collaboration happens at the edge (shared data exchange, federated identity) rather than inside the authorization model. This is the simplest path for cost isolation and blast radius.

**Shared cluster with tenant isolation** — one EKS cluster with namespace-per-org or workspace-prefix-per-org. Authorization adds a `tenant_id` dimension to every check. This is cheaper for small orgs but harder to enforce isolation guarantees.

### What this design preserves for either path

The authorization model in Tiers 1-3 is deliberately **tenant-unaware**:

- **No `org_id` or `tenant_id` in the schema.** Workspace IDs, membership, resource permissions, and the workspace graph all operate within a single deployment. If multi-tenancy arrives via cellular architecture, nothing changes — each cell has its own Warden.

- **No cross-deployment references.** The workspace graph edges, resource permissions, and delegation grants all reference workspace IDs within the same database. No foreign keys to external systems.

- **Workspace types remain behavioral, not organizational.** `personal`/`team`/`public` describe lifecycle and membership rules, not tenancy scope. A future multi-tenant model could add `org_id` to the `workspaces` table as a partition key without changing workspace types or the authorization tiers.

- **The policy engine hook (Tier 3) is the multi-tenancy extension point.** If shared-cluster tenancy is chosen, org-scoped policies ("user in org A cannot access workspaces in org B") are expressed as policy engine rules, not as changes to Warden's core authorization logic. The `evaluate_policy()` hook receives full request context including any future `org_id` claim.

```
Single-tenant (now)          Cellular multi-tenant          Shared-cluster multi-tenant
┌──────────────────┐         ┌──────────────────┐          ┌──────────────────────────┐
│ Warden           │         │ Cell A: Warden   │          │ Warden                   │
│ ├─ Tiers 1-3     │         │ ├─ Tiers 1-3     │          │ ├─ Tiers 1-3             │
│ ├─ workspace     │    →    │ └─ own DB/S3     │    or    │ ├─ workspace graph       │
│ │  graph         │         │ Cell B: Warden   │          │ ├─ tenant_id on workspace│
│ └─ single DB     │         │ ├─ Tiers 1-3     │          │ └─ policy engine rules   │
└──────────────────┘         │ └─ own DB/S3     │          │    for org isolation     │
                             └──────────────────┘          └──────────────────────────┘
```

The key invariant: **authorization enforcement (Tiers 1-3) never needs to know about organizational boundaries.** Either cells provide the boundary (cellular), or the policy engine provides it (shared cluster). Warden's core logic stays the same.

---

## Security audit: current vulnerabilities

This section catalogs vulnerabilities in the current codebase that this design must close. Organized by severity.

### Critical: token exchange is an open privilege escalation

`POST /api/v1/token/exchange` (`token_exchange.py`) accepts any valid identity JWT and mints an execution token with **any requested scopes and any workspace binding** — no membership check, no scope validation. A user with a valid Cognito JWT can:

1. Request `scopes: ["admin", "manage"]` and get them
2. Bind to `workspace_id: "any-workspace-id"` they aren't a member of
3. Use the resulting execution token to bypass all authorize checks (execution tokens skip the membership path entirely — `_authorize_execution_token` trusts the claims)

**Closed by**: Tier 1.2 (workspace membership + scope ceiling on exchange) and Tier 1.4 (restrict exchange to service principals).

### Critical: execution tokens bypass all authorization

When `authorize.py` receives a Warden execution token (lines 158-165), it calls `_authorize_execution_token` which trusts **all claims verbatim** — workspace, scopes, readable workspaces, delegate identity. No re-validation against the workspace store. Combined with the open token exchange above, this creates a full authorization bypass: mint a token with arbitrary claims, present it to any service, get access.

**Closed by**: Tier 1.2 closes the minting side. Additionally, `_authorize_execution_token` should validate that the workspace still exists and the subject still has membership (tokens can outlive membership revocation given the 86400s default TTL).

### High: ext_authz returns identity without authorization

`ext_authz.py` validates that a JWT is authentic, then returns `X-Fangorn-User-Id` and `X-Fangorn-User-Email` headers. It performs **zero authorization** — no workspace check, no role check, no action check. Any authenticated user reaches MLflow, Argo, and Grafana dashboards. These services trust the injected identity headers.

**Closed by**: ext_authz should check workspace membership or at minimum validate that the user has an active workspace. Currently not addressed by the tier design — add as Tier 1 work: ext_authz should call the authorize logic or at least check that the principal has any active membership.

### High: worker builds RequestContext with empty scopes and hardcoded principal

`entmoot/application/worker.py:178-189` constructs a `RequestContext` with:
- `principal_id="system"` — a fabricated identity, not a real principal
- `scopes=[]` — empty, so any future `require_scope` check would deny it
- `auth_token=job.auth_token` — the original user's token, but the context says `principal_type="service"` with `principal_id="system"`

This creates an identity laundering path: user request → Entmoot → worker drops user identity, becomes "system" with the user's token. Downstream services see "system" as the principal but the token authenticates as the original user.

**Closed by**: Workers should use properly delegated execution tokens (Tier 1.2 + 1.4). The delegation should preserve the original principal_id as the subject and set delegate_id to the worker identity. `job_main.py` already does this correctly (uses `exchange_token`), but `worker.py` fabricates context directly.

### High: MCP auth middleware defaults to fail-open

`MCPHttpAuthMiddleware` defaults `fail_on_auth_error=False` (line 97). When auth fails — invalid token, no resolver configured, Warden unreachable — the request **proceeds without context**. Individual MCP tools must check `get_request_context() is None` and fail, but this is not enforced.

**Closed by**: Not directly addressed by the tier design. All MCP server instantiations should use `fail_on_auth_error=True` (the `heartwood/mcp/server.py` default is already True at line 569, but custom middleware instantiations may override). Audit all middleware instantiations.

### High: Warden management APIs have no AuthMiddleware

Warden's own routes (`/api/v1/workspaces`, `/api/v1/workspaces/{id}/members`) use per-route `Depends(get_current_user)` for auth but have **no AuthMiddleware**. This means:

- The `authorize` endpoint itself has no auth requirement — it accepts the token in the `Authorization` header as the thing being validated, not as proof of the caller's identity. This is by design (services call authorize on behalf of users).
- But workspace CRUD and member management routes rely solely on `get_current_user` which validates the JWT but doesn't go through the authorize flow. There's no workspace-level action gating on these routes.

**Partially addressed by**: Tier 1.1 would add action gating, but Warden's management routes use `require_workspace_owner` directly rather than calling its own authorize endpoint. These routes need `manage` action checks added to their dependency chain.

### Medium: S3 path traversal via workspace_id

`s3_handler.py:46` builds S3 keys as `{prefix}/{workspace_id}/{source}/{id}{ext}`. The `workspace_id` comes from `RequestContext` which comes from the `X-Fangorn-Workspace` header validated by Warden. If workspace_id validation is bypassed (via the execution token vulnerability above), an attacker could read/write S3 objects in any workspace's path.

**Closed by**: Tier 1.2 (workspace validation on token exchange) closes the minting path. S3 handler itself has no independent authorization — it trusts the workspace_id in the context completely. This is acceptable if the context is always Warden-validated, but defense-in-depth would add S3 bucket policy restrictions per workspace prefix.

### Medium: execution token TTL of 86400s (24 hours)

`token_exchange.py:85` uses a 24-hour default TTL. If a user's workspace membership is revoked, their execution token remains valid for up to 24 hours. Execution tokens are verified locally via ES256 signature (`signing.py:95-100`) with no revocation check.

**Partially closed by**: Tier 1.2 validates membership at mint time, but doesn't address revocation. Options: shorter TTL (1 hour), token revocation list (adds complexity), or re-validation of workspace membership in `_authorize_execution_token` (adds a DB call but provides real-time revocation).

### Medium: no audience claim in execution tokens

Execution tokens (`signing.py:66-81`) have no `aud` claim. Any service that can verify Warden's public key accepts any execution token — there's no way to scope a token to a specific service. A token minted for Entmoot worker execution is equally valid when presented to Xylem or Warden itself.

**Addressed by**: Tier 2.4 (delegation grants with structured resource scopes) partially addresses this by scoping what the token can do, even if it doesn't restrict which service accepts it. Adding an `aud` claim is a low-cost improvement that could be done in Tier 1.

### Medium: ephemeral signing key by default

`signing.py:37` generates an ephemeral EC key when no PEM is provided. On pod restart, all previously issued execution tokens become invalid (new key, different signatures). In production, the signing key should be loaded from a persistent secret.

**Not addressed by**: the tier design. Operational concern — ensure signing key is persisted in ExternalSecret for AWS deployments. Document as a deployment requirement.

### Medium: tool invocation has no authorization beyond authentication

`POST /tools/{server_id}/{tool_name}/invoke` on Xylem requires a valid `RequestContext` (authenticated user) but performs no authorization check on whether the user should have access to that specific tool or server. Any authenticated user can invoke any registered tool — including MLOps pipeline tools, admin tools, or tools intended for specific teams. Tool discovery (`GET /tools/search`) similarly returns all tools globally with no workspace scoping.

The `tool_group` field on `ServerRegistration` was designed for access control ("Optional tool group for access control. None means globally accessible") but is only consumed by Entmoot's agent `tool_groups` config as a discovery hint. It is not enforced at the Xylem invocation boundary.

**Closed by**: Tier 1 scope gating (`require_scope("execute")` on invoke, `require_scope("read")` on search) provides basic action control. Workspace-scoped tool visibility (Tool access control section, phases 11-12) provides the real enforcement — tools are only discoverable and invocable within workspaces that have been granted access to their server.

### Low: header injection via X-Fangorn-* headers

Clients send `X-Fangorn-Workspace` and `X-Fangorn-Readable-Workspaces` headers directly. While Warden validates these against membership, the ext_authz flow for MLflow/Argo/Grafana injects `X-Fangorn-User-Id` and `X-WEBAUTH-USER` as trusted identity headers. If a client sends these headers directly, Envoy Gateway should strip them before ext_authz processing — otherwise a client could spoof identity headers on routes that don't go through ext_authz.

**Partially addressed by**: Envoy Gateway SecurityPolicy config should use `headersToBackend` (which it does) to control which headers are forwarded. Verify that client-supplied `X-Fangorn-User-*` headers are stripped and only ext_authz-injected ones reach upstream services.

### Low: authorize endpoint information leakage

`authorize.py` returns different error messages for different failure modes: "Authentication required", "Invalid or expired token", "Access denied", "Workspace provisioning failed", "Workspace service unavailable". An attacker can distinguish between "token is invalid" and "token is valid but no access" — this reveals whether a workspace exists and whether a user is a member.

**Not directly addressed by**: the tier design. Consider returning a uniform "Access denied" for all authorization failures (already done for some paths). Log detailed reasons server-side only.

### Summary: what each tier closes

| Vulnerability | Severity | Closed by |
|---|---|---|
| Token exchange privilege escalation | Critical | Tier 1.2 + 1.4 |
| Execution tokens bypass authorization | Critical | Tier 1.2 (minting) + 1.6 (re-validation, TTL, `aud`) |
| ext_authz returns identity without authz | High | Tier 1.5 (membership check) |
| Worker identity laundering | High | Tier 1.2 + 1.4 (proper delegation) |
| MCP fail-open default | High | Tier 1.7 (fail-closed audit) |
| Warden management routes lack action gating | High | Tier 1.8 (`require_workspace_manager`) |
| S3 path traversal via workspace_id | Medium | Tier 1.2 (closes minting path) |
| 24-hour execution token TTL | Medium | Tier 1.6 (1-hour default, 4-hour cap) |
| No audience claim on execution tokens | Medium | Tier 1.6 (`aud` claim) |
| Ephemeral signing key | Medium | Tier 1.9 (persistence requirement + warning) |
| Tool invocation ungated | Medium | Tier 1 scopes (phase 10) + Tier 2 tool grants (phases 11-12) |
| Header injection via X-Fangorn-* | Low | Envoy Gateway config verification (operational) |
| Authorize endpoint info leakage | Low | Uniform error messages (low priority) |

---

## Open questions

1. **Role hierarchy**: Should `owner` implicitly have all `member` permissions, or should each role's permissions be explicitly enumerated? Explicit is clearer but requires updating multiple entries when a new action is added. The design above uses explicit sets.

2. **Default workspace behavior**: Today, Warden auto-provisions a personal workspace for new users. Should auto-provisioned workspaces get a default set of resource permissions, or start with role-only access (Tier 1)?

3. **Scope format migration**: Tier 2 changes execution token scopes from flat strings (`"read"`, `"write"`) to structured `ResourceScope` objects. This requires a migration path — services must accept both formats during rollout. Use a version claim in the token (`warden:scope_version: 2`)?

4. **Policy engine selection**: OPA vs Cedar for Tier 3. Cedar's formal verification properties are attractive for authorization (provably no unintended access), but OPA has broader ecosystem support. Defer decision until Tier 2 is complete.

5. **Audit log retention**: How long to retain authorization audit records? Compliance requirements vary by deployment. Make retention configurable with a sensible default (90 days).

6. **Public workspace role ceiling**: Public workspaces grant implicit `viewer` access to all authenticated users. With Tier 1 action gating, `viewer` permits `read`/`list`/`discover`. Should public workspaces support elevated roles via explicit membership (e.g., a user is `viewer` by default but `editor` if explicitly added), or is `viewer` the ceiling for public data?

---

## References

- Current authorize logic: `src/warden/warden/api/routes/authorize.py`
- Current token exchange: `src/warden/warden/api/routes/token_exchange.py`
- Execution token signing: `src/warden/warden/auth/signing.py`
- Warden client library: `src/warden/warden/client/`
- Workspace graph design: warden-workspace-graph.md
- Authorization models: `src/warden/warden/models/authorization.py`
