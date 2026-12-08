# Trust Boundaries

How credentials are distributed, how authentication flows between services, and where the platform's security perimeter lies.

## Principles

1. **Zero-trust propagation** — a service authenticates every inbound request through Warden rather than trusting network position or a header another service set.
2. **User identity flows through the chain** — the original user's token (or a Warden execution token) propagates through every hop. Downstream services know who initiated the request.
3. **Credentials are scoped** — each service holds only the credentials it needs. A roots-geospatial-esri pod has ESRI API keys, and no service holds another service's signing key or identity-provider secret. The boundary is per-concern, not per-service: entmoot, xylem and the scheduler share one `platform` role, so they share its S3 and Bedrock access.
4. **No shared secrets** — services don't share API keys or service accounts. Authentication is always via token validation, never via "I have the same password as you."

## Credential distribution

| Service | AWS credentials | Database | Identity provider | External APIs | Signing keys |
|---------|----------------|----------|-------------------|---------------|--------------|
| **Entmoot** | Pod Identity (Bedrock + S3) | PostgreSQL DSN (SecretStr) | Via Warden | Optional: OpenAI-compatible LLM gateway — bearer key (SecretStr) and/or a mounted mTLS client cert | None |
| **Xylem** | Pod Identity (S3 + Bedrock) | PostgreSQL DSN (SecretStr) | Via Warden | None | None |
| **Warden** | None | PostgreSQL DSN (SecretStr) | Keycloak/Cognito JWKS | None | ES256 signing key |
| **Roots** | Pod Identity (S3) | Iceberg catalogue DSN; `roots-mlops-capabilities` also has its own | Via Warden | Per-server (ESRI keys, etc.) | None |
| **Envoy** | None | None | None | None | None |

**How AWS credentials arrive:**

- **AWS (EKS)**: EKS Pod Identity — a Pod Identity Association binds a ServiceAccount to an IAM role. Note the platform, entmoot-worker and script-scheduler accounts share one `platform` role; the split is per-namespace-concern, not per-service, and the Pod Identity Agent vends short-lived credentials over `AWS_CONTAINER_CREDENTIALS_FULL_URI`. boto3 picks them up and refreshes them automatically. No secrets stored in Kubernetes, and no OIDC trust policy per role. Under IAM database auth that shared role also carries `rds-db:connect` for each service user, which is the whole of its database access — it has no `secretsmanager` permission on any database secret. db-init is the exception to the shared role: it runs on its own account with its own role, because it is the only workload that logs in as the master user. It has no Secrets Manager access: the master user has no password at all (`MasterUserAuthenticationType=iam-db-auth`), so there is nothing to read.
- **Local dev (k3s)**: Explicit credentials in `.env` → k8s Secret → environment variables.

**Entmoot's optional LLM-gateway credentials:** by default Entmoot reaches a model only through Bedrock (Pod Identity), so its *External APIs* cell is empty. When an environment routes agent LLM calls to an OpenAI-compatible gateway instead (a LiteLLM proxy, a sanctioned enterprise endpoint), Entmoot authenticates to that gateway with a bearer API key (held as `SecretStr`, from a Kubernetes Secret, never inlined) and/or a mutual-TLS client certificate (the NPE identity, mounted read-only from a Secret). Both are optional and off unless the gateway is configured; a custom CA bundle verifies a privately issued server certificate. `platform:admin` chooses the destination these credentials are sent to (`LLMSettings.openai_gateway.base_url`, settable at runtime via `PUT /admin/llm/settings`), the same trust tier that already governs the whole routing policy and model governance.

## The authentication chain

```mermaid
sequenceDiagram
    participant C as Client
    participant E as Envoy
    participant W as Warden
    participant S as Service

    C->>E: Request + Bearer token
    E->>S: Route (Envoy does not authorize platform routes)
    S->>W: POST /api/v1/authorize (token + workspace)

    alt Warden execution token
        W->>W: ES256 verify against its own key
    else Identity provider JWT
        W->>W: Validate via cached JWKS (RS256)
    else Session cookie
        W->>W: Lookup in Postgres
    end

    W->>W: Check workspace membership
    W->>W: Check role permissions
    W-->>S: RequestContext (principal, workspace, scopes)
    S->>S: Middleware stores it; handlers require it
```

