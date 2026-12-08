"""Token exchange endpoint: identity JWT -> Warden execution token.

Services authenticate via Keycloak client_credentials to get an identity JWT,
then exchange it here for a scoped execution token (ES256, Warden-signed)
with workspace binding, scopes, and TTL.
"""

from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field

from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.heartwood.logging import logger
from fangorn.heartwood.utils.bearer import extract_bearer_token
from fangorn.warden.auth.exceptions import JWKSFetchError, JWTValidationError
from fangorn.warden.auth.jwt_validator import is_service_principal
from fangorn.warden.auth.permissions import scope_allowed
from fangorn.warden.auth.session_validator import SessionStoreUnavailable
from fangorn.warden.auth.signing import TokenSigner
from fangorn.warden.auth.token_review import TokenReviewError
from fangorn.warden.observability.metrics import (
    measure_authz_duration,
    record_token_exchange,
)

router = APIRouter()

BoundedId = Annotated[str, Field(min_length=1, max_length=255)]
Scope = Annotated[str, Field(min_length=1, max_length=100)]
MAX_SCOPES = 32


class TokenExchangeRequest(BaseModel):
    """Request body for token exchange."""

    scope: list[Scope] = Field(
        default_factory=lambda: ["service"],
        min_length=1,
        max_length=MAX_SCOPES,
        description="Requested scopes for the execution token",
    )
    workspace_id: BoundedId = Field(
        default="system",
        description="Workspace to bind the execution token to",
    )


class TokenExchangeResponse(BaseModel):
    """OAuth 2.0-style token response."""

    access_token: str = Field(description="Warden-signed ES256 execution token")
    token_type: str = Field(default="Bearer")
    expires_in: int = Field(description="Token lifetime in seconds")
    scope: str = Field(description="Space-separated granted scopes")


@router.post("/token/exchange", response_model=TokenExchangeResponse)
async def exchange_token(
    request: Request,
    body: TokenExchangeRequest,
    authorization: str | None = Header(default=None),
) -> TokenExchangeResponse:
    """Exchange an identity JWT for a Warden execution token.

    The identity JWT (from Keycloak/Cognito client_credentials grant) is
    validated, then a scoped execution token is signed and returned.

    Returns:
        TokenExchangeResponse with the execution token.

    Raises:
        HTTPException 401: Missing or empty authorization.
        HTTPException 403: Invalid identity JWT.
        HTTPException 503: Token signer not available.
    """
    with measure_authz_duration("token_exchange"):
        return await _exchange_token_impl(request, body, authorization)


async def _exchange_token_impl(
    request: Request,
    body: TokenExchangeRequest,
    authorization: str | None,
) -> TokenExchangeResponse:
    """Core exchange logic, separated so the route can be timed."""
    identity_token = extract_bearer_token(authorization)
    if not identity_token:
        raise HTTPException(status_code=401, detail="Authentication required")

    jwt_validator = getattr(request.app.state, "jwt_validator", None)
    if jwt_validator is None:
        raise HTTPException(status_code=503, detail="Identity provider unavailable")

    if not getattr(request.app.state, "jwks_ready", False):
        raise HTTPException(
            status_code=503,
            detail="Identity provider not ready",
            headers={"Retry-After": str(TIMEOUTS.retry_after_transient)},
        )

    try:
        claims = await jwt_validator.validate_async(identity_token)
    except JWKSFetchError as e:
        logger.error(f"Token exchange: JWKS fetch failed: {e}")
        record_token_exchange("error", "jwks_unavailable")
        raise HTTPException(
            status_code=503,
            detail="Identity provider temporarily unavailable",
            headers={"Retry-After": str(TIMEOUTS.retry_after_dependency)},
        ) from None
    except JWTValidationError as e:
        logger.warning(f"Token exchange rejected: JWT validation failed: {e}")
        record_token_exchange("error", "invalid_jwt")
        raise HTTPException(
            status_code=403, detail="Invalid or expired identity token"
        ) from None

    # Caller-type gating: restrict to service principals
    subject = claims.sub
    config = getattr(request.app.state, "config", None)
    if config is None:
        raise HTTPException(status_code=503, detail="Service configuration unavailable")

    if config.restrict_exchange_to_services and not is_service_principal(
        claims, config.system_workspace_subject_prefixes
    ):
        logger.warning(
            f"Token exchange rejected: non-service principal "
            f"(subject={subject}, preferred_username={claims.preferred_username}). "
            f"Use POST /token/sessions for interactive users."
        )
        record_token_exchange("error", "not_service_principal")
        raise HTTPException(
            status_code=403,
            detail=(
                "This endpoint is restricted to service principals. "
                "Use POST /api/v1/token/sessions for interactive sessions."
            ),
        )

    return await _authorize_and_sign(
        request,
        body,
        subject=subject,
        principal_name=claims.preferred_username or subject,
    )


