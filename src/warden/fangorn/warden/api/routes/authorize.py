"""Authorization endpoint for access decisions.

This endpoint validates JWTs, resolves workspace context, mints execution IDs,
and returns authorization decisions with identity context for workspace-scoped
operations.
"""

import uuid
from datetime import UTC, datetime

import jwt as pyjwt
from fastapi import APIRouter, Header, HTTPException, Request, status

from fangorn.heartwood import PlatformRole, RequestContext
from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.heartwood.exceptions.codes import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.utils.bearer import extract_bearer_token
from fangorn.heartwood.utils.context import grants_scope
from fangorn.warden.auth.exceptions import (
    JWKSFetchError,
    JWTExpiredError,
    JWTValidationError,
)
from fangorn.warden.auth.jwt_validator import JWTValidator
from fangorn.warden.auth.permissions import ROLE_SCOPES, action_allowed, requirement_for
from fangorn.warden.auth.role_mapper import (
    PlatformRoleUnavailable,
    is_interactive_platform_eligible,
    resolve_interactive_platform_role,
)
from fangorn.warden.auth.signing import TokenSigner
from fangorn.warden.models.authorization import AuthzRequest, AuthzResponse
from fangorn.warden.observability.metrics import (
    measure_authz_duration,
    record_authz_decision,
)
from fangorn.warden.permissions.store import PostgresPermissionStore
from fangorn.warden.workspace.store import PostgresWorkspaceStore

router = APIRouter()


def _get_jwt_validator(request: Request) -> JWTValidator | None:
    """Get JWT validator from app state."""
    if hasattr(request.app.state, "jwt_validator"):
        return request.app.state.jwt_validator
    return None


def _get_workspace_store(request: Request) -> PostgresWorkspaceStore | None:
    """Get workspace store from app state."""
    if hasattr(request.app.state, "workspace_store"):
        return request.app.state.workspace_store
    return None


def _get_permission_store(request: Request) -> PostgresPermissionStore | None:
    """Get permission store from app state."""
    if hasattr(request.app.state, "permission_store"):
        return request.app.state.permission_store
    return None


def _get_audit_store(request: Request):
    """Get audit store from app state."""
    return getattr(request.app.state, "audit_store", None)


def _decision_label(response: AuthzResponse, *, allowed: str, denied: str) -> str:
    """Classify a decision as allowed / denied / error for the audit log and metric.

    A dependency failure is not a policy decision. Recording one as "denied" made a
    Postgres or JWKS blip indistinguishable from a real refusal, so anyone asking
    "why was I denied?" read a row saying they were, when nothing was evaluated.
    `error_code` already carried the truth; neither sink read it.
    """
    if response.authorized:
        return allowed
    if response.error_code == ErrorCode.SERVICE_UNAVAILABLE:
        return "error"
    return denied


def _fire_audit(
    audit_store,
    response: AuthzResponse,
    authz_request: AuthzRequest,
    request: Request,
) -> None:
    """Fire a non-blocking audit write for an authorization decision.

    Creates an asyncio task so the audit write doesn't block the response.

    A denial carries no principal, so its subject and workspace come from what
    `_authorize_impl` verified before refusing (`_note_audit_subject`). The
    workspace audit log filters on `workspace_id`, so a denial without one would
    be invisible to the workspace's owner.
    """
    if audit_store is None:
        return

    principal_id = getattr(request.state, "audit_principal_id", "")
    workspace_id = getattr(request.state, "audit_workspace_id", None)
    delegate_id = None
    execution_id = None

    if response.principal:
        principal_id = response.principal.principal_id
        workspace_id = response.principal.workspace_id
        delegate_id = response.principal.delegate_id
        execution_id = response.principal.execution_id
    elif not principal_id and authz_request.subject:
        principal_id = authz_request.subject

    decision = _decision_label(response, allowed="allowed", denied="denied")

    audit_store.record_decision_background(
        principal_id=principal_id,
        decision=decision,
        workspace_id=workspace_id,
        action=authz_request.action,
        resource=authz_request.resource,
        reason=response.reason,
        delegate_id=delegate_id,
        execution_id=execution_id,
        request_id=response.request_id,
    )


