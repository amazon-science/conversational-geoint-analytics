"""Scheduled-execution token minting.

A single endpoint — ``POST /executions/scheduled`` — mints a token that acts as
a schedule's declared owner, authorized against that owner's LIVE workspace
membership. No ``delegation_grants`` row is created, listed, revoked, or
validated: scheduled authority is derived at run time, not stored. The
historical grant-CRUD routes were removed with the grant store.
"""

from fastapi import APIRouter, Depends, HTTPException, Request, status

from fangorn.heartwood.logging import logger
from fangorn.heartwood.models.delegation import (
    SCHEDULED_EXECUTION_SCOPES,
    SCHEDULED_EXECUTION_SERVICE_SCOPE,
    SCHEDULER_DELEGATE_ID,
)
from fangorn.warden.api.dependencies import (
    get_current_user_claims,
)
from fangorn.warden.auth.jwt_validator import JWTClaims
from fangorn.warden.auth.permissions import scope_allowed
from fangorn.warden.auth.signing import TokenSigner
from fangorn.warden.models.grants import (
    ScheduledExecutionRequest,
    ScheduledExecutionResponse,
)
from fangorn.warden.workspace.store import PostgresWorkspaceStore

router = APIRouter(tags=["grants"])


def _get_workspace_store(request: Request) -> PostgresWorkspaceStore | None:
    """Get workspace store from app state."""
    if hasattr(request.app.state, "workspace_store"):
        return request.app.state.workspace_store
    return None


def _get_token_signer(request: Request) -> TokenSigner | None:
    """Get token signer from app state."""
    return getattr(request.app.state, "token_signer", None)


def _has_trusted_service_scope(
    request: Request,
    claims: JWTClaims,
    required_scope: str,
) -> bool:
    """Check a service capability against its configured workload identity."""
    config = getattr(request.app.state, "config", None)
    if config is None or required_scope not in claims.scopes:
        return False
    allowed_accounts = set(config.service_token_allowed_accounts)
    account_scopes = set(config.service_token_account_scopes.get(claims.sub, []))
    return claims.sub in allowed_accounts and required_scope in account_scopes


def _audit_mint(
    request: Request,
    body: ScheduledExecutionRequest,
    caller: str,
    *,
    decision: str,
    reason: str,
) -> None:
    """Record a mint attempt in the append-only decision log.

    The ``delegation_grants`` row this endpoint replaces was itself the durable
    answer to "what unattended authority existed, and how often was it used".
    With the table gone, a log line would make that answerable only for as long
    as logs are retained — so each outcome lands in the same store both sibling
    authz surfaces write to. Non-blocking, like theirs: an audit write must not
    sit in front of a mint.

    The row is attributed to the OWNER the token acts as, with the calling
    workload recorded as the delegate — the same shape the downstream
    ``/authorize`` rows for this run carry, so they join on principal, workspace
    and execution id.
    """
    audit_store = getattr(request.app.state, "audit_store", None)
    if audit_store is None:
        return
    audit_store.record_decision_background(
        principal_id=body.principal_id,
        decision=decision,
        principal_type="user",
        workspace_id=body.workspace_id,
        action="execute",
        resource=f"{body.resource_type}:{body.resource_id}",
        reason=reason,
        delegate_id=SCHEDULER_DELEGATE_ID,
        execution_id=body.execution_id,
        metadata={"caller": caller, "scopes": sorted(body.scopes)},
    )


def _deny(
    request: Request,
    body: ScheduledExecutionRequest,
    caller: str,
    *,
    log_detail: str,
    reason: str,
    audit_reason: str | None = None,
) -> HTTPException:
    """Log, audit and build the 403 for one refused mint.

    Every refusal goes through here so the three steps cannot drift apart — in
    particular so a branch added later cannot forget the audit row, which is
    this endpoint's only durable record.

    ``audit_reason`` defaults to ``reason`` and is given separately only where
    the client-facing message is deliberately vaguer than what an operator
    needs: the trust gate tells an untrusted caller nothing about which gate it
    hit, while the audit row has to name it.
    """
    logger.warning(
        f"Scheduled execution denied ({log_detail}): owner={body.principal_id}, "
        f"workspace={body.workspace_id}, caller={caller}"
    )
    _audit_mint(request, body, caller, decision="denied", reason=audit_reason or reason)
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=reason)