async def _authorize_and_sign(
    request: Request,
    body: "TokenExchangeRequest | SessionTokenExchangeRequest",
    *,
    subject: str,
    principal_name: str,
    interactive: bool = False,
) -> TokenExchangeResponse:
    """Validate workspace/scope and sign an execution token.

    Shared by every token endpoint AFTER the caller's identity has been
    authenticated (by JWT validation, k8s TokenReview, or a session lookup).
    The single signing path means the access-control rules (workspace
    membership, scope ceiling) cannot drift between the ways a caller can
    authenticate.

    Args:
        interactive: True only for an exchange driven by a live browser session,
            which marks the minted token eligible for platform-role
            re-resolution at ``/authorize``. Defaults False so every unattended
            caller (service token, delegated execution, scheduled script) stays
            unprivileged by omission rather than by remembering to say so.
    """
    config = getattr(request.app.state, "config", None)
    if config is None:
        raise HTTPException(status_code=503, detail="Service configuration unavailable")

    # Validate workspace membership and scope ceiling
    workspace_store = getattr(request.app.state, "workspace_store", None)
    if body.workspace_id == "system":
        # System workspace: service accounts get full access.
        # Regular users get a scoped-down token (workspace discovery only).
        prefixes = config.system_workspace_subject_prefixes
        if not any(principal_name.startswith(p) for p in prefixes):
            # Regular user requesting system token — restrict scope to read-only
            body.scope = ["read"]
    else:
        if workspace_store is None:
            raise HTTPException(
                status_code=503,
                detail="Workspace service unavailable",
            )
        role = await workspace_store.get_user_role(body.workspace_id, subject)
        if role is None:
            logger.warning(
                f"Token exchange rejected: {subject} not a member of "
                f"{body.workspace_id}"
            )
            record_token_exchange("error", "not_member")
            raise HTTPException(
                status_code=403,
                detail=f"Not a member of workspace: {body.workspace_id}",
            )

        # Scope ceiling: requested scopes must be within role's allowed scopes
        # "service" scope is always allowed (default for service tokens)
        non_service_scopes = {s for s in body.scope if s != "service"}
        disallowed = {s for s in non_service_scopes if not scope_allowed(role, s)}
        if disallowed:
            logger.warning(
                f"Token exchange rejected: role '{role}' in {body.workspace_id} "
                f"cannot request scopes {sorted(disallowed)}"
            )
            record_token_exchange("error", "scope_exceeded")
            raise HTTPException(
                status_code=403,
                detail=f"Role '{role}' cannot request scopes: {sorted(disallowed)}",
            )

    token_signer: TokenSigner | None = getattr(request.app.state, "token_signer", None)
    if token_signer is None:
        raise HTTPException(status_code=503, detail="Token signer not available")

    ttl = min(config.execution_token_ttl, 14400)

    # Exchange-minted tokens are never interactive, whatever the caller claims:
    # only /token/sessions sets that marker, because only it starts from a live
    # browser session. Belt-and-braces with the RequestContext validator that
    # refuses a delegated context holding a platform role.
    execution_token = token_signer.sign(
        subject=subject,
        workspace_id=body.workspace_id,
        scopes=body.scope,
        ttl_seconds=ttl,
        interactive=interactive,
    )

    record_token_exchange("success", "success")
    logger.info(
        f"Token exchange: issued execution token for {subject} "
        f"(workspace={body.workspace_id}, scopes={body.scope}, ttl={ttl}s)"
    )

    if workspace_store and body.workspace_id != "system":
        try:
            await workspace_store.touch_workspace_access(body.workspace_id, subject)
        except Exception as e:
            logger.debug(f"Failed to update last_accessed_at: {e}")

    return TokenExchangeResponse(
        access_token=execution_token,
        expires_in=ttl,
        scope=" ".join(body.scope),
    )


