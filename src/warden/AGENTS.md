---
name: warden-guide
description: Warden authorization service — token validation, workspace/membership authority, scheduled-execution minting, resource permissions, and Envoy ext_authz.
---
# Warden

Warden is the platform's authorization authority: workspace identity, membership,
user/session storage, scheduled-execution authority, resource permissions, and the decision
every other service consults through `fangorn.warden.client.WardenClient`. It has **no
`AuthMiddleware`** — it is the service that middleware talks to, so every Warden
route guards itself. Layout is flat capability modules, not DDD layers. All
stores share one asyncpg pool with `search_path=warden`; schema and migrations
live in `packages/infrastructure/helm/fangorn/db/migrations/`, **not** here.

Three credentials: the identity JWT (Keycloak/Cognito, verified by
`JWTValidator` against cached JWKS); the execution token (minted and verified
locally by `TokenSigner`, no network call, carrying `warden:`-namespaced claims);
the better-auth session cookie (`SessionValidator` against `sessions`, accepted
only if its HMAC verifies under the UI's better-auth secret,
`WARDEN_SESSION_COOKIE_SECRET` — a session row alone is not proof of sign-in).
`/authorize` and `/ext-authz` try the execution token first and fall back
to the identity JWT; `/ext-authz` checks the session cookie when there is no
Bearer header, and its `/ext-authz/platform-admin` variant additionally requires
platform admin (an execution token qualifies only if `warden:interactive`).

Every router mounts under `/api/v1` except `/health`, `/ready`, and
`/.well-known/jwks.json` (public key for execution tokens); `api/main.py`'s
`include_router` calls and each module's decorators are the route list. What the
code doesn't make obvious is which store each module stands on:

| Module (`api/routes/`) | Store / dependency |
|------------------------|--------------------|
| `authorize`, `ext_authz` | all of the below |
| `workspaces`, `members` | `PostgresWorkspaceStore` |
| `grants` | `TokenSigner`, `PostgresWorkspaceStore` (scheduled-execution mint) |
| `permissions` | `PostgresPermissionStore` |
| `token_exchange` | `TokenSigner`, `TokenReviewValidator` |
| `audit` | `PostgresAuditStore` |
| `users`, `accounts`, `sessions`, `verifications`, `test_seed` | better-auth adapter storage |

## Identity Store

The users, sessions, accounts and verifications routers are Better-Auth's store,
and the UI's adapter is their only intended caller. `require_service_principal`
admits a bearer only if it is a service principal (`is_service_principal`) *and*
exactly named in `WARDEN_IDENTITY_STORE_PRINCIPALS` — the UI's own IdP client,
as its token names it (Keycloak `service-account-<client>`, Cognito the client
id). Helm renders it from the UI's `WARDEN_SERVICE_CLIENT_ID`; empty admits no
one. Everything else gets 403: interactive tokens, other IdP clients, and
Kubernetes ServiceAccount execution tokens from `/token/service`. The client is
shared with whatever holds its secret — operator scripts, evals and the
integration suite's `service_client` stand in for the UI with it. The one
exception is `GET /users/search`, the members view's directory search, open to
any signed-in user and returning only id, email and name. `users.role` is
never written from a request body — only by role resolution on `POST /account`
(a verified id_token), plus `PUT /user/{id}/seeded-role` (`routes/test_seed.py`),
mounted by `create_app` only with `WARDEN_TEST_SEED_ENABLED` (test clusters,
for the UI test seed) — absent from the app and OpenAPI otherwise.
Session responses carry the raw `token` because better-auth looks sessions up by
it; that is why no other caller may read them.

## Roles and Scopes

Workspace roles (`viewer`, `member`, `owner`) map to scopes in exactly one place,
`auth/permissions.ROLE_PERMISSIONS` (`ROLE_SCOPES` aliases it). Use
`action_allowed()` / `scope_allowed()`; do not re-derive role capability at a
call site. `AddMemberRequest` accepts only `member`/`viewer` — `owner` is
assignable only via `UpdateMemberRoleRequest`.

### A token's scopes cap what it is granted

