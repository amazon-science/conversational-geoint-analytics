"""Envoy Gateway ext_authz endpoint.

Implements the HTTP external authorization protocol for Envoy Gateway
SecurityPolicy. Envoy forwards the original request headers to this
endpoint. Warden validates the token and returns:
- 200 with identity headers on success (Envoy injects these upstream)
- 403 with JSON error on failure (Envoy returns this to the client)

This replaces the custom auth proxy sidecars that previously sat in
front of MLflow and Grafana.

Two variants share the route:
- the plain path authenticates any principal with a workspace membership;
- the ``/platform-admin`` suffix additionally requires the platform-admin
  role after authentication (used for the Grafana SecurityPolicy). On this
  suffix the membership check is skipped: platform authority is
  platform-wide and does not derive from workspace membership, so an admin
  with zero memberships still passes.
"""

import jwt as pyjwt
from fastapi import APIRouter, Request, Response

from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.heartwood.logging import logger
from fangorn.heartwood.utils.bearer import extract_bearer_token
from fangorn.heartwood.utils.context import PlatformRole
from fangorn.warden.auth.exceptions import JWKSFetchError, JWTValidationError
from fangorn.warden.auth.jwt_validator import JWTValidator
from fangorn.warden.auth.role_mapper import (
    PlatformRoleUnavailable,
    is_interactive_platform_eligible,
    resolve_interactive_platform_role,
)
from fangorn.warden.auth.session_validator import SessionStoreUnavailable
from fangorn.warden.auth.signing import TokenSigner
from fangorn.warden.observability.metrics import (
    measure_authz_duration,
    record_ext_authz_decision,
)

router = APIRouter()

# Path suffix (captured by the route's ``{path:path}`` param) that marks the
# platform-admin variant. Envoy configures its ext_authz path as
# /api/v1/ext-authz/platform-admin and appends the original request URI, so
# requests arrive as /platform-admin/<original path> in the param. Upstream
# original paths (/grafana, /mlflow, /{svc}/docs) cannot collide with it on
# the plain path.
PLATFORM_ADMIN_SEGMENT = "/platform-admin"

# The platform-admin variant refuses for two different reasons that must not
# read alike in the logs or the audit trail: the token is not an interactive
# session at all, or it is but the principal holds no platform-admin role.
_REASON_NOT_INTERACTIVE = "Platform admin required: token is not an interactive session"
_REASON_NOT_ADMIN = "Platform admin required: principal is not a platform admin"


def _requires_platform_admin(request: Request) -> bool:
    """Whether this call arrived on the platform-admin variant of the route."""
    path_param = request.path_params.get("path", "")
    return path_param == PLATFORM_ADMIN_SEGMENT or path_param.startswith(
        PLATFORM_ADMIN_SEGMENT + "/"
    )


def _fire_audit(
    request: Request,
    principal_id: str,
    decision: str,
    method: str,
    reason: str,
) -> None:
    """Record an /ext-authz decision without blocking the response.

    /ext-authz guards MLflow and Grafana, which are not workspace-scoped, so there
    is no workspace or action to record — only who was let through to what. That is
    still the difference between an audited and an unaudited door.
    """
    audit_store = getattr(request.app.state, "audit_store", None)
    if audit_store is None:
        return
    audit_store.record_decision_background(
        principal_id=principal_id,
        decision=decision,
        action="access",
        resource=f"ext-authz:{request.headers.get('x-forwarded-uri', 'unknown')}",
        reason=reason,
        metadata={"method": method},
    )


@router.api_route(
    "/ext-authz{path:path}",
    methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"],
)
async def ext_authz(request: Request) -> Response:
    """Envoy ext_authz check endpoint.

    Validates the Authorization header (Bearer token) and returns
    identity headers for the upstream service on success.
    """
    with measure_authz_duration("ext_authz"):
        response = await _ext_authz_impl(request)
    return response