### Token types (priority order)

| Token type | Validation | Latency | When used |
|------------|-----------|---------|-----------|
| Warden execution token (ES256) | Local signature verify | ~1ms | Delegated execution, scheduled jobs, service-to-service |
| IdP JWT (RS256) | JWKS fetch (cached) | ~5ms (cache hit) | Direct user requests from UI |
| Session cookie | Postgres lookup | ~10ms | Browser-based access to external UIs (MLflow, Grafana) |

### Execution token claims

When Warden mints a delegated execution token (via
`/api/v1/executions/scheduled` — `/token/exchange` no longer accepts a
delegate, so the scheduled-run path is the only issuer):

```json
{
  "sub": "user-123",
  "iss": "warden",
  "aud": "fangorn-platform",
  "exp": 1234571490,
  "warden:workspace_id": "ws-123",
  "warden:scopes": ["read", "execute"],
  "warden:delegate_id": "entmoot-scheduler",
  "warden:execution_id": "sched-9f2c1e..."
}
```

Custom claims use the `warden:` prefix to avoid collisions with IdP claims.
`warden:execution_id` is the run the token authorizes: `/authorize` audits every
decision the run makes under it instead of minting a per-call id, so the rows
for one scheduled run join to each other and to the run itself.

No token carries a readable-workspace list: a token reads only its own
workspace, and data crosses workspaces only by copy. `/authorize` does not read
a `warden:readable_workspace_ids` claim, so a token that still carries one
gains nothing from it.

A token minted from a live browser session (`POST /token/sessions`) instead
carries `"warden:interactive": true` and no delegation claims. The marker is set
for no other path and confers nothing on its own — it only makes the token
eligible to have its `platform_role` re-resolved from `users.role` at
`/authorize`, on every request. The role is deliberately not a claim: an
execution token lives for its full TTL and cannot be revoked, so a baked-in
`admin` would outlive the revocation of the role it asserts.

## Context propagation

Every service-to-service call propagates identity via headers:

```
Authorization: Bearer <original token>
X-Fangorn-Workspace: ws-123
X-Fangorn-Execution: exec-789
```