A scheduled or delegated run acts as its owner, so the owner's role answers
for it; its token's scopes are what keep it to what it was minted for. On the
execution-token path `/authorize` therefore refuses an action the token's scopes
do not grant (`SCOPE_NOT_GRANTED`): a scheduled run holds `read` and `execute`,
never `write`. An action is the role permission, resource grant and scope it
needs, unless `NAMED_ACTIONS` in `auth/permissions.py` says otherwise:
`write_output` (`WRITE_OUTPUT_ACTION` in `fangorn.heartwood.models.delegation`), which
running code sends to write its own output (a tool result that replaces an
object, an ingest continuation, `UpdateArtifact`), needs the `write` grant and
only the `execute` scope. An empty action is workspace resolution and is not
checked. A live browser session is not checked either: it is the
person, and the role check that follows decides, as for an identity token.

The scopes mean:

- `write` for a person's change: creating, editing or deleting a dataset,
  script, monitor, workspace, member or permission, or scheduling a script.
- `execute` for what running code produces: a tool call, lineage, a monitor's
  declared state, a script run, revising its own output.
- `read` for a viewer's own actions (chatting, dismissing an alarm from their
  own feed) and for reads sent as POST.

The second layer is a declaration on every mutating route and local verb,
which also covers what never asks `/authorize`: Warden's own routes, Entmoot's
local verbs and routes with no grant check. Routes declare `require_scope`
(from `fangorn.warden.client.fastapi` in the other services, from
`fangorn.warden.api.dependencies` here), Entmoot's local verbs declare `LocalTool.scope`
in `src/entmoot/fangorn/entmoot/domain/local_tool_suites.py`, and Xylem's MCP
passthrough refuses a call without `execute`. The rule is `grants_scope` in
`fangorn.heartwood.utils.context` (`RequestContext.has_scope`): the scope by name, or
`*`.

### Platform role is a separate axis

Platform admin comes **only** from verified IdP claims (Keycloak realm
roles/groups, Cognito groups, or the role segment of an OAuth scope on
`platform_scope_resource_server`), resolved by `resolve_platform_role()` and
persisted to `users.role` by `RoleMapper`. A workspace `owner` holds `manage`
inside its workspace and is still `PlatformRole.NONE`. Because the vocabularies
overlap (`read`, `write`, `manage` are both workspace scopes and plausible OAuth
scope names), `WardenConfig` **rejects at construction** any
`platform_admin_roles` or `role_mapping_*_admin_groups` naming a value in
`ALL_ROLE_SCOPES`. Do not relax that validator.
`build_role_mappings()` feeds one mapping to both `JWTValidator` and
`RoleMapper`, so the `users.role` the UI reads and the `/authorize` gate behind
it cannot resolve differently — keep them on one mapping. Platform role is
**never** read off an execution token: for a token marked `warden:interactive`,
`/authorize` re-resolves it from `users.role` per request so revocation takes
effect immediately, and delegated or scheduled runs stay `NONE` by construction.

## Perimeter, Isolation, and Liveness

**`tests/api/test_auth_perimeter.py` pins the set of routes with no guard
dependency to a reviewed allowlist.** A new route without a guard fails CI: add
a guard, or amend the allowlist deliberately. `/api/v1/authorize` self-validates
its token inside the handler, so it looks unguarded to a casual read.

`workspace_id` is the isolation boundary. Workspaces are soft-deleted —
`delete_workspace()` sets `archived_at`, nothing is hard-deleted — so every store
method feeding an authorization decision JOINs `workspaces` and filters
`archived_at IS NULL` **in SQL** (WorkspaceStore membership/listing,
PermissionStore checks). A new workspace-scoped query must do the
same. `get_workspace`, `get_permission` deliberately skip it —
administrative lookups that must see archived state, so the `require_workspace_*`
dependencies re-check `archived_at is not None` themselves; a new intentional
lookup of this kind must say so in its docstring.