def _note_audit_subject(
    request: Request, principal_id: str, workspace_id: str | None
) -> None:
    """Record who is asking about which workspace, once both are verified.

    Only call this with a verified identity: the subject is the token's own
    `sub`, never the request body's `subject`, and the workspace is the one the
    caller named after their token validated (or the one a Warden-signed token
    carries). An unauthenticated caller therefore cannot write rows into a
    workspace's audit log. `"system"` is not a workspace and is not recorded.
    """
    request.state.audit_principal_id = principal_id
    if workspace_id and workspace_id != "system":
        request.state.audit_workspace_id = workspace_id


def _deny(
    request_id: str, reason: str, error_code: ErrorCode = ErrorCode.PERMISSION_DENIED
) -> AuthzResponse:
    """Create a denial AuthzResponse."""
    return AuthzResponse(
        authorized=False,
        reason=reason,
        error_code=error_code,
        request_id=request_id,
        evaluated_at=datetime.now(UTC),
    )


async def _check_resource_permission(
    authz_request: AuthzRequest,
    subject_id: str,
    workspace_id: str,
    subject_roles: list[str],
    permission_store: PostgresPermissionStore | None,
    request_id: str,
) -> AuthzResponse | None:
    """Return a denial if a resource-level grant is required and missing.

    `None` means "nothing to refuse here" — either the resource is not
    `type:id`-scoped so no grant applies, or a grant matched. Fail-closed: a
    `type:id` resource with no matching grant is denied.

    Note the polarity is the opposite of `PermissionStore.check_permission`, which
    it calls: there `None` means *denied*. Keeping both was a trip hazard, so this
    one is named for what it returns (a denial) and the store's result is unpacked
    into a boolean below rather than passed along as a sentinel.
    """
    if not authz_request.resource or ":" not in authz_request.resource:
        # No resource scoping was requested — not the same thing as "a grant
        # matched", though both mean there is nothing to refuse.
        return None

    if permission_store is None:
        logger.warning(
            f"AuthZ request {request_id}: permission store unavailable, "
            f"denying resource check for {authz_request.resource}"
        )
        return _deny(request_id, "Service unavailable", ErrorCode.SERVICE_UNAVAILABLE)

    resource_type, resource_id = authz_request.resource.split(":", 1)

    matched_permission_id = await permission_store.check_permission(
        subject_id=subject_id,
        action=requirement_for(authz_request.action or "read").permission,
        resource_type=resource_type,
        resource_id=resource_id,
        workspace_id=workspace_id,
        subject_roles=subject_roles,
    )
    granted = matched_permission_id is not None

    if granted:
        return None

    # No grant found — fail closed (zero trust)
    logger.warning(
        f"AuthZ request {request_id}: Resource permission denied "
        f"(subject={subject_id}, resource={authz_request.resource}, "
        f"workspace={workspace_id})"
    )
    return _deny(request_id, "Access denied")


def _role_action_denial(
    role: str | None,
    authz_request: AuthzRequest,
    request_id: str,
    workspace_id: str,
    path: str,
) -> AuthzResponse | None:
    """Deny if `role` may not perform `authz_request.action`. None means allowed.

    Both /authorize paths call this. They used to hand-copy it, which is how they
    diverged: the execution-token path had no action check at all, so a viewer's
    read-scoped token could authorize a write.

    An empty action is not checked. It is not "no permission needed" — the rest of
    the file reads it as "read" (`authz_request.action or "read"` at the resource
    and delegated-scope checks), and every role has `read`, so gating on it would
    only ever produce a false denial.
    """
    if not authz_request.action:
        return None
    if role is None:
        logger.warning(
            f"AuthZ request {request_id}: No role found for user in "
            f"workspace {workspace_id} during action check ({path})"
        )
        return _deny(request_id, "Access denied")
    if not action_allowed(role, requirement_for(authz_request.action).permission):
        logger.warning(
            f"AuthZ request {request_id}: Role '{role}' cannot perform "
            f"'{authz_request.action}' in workspace {workspace_id} ({path})"
        )
        return _deny(request_id, "Access denied")
    return None


