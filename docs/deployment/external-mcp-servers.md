# External MCP servers

Registering a third-party MCP server that lives outside the Fangorn cluster —
a customer's API, a partner's data feed, or any MCP-compliant endpoint you
don't operate.

For deploying your own connector **inside** the cluster, see
[bring-your-own-connector.md](bring-your-own-connector.md).

## Choosing an auth strategy

The `auth_strategy` field on a server registration controls how Fangorn
authenticates outbound requests. Pick based on how the external server
identifies callers:

| Their access control model | Strategy | What happens |
|---|---|---|
| They federate with our IdP (validate our tokens via JWKS) | `on_behalf_of_forwarded` | Each user's token is forwarded — they see individual users |
| System-level access, single API key/token for Fangorn | `service` | Shared credential from `auth_config` — all users appear as one principal |
| mTLS required + they validate our user assertion header | `mtls_on_behalf_of_forwarded` | Client cert authenticates the channel; user identity in a signed header |
| mTLS required, no per-user differentiation | `mtls_service` | Client cert only — platform identity, no user context |

**Decision tree:**

1. Does the external server need to know *which* Fangorn user is calling?
   - No → `service` (simplest)
   - Yes → continue
2. Can they validate our Warden tokens (JWKS federation)?
   - Yes → `on_behalf_of_forwarded`
   - No, but they trust our platform cert and will read a user header → `mtls_on_behalf_of_forwarded`
   - No, and they issue their own per-user credentials → not yet supported (Phase 3 credential store)

## Registering a server

> **Prerequisite: `$TOKEN` must be a platform-admin identity token.**
>
> An MCP server registration is platform-global — visible to, and invokable
> from, every workspace — so register, unregister, `PATCH`, tool curation and
> the cross-workspace unscoped-tools audit
> (`GET /gateway/tools/audit/unscoped`) are gated on the platform-admin axis
> (Warden `platform_admin_roles`), not on a workspace scope. A workspace *owner*
> holds `manage` in their own workspace and will get
> `403 "Platform administrator role required"` from every command below.
>
> It must also be an **identity** token (or a browser session, which Warden
> re-resolves per request). A delegated or scheduled execution token never
> carries a platform role, by construction — unattended code cannot mutate the
> registry even when its grantor is an administrator.
>
> Reads of a workspace's own view (`GET /servers`, `GET /servers/{id}/tools`)
> stay on the `read` scope, so exploring the registry is ordinary work for any
> member. The unscoped-tools audit is the one read that still requires the
> platform-admin role, because it spans every workspace.

A registration names an address. Its tools are what that endpoint answers,
read at registration (`"introspect": true`) or later by
`POST /gateway/servers/{id}/refresh` and the heartbeat. With
`"introspect": false` the row has no tools until one of those reads them.
Every tool description goes into every agent's prompt, so a request cannot
supply tool definitions. A body with a `tools` field, or any other field the
route does not define, gets a 422 and nothing is written. Every refresh
re-reads the endpoint; no metadata key exempts a server from it.

### Passthrough (per-user identity)

```bash
curl -X POST http://localhost:3000/xylem/api/v1/gateway/servers \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "id": "customer-threat-feed",
    "name": "Customer Threat Feed",
    "endpoint": "https://customer.example.com/mcp",
    "transport": "streamable-http",
    "auth_strategy": "on_behalf_of_forwarded",
    "introspect": true
  }'
```

The external server receives each user's Fangorn token in the `Authorization`
header. No `auth_config` is needed (and providing `bearer_token` in auth_config
with passthrough is rejected — the two are contradictory).

### Service (shared credential)

```bash
curl -X POST http://localhost:3000/xylem/api/v1/gateway/servers \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "id": "vendor-api",
    "name": "Vendor Data API",
    "endpoint": "https://vendor.example.com/mcp",
    "transport": "streamable-http",
    "auth_strategy": "service",
    "auth_config": {
      "bearer_token": "shared-api-key-from-vendor"
    },
    "introspect": true
  }'
```

Every user's request reaches the vendor as the same Fangorn service principal.
Per-user restriction is only possible via Fangorn's own grant layer (Warden
`external_tool` grants control who can call the server at all).