The caller always names its workspace. `/authorize` with an identity token and no
`X-Fangorn-Workspace` denies with `WORKSPACE_REQUIRED`; it never picks a
membership or provisions one, because a guessed boundary silently moves when the
guessed workspace is archived. A principal with no workspace gets its personal one
from `POST /workspaces/personal` (idempotent; identity tokens only — execution
tokens get 403). `ensure_personal_workspace()` is the only creator — also called
by `POST /user` and by `/token/sessions` for `workspace_id="system"` — and holds a
per-owner advisory lock, so concurrent first calls create one. Execution tokens
carry their workspace in their claims and are unaffected.

Use `add_member_atomic()` / `remove_member_atomic()` /
`update_member_role_atomic()`: the remove/update pair hold `SELECT ... FOR UPDATE`
so last-owner protection cannot lose a TOCTOU race, and add validates and inserts
in one transaction with `ON CONFLICT DO NOTHING`. The non-atomic `remove_member()` /
`update_member_role()` do not.

## Token Exchange and Scheduled Execution

`POST /token/exchange` is for **service principals**: with
`restrict_exchange_to_services` (default true) a non-service principal gets 403
pointing at `/token/sessions`, where interactive browsers exchange their session
cookie instead. `POST /token/service` authenticates a Kubernetes ServiceAccount
via TokenReview — both `service_token_allowed_accounts` and that account's entry
in `service_token_account_scopes` must permit it, fail closed. Every path
converges on `_authorize_and_sign()` so membership and the scope ceiling cannot
drift between authentication methods; keep new token endpoints on it. Two paths
sign on their own instead, so a rule change must be mirrored into each by hand:
`POST /token/sessions`, and `POST /executions/scheduled` (below) — the latter
mints AS a third-party owner on a service caller's authority, a shape
`_authorize_and_sign` (which signs for the authenticated *caller*) does not
model, so it re-derives the owner's membership and applies the same role-scope
ceiling inline. Every path requires membership — there are no public
workspaces and no implicit non-member role: `/token/sessions`,
`_authorize_and_sign`, `/executions/scheduled`, `GET /workspaces/{id}` and the
re-check of every execution token in `/authorize` all resolve the role with
`get_user_role` (None for a non-member or an archived workspace). No path
issues a readable-workspace set: a token reads only its own workspace (data
crosses workspaces only by copy). `/authorize` ignores a client-sent
`X-Fangorn-Readable-Workspaces` header and an old token's
`warden:readable_workspace_ids` claim, and `/token/exchange` ignores a
`readable_workspace_ids` body field.
`/token/sessions` is also the one deliberate divergence in scope: it grants
the subset of the requested scopes the role allows and returns 403 only when
none is allowed, because the browser asks every workspace for every
workspace scope (`manage` included) and the role trims it.

Scheduled runs use **derived authority — there is no persisted delegation grant**:

- `POST /executions/scheduled` (a `worker:execute` service caller) mints an
  execution token acting AS the schedule's declared owner. It authorizes from the
  owner's CURRENT membership via `get_user_role` (None for a non-member OR an
  archived workspace) and ceilings the minted scopes to that owner's role.
- The token carries the owner as its subject and no grant id, so `/authorize`
  runs it through the ordinary execution-token path: membership and role-action
  are re-checked live on every downstream call.
- It also carries the caller's `execution_id`, which `/authorize` honours in
  place of minting a per-call one. Two identities are in play on a scheduled run
  — the workload credential that asks for the token, and the owner the token
  acts as — so without this the audit log records the owner under a fresh id on
  every call and nothing joins those rows to the run the workload started. The
  claim is an audit anchor only, never an input to a decision, and only this
  (service-scoped) endpoint can set it.
- Authority is therefore always current — a run whose owner lost workspace access
  or whose workspace was archived simply stops minting, with nothing to store,
  revoke, or reap.

## Failure Semantics

