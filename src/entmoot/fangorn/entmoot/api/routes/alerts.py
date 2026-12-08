"""Alert endpoints — monitors whose scripts declare their own state.

An alert is a named monitor attached to a script. The script declares its state
via the sandbox ``alerts`` namespace; these endpoints store that declaration, serve
the monitoring view, and derive each user's notification feed from it.

Authorization rides on the owning script's grant rather than a resource type of
its own: a monitor is an aspect of a script, so "can read the script" is exactly
"can see its monitors". That keeps one grant lifecycle instead of two and needs no
seed migration.

These endpoints live in entmoot alongside the script routes because the writer is
always a script run: the executor declares state mid-run, so the write path never
leaves this service. Co-locating them with the script row also makes the monitor's
``script_id`` a real foreign key instead of a cross-service reference.

Declaring or retiring a monitor's state needs ``execute``, deleting one
``write``, and dismissing one from the caller's own feed ``read``.

Workspace is derived from the authenticated request context, never the URL.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, field_validator

from fangorn.entmoot.api.dependencies import (
    AlertStoreDep,
    RequestContextDep,
    WardenClientDep,
)
from fangorn.entmoot.application.resource_grants import check_resource_grant
from fangorn.entmoot.domain.models.alert import Alert, AlertState
from fangorn.entmoot.utils import decode_cursor, encode_cursor
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import PaginatedResponse
from fangorn.warden.client.fastapi import require_scope

router = APIRouter()

MAX_DETAIL_BYTES = 64_000
"""Ceiling on the evidence a single declaration may carry.

Evidence rides inline in ``details`` specifically so no dataset is persisted to
justify a state. That trade only holds if the payload stays small — an unbounded
``details`` would just relocate the pollution from the catalogue into Postgres.
The SDK truncates before sending; this is the server-side backstop.
"""


class AlertDeclareRequest(BaseModel):
    """A script declaring one monitor's state."""

    script_id: str = Field(min_length=1, max_length=255)
    name: str = Field(min_length=1, max_length=255)
    # A DECLARATION is only ever alarm/ok — "unknown" is the internal initial
    # value for a monitor whose script has not run, never something a script
    # states. The SDK and the SetAlertState MCP tool already reject anything
    # else; this narrows the REST contract to match so the endpoint can't store
    # a state a declaration can't legitimately produce (which would silently
    # drop an alarming monitor off the feed, since the feed filters state='alarm').
    state: Literal["ok", "alarm"]
    reason: str = Field(default="", max_length=2_000)
    details: dict[str, Any] = Field(default_factory=dict)
    source_dataset_ids: list[str] = Field(
        default_factory=list,
        max_length=32,
        description="Datasets the judgement was made about — lineage entry points.",
    )
    description: str = Field(default="", max_length=4_000)
    execution_id: str | None = Field(default=None, max_length=255)

    @field_validator("script_id", "name")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        # min_length counts characters, so a lone space passes it; a monitor
        # addressed by a whitespace-only (workspace, script, name) key is not a
        # real monitor. The SDK strips + rejects already; this is the server-side
        # backstop for any caller that bypasses it.
        if not v.strip():
            raise ValueError("must not be blank or whitespace-only")
        return v


class AlertResponse(BaseModel):
    """A monitor as returned by the API."""

    id: str
    workspace_id: str
    name: str
    description: str
    script_id: str
    state: AlertState
    reason: str
    details: dict[str, Any]
    source_dataset_ids: list[str]
    state_changed_at: datetime | None
    last_execution_id: str | None
    last_run_at: datetime | None
    created_at: datetime | None
    updated_at: datetime | None

    @classmethod
    def from_alert(cls, alert: Alert) -> "AlertResponse":
        """Project a stored monitor onto the API shape."""
        return cls(**alert.model_dump())


class AlertSummaryResponse(BaseModel):
    """Lean monitor metadata for the card grid and the feed.

    Omits ``details`` — the evidence is only rendered when a card is opened, and
    including it would make every poll carry every monitor's payload.
    """

    id: str
    workspace_id: str
    name: str
    description: str
    script_id: str
    state: AlertState
    reason: str
    state_changed_at: datetime | None
    last_run_at: datetime | None

    @classmethod
    def from_alert(cls, alert: Alert) -> "AlertSummaryResponse":
        """Project a stored monitor without its evidence payload."""
        return cls(
            id=alert.id,
            workspace_id=alert.workspace_id,
            name=alert.name,
            description=alert.description,
            script_id=alert.script_id,
            state=alert.state,
            reason=alert.reason,
            state_changed_at=alert.state_changed_at,
            last_run_at=alert.last_run_at,
        )