async def _ext_authz_impl(request: Request) -> Response:
    """Core ext_authz logic (separated for metrics wrapping)."""
    token = extract_bearer_token(request.headers.get("authorization"))
    require_admin = _requires_platform_admin(request)

    if token is None:
        session_validator = getattr(request.app.state, "session_validator", None)
        logger.debug(
            "ext_authz: validator={}, cookie present={}",
            session_validator is not None,
            "cookie" in request.headers,
        )
        if session_validator is not None:
            cookie_header = request.headers.get("cookie", "")
            if cookie_header:
                try:
                    principal_id = await session_validator.validate_cookie(
                        cookie_header
                    )
                except SessionStoreUnavailable as e:
                    # 503, not 403. Returning 403 here made Envoy show the browser
                    # a logout during a Postgres blip, for a session that may well
                    # be valid.
                    logger.error(f"ext_authz: session store unavailable: {e}")
                    record_ext_authz_decision("error", "session_cookie")
                    return _service_unavailable()
                if principal_id is not None:
                    denial = await _authorize_principal(
                        request,
                        principal_id,
                        "session_cookie",
                        require_admin=require_admin,
                    )
                    if denial is not None:
                        return denial
                    record_ext_authz_decision("allow", "session_cookie")
                    _fire_audit(
                        request,
                        principal_id,
                        "allowed",
                        "session_cookie",
                        "Session cookie valid",
                    )
                    return _success_response(principal_id, None)

        logger.debug("ext_authz: no valid Bearer token or session cookie")
        record_ext_authz_decision("deny", "none")
        return Response(
            content='{"error": "Authorization required"}',
            status_code=403,
            media_type="application/json",
        )

    if not token:
        logger.debug("ext_authz: empty Bearer token")
        record_ext_authz_decision("deny", "none")
        return Response(
            content='{"error": "Authorization required"}',
            status_code=403,
            media_type="application/json",
        )

    # Try Warden execution token first (fast local verify, no network)
    token_signer: TokenSigner | None = getattr(request.app.state, "token_signer", None)
    if token_signer is not None:
        try:
            claims = token_signer.verify(token)
            principal_id = claims["sub"]
            email = claims.get("email", principal_id)
            workspace_id = claims.get("warden:workspace_id")
            if require_admin and not is_interactive_platform_eligible(claims):
                # Delegated/scheduled/service tokens are never platform admins;
                # only a live interactive session may carry platform authority.
                # The system-token membership skip does not apply here.
                return _platform_admin_denied(
                    request,
                    principal_id,
                    "execution_token",
                    reason=_REASON_NOT_INTERACTIVE,
                )
            denial = await _authorize_principal(
                request,
                principal_id,
                "execution_token",
                require_admin=require_admin,
                skip_membership=workspace_id == "system",
            )
            if denial is not None:
                return denial
            record_ext_authz_decision("allow", "execution_token")
            _fire_audit(
                request,
                principal_id,
                "allowed",
                "execution_token",
                "Execution token valid",
            )
            return _success_response(principal_id, email)
        except pyjwt.InvalidTokenError:
            pass  # Not a Warden token — fall through to JWT

    jwt_validator: JWTValidator | None = getattr(
        request.app.state, "jwt_validator", None
    )
    if jwt_validator is None:
        logger.error("ext_authz: JWT validator not initialized")
        record_ext_authz_decision("error", "jwt")
        return _service_unavailable()

    if not getattr(request.app.state, "jwks_ready", False):
        record_ext_authz_decision("error", "jwt")
        return Response(
            content='{"error": "Identity provider not ready"}',
            status_code=503,
            media_type="application/json",
            headers={"Retry-After": str(TIMEOUTS.retry_after_transient)},
        )

    try:
        jwt_claims = await jwt_validator.validate_async(token)
        principal_id = jwt_claims.sub
        email = getattr(jwt_claims, "email", None) or principal_id
        role: PlatformRole | None = None
        if require_admin:
            # For a raw identity token the validator's resolved claims decide;
            # no stored-role read is needed, so there is no 503 case here.
            # This is a different evidence source than the session-cookie and
            # execution-token branches (which read users.role), but not a
            # different policy: IdP claims are the authoritative platform-role
            # source, and users.role is RoleMapper's persisted mirror of the
            # SAME mapping (build_role_mappings feeds both). The two can only
            # disagree between logins; a direct users.role edit is not a
            # supported promotion path.
            role = jwt_validator.resolve_platform_role(jwt_claims)
        denial = await _authorize_principal(
            request, principal_id, "jwt", require_admin=require_admin, role=role
        )
        if denial is not None:
            return denial
        record_ext_authz_decision("allow", "jwt")
        _fire_audit(request, principal_id, "allowed", "jwt", "Identity token valid")
        return _success_response(principal_id, email)
    except JWKSFetchError as e:
        logger.error(f"ext_authz: JWKS fetch failed: {e}")
        record_ext_authz_decision("error", "jwt")
        return Response(
            content='{"error": "Identity provider temporarily unavailable"}',
            status_code=503,
            media_type="application/json",
            headers={"Retry-After": str(TIMEOUTS.retry_after_dependency)},
        )
    except JWTValidationError:
        logger.debug("ext_authz: JWT validation failed")
        record_ext_authz_decision("deny", "jwt")
        return Response(
            content='{"error": "Invalid or expired token"}',
            status_code=403,
            media_type="application/json",
        )


async def _check_membership(
    request: Request, principal_id: str, method: str
) -> Response | None:
    """Check that principal has at least one workspace membership.

    Like :func:`_check_platform_admin`, this records its own metric and audit
    row, so callers only return what comes back. A 403 (the principal genuinely
    has no platform access) and a 503 (the store could not answer) both fail
    closed, but they are not the same event and must not read the same in the
    logs or the metric — callers that recorded one ``deny`` for both published
    store outages as refusals, and /authorize had the same conflation.

    Args:
        request: The incoming ext_authz request.
        principal_id: The already-authenticated principal.
        method: The auth method label for metrics/audit.

    Returns:
        None to proceed, or a Response to return as-is: 403 when the principal
        has no membership (recorded as ``deny`` plus a denied audit row), 503
        when the store could not answer (recorded as ``error``, no audit row —
        no decision was reached about this principal).
    """
    workspace_store = getattr(request.app.state, "workspace_store", None)
    if workspace_store is None:
        logger.error("ext_authz: workspace store unavailable, cannot verify access")
        record_ext_authz_decision("error", method)
        return _service_unavailable()
    try:
        memberships = await workspace_store.get_user_memberships(principal_id)
    except Exception:
        logger.exception(f"ext_authz: Membership check failed for {principal_id}")
        record_ext_authz_decision("error", method)
        return _service_unavailable()
    if not memberships:
        logger.warning(f"ext_authz: User {principal_id} has no workspace memberships")
        record_ext_authz_decision("deny", method)
        _fire_audit(request, principal_id, "denied", method, "No platform access")
        return Response(
            content='{"error": "No platform access"}',
            status_code=403,
            media_type="application/json",
        )
    return None