A dependency that cannot answer (Postgres, JWKS) is 503 /
`ErrorCode.SERVICE_UNAVAILABLE` — "we cannot tell" — while a principal that
genuinely lacks access is 403 / `WORKSPACE_ACCESS_DENIED`. Never collapse 503
into 403: ext_authz returning 403 on a Postgres blip logs the browser out.
`/authorize` returns denials as 200 bodies carrying `error_code`, which
`WardenClient` maps to exceptions.
An unreadable `users.role` is the same "we cannot tell":
`resolve_interactive_platform_role()` raises `PlatformRoleUnavailable` rather
than resolving to `PlatformRole.NONE`, and both callers — `/authorize` and
`/ext-authz` — answer unavailable, so one users-table blip cannot mean 503 at
`/grafana` and 403 at every in-process admin route. A failed JWKS warm at startup leaves `app.state.jwks_ready`
false and yields 503 + `Retry-After`; startup does **not** crash. The lifespan
then retries the warm in a background task (capped exponential backoff,
cancelled at shutdown) and sets the flag when it succeeds. The guards answer 503
before the validator can fetch lazily, so that task is the only recovery path. In `/authorize`,
expiry maps to `ErrorCode.AUTH_EXPIRED` in an arm that must precede `AUTH_INVALID`, being a
subclass. Pool settings in `main.py` (`min_size=0`, `timeout=10`,
`command_timeout=10`) bound every blocking RDS path so a slow handshake cannot
starve the event loop; do not raise them without understanding the
lock-starvation failure they cap.

## Configuration

`WardenConfig`, prefix `WARDEN_`. Defaults that change behavior:

| Variable | Default | Effect |
|----------|---------|--------|
| `RESTRICT_EXCHANGE_TO_SERVICES` | `true` | Confines `/token/exchange` to service principals |
| `REQUIRE_SIGNING_KEY` | `false` | Off means signing keys are auto-generated per pod — enable in prod |
| `ROLE_MAPPING_*_ADMIN_GROUPS` | unset | An explicit `[]` means "none", not "unset" |
| `SESSION_COOKIE_SECRET` | unset | The UI's `JWT_SECRET`; unset refuses every session cookie. Helm wires it from the UI's own source |
| `IDENTITY_STORE_PRINCIPALS` | `[]` | The UI's IdP client, the identity store's only caller; empty refuses all (startup warning). Helm wires it from the UI's `WARDEN_SERVICE_CLIENT_ID` |
| `TEST_SEED_ENABLED` | `false` | Mounts `PUT /user/{id}/seeded-role`; Helm turns it on exactly where the UI's test seed is |
| `PLATFORM_SCOPE_RESOURCE_SERVER` | `fangorn-api` | Only this resource server's scopes may name a platform role; must match `auth-stack.ts` |

JWKS is fetched from `keycloak_url` but the issuer is validated against
`keycloak_issuer_url` — possibly a different hostname. Cognito access tokens have
no `aud` claim, so audience verification is skipped for that provider; for
Keycloak it is skipped too unless `WARDEN_KEYCLOAK_AUDIENCE` is set (default
unset).

## Consumers and Tests

Other services depend on Warden only through the client: call
`install_warden_auth(app, exclude_paths=...)`, then read `RequestContext` via
`Depends(get_request_context)`. It adds `AuthMiddleware` and the handlers that make
Warden errors raised inside routes (grant checks) answer 403/429/503, not 500. Client exceptions come from
`fangorn.heartwood.exceptions.auth`, not this package, and `WardenClient` maps the
response's structured `ErrorCode` through `_ERROR_CODE_TO_EXCEPTION` — a new
denial reason needs an `ErrorCode`, never a message string.

Unit tests live in `src/warden/tests/` and never need a database: Postgres stores are
tested over fakes of the asyncpg pool/connection (SQL text, bound parameters,
transaction use, row mapping); behaviour that is the database's own belongs in
`packages/tests/integration/`, and an uncovered one is named as a known gap in the unit
test module's docstring. Read before editing routes or role logic:
`tests/api/test_auth_perimeter.py` (unguarded-route allowlist),
`tests/api/test_mutating_routes_declare_a_scope.py` (every mutating route
declares its scope),
`tests/api/test_identity_routes_service_principal.py` (identity-store caller gate),
`tests/api/test_caller_type_gating.py` (`/token/exchange` principal restriction),
`tests/auth/test_permissions_properties.py` (role/scope invariants),
`tests/test_config.py` (axis-collapse rejection).