@router.put("/alerts/state", dependencies=[Depends(require_scope("execute"))])
async def declare_alert_state(
    context: RequestContextDep,
    request: AlertDeclareRequest,
    alerts: AlertStoreDep = None,
    warden: WardenClientDep = None,
) -> AlertResponse:
    """Record a monitor's state, creating it on first declaration.

    This is the only write in the alerts surface. The script that owns the monitor
    is the one thing that holds the rows and understands them, so it declares the
    state directly instead of persisting evidence for a server-side evaluator to
    re-derive a verdict from.

    Nothing is dispatched here. Entering alarm advances ``state_changed_at``, and
    that alone puts the monitor in the feed of every user who has not dismissed it
    since — so there is no delivery step to fail, retry, or leave unsubscribed, and
    no cooldown window to tune.

    Authorized on ``execute``, not ``write``: declaring state happens *inside* a
    script run, and the primary case is a scheduled run, which holds only the
    scheduler's ``{read, execute}`` derived authority on the script — never
    ``write``. "May run this script" is exactly "may report what running it
    found", so gating on ``write`` here would silently 403 every scheduled alarm
    while letting only interactive edits through — the inverse of what's wanted.
    """
    if not await _check_script_grant(warden, context, request.script_id, "execute"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"No execute grant for script {request.script_id}",
        )
    if not _details_within_limit(request.details):
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=(
                f"details exceeds {MAX_DETAIL_BYTES} bytes — attach a summary "
                "(counts, top rows), not a full result set"
            ),
        )
    try:
        alert = await alerts.declare(
            context.workspace_id,
            request.script_id,
            request.name,
            state=request.state,
            reason=request.reason,
            details=request.details,
            source_dataset_ids=request.source_dataset_ids,
            description=request.description,
            execution_id=request.execution_id,
            alert_id=f"alert-{uuid.uuid4()}",
        )
    except Exception:
        logger.exception(f"Failed to declare alert state for {request.name}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to declare alert state",
        )
    return AlertResponse.from_alert(alert)


class AlertClearRequest(BaseModel):
    """A script retiring one of its monitors by name."""

    script_id: str = Field(min_length=1, max_length=255)
    name: str = Field(min_length=1, max_length=255)

    @field_validator("script_id", "name")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("must not be blank or whitespace-only")
        return v


@router.post(
    "/alerts/clear",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_scope("execute"))],
)
async def clear_alert_state(
    context: RequestContextDep,
    request: AlertClearRequest,
    alerts: AlertStoreDep = None,
    warden: WardenClientDep = None,
) -> None:
    """Retire a monitor a script has stopped declaring — the script-facing delete.

    The counterpart to ``PUT /alerts/state``: a script addresses its monitor by
    name (it has no id), so this deletes by (script, name). Modelled as a POST
    action rather than a DELETE-with-body — the script isn't deleting a
    URL-addressable resource it knows the id of, it's issuing a "stop watching
    this" command, and DELETE bodies are unreliable across proxies. Same
    ``execute`` authorization as declaring, and for the same reason — retiring a
    monitor happens inside a run that holds only the script's execute grant.

    Idempotent: clearing a monitor that was never declared (or already cleared)
    succeeds with 204, so a script that conditionally retires a monitor need not
    first check whether it exists.
    """
    if not await _check_script_grant(warden, context, request.script_id, "execute"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"No execute grant for script {request.script_id}",
        )
    try:
        await alerts.delete_by_name(
            context.workspace_id, request.script_id, request.name
        )
    except Exception:
        logger.exception(f"Failed to clear alert {request.name}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to clear alert state",
        )


@router.get("/alerts")
async def list_alerts(
    context: RequestContextDep,
    alerts: AlertStoreDep = None,
    cursor: str | None = Query(default=None, description="Opaque pagination cursor"),
    limit: int = Query(default=50, ge=1, le=100),
) -> PaginatedResponse[AlertSummaryResponse]:
    """List monitors in the caller's workspace, alarming first."""
    try:
        offset = decode_cursor(cursor)
        rows = await alerts.list(
            [context.workspace_id],
            limit=limit + 1,
            offset=offset,
        )
    except Exception:
        logger.exception("Failed to list alerts")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list alerts",
        )
    has_more = len(rows) > limit
    page = rows[:limit]
    return PaginatedResponse[AlertSummaryResponse](
        items=[AlertSummaryResponse.from_alert(a) for a in page],
        next_cursor=encode_cursor(offset + limit) if has_more else None,
        has_more=has_more,
    )


