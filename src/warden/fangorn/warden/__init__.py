"""Warden - Authorization Service for the Fangorn Platform.

Warden provides centralized authorization decisions for all platform services.
It validates JWT tokens from the identity provider and evaluates access policies.

It answers two different questions on two endpoints:

    /authorize   — may this principal perform this action on this resource in
                   this workspace? Validates the token, resolves workspace
                   membership and role, gates the action against the role, checks
                   resource-level grants, and mints an execution id for the audit
                   trail. Fails closed.
    /ext-authz   — does this principal have platform access at all? Called by
                   Envoy before forwarding to MLflow and Grafana, which are not
                   workspace-scoped. Requires at least one workspace membership.

Why /ext-authz is not just /authorize
-------------------------------------
It is a fair question, and the answer is the Envoy ext_authz HTTP contract rather
than the policy:

1. **Envoy decides on the status code.** 2xx allows, anything else denies.
   /authorize answers with HTTP 200 and `authorized: false` in the body, because
   its callers are services that read the response. Pointing Envoy at it would
   allow every request — a fail-open on the two routes with no other guard.
2. **Envoy injects response headers upstream.** The SecurityPolicy forwards
   `x-fangorn-user-id`, `x-fangorn-user-email` and `x-webauth-user` from the
   ext_authz response; the last is what auto-logs the user into Grafana.
   /authorize returns identity in the JSON body, which Envoy cannot forward.
3. **Envoy cannot synthesise the request.** `extAuth.http` replays the original
   request's method and headers against a fixed path. /authorize is a POST taking
   an `AuthzRequest` body and an `X-Fangorn-Workspace` header — neither of which
   exists on a browser GET to /grafana, and MLflow and Grafana have no workspace
   to name.
4. **/authorize mints an execution id** for the audit trail on every allow. Doing
   that per static asset request would be noise, not a trail.

Collapsing them would mean changing /authorize's response contract for every
existing caller. The endpoints are two adapters over the same policy, not two
policies — which is why the parts that must agree (role-vs-action, deny vs
dependency-failure, session-store failure handling) live in shared helpers.
"""

from fangorn.warden.auth import JWTClaims, JWTValidationError, JWTValidator
from fangorn.warden.client import WardenClient
from fangorn.warden.models.authorization import AuthzRequest, AuthzResponse
from fangorn.warden.workspace import PostgresWorkspaceStore, generate_workspace_id

__all__ = [
    "JWTClaims",
    "JWTValidationError",
    "JWTValidator",
    "WardenClient",
    "AuthzRequest",
    "AuthzResponse",
    "PostgresWorkspaceStore",
    "generate_workspace_id",
]
