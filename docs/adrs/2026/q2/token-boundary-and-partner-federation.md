# Token boundary and partner federation

> **Status:** Draft
> **Component:** Warden, Web UI, Heartwood, Roots
> **Last updated:** April 2026

## Overview

Tracing the UI's authentication flow surfaced a parallel token-management system that the architecture docs don't describe. The UI backend holds IDP access and refresh tokens KMS-encrypted in Postgres, exposes its own `/api/auth/exchange-token` endpoint, and caches the decrypted JWT client-side for five minutes. Warden — the documented authority for platform AuthN/AuthZ — is bypassed on this path.

A deployment may also need to call external partner systems that share a common PKI and remote IDP. Those partners validate raw IDP JWTs directly via the shared IDP's JWKS. The token on the wire to partners must be the raw IDP JWT — execution tokens minted by Warden are not accepted and should never leave the platform.

This design names the current boundary, calls out the risks, recommends a staged path forward, and defines how IDP-scoped JWTs flow through the platform to partner systems.

## Problem

Two systems hold, issue, and manage credentials that affect platform access. The boundary between them is undocumented, and new engineers reading `CLAUDE.md` reasonably assume Warden is the single source of truth.

### Current state

```mermaid
graph TB
    subgraph browser ["Browser"]
        user["👤 User"]
    end
    subgraph ui_backend ["UI backend"]
        betterauth["Better-Auth<br/><i>OAuth code flow, refresh</i>"]
        exchange["/api/auth/exchange-token<br/><i>Session cookie to IDP JWT</i>"]
        idpstore[("IDP tokens<br/><i>KMS-encrypted in PG</i>")]
    end
    subgraph platform ["Platform"]
        warden["🛡️ Warden<br/><i>Execution tokens, authorize</i>"]
        xylem["🪵 Xylem"]
        entmoot["🌳 Entmoot"]
        roots["🌱 Roots"]
    end
    subgraph partners ["Partner systems"]
        mdl["Partner A"]
        other["Other partners"]
    end
    user --> betterauth
    betterauth --> idpstore
    user --> exchange
    exchange --> idpstore
    exchange --> xylem
    exchange --> entmoot
    exchange --> warden
    xylem --> warden
    entmoot --> warden
    roots --> warden
    roots --> mdl
    roots --> other
    style warden fill:#BFDBFE,color:#000
    style xylem fill:#BBF7D0,color:#000
    style entmoot fill:#DDD6FE,color:#000
    style roots fill:#FED7AA,color:#000
    style mdl fill:#FFEDD5,color:#000
    style other fill:#FFEDD5,color:#000
```

| Concern | Warden | UI backend |
|---------|--------|------------|
| Inbound IDP JWT validation | Yes (JWKS, RS256) | No (trusts Better-Auth) |
| Issues platform-internal tokens | Yes (ES256 execution) | No |
| Holds raw IDP JWT | No | Yes (KMS-encrypted in PG) |
| OAuth authorization code exchange | No | Yes (Better-Auth) |
| Refresh token rotation | No | Yes (Better-Auth) |
| Browser session concept | No | Yes (httpOnly cookie) |

### Why this exists

A browser cannot safely hold a raw IDP JWT. Any JS-accessible storage is an XSS hazard, and the OWASP-blessed pattern is a server-side session keyed by an httpOnly cookie. Warden today has no HTTP-session concept, no OAuth authorization-code flow, and no refresh-token handling. Better-Auth gave the UI all of that when it was built, and the UI backend filled the gap because it was adjacent to the browser. The deviation is not accidental — it is a gap Warden never closed.

### Actual problems

| Problem | Impact |
|---------|--------|
| Two KMS keys for the same secret class | Warden signs with its own ES256 key; the UI backend encrypts IDP tokens under `TOKEN_ENCRYPTION_KEY_ARN`. Rotation and incident response are two playbooks. |
| Revocation asymmetry | A user revoked in Warden retains a working IDP token in the UI cache for up to five minutes, and their stored refresh token keeps issuing new access tokens until Better-Auth notices. |
| Observability gap | Warden logs every `/authorize` call. The UI backend's `exchange-token` endpoint reads Postgres directly — platform audit never sees it. |
| Undocumented contract | The UI cache is invisible until someone reads the code. Everyone assumes Warden. |
| Blast radius of the UI backend | The Next.js process is now a credential vault for every authenticated user. That raises it a target class above "frontend server." |

## Solution

### Options considered

#### Option A — Document the boundary, keep both

Declare explicitly that the UI backend owns user session and IDP token storage, and Warden owns platform tokens and authorization decisions. Add architectural notes to `CLAUDE.md` and `src/warden/CLAUDE.md`. Wire the UI's `exchange-token` endpoint to emit a fire-and-forget audit event to Warden. Don't move code.