def _scope_denial(
    claims: dict, authz_request: AuthzRequest, request_id: str
) -> AuthzResponse | None:
    """Deny if an unattended token's scopes do not grant the action. None means allowed.

    The owner's role answers for what a scheduled or delegated run may do, so
    the token's scopes are what keep it to what it was minted for: a run holds
    ``read`` and ``execute``, never ``write``. An action is the scope it needs
    (``read``, ``write``, ``execute``, ``manage``, ``resolve``), unless
    ``NAMED_ACTIONS`` says otherwise: ``write_output`` needs ``execute``. An
    empty action is workspace resolution, not an action: the route that follows
    checks its own grant and scope.

    A live browser session is not checked: it is the person, its scopes describe
    the workspace it is bound to as the role there does, and the role check
    that follows already applies.
    """
    if not authz_request.action or is_interactive_platform_eligible(claims):
        return None
    scope = requirement_for(authz_request.action).scope
    if grants_scope(claims.get("warden:scopes", []), scope):
        return None
    logger.warning(
        f"AuthZ request {request_id}: token for {claims['sub']} lacks scope "
        f"'{scope}' for action '{authz_request.action}'"
    )
    return _deny(
        request_id,
        f"Missing required scope: {scope}",
        ErrorCode.SCOPE_NOT_GRANTED,
    )


def _mint_execution_id() -> str:
    """Mint a new execution ID for audit trail.

    Returns:
        Globally unique execution ID prefixed with 'exec-'
    """
    return f"exec-{uuid.uuid4().hex[:16]}"