@router.post("/token/service", response_model=TokenExchangeResponse)
async def service_token(
    request: Request,
    body: TokenExchangeRequest,
    authorization: str | None = Header(default=None),
) -> TokenExchangeResponse:
    """Mint an execution token for an in-cluster service via Kubernetes TokenReview.

    The caller presents its pod's *projected ServiceAccount token* (bound to the
    ``warden`` audience) in the Authorization header. Warden validates it against
    the cluster's TokenReview API and, if the authenticated ServiceAccount is in
    the allowlist, signs a service execution token — exactly as
    /token/exchange would, but WITHOUT the caller needing an IdP client secret.

    This is how the Entmoot worker obtains its service identity: the IdP
    machine-client secret no longer has to be distributed to that workload. The
    same workspace / scope rules apply (shared `_authorize_and_sign`).

    Raises:
        HTTPException 401: Missing token.
        HTTPException 403: TokenReview rejected the token or SA not allowlisted.
        HTTPException 503: Service-token vending disabled or validator/signer
            unavailable.
    """
    config = getattr(request.app.state, "config", None)
    if config is None:
        raise HTTPException(status_code=503, detail="Service configuration unavailable")
    if not config.service_token_enabled:
        raise HTTPException(
            status_code=503, detail="Service-token vending is not enabled"
        )

    sa_token = extract_bearer_token(authorization)
    if not sa_token:
        raise HTTPException(status_code=401, detail="Authentication required")

    validator = getattr(request.app.state, "token_review_validator", None)
    if validator is None:
        raise HTTPException(
            status_code=503, detail="TokenReview validator not available"
        )

    try:
        identity = await validator.validate(sa_token)
    except TokenReviewError as e:
        # Infrastructure failure (API server unreachable, missing RBAC): fail
        # closed with 503 so the caller retries rather than treating it as a
        # hard authz denial.
        logger.error(f"Service-token TokenReview failed: {e}")
        record_token_exchange("error", "token_review_unavailable")
        raise HTTPException(
            status_code=503, detail="Identity verification temporarily unavailable"
        ) from None

    if identity is None:
        record_token_exchange("error", "invalid_sa_token")
        raise HTTPException(
            status_code=403, detail="Invalid or unauthenticated ServiceAccount token"
        )

    if identity.username not in config.service_token_allowed_accounts:
        logger.warning(
            f"Service-token rejected: ServiceAccount {identity.username!r} "
            f"is not in the allowlist"
        )
        record_token_exchange("error", "sa_not_allowed")
        raise HTTPException(
            status_code=403,
            detail="ServiceAccount not authorized to mint service tokens",
        )

    allowed_scopes = set(config.service_token_account_scopes.get(identity.username, []))
    requested_scopes = set(body.scope)
    if not requested_scopes.issubset(allowed_scopes):
        logger.warning(
            f"Service-token rejected: ServiceAccount {identity.username!r} "
            f"requested unauthorized scopes {sorted(requested_scopes - allowed_scopes)}"
        )
        record_token_exchange("error", "service_scope_exceeded")
        raise HTTPException(
            status_code=403,
            detail="ServiceAccount is not authorized for the requested scopes",
        )

    # The authenticated SA is the principal. Reuse the shared authorize+sign
    # path so the scope rules are identical to /token/exchange.
    logger.info(
        f"Service-token: minting for ServiceAccount {identity.username} "
        f"(workspace={body.workspace_id})"
    )
    return await _authorize_and_sign(
        request, body, subject=identity.username, principal_name=identity.username
    )


class SessionTokenExchangeRequest(BaseModel):
    """Request body for session-cookie-based token exchange."""

    workspace_id: BoundedId = Field(
        description="Workspace to bind the execution token to"
    )
    scope: list[Scope] = Field(
        default_factory=lambda: ["user"],
        min_length=1,
        max_length=MAX_SCOPES,
        description="Requested scopes for the execution token",
    )