The [`RequestContext`](workspaces.md#requestcontext-how-workspace-flows-through-code) model carries this state through each service — see the Workspaces concept page for the full lifecycle (how Warden creates it, how it's stored in a ContextVar, and how every service consumes it identically regardless of client type).

| Field | Purpose |
|-------|---------|
| `principal_id` | Who initiated the request (user ID or service name) |
| `principal_type` | `user`, `service`, or `execution` |
| `workspace_id` | The active workspace — the only one the request reads or writes |
| `execution_id` | Audit identifier. Warden mints one per `/authorize` call, except for a scheduled run: the worker sends the run's id with the mint request, Warden carries it in the token, and every decision the run makes is audited under that one id |
| `scopes` | Granted permission scopes |
| `auth_token` | Original token (for propagation to next hop) |
| `delegate_id` | Agent/service acting on behalf of user |
| `platform_role` | Platform-wide role (`none` / `admin`), orthogonal to `scopes`. Resolved by Warden from verified identity claims, never from workspace membership — a workspace owner holds `manage` and is still `none`. A delegated context may never carry a role other than `none`. |

## Encryption

| Boundary | Protection | Mechanism |
|----------|-----------|-----------|
| Client → Envoy | TLS 1.3 | ACM certificate on NLB |
| Envoy → services | Plaintext HTTP | Private cluster network + network policies |
| Services → PostgreSQL | TLS (optional, configurable) | `?sslmode=require` in DSN |
| Services → S3 / Bedrock | TLS 1.2+ | boto3 default (HTTPS) |
| Warden signing key | In-memory only | Loaded from env var, never written to disk |
| Database passwords | SecretStr | Masked in logs, not serialized |

**Design choice**: intra-cluster traffic is unencrypted. Security relies on Kubernetes network policies + workspace isolation at the application layer, not mTLS between pods. This trades some defense-in-depth for operational simplicity in a single-tenant cluster.

## Workspace isolation enforcement

Workspace scoping is the primary data isolation mechanism. It's enforced at every layer:

| Layer | How workspace is determined | What happens if wrong |
|-------|----------------------------|----------------------|
| **Service middleware** | Warden validates the token and resolves membership per request | 401/403 before any handler runs |
| **Services** | `WHERE workspace_id = ?` on every query | Query returns empty (not other workspace's data) |
| **S3** | Paths include workspace ID: `s3://bucket/{workspace_id}/...` | Permission denied (IAM policy) or wrong path |
| **MCP tools** | Workspace context injected into every call | Tools write to wrong workspace path (prevented by context propagation) |
| **Catalogue** | Object-to-workspace binding in Postgres | Object not found (composite key: workspace_id + object_id) |

**There is no automatic query filtering.** Each store method must explicitly include the workspace filter. Missing it is a data leak. This is a deliberate choice — explicit is safer than magic.

## External service authentication (ext-authz for third-party UIs)

MLflow, Grafana, and the per-service API-docs routes (`/{service}/docs`, `/redoc`, `/openapi.json`) sit behind Envoy with Warden's ext-authz protecting them:

```yaml
# SecurityPolicy on HTTPRoute
extAuth:
  headersToExtAuth: ["cookie"]
  http:
    backendRefs: [{name: warden}]
    path: "/api/v1/ext-authz"              # MLflow + API docs: any workspace member
    # path: "/api/v1/ext-authz/platform-admin"  # Grafana: platform-admin role
    headersToBackend:
      - "authorization"
      - "x-webauth-user"
      - "x-fangorn-user-email"
```

Warden validates the session cookie, resolves identity, and injects `X-Webauth-User` — which MLflow/Grafana use for auto-login (proxy auth mode). No custom auth middleware needed in these third-party services.

Two variants of the same Warden route, chosen by the `path` each SecurityPolicy points at:

| Variant | Used by | Requirement | Denial |
|---------|---------|-------------|--------|
| `/api/v1/ext-authz` | MLflow, API docs | At least one workspace membership | 403 `No platform access` |
| `/api/v1/ext-authz/platform-admin` | Grafana | The platform-admin role (membership is *not* checked — an admin with no workspaces passes) | 403 `Platform administrator role required` |

Grafana is the admin variant because traces cross every workspace, so workspace membership is the wrong authority for it. Delegated, scheduled, and service tokens never satisfy the admin variant — only a live interactive session carries platform authority. When Warden cannot read the stored role (store outage) it returns 503 with `Retry-After`, not 403: "we cannot tell" is not "you are not an admin".

## Delegated execution limitations

Scheduled jobs and autonomous agents use execution tokens (not IdP tokens). A scheduled run's token holds `read` and `execute`, never `write`. This means:

- **Works**: What running code reads or produces: tool calls, catalogue queries, saved frames and artifacts, its monitor's declared state
- **Doesn't work**: A person's change, which needs `write`: creating, editing or deleting a dataset, script, monitor, workspace, member or permission, or scheduling a script. The route refuses it with `Missing required scope: write`
- **Doesn't work**: Operations requiring an IdP token (external OAuth flows, services that validate against Keycloak directly)

If a delegated execution attempts an IdP-dependent operation, it gets `DelegatedExecutionError`: external services that validate an IdP token are not reachable from a scheduled/delegated run, which carries only a Warden execution token.

## Outbound identity — evolution toward zero trust

The platform's inbound trust model (Warden validates every request) is mature. The outbound trust model — how Fangorn identifies itself and its users to external systems — evolves in phases:

### Phase 1: Auth strategy per server (current)

`ServerRegistration.auth_strategy` declares how outbound requests authenticate:

| Strategy | Channel | User identity | Use case |
|----------|---------|---------------|----------|
| `service` | Plaintext/TLS | Shared credential (or caller's token for in-platform) | Platform-internal servers, legacy integrations |
| `on_behalf_of_forwarded` | TLS | Caller's token forwarded as-is | External servers that federate with our IdP |
| `mtls_on_behalf_of_forwarded` | mTLS (client cert) | User assertion in custom header | Cross-org integrations with channel-level trust |
| `mtls_service` | mTLS (client cert) | None — platform identity only | External APIs with system-level access |

This eliminates the core defect: `_build_headers` no longer silently overwrites the caller's identity with a shared credential. The strategy is explicit per server, not inferred from which keys `auth_config` happens to carry.

### Phase 2: Purpose-scoped assertions

`on_behalf_of_forwarded` forwards the caller's IdP JWT — for interactive requests, that's the original token issued by the identity provider (Keycloak/Cognito). An external verifier validates it against the shared IdP's JWKS. Delegated executions (which carry Warden execution tokens) are refused by the `is_delegated` guard, for this strategy and for `mtls_on_behalf_of_forwarded`.

The next step mints a **purpose-scoped assertion** per outbound call:

- Short-lived (5 min TTL)
- `aud` names the target server (RFC 8707 resource indicator) — replay to other servers fails validation
- `sub` is the calling user; `warden:workspace_id` + `warden:scopes` limit what they asked for
- Signed with the same ES256 key published at `/.well-known/jwks.json`

This is strictly better than passthrough: the external party validates a token scoped to them, not a general-purpose platform token that could be replayed against other services.

### Phase 3: Per-user credential store

Some external systems cannot validate our tokens at all — they issue their own credentials (OAuth tokens, API keys, client certificates). For these:

- A **credential store** (per user, per server) holds the user's external credential
- On outbound call, the connector fetches the user's stored credential for the target server
- Scheduled/delegated executions that need user credentials must have them pre-stored (the `is_delegated` guard in the connector already refuses every user-forwarding strategy for these contexts)
- Credentials are encrypted at rest (KMS envelope encryption on the stored material)

This phase requires a consent UI ("Connect your account on Server X") and a refresh mechanism (OAuth token rotation).

### Phase 4: Dynamic client registration + AS discovery

For external systems with a standards-compliant OAuth Authorization Server:

- Discover AS metadata (RFC 8414)
- Dynamic client registration (RFC 7591) — Fangorn registers itself as an OAuth client
- Authorization code flow with per-user consent
- Token store + refresh (Phase 3 infrastructure)

This is the heaviest integration — only warranted when the external party's AS is the sole credential source.

### Design invariants across all phases

These hold regardless of which phase a particular server is in:

1. **The strategy is always declared, never inferred.** No "if auth_config has bearer_token, assume service" logic.
2. **Caller identity is never silently dropped.** SERVICE mode is an explicit choice that the server does not need (or cannot handle) per-user identity.
3. **Secrets are references, not inline material.** `auth_config.client_cert` is a path to a mounted secret, not PEM text in a database column. Private keys never transit the API.
4. **Delegated executions cannot forward user identity.** The `is_delegated` guard in `_build_headers` refuses `on_behalf_of_forwarded` and `mtls_on_behalf_of_forwarded` for scheduled/agent runs — they carry execution tokens, not IdP JWTs. Stored credentials (Phase 3) are the only option for outbound identity in delegated contexts.
5. **Token boundary: IDP JWTs leave the platform, execution tokens do not.** When a shared IDP exists (see `docs/adrs/2026/q2/token-boundary-and-partner-federation.md`), partners validate the raw IDP JWT via the shared IDP's JWKS. Warden's `/.well-known/jwks.json` is primarily internal infrastructure. It enables future purpose-scoped assertions (Phase 2) for partners who explicitly opt into trusting Fangorn's signing key — but this is the exception, not the default. The signing key must be stable (not ephemeral) in any environment where external verification is configured.