async def _authorize_principal(
    request: Request,
    principal_id: str,
    method: str,
    *,
    require_admin: bool,
    role: PlatformRole | None = None,
    skip_membership: bool = False,
) -> Response | None:
    """Apply the route variant's authorization gate to an authenticated principal.

    Both gates record their own metric and audit row, so every caller reduces to
    "return whatever comes back".

    Args:
        request: The incoming ext_authz request.
        principal_id: The already-authenticated principal.
        method: The auth method label for metrics/audit.
        require_admin: True on the ``/platform-admin`` variant, where platform
            authority replaces the membership check rather than adding to it.
        role: A role already resolved from verified identity-token claims,
            passed through to :func:`_check_platform_admin`.
        skip_membership: Skip the membership check on the plain path (system
            execution tokens hold no memberships by design). Ignored when
            ``require_admin`` is set — the admin gate is never skipped.

    Returns:
        None to proceed, or the denial Response to return as-is.
    """
    if require_admin:
        return await _check_platform_admin(request, principal_id, method, role=role)
    if skip_membership:
        return None
    return await _check_membership(request, principal_id, method)


def _platform_admin_denied(
    request: Request, principal_id: str, method: str, *, reason: str
) -> Response:
    """Refuse the platform-admin variant: authenticated, but not an admin.

    Args:
        request: The incoming ext_authz request.
        principal_id: The already-authenticated principal.
        method: The auth method label for metrics/audit.
        reason: Why the refusal happened, logged and recorded verbatim so the
            interactivity refusal and the not-an-admin refusal can be told
            apart after the fact.
    """
    logger.warning(f"ext_authz: {reason} for {principal_id} ({method})")
    record_ext_authz_decision("deny", method)
    _fire_audit(request, principal_id, "denied", method, reason)
    return Response(
        content='{"error": "Platform administrator role required"}',
        status_code=403,
        media_type="application/json",
    )


async def _check_platform_admin(
    request: Request,
    principal_id: str,
    method: str,
    *,
    role: PlatformRole | None = None,
) -> Response | None:
    """Require the platform-admin role on the ``/platform-admin`` variant.

    Returns None to proceed, or a Response to return as-is: 403 when the
    principal is authenticated but not a platform admin, 503 when the stored
    role could not be read. Both the stored-role read and its unavailable case
    come from :func:`resolve_interactive_platform_role`, the same helper
    ``/authorize`` uses, so one unreadable
    ``users.role`` cannot mean 503 here and 403 there.

    Args:
        request: The incoming ext_authz request.
        principal_id: The already-authenticated principal.
        method: The auth method label for metrics/audit.
        role: A role already resolved from verified identity-token claims
            (raw-JWT path). When given, the stored role is not read and there
            is no 503 case.
    """
    if role is not None:
        if role is PlatformRole.ADMIN:
            return None
        return _platform_admin_denied(
            request, principal_id, method, reason=_REASON_NOT_ADMIN
        )

    workspace_store = getattr(request.app.state, "workspace_store", None)
    try:
        resolved = await resolve_interactive_platform_role(
            workspace_store, principal_id, log_context="ext_authz: "
        )
    except PlatformRoleUnavailable as e:
        logger.error(f"ext_authz: cannot resolve platform role: {e}")
        record_ext_authz_decision("error", method)
        return _service_unavailable()

    if resolved is PlatformRole.ADMIN:
        return None
    return _platform_admin_denied(
        request, principal_id, method, reason=_REASON_NOT_ADMIN
    )


def _service_unavailable() -> Response:
    """A dependency could not answer, so access is unknown — not refused.

    Distinct from the 403s around it: those mean "you do not have access", this means
    "we cannot tell". Returning 403 here made Envoy show the browser a logout during
    a Postgres blip.
    """
    return Response(
        content='{"error": "Authorization service unavailable"}',
        status_code=503,
        media_type="application/json",
        headers={"Retry-After": str(TIMEOUTS.retry_after_dependency)},
    )


def _success_response(principal_id: str, email: str | None) -> Response:
    """Build a 200 response with identity headers for Envoy to inject."""
    headers = {"X-Fangorn-User-Id": principal_id}
    if email:
        headers["X-Fangorn-User-Email"] = email
        headers["X-WEBAUTH-USER"] = email
    return Response(status_code=200, headers=headers)