@router.post("/token/sessions", response_model=TokenExchangeResponse)
async def session_exchange_token(
    request: Request,
    body: SessionTokenExchangeRequest,
) -> TokenExchangeResponse:
    """Exchange a session cookie for a Warden execution token.

    The browser sends its session cookie (set by better-auth during login).
    Warden validates the session, checks workspace membership, and returns
    a signed execution token. This decouples API access from the UI process.

    Returns:
        TokenExchangeResponse with the execution token. The granted ``scope``
        can be narrower than the request: the browser asks every workspace for
        what a member may do, so the token carries the subset this role allows.

    Raises:
        HTTPException 401: No valid session cookie.
        HTTPException 403: User is not a member of the requested workspace, or
            the role allows none of the requested scopes.
        HTTPException 503: Required services not available.
    """
    session_validator = getattr(request.app.state, "session_validator", None)
    if session_validator is None:
        raise HTTPException(status_code=503, detail="Session validator not available")

    cookie_header = request.headers.get("cookie", "")
    if not cookie_header:
        raise HTTPException(status_code=401, detail="No session cookie provided")

    try:
        user_id = await session_validator.validate_cookie(cookie_header)
    except SessionStoreUnavailable as e:
        # 503, not 401 — the session may be valid, we just cannot tell. The
        # sibling consumer (/ext-authz) returned 403 for the same condition, so
        # the two disagreed on a dependency failure.
        logger.error(f"Session store unavailable during token exchange: {e}")
        record_token_exchange("error", "session_store_unavailable")
        raise HTTPException(
            status_code=503,
            detail="Authorization service unavailable",
            headers={"Retry-After": str(TIMEOUTS.retry_after_dependency)},
        ) from e
    if user_id is None:
        raise HTTPException(status_code=401, detail="Invalid or expired session")

    workspace_store = getattr(request.app.state, "workspace_store", None)
    if workspace_store is None:
        raise HTTPException(status_code=503, detail="Workspace service unavailable")

    # System workspace: any authenticated user can get a read-only token
    # (needed for workspace discovery before a workspace is selected).
    # Also auto-provisions a personal workspace on first access.
    if body.workspace_id == "system":
        ws_id, created = await workspace_store.ensure_personal_workspace(user_id)
        if created:
            logger.info(
                f"Auto-provisioned personal workspace {ws_id} for user {user_id}"
            )
            body.workspace_id = ws_id
            role = "owner"
            body.scope = ["read", "write", "execute"]
        else:
            # User has workspaces — use system scope for discovery
            role = "viewer"
            body.scope = ["read"]
    else:
        role = await workspace_store.get_user_role(body.workspace_id, user_id)
        if role is None:
            raise HTTPException(
                status_code=403,
                detail=f"Not a member of workspace: {body.workspace_id}",
            )

        non_service_scopes = {s for s in body.scope if s != "user"}
        disallowed = {s for s in non_service_scopes if not scope_allowed(role, s)}
        if disallowed and disallowed == non_service_scopes:
            raise HTTPException(
                status_code=403,
                detail=f"Role '{role}' cannot request scopes: {sorted(disallowed)}",
            )
        body.scope = [s for s in body.scope if s not in disallowed]

    token_signer: TokenSigner | None = getattr(request.app.state, "token_signer", None)
    if token_signer is None:
        raise HTTPException(status_code=503, detail="Token signer not available")

    config = getattr(request.app.state, "config", None)
    if config is None:
        raise HTTPException(status_code=503, detail="Service configuration unavailable")

    # Capped at 1h, shorter if configured lower. The UI refreshes transparently
    # via getOrRefreshToken(), so a browser session gains nothing from a longer
    # token, and execution tokens are not revocable — the cap limits exposure
    # after logout independently of the service-path ceiling (4h) in
    # _authorize_and_sign.
    ttl = min(config.execution_token_ttl, 3600)

    # Marked interactive: a live browser session is the one execution-token path
    # with a human behind it, so it is the one eligible to have its platform role
    # re-resolved at /authorize. Without this the admin pane rendered for a real
    # admin while every mutation behind it 403'd, because an execution token
    # carries warden: claims rather than realm roles and so could never satisfy
    # require_platform_admin(). The claim marks eligibility only — the role is
    # read from users.role per request, never carried in the token.
    execution_token = token_signer.sign(
        subject=user_id,
        workspace_id=body.workspace_id,
        scopes=body.scope,
        ttl_seconds=ttl,
        interactive=True,
    )

    logger.info(
        f"Session exchange: issued interactive execution token for {user_id} "
        f"(workspace={body.workspace_id}, scopes={body.scope}, ttl={ttl}s)"
    )

    try:
        await workspace_store.touch_workspace_access(body.workspace_id, user_id)
    except Exception as e:
        logger.debug(f"Failed to update last_accessed_at: {e}")

    return TokenExchangeResponse(
        access_token=execution_token,
        expires_in=ttl,
        scope=" ".join(body.scope),
    )
