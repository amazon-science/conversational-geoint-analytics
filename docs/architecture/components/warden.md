# Warden — Authorization

## Why Warden exists

A multi-tenant platform where AI agents execute tools on behalf of users has a uniquely dangerous authorization surface:

1. **Workspace isolation cannot be optional** — if a misconfigured MCP server forgets to filter by workspace, data leaks silently. Every service must resolve the caller's workspace the same way, from one authority.
2. **Every request must be authenticated without latency** — calling the identity provider (Keycloak/Cognito) per request adds round-trips and a single point of failure. Warden is the single authority every service asks, so no service embeds provider-specific validation logic and none of them call the IdP per request.
3. **Agents act on behalf of users** — a scheduled job or autonomous agent needs to perform actions with a user's permissions without holding their credentials. Standard OAuth has no delegation model for this.
4. **Multiple identity providers** — the platform runs locally with Keycloak and in AWS with Cognito. Without centralized token validation, every service would implement provider-specific logic.
5. **Compliance requires audit** — who accessed what, when, with what authorization. Without an append-only audit trail at the authorization boundary, compliance is manual reconstruction.

Without Warden, workspace isolation depends on every service implementing it correctly, service-to-service auth requires shared secrets, delegation is impossible, and audit is nonexistent.

```mermaid
graph TB
    envoy["Envoy Gateway"] -->|"ext-authz<br/>(MLflow, Grafana routes)"| extauthz
    services["Platform services<br/><i>xylem, entmoot, roots</i>"] -->|"validate + resolve<br/>(per request, in-process)"| api

    subgraph warden ["Warden"]
        extauthz["ext-authz Handler<br/><i>Token validate + workspace check,<br/>or platform-admin check (Grafana)</i>"]
        api["REST API<br/><i>accounts, users, sessions</i>"]

        extauthz --> auth["Auth Module<br/><i>JWT validation, token exchange</i>"]
        extauthz --> permissions["Permissions<br/><i>RBAC, caller-type gating</i>"]

        api --> workspace["Workspace Module<br/><i>Create, share, transfer</i>"]
        api --> grants["Delegation<br/><i>Derived authority, no stored grant</i>"]
        api --> auth

        workspace --> infra["Infrastructure<br/><i>Postgres client</i>"]
        grants --> infra
        auth --> infra
        audit["Audit Module<br/><i>Append-only log</i>"] --> infra
    end

    auth -->|"JWKS fetch"| idp["Identity Provider<br/><i>Keycloak / Cognito</i>"]
    infra --> postgres[("PostgreSQL")]

    style extauthz fill:#FED7AA,color:#000
    style api fill:#FED7AA,color:#000
    style auth fill:#FED7AA,color:#000
    style permissions fill:#FED7AA,color:#000
    style workspace fill:#FED7AA,color:#000
    style grants fill:#FED7AA,color:#000
    style audit fill:#FED7AA,color:#000
    style infra fill:#f5f5f5,color:#000
    style envoy fill:#f5f5f5,color:#000
    style idp fill:#BFDBFE,color:#000
    style postgres fill:#f5f5f5,color:#000
```

## Features

### Authentication

| Feature | Description |
|---------|-------------|
| **Multi-provider JWT validation** | Validate tokens from Keycloak (local) or Cognito (AWS) with JWKS caching |
| **Token exchange** | Exchange identity JWT for Warden-signed execution token (ES256, fast local verification) |
| **Session management** | Cookie-based sessions for browser UI; session tracking with IP, user-agent, expiry |
| **Personal workspace** | First browser login creates one; an API principal calls `POST /api/v1/workspaces/personal` (idempotent). It cannot be archived |

### Authorization

| Feature | Description |
|---------|-------------|
| **ext-authz integration** | Envoy calls Warden for the third-party UI routes (MLflow, Grafana), which have no auth of their own. Two variants: `/api/v1/ext-authz` requires a workspace membership (MLflow, API docs); `/api/v1/ext-authz/platform-admin` requires the platform-admin role (Grafana) |
| **In-process validation** | Platform services validate the caller and resolve workspace context per request via Warden client middleware (`fangorn.heartwood.mcp`) |
| **Workspace membership enforcement** | Users only access workspaces they're members of, reads included, and each request reads only its own workspace: no readable-workspace set is issued, and `/authorize` does not read a `warden:readable_workspace_ids` claim |
| **Declared workspace** | An identity token must name its workspace in `X-Fangorn-Workspace`; without one `/authorize` denies with `WORKSPACE_REQUIRED` — Warden never picks or provisions one |
| **Role-based access control** | Roles: owner, member, viewer (`WorkspaceRole`). Role determines permitted actions. |
| **Token scope enforcement** | A scheduled, delegated or service token is granted only the actions its scopes name; `/authorize` refuses the rest with `SCOPE_NOT_GRANTED`. A scheduled run holds `read` and `execute`, never `write` |
| **Resource permissions** | Fine-grained grants on specific resources (dataset X, model Y) with expiry and conditions |
| **Batch permission checks** | Check up to 100 permissions in one call — for filtering resource lists in the UI |
| **Privilege escalation prevention** | Grantors can only delegate permissions they themselves possess |
| **Caller-type gating** | Different permissions for humans vs. service accounts vs. agent executions |