@router.get("/alerts/feed")
async def list_alert_feed(
    context: RequestContextDep,
    alerts: AlertStoreDep = None,
    limit: int = Query(default=50, ge=1, le=100),
) -> list[AlertSummaryResponse]:
    """Return the caller's undismissed alarming monitors — the notification feed.

    Derived, not stored: a monitor is here while it is in alarm and this user has
    not dismissed it since it last changed, and it reappears on its own if it
    recovers and breaks again. Scoped to ``context.principal_id``, so there is no
    workspace-wide variant to reach for by mistake.

    Declared before ``/alerts/{alert_id}`` so "feed" is not captured as an id.
    """
    try:
        rows = await alerts.list_feed(
            context.workspace_id,
            context.principal_id,
            limit=limit,
        )
    except Exception:
        logger.exception("Failed to list alert feed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list alert feed",
        )
    return [AlertSummaryResponse.from_alert(a) for a in rows]


@router.get("/alerts/{alert_id}")
async def get_alert(
    alert_id: str,
    context: RequestContextDep,
    alerts: AlertStoreDep = None,
    warden: WardenClientDep = None,
) -> AlertResponse:
    """Fetch one monitor with its evidence — the card's 'why?' view."""
    alert = await _authorized_alert(alerts, warden, context, alert_id, "read")
    return AlertResponse.from_alert(alert)


@router.post(
    "/alerts/{alert_id}/acknowledge",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_scope("read"))],
)
async def acknowledge_alert(
    alert_id: str,
    context: RequestContextDep,
    alerts: AlertStoreDep = None,
    warden: WardenClientDep = None,
) -> None:
    """Dismiss a monitor from the caller's own feed.

    Per-user and idempotent: this changes neither the monitor's state nor anyone
    else's feed, and dismissing twice succeeds. The UI dismisses optimistically on
    click and must not have to distinguish "already gone" from a real failure.
    """
    await _authorized_alert(alerts, warden, context, alert_id, "read")
    await alerts.acknowledge(context.workspace_id, context.principal_id, alert_id)


@router.delete(
    "/alerts/{alert_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_scope("write"))],
)
async def delete_alert(
    alert_id: str,
    context: RequestContextDep,
    alerts: AlertStoreDep = None,
    warden: WardenClientDep = None,
) -> None:
    """Delete a monitor and every user's dismissals of it.

    A monitor whose script still declares it will reappear on the next run, which
    is correct: the script is the source of truth for which monitors exist.
    """
    await _authorized_alert(alerts, warden, context, alert_id, "write")
    await alerts.delete(context.workspace_id, alert_id)


async def _authorized_alert(
    alerts, warden, context, alert_id: str, action: str
) -> Alert:
    """Fetch a monitor the caller may act on, or raise 404/403.

    Existence is resolved before authorization because the grant lives on the
    owning script, whose id only the stored monitor knows.
    """
    alert = await alerts.get(context.workspace_id, alert_id)
    if alert is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Alert {alert_id} not found",
        )
    if not await _check_script_grant(warden, context, alert.script_id, action):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"No {action} grant for script {alert.script_id}",
        )
    return alert


def _details_within_limit(details: dict[str, Any]) -> bool:
    """Whether an evidence payload fits the inline budget.

    Measured as serialized JSON because that is what gets stored; a dict with few
    keys can still hold a megabyte of rows.
    """
    try:
        return len(json.dumps(details).encode()) <= MAX_DETAIL_BYTES
    except (TypeError, ValueError):
        # Unserializable details would fail at the DB anyway; reject with the
        # actionable 413 rather than a 500 from asyncpg.
        return False


async def _check_script_grant(
    warden,
    context,
    script_id: str,
    action: str,
) -> bool:
    """Authorize a monitor through its owning script's grant."""
    return await check_resource_grant(
        warden,
        context,
        resource_type="script",
        resource_id=script_id,
        action=action,
    )