@router.post(
    "/executions/scheduled",
    response_model=ScheduledExecutionResponse,
)
async def create_scheduled_execution(
    body: ScheduledExecutionRequest,
    claims: JWTClaims = Depends(get_current_user_claims),
    request: Request = None,
) -> ScheduledExecutionResponse:
    """Mint a scheduled-execution token from the owner's LIVE membership.

    The stored-grant replacement for scheduled runs: no ``delegation_grants`` row
    is read or written. The scheduler service asks Warden to act as the
    schedule's declared owner, and Warden authorizes it against that owner's
    CURRENT membership in the (active) workspace. An archived workspace or a
    removed owner therefore stops the next run from executing — it fails here at
    the mint, and the schedule is retired once the worker's auto-suspend
    threshold of consecutive failures is reached. There is no stored grant to go
    stale, revoke, or reap. Downstream ``/authorize`` re-runs
    the same membership check on every tool call the run makes, so authority is
    live end-to-end rather than frozen at schedule time.
    """
    token_signer = _get_token_signer(request)
    if token_signer is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Token signing unavailable",
        )

    # Only the scheduler/worker workload identities may mint on an owner's
    # behalf. This is the trust anchor: the token minted below asserts the
    # owner's identity, so the right to request it is gated on the service scope.
    if not _has_trusted_service_scope(
        request, claims, SCHEDULED_EXECUTION_SERVICE_SCOPE
    ):
        raise _deny(
            request,
            body,
            claims.sub,
            log_detail="untrusted caller",
            reason="Not authorized to mint scheduled executions",
            audit_reason="Caller lacks the scheduled-execution service scope",
        )

    # First ceiling: what a scheduled run is ever allowed to ask for. The owner's
    # role is the SECOND ceiling below, and on its own it is too wide — an owner
    # holds `manage`, so a `worker:execute` caller could mint a managing token
    # acting as them from an endpoint that only ever needs read+execute. Checked
    # before the membership lookup so an over-broad request is refused without a
    # database round trip.
    excess_capability = set(body.scopes) - set(SCHEDULED_EXECUTION_SCOPES)
    if excess_capability:
        raise _deny(
            request,
            body,
            claims.sub,
            log_detail=f"scopes beyond a scheduled run: {sorted(excess_capability)}",
            reason=f"Scopes exceed a scheduled run's: {sorted(excess_capability)}",
        )

    workspace_store = _get_workspace_store(request)
    if workspace_store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Workspace service unavailable",
        )

    # Derived authority. get_user_role returns None for a non-member OR an
    # archived workspace, so this one check covers both "owner lost access" and
    # "workspace archived" without a separate archived probe.
    role = await workspace_store.get_user_role(body.workspace_id, body.principal_id)
    if role is None:
        raise _deny(
            request,
            body,
            claims.sub,
            log_detail="owner not an active member",
            reason="Schedule owner is not a member of an active workspace",
        )

    # Ceiling the minted scopes by the owner's role, through the same evaluator
    # token exchange uses, so this endpoint stays on one policy if wildcard or
    # scope-name handling ever moves inside it. The deliberate difference from
    # token exchange is the absence of its "service" exemption: an unattended run
    # acts as a human owner and has no service identity of its own to claim.
    excess = {scope for scope in body.scopes if not scope_allowed(role, scope)}
    if excess:
        raise _deny(
            request,
            body,
            claims.sub,
            log_detail=f"scopes exceed owner role {role}: {sorted(excess)}",
            reason=f"Requested scopes exceed the owner's role: {sorted(excess)}",
        )

    # TTL from the same operator knob every other execution token uses, so
    # WARDEN_EXECUTION_TOKEN_TTL is not silently ignored on this path (matches
    # _authorize_and_sign's min(config.execution_token_ttl, 14400)). This mints
    # AS a third-party owner on a service caller's authority — a shape
    # _authorize_and_sign (which signs for the authenticated caller) does not
    # model — so it stays a separate endpoint, but it must not diverge on TTL.
    config = getattr(request.app.state, "config", None)
    ttl = min(config.execution_token_ttl, 14400) if config is not None else 3600
    # The run id travels in the token. The caller authenticates as a service
    # (its workload credential), but the token it gets back acts as the OWNER —
    # so without this the audit trail records the owner against a different,
    # freshly minted id on every tool call, and nothing ties those rows to the
    # run the system identity started. Carrying it here is what makes the
    # service credential and the run id arrive together on the same decision.
    token = token_signer.sign(
        subject=body.principal_id,
        workspace_id=body.workspace_id,
        scopes=body.scopes,
        ttl_seconds=ttl,
        delegate_id=SCHEDULER_DELEGATE_ID,
        execution_id=body.execution_id,
        # No grant claim: /authorize re-derives authority from live membership.
    )

    _audit_mint(
        request,
        body,
        claims.sub,
        decision="allowed",
        reason="Scheduled execution minted from live membership",
    )

    logger.info(
        f"Scheduled execution minted: owner={body.principal_id}, "
        f"workspace={body.workspace_id}, delegate={SCHEDULER_DELEGATE_ID}, "
        f"resource={body.resource_type}:{body.resource_id}, "
        f"execution={body.execution_id or 'unbound'}, caller={claims.sub}"
    )

    return ScheduledExecutionResponse(
        token=token,
        principal_id=body.principal_id,
        workspace_id=body.workspace_id,
        delegate_id=SCHEDULER_DELEGATE_ID,
        scopes=body.scopes,
        resource_type=body.resource_type,
        resource_id=body.resource_id,
        execution_id=body.execution_id,
    )