async def _authorize_execution_token(
    claims: dict,
    request_id: str,
    token: str,
    authz_request: AuthzRequest,
    workspace_store: PostgresWorkspaceStore | None = None,
    permission_store: PostgresPermissionStore | None = None,
) -> AuthzResponse:
    """Build an AuthzResponse from verified Warden execution token claims.

    Re-validates workspace membership at authorization time to catch
    membership revocations that occurred after the token was issued.
    Also checks resource-level permissions when a resource is specified.
    """
    workspace_id = claims.get("warden:workspace_id", "system")
    scopes = claims.get("warden:scopes", [])
    delegate_id = claims.get("warden:delegate_id")
    # A ``warden:readable_workspace_ids`` claim on a token minted before
    # readable workspaces were retired is ignored: a token reads only its own
    # workspace, and data crosses workspaces only by copy.

    # Re-validate workspace membership (catches revocations after token
    # issuance) for every non-system execution token. A scheduled run's token is
    # minted to act AS its owner and carries that owner's own membership, so
    # there is no delegation grant to authorize a token by — the check is
    # unconditional. A token from an earlier issuer may still carry the retired
    # grant claim until its TTL lapses; it is not read, so such a token is held
    # to exactly this check and gains nothing from the claim.
    role: str | None = None
    if workspace_id != "system":
        if workspace_store is None:
            logger.warning(
                f"AuthZ request {request_id}: workspace store unavailable, "
                f"cannot re-validate execution token membership"
            )
            return _deny(
                request_id,
                "Service unavailable",
                ErrorCode.SERVICE_UNAVAILABLE,
            )
        role = await workspace_store.get_user_role(workspace_id, claims["sub"])
        if role is None:
            logger.warning(
                f"AuthZ request {request_id}: execution token membership "
                f"re-validation failed (sub={claims['sub']}, "
                f"workspace={workspace_id})"
            )
            return _deny(
                request_id,
                "Access denied",
                ErrorCode.WORKSPACE_ACCESS_DENIED,
            )

        # The role must permit the ACTION, not merely prove membership. Without
        # this a non-delegated execution token reached `authorized=True` after a
        # membership check alone, so a viewer who minted a read-scoped token
        # (which token_exchange permits) could have action="write" authorized
        # here and denied on the identity path. A scheduled run's token is held
        # to the same bar: it acts as its owner, so it clears the owner's role
        # for the action or it is denied.
        denial = _role_action_denial(
            role, authz_request, request_id, workspace_id, "execution token"
        )
        if denial is not None:
            return denial

    scope_denial = _scope_denial(claims, authz_request, request_id)
    if scope_denial is not None:
        return scope_denial

    subject_roles = [role] if role else []
    resource_denial = await _check_resource_permission(
        authz_request=authz_request,
        subject_id=claims["sub"],
        workspace_id=workspace_id,
        subject_roles=subject_roles,
        permission_store=permission_store,
        request_id=request_id,
    )
    if resource_denial is not None:
        return resource_denial

    # Honour a run id the token was minted with, rather than minting a per-call
    # one. Only the privileged scheduled-execution mint sets this claim (its
    # caller must hold the worker's service scope), so every other token still
    # gets a fresh id exactly as before. It anchors the audit trail and is never
    # an input to a decision, so the value cannot widen what the token may do —
    # what it buys is that all of one scheduled run's decisions audit under the
    # run's own id, against the owner, with the delegate recorded alongside.
    execution_id = claims.get("warden:execution_id") or _mint_execution_id()

    # Re-resolve the platform role for an INTERACTIVE session only.
    #
    # An execution token carries warden: claims, not identity realm roles, so
    # there is nothing in the token itself to resolve a platform role from. The
    # browser only ever holds one of these — it exchanges its session cookie at
    # /token/sessions — so leaving the role unconditionally NONE rendered the
    # whole admin pane for a real admin and then 403'd every mutation behind it.
    #
    # The role is read from users.role per request rather than stamped into the
    # token at exchange time: an execution token lives for its full TTL and
    # cannot be revoked, so a baked-in admin claim would outlive the revocation
    # of the role it asserts. users.role was written by RoleMapper from verified
    # claims at login, so this reads that decision back rather than making a
    # second one.
    #
    # Delegated and scheduled runs stay NONE by construction: the interactive
    # claim is only ever set for a session exchange with no delegate, and
    # RequestContext itself refuses a delegated context holding a platform role.
    # Unattended code must not inherit its grantor's reach over the registry.
    #
    # An unreadable role denies the whole call as unavailable rather than
    # answering NONE. A narrowed answer is not a smaller failure here: it is a
    # wrong one that every downstream service caches in its RequestContext and
    # reports as a flat 403 "Platform administrator role required", which reads
    # as a revoked role rather than an outage. SERVICE_UNAVAILABLE is the one
    # denial the client retries (client.py `_TRANSIENT_ERROR_CODES`) before
    # surfacing a 503, so a momentary blip is usually invisible to the caller.
    platform_role = PlatformRole.NONE
    if is_interactive_platform_eligible(claims):
        try:
            platform_role = await resolve_interactive_platform_role(
                workspace_store,
                claims["sub"],
                log_context=f"AuthZ request {request_id}: ",
            )
        except PlatformRoleUnavailable as e:
            logger.warning(
                f"AuthZ request {request_id}: platform role unavailable: {e}"
            )
            return _deny(
                request_id,
                "Service unavailable",
                ErrorCode.SERVICE_UNAVAILABLE,
            )

    principal = RequestContext(
        principal_id=claims["sub"],
        principal_type="execution",
        workspace_id=workspace_id,
        execution_id=execution_id,
        scopes=scopes,
        auth_token=token,
        delegate_id=delegate_id,
        is_delegated=delegate_id is not None,
        platform_role=platform_role,
    )

    logger.info(
        f"AuthZ request {request_id}: ALLOWED (execution) "
        f"(sub={claims['sub']}, workspace={workspace_id}, "
        f"scopes={scopes}, execution={execution_id})"
    )

    return AuthzResponse(
        authorized=True,
        reason="Execution token valid",
        request_id=request_id,
        evaluated_at=datetime.now(UTC),
        principal=principal,
    )