### mTLS + passthrough (channel trust + user identity)

```bash
curl -X POST http://localhost:3000/xylem/api/v1/gateway/servers \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "id": "partner-secure-feed",
    "name": "Partner Secure Feed",
    "endpoint": "https://partner.example.com/mcp",
    "transport": "streamable-http",
    "auth_strategy": "mtls_on_behalf_of_forwarded",
    "auth_config": {
      "client_cert": "/certs/partner/client.pem",
      "client_key": "/certs/partner/client-key.pem",
      "ca_bundle": "/certs/partner/ca.pem"
    },
    "user_identity_header": "X-Partner-User-Identity",
    "introspect": true
  }'
```

The TLS handshake uses the client certificate (platform-level trust). The
calling user's IdP JWT is placed in the custom header for the partner to
validate against the shared IdP's JWKS. Mount the cert files into the xylem
pod via a Kubernetes secret.

## What the external party needs

### For on_behalf_of_forwarded / mtls_on_behalf_of_forwarded

Passthrough forwards the caller's **IdP JWT** — the token issued by the
identity provider (Keycloak or Cognito), not a Warden-minted platform token.

Give the external party:

1. **IdP JWKS endpoint**: The shared identity provider's `.well-known/jwks.json`
   (e.g., `https://keycloak.example.com/realms/fangorn/protocol/openid-connect/certs`
   or the Cognito JWKS URL)
2. **Token format**: RS256-signed JWT from the IdP with standard claims:
   - `sub` — user identifier
   - `iss` — the IdP (e.g., Keycloak realm URL or Cognito issuer)
   - `aud` — the IdP client ID
   - `exp` — expiry
3. **Validation steps**:
   - Fetch the public key from the IdP's JWKS endpoint
   - Verify RS256 signature
   - Check `iss` matches the expected IdP
   - Check `exp` is in the future
   - Use `sub` to apply their access control

### For mTLS

Additionally provide:
- Your client certificate's CA (so they can add it to their trust store)
- The header name where user identity will appear (`user_identity_header`)

They provide:
- Their server certificate's CA (for `ca_bundle` in auth_config)

## Mounting certificates

For mTLS strategies, certificates must be available as files in the xylem pod.
Create a Kubernetes secret and reference it in your cluster's values overlay:

```bash
kubectl create secret generic partner-mtls-certs \
  --from-file=client.pem=/path/to/client.pem \
  --from-file=client-key.pem=/path/to/client-key.pem \
  --from-file=ca.pem=/path/to/partner-ca.pem \
  -n fangorn-platform
```

Then mount it in xylem's pod spec via a cluster overlay (volumes + volumeMounts).
The `auth_config` paths must match the mount location.

## Limitations

- **Passthrough requires federation.** If the external server can't validate
  Fangorn tokens, passthrough is useless — they get a JWT they can't verify.
- **Scheduled executions can't passthrough.** Delegated and scheduled runs
  carry an execution token, not a live user session, so Xylem refuses to call a
  server registered with `on_behalf_of_forwarded` or
  `mtls_on_behalf_of_forwarded` from one. Register a server that scheduled
  scripts need with `service` or `mtls_service`.
- **No per-user credential store yet.** If the external system issues its own
  credentials per user (OAuth tokens, personal API keys), there's no mechanism
  to store and inject those per-user. This is Phase 3 of the outbound identity
  roadmap (see `docs/concepts/trust-boundaries.md`).
- **Secrets in auth_config are stored as JSON.** The `auth_config` column stores
  configuration as plaintext JSON. For bearer tokens this is acceptable (they're
  short-lived or rotatable). For mTLS private keys, always use a file path
  pointing at a mounted Kubernetes secret — never put key material in
  `auth_config` directly.

## Verifying the setup

After registration, verify the server is reachable and tools are discovered:

```bash
# Check server health
curl http://localhost:3000/xylem/api/v1/gateway/servers/customer-threat-feed

# List discovered tools
curl http://localhost:3000/xylem/api/v1/gateway/servers/customer-threat-feed/tools

# Verify JWKS is published (for passthrough consumers)
curl http://localhost:3000/warden/.well-known/jwks.json
```