- **Pro:** Zero migration risk. Better-Auth continues carrying its weight.
- **Con:** Leaves revocation asymmetry and observability gap only partially addressed.

#### Option B — Consolidate to Warden

Move OAuth code exchange, encrypted IDP token storage, and refresh into Warden. The UI backend shrinks to: validate session cookie, call `warden/api/v1/session/token`, receive IDP JWT or execution token. Better-Auth stays for cookie and session only.

- **Pro:** Single source of truth for platform credentials. Instant revocation. One KMS key. Non-UI callers gain a natural place to obtain IDP tokens.
- **Con:** Substantial Warden work. Rebuilds a chunk of Better-Auth's server-side. Higher coupling to UI.

#### Option C — UI backend is authoritative for user auth

Accept the current state. Warden stops claiming to own AuthN; it owns platform-internal AuthZ only.

- **Pro:** Matches reality. Smallest change.
- **Con:** Service-originated calls (deferred but coming) have no natural home. `roots-*` services talking to external partners still need IDP tokens and can't reach the UI backend. Option B ends up being built anyway, just later and more reactively.

### Recommendation

**Option A now, with a committed path to Option B when service-originated calls get un-deferred.**

The forcing function for Option B is non-UI call paths needing IDP tokens — agents, schedulers, webhooks. Until those exist, Option B is premature and the UI backend is the only consumer. Option C is wrong because it paints Warden into a corner that makes service-originated auth painful later.

#### Option A work items

1. Document the boundary in `src/warden/CLAUDE.md` and `CLAUDE.md`, naming the UI backend as the browser-session authority and Warden as the platform authority.
2. Have the UI's `exchange-token` endpoint emit a fire-and-forget audit event to Warden. Closes the observability gap.
3. Document the five-minute revocation window as a known limitation. If security rejects it, shorten the UI cache TTL before considering Option B.

## Partner federation

Partner systems share a common PKI and the same remote IDP as Fangorn. Each partner validates raw IDP JWTs directly via the shared IDP's JWKS. No federation through Warden is required or desired.

### The distinction that matters

| Token type | Signed by | Accepted by | Scope |
|------------|-----------|-------------|-------|
| IDP JWT | Shared IDP (RS256) | Fangorn services, all partners | User identity + claims |
| Execution token | Warden (ES256) | Fangorn services only | Platform-internal authz |

Execution tokens are Fangorn-internal. They authorize calls between Fangorn services and never leave the platform. IDP JWTs are the only currency partners accept and must be forwarded unmodified.

Asking partner operators to register Warden as an additional issuer would reintroduce the federation problem the shared IDP already solves. Don't.

### Required plumbing

1. **Extend `RequestContext`** with an explicit `idp_token: SecretStr | None` field. Use `SecretStr` so it does not leak into logs.
2. **Inbound middleware** populates `idp_token` when the bearer token on the request is an IDP JWT (detectable by `iss` or RS256 headers). When the bearer is an execution token, the middleware reads a side-channel header (e.g., `X-Fangorn-Idp-Token`) to recover the user's original IDP JWT.
3. **Internal HTTP clients** (Fangorn-API to Entmoot to Roots) forward two headers on every hop:
   - `Authorization: Bearer <execution token>` for internal authz
   - `X-Fangorn-Idp-Token: <raw IDP JWT>` carrying the user's JWT forward
4. **Partner adapters** (one Roots adapter per partner) read `request_context.idp_token` and forward it as `Authorization: Bearer <IDP JWT>`. Nothing else.

### Why not put the IDP JWT inside the execution token

- Bloats the ES256 token
- Double-encodes credentials
- Couples internal-token rotation to IDP-trust-chain rotation
- Makes audit confusing — is the IDP JWT "part of" the execution token or not?

Keep them in separate transport lanes.

### Target state

```mermaid
graph LR
    subgraph ui ["UI backend"]
        ui_be["Session, IDP token store"]
    end
    subgraph platform ["Platform"]
        fangorn_api["Fangorn API"]
        entmoot["🌳 Entmoot"]
        roots["🌱 Roots"]
        warden["🛡️ Warden"]
    end
    subgraph partners ["Partner systems"]
        mdl["Partner A"]
        other["Other partners"]
    end
    ui_be -->|Auth bearer IDP JWT| fangorn_api
    fangorn_api -->|Auth exec token + X-Fangorn-Idp-Token| entmoot
    entmoot -->|Auth exec token + X-Fangorn-Idp-Token| roots
    fangorn_api --> warden
    entmoot --> warden
    roots --> warden
    roots -->|Auth bearer IDP JWT| mdl
    roots -->|Auth bearer IDP JWT| other
    style warden fill:#BFDBFE,color:#000
    style entmoot fill:#DDD6FE,color:#000
    style roots fill:#FED7AA,color:#000
    style mdl fill:#FFEDD5,color:#000
    style other fill:#FFEDD5,color:#000
```