@router.post("/authorize", response_model=AuthzResponse)
async def authorize(
    request: Request,
    authz_request: AuthzRequest,
    authorization: str | None = Header(default=None),
    x_fangorn_workspace: str | None = Header(default=None, alias="X-Fangorn-Workspace"),
) -> AuthzResponse:
    """Evaluate an authorization request.

    Args:
        request: FastAPI request object
        authz_request: The authorization request to evaluate
        authorization: Optional Bearer token for authentication
        x_fangorn_workspace: Optional workspace ID for write access

    Returns:
        AuthzResponse with the authorization decision and RequestContext
        when authorized.
    """
    with measure_authz_duration("authorize"):
        response = await _authorize_impl(
            request,
            authz_request,
            authorization,
            x_fangorn_workspace,
        )

    decision = _decision_label(response, allowed="allow", denied="deny")
    workspace_id = ""
    method = "jwt"
    if response.principal:
        workspace_id = response.principal.workspace_id or ""
        if response.principal.principal_type == "execution":
            method = "execution_token"
    record_authz_decision(decision, workspace_id, method)

    # Non-blocking audit write
    audit_store = _get_audit_store(request)
    _fire_audit(audit_store, response, authz_request, request)

    return response


async def _authorize_impl(
    request: Request,
    authz_request: AuthzRequest,
    authorization: str | None,
    x_fangorn_workspace: str | None,
) -> AuthzResponse:
    """Core authorization logic (separated for audit wrapping)."""
    request_id = str(uuid.uuid4())
    jwt_validator = _get_jwt_validator(request)
    workspace_store = _get_workspace_store(request)
    permission_store = _get_permission_store(request)

    logger.info(
        f"AuthZ request {request_id}: "
        f"subject={authz_request.subject} "
        f"action={authz_request.action} "
        f"resource={authz_request.resource}"
    )

    if not authorization:
        logger.warning(f"AuthZ request {request_id}: No token provided")
        return _deny(request_id, "Authentication required", ErrorCode.AUTH_REQUIRED)

    token = extract_bearer_token(authorization)
    if not token:
        logger.warning(f"AuthZ request {request_id}: No Bearer token")
        return _deny(request_id, "Authentication required", ErrorCode.AUTH_REQUIRED)

    # Try Warden execution token first (fast local verify, no network)
    token_signer: TokenSigner | None = getattr(request.app.state, "token_signer", None)
    if token_signer is not None:
        try:
            exec_claims = token_signer.verify(token)
            _note_audit_subject(
                request,
                exec_claims["sub"],
                exec_claims.get("warden:workspace_id", "system"),
            )
            return await _authorize_execution_token(
                exec_claims,
                request_id,
                token,
                authz_request,
                workspace_store,
                permission_store,
            )
        except pyjwt.InvalidTokenError:
            pass  # Not a Warden token — fall through to Keycloak/Cognito JWT

    if jwt_validator is None:
        logger.error(f"AuthZ request {request_id}: JWT validator not initialized")
        return _deny(request_id, "Service unavailable", ErrorCode.SERVICE_UNAVAILABLE)

    if not getattr(request.app.state, "jwks_ready", False):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Identity provider not ready",
            headers={"Retry-After": str(TIMEOUTS.retry_after_transient)},
        )

    try:
        claims = await jwt_validator.validate_async(token)
        user_id = claims.sub
        logger.debug(f"AuthZ request {request_id}: JWT validated for user {user_id}")
    except JWKSFetchError as e:
        logger.error(f"AuthZ request {request_id}: JWKS fetch failed: {e}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Identity provider temporarily unavailable",
            headers={"Retry-After": str(TIMEOUTS.retry_after_dependency)},
        )
    except JWTExpiredError as e:
        # Distinct from AUTH_INVALID so the caller can refresh rather than treat
        # the token as bogus. Must precede the JWTValidationError arm — it is a
        # subclass.
        logger.info(f"AuthZ request {request_id}: token expired: {e}")
        return _deny(request_id, "Token expired", ErrorCode.AUTH_EXPIRED)
    except JWTValidationError as e:
        logger.warning(f"AuthZ request {request_id}: JWT validation failed: {e}")
        return _deny(request_id, "Access denied", ErrorCode.AUTH_INVALID)

    _note_audit_subject(request, user_id, x_fangorn_workspace)

    if workspace_store is None:
        logger.error(f"AuthZ request {request_id}: Workspace store not initialized")
        return _deny(request_id, "Service unavailable", ErrorCode.SERVICE_UNAVAILABLE)

    try:
        memberships = await workspace_store.get_user_memberships(user_id)
    except Exception as e:
        logger.error(f"AuthZ request {request_id}: Membership lookup failed: {e}")
        return _deny(request_id, "Service unavailable", ErrorCode.SERVICE_UNAVAILABLE)

    member_workspaces = {m.workspace_id for m in memberships}

    # The workspace is the isolation boundary, so the caller names it and Warden
    # never picks one: an identity token with no workspace is refused outright.
    if not x_fangorn_workspace:
        logger.info(f"AuthZ request {request_id}: User {user_id} named no workspace")
        return _deny(
            request_id,
            "X-Fangorn-Workspace is required",
            ErrorCode.WORKSPACE_REQUIRED,
        )
    if x_fangorn_workspace not in member_workspaces:
        logger.warning(
            f"AuthZ request {request_id}: User {user_id} is not a member of "
            f"workspace {x_fangorn_workspace}"
        )
        return _deny(request_id, "Access denied", ErrorCode.WORKSPACE_ACCESS_DENIED)
    workspace_id = x_fangorn_workspace

    # The caller reads only this workspace. A client-sent
    # X-Fangorn-Readable-Workspaces header is not read: data crosses workspaces
    # only by copy.
    user_role = next(
        (m.role for m in memberships if m.workspace_id == workspace_id), None
    )

    denial = _role_action_denial(
        user_role, authz_request, request_id, workspace_id, "identity token"
    )
    if denial is not None:
        return denial

    subject_roles = [user_role] if user_role else []
    resource_denial = await _check_resource_permission(
        authz_request=authz_request,
        subject_id=user_id,
        workspace_id=workspace_id,
        subject_roles=subject_roles,
        permission_store=permission_store,
        request_id=request_id,
    )
    if resource_denial is not None:
        return resource_denial

    execution_id = _mint_execution_id()

    # Derive scopes from the user's role so downstream services
    # can enforce scope-based access control even for identity JWTs
    role_scopes = ROLE_SCOPES.get(user_role or "", set())
    user_scopes = sorted(role_scopes)

    # The validator owns the active provider mapping. It gathered these claim
    # candidates with that mapping and must also apply its effective admin-group
    # override; falling back to global config here would make the two decisions
    # disagree and can turn an explicit empty provider override into admin.
    platform_role = jwt_validator.resolve_platform_role(claims)

    principal = RequestContext(
        principal_id=user_id,
        principal_type="user",
        workspace_id=workspace_id,
        execution_id=execution_id,
        scopes=user_scopes,
        auth_token=token,
        platform_role=platform_role,
    )

    logger.info(
        f"AuthZ request {request_id}: ALLOWED "
        f"(user={user_id}, workspace={workspace_id}, execution={execution_id})"
    )

    return AuthzResponse(
        authorized=True,
        reason="Access granted",
        request_id=request_id,
        evaluated_at=datetime.now(UTC),
        principal=principal,
    )