### Workspace management

| Feature | Description |
|---------|-------------|
| **Workspace lifecycle** | Create, list, archive workspaces (team and personal types) |
| **Membership control** | Add/remove members with role assignment; last-owner protection |
| **Workspace sharing** | Invite users with specific roles; track invited-by for audit |

### Delegation

Scheduled runs use **derived** authority — no persisted grant is created, stored, or revoked.

| Feature | Description |
|---------|-------------|
| **Derived authority** | A scheduled run acts AS the schedule's declared owner; the schedule stores only the owner + workspace, never a grant |
| **Live authorization** | `POST /executions/scheduled` mints a token only while the owner is still a member of the (active) workspace — after an archive or a removed owner no further run executes; the scheduler keeps enqueueing and each run fails at the mint, and the schedule is auto-suspended after `schedule_suspend_threshold` (default 3) consecutive mint failures |
| **Scope ceiling** | The minted token holds `read` and `execute` only, and never more than the owner's role allows: a scheduled run reads and runs code as its owner but never makes a person's change (`write`), such as editing a script |
| **Live end-to-end** | Downstream `/authorize` re-checks membership on every tool call, so authority is never frozen at schedule time |

### Audit

| Feature | Description |
|---------|-------------|
| **Authorization decision logging** | Every allow/deny decision recorded with principal, action, resource, reason |
| **Non-blocking writes** | Audit does not add latency to authorization decisions |
| **Queryable history** | Filter by workspace, principal, decision type; pagination support |
| **Immutable** | Append-only — entries are never updated or deleted |
| **Retired grant column dropped** | `authorization_audit_log.grant_id` predated the retirement of delegation grants. Migration `20261027000002` drops it along with its values (it reports how many were non-null), so the log no longer records which grant, if any, a past decision was made under. A Warden image that still writes the column cannot record audit decisions against the migrated schema — roll forward, not back |

### Identity management (OAuth adapter)

| Feature | Description |
|---------|-------------|
| **User CRUD** | Create, search, update, ban users with role resolution from provider claims |
| **OAuth account storage** | Encrypted token storage (access, refresh, id tokens) |
| **Verification tokens** | Magic links, OTP codes for email verification |
| **Bulk session management** | Sign-out-all, expired session cleanup |

## Authorization flow

There are two paths, and the difference matters:

**Platform services** (xylem, entmoot, roots) authorize per request through their
own middleware rather than at the edge. Envoy just routes. Entmoot and Xylem REST
use `fangorn.warden.client.fastapi.AuthMiddleware` (context on `request.state`); the MCP
surfaces use `heartwood/mcp/http_auth_middleware.py` (context in a ContextVar,
read via `require_request_context()`). Both wire it with
`install_warden_auth(app, ...)`, which also makes Warden errors raised inside
routes (grant checks) answer 403/429/503 instead of 500. Both call Warden over HTTP:

```
1. Request reaches the service with a Bearer token
2. The middleware calls Warden, which validates it:
   - Fast path: Warden execution token → ES256 verify against its own key
   - Slow path: Identity JWT → JWKS fetch from IdP (cached)
   - Fallback: Session cookie → lookup in Postgres
3. Warden resolves: user → workspace membership → role
4. The resolved RequestContext is stored in a ContextVar
5. Tool handlers read it via require_request_context() — no handler
   may reach data without one
```

**Third-party UIs** (MLflow, Grafana) have no auth of their own, so Envoy
authorizes them at the edge via an ext-authz `SecurityPolicy` that calls
Warden and injects identity headers (for Grafana, the `X-WEBAUTH-USER`
auth-proxy header). Which Warden path the policy points at is the whole policy:

- `/api/v1/ext-authz` — MLflow and the API-docs routes. Any principal with at
  least one workspace membership passes; 403 `No platform access` otherwise.
- `/api/v1/ext-authz/platform-admin` — Grafana. Requires the platform-admin
  role and skips the membership check entirely, because platform authority is
  platform-wide. So a **403 at `/grafana` means "not a platform admin"**
  (`Platform administrator role required`), not a dead session — an operator
  chasing it should check the user's role, not their workspaces. If the stored
  role cannot be read, the edge returns **503 with `Retry-After`, not 403**:
  refusing on an unreadable role would log people out during a Postgres blip.

Why not ext-authz for everything: an edge check authorizes a *route*, but a tool
call needs the workspace resolved and carried into the handler. Doing it in the
service means the same `RequestContext` covers HTTP, MCP, and worker execution
paths identically — including scheduled runs that never traverse the gateway.

## Workspace isolation enforcement

Isolation is enforced at multiple layers, but Warden is the root of trust:

| Layer | Mechanism | Warden's role |
|-------|-----------|---------------|
| Service middleware | Per-request call to Warden | Warden decides allow/deny |
| Services | `WHERE workspace_id = ?` on all queries | Workspace ID injected by Warden |
| Storage | S3 paths prefixed with workspace ID | Workspace comes from Warden-validated context |
| Tools | MCP calls carry workspace context | Context originates from Warden auth |
| Objects | Every object belongs to one workspace | Workspace assigned from Warden-resolved identity |