### Interaction with the UI-cache boundary

| Phase | Source of the IDP JWT | Partner call path |
|-------|-----------------------|-------------------|
| Option A (today) | UI backend, forwarded as the primary bearer to Fangorn services | Propagate via `X-Fangorn-Idp-Token` on internal hops; Roots forwards to partners |
| Option B (future) | Warden, queried by principal | Partner adapters ask Warden for the user's current IDP JWT; unlocks service-originated and agent-loop scenarios |

### Edge cases to decide now

- **IDP JWT expires mid-chain.** Execution token is still valid, but the partner call returns 401. Three choices: fail the whole request, degrade gracefully by dropping partner-dependent work, or refresh (which pulls into the cache and refresh design deferred by Option A). Pick the failure mode deliberately.
- **Agent loops.** Long-running agents eventually outlive the user's original JWT. Token propagation alone cannot solve this — it requires Option B or a scoped refresh-token-holding service. Deferred, but the first concrete agent-loop scenario is the forcing function.
- **Service-originated calls.** Not supported today. When introduced, they need a service identity in the shared IDP (or a service cert in the shared PKI). That identity must be granted appropriate permissions at each partner. Warden does not participate in this hop.

### What does not change

- Warden's ES256 signing code and key material (`src/warden/warden/auth/signing.py`)
- Warden's `/authorize` and `/token/exchange` endpoints
- The execution token's `iss`, `aud`, or claim shape
- Partner trust anchors (shared IDP JWKS)

## Trade-offs

| Benefit | Cost |
|---------|------|
| Preserves current UI auth stack with no migration risk | Two systems hold credentials until Option B ships |
| Partner integration pattern is uniform across all 4-5 downstreams | Every internal HTTP client must forward a second header |
| Execution tokens remain Fangorn-internal — no federation ask to partners | Middleware must distinguish IDP JWTs from execution tokens on inbound |
| Naming the boundary unblocks future consolidation | Five-minute revocation window persists under Option A |
| Option B path is charted but deferred | Service-originated auth is blocked on Option B landing |

## Migration path

### Phase 1 — document and observe (Option A)

1. Land boundary documentation in `src/warden/CLAUDE.md` and `CLAUDE.md`.
2. Add audit event emission from the UI's `exchange-token` endpoint to Warden.
3. Capture the revocation-window limitation in `docs/roadmap/known-issues.md`.

### Phase 2 — partner federation plumbing

1. Add `idp_token: SecretStr | None` to `RequestContext` in Heartwood.
2. Update inbound middleware to populate `idp_token` from either the primary bearer (when IDP JWT) or from `X-Fangorn-Idp-Token`.
3. Update internal HTTP clients (Fangorn-API, Entmoot, Roots) to forward `X-Fangorn-Idp-Token`.
4. Build a first Roots partner adapter that reads `request_context.idp_token` and forwards to the partner.
5. Replicate the adapter pattern for any further partners.

### Phase 3 — consolidate to Warden (Option B, deferred)

Triggered when any of the following lands:
- First service-originated partner call
- First agent-loop scenario that outlives the user session
- Security mandate for sub-minute revocation

Work:

1. Add OAuth authorization-code flow, encrypted token store, and refresh handling to Warden.
2. Replace the UI's `exchange-token` endpoint with a call to `warden/api/v1/session/token`.
3. Retire the UI's IDP token store and `TOKEN_ENCRYPTION_KEY_ARN`.
4. Partner adapters switch from reading `request_context.idp_token` to querying Warden by principal.

## Open questions

- Does security accept the five-minute revocation window under Option A? If not, Option A is insufficient and Option B is forced sooner.
- What is the first concrete service-originated auth use case? That is the forcing function for Option B — name it early so the migration is proactive.
- Who operates `TOKEN_ENCRYPTION_KEY_ARN` vs. Warden's ES256 key? If different teams, that is two audit trails and two rotation cadences. Worth aligning now even under Option A.
- Which partners accept raw IDP JWTs via JWKS, and which require their own token-service exchange (such as a PKI-backed OAuth exchange)? The latter need per-partner adapter logic; the former share one adapter pattern.

## Related documentation

- [Warden authorization enforcement](../q1/warden-authorization-enforcement.md)
- [Platform PKI and signing infrastructure](../q1/platform-pki-signing-infrastructure.md)
- Authentication
- Delegation
