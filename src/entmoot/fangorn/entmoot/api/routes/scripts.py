"""Script CRUD endpoints — agent-authored plans-as-code.

A script is a flat unit (metadata + Python ``code`` + optional cron) stored in
``entmoot.scripts``. Authoring writes a row here, the worker reads the row to
execute, and the scheduler queries schedule-enabled rows via an index.

These endpoints live in entmoot rather than xylem because every reader of a
script is an execution component, and the worker previously paid an HTTP hop to
xylem on every run just to fetch the code it was about to execute.

There is deliberately no ``POST /scripts/{id}/execute``: running a script is
``POST /api/v1/executions`` with ``ScriptExecutionParams``, which already exists
and already routes onto the Valkey job stream. A second submission path would be
a second place for run semantics to drift.

Writing, scheduling and deleting a script is a person's change and needs
``write``.

Workspace is derived from the authenticated request context, never the URL.
"""

from __future__ import annotations

import zoneinfo
from datetime import datetime
from typing import Any

from croniter import croniter
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field, field_validator, model_validator

from fangorn.entmoot.application.local_tools.scripts import new_script_row
from fangorn.entmoot.application.resource_grants import check_script_grant
from fangorn.entmoot.application.script_scheduling import (
    ScheduleError,
    ScriptScheduler,
    next_run_at,
)
from fangorn.entmoot.domain.models.script import Script
from fangorn.entmoot.domain.script_graph import ScriptGraph, summarize_graph
from fangorn.entmoot.infrastructure.sandbox.sdk_version import SANDBOX_SDK_VERSION
from fangorn.entmoot.utils import decode_cursor, encode_cursor
from fangorn.heartwood import RequestContext
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import PaginatedResponse
from fangorn.warden.client import get_request_context
from fangorn.warden.client.fastapi import require_scope

router = APIRouter()


def _get_scripts(request: Request):
    store = getattr(request.app.state, "script_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="Script store not initialized")
    return store


def _get_warden(request: Request):
    warden = getattr(request.app.state, "warden_client", None)
    if warden is None:
        raise HTTPException(status_code=503, detail="Warden client not initialized")
    return warden


def _get_scheduler(request: Request) -> ScriptScheduler:
    """Build the schedule service for this request (a local write; no Warden)."""
    return ScriptScheduler(_get_scripts(request))


class ScriptWriteRequest(BaseModel):
    """Create or replace a script's content.

    Schedule fields are deliberately absent: ``PATCH /scripts/{id}/schedule`` is
    the sole owner of the cron/enabled/owner state. A re-POST (editing code)
    therefore never disturbs a live schedule.
    """

    id: str = Field(
        min_length=1,
        max_length=255,
        description="Stable script id (e.g. 'script-<uuid>').",
    )
    name: str = Field(min_length=1, max_length=255)
    code: str = Field(min_length=1, max_length=100_000)

    @field_validator("code", "name")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        """Reject whitespace-only code or name.

        ``min_length`` counts CHARACTERS, so "   " passes it — and a script whose
        body is blank is an authoring mistake that must fail fast rather than
        create a row that can never run (and that a cron would then fire nightly).
        The SDK path already refuses this; without the same check here the two
        entry points disagreed, and the REST one returned 201.
        """
        if not v.strip():
            raise ValueError("must not be blank or whitespace-only")
        return v

    description: str = Field(default="", max_length=4_000)
    params: dict[str, Any] = Field(default_factory=dict, max_length=100)
    # No ``sdk_scopes``: the server derives them (see new_script_row). A caller
    # that omitted it stored [] and the run then died on a NameError; a caller
    # that sent a stale set kept a dead namespace forever. Extra keys are ignored
    # by pydantic, so an old client still sending it is harmless.
    version: str = Field(default="0.0.1", max_length=50)
    provenance: dict[str, Any] | None = Field(default=None, max_length=50)


class ScriptScheduleRequest(BaseModel):
    """Attach, change, or remove a script's cron schedule.

    Unlike the xylem endpoint this replaces, the caller supplies neither the
    delegation ``schedule_context`` nor a compare-and-swap token: the server
    builds the derived-owner context and CASes the write against the row's
    observed ``updated_at`` (see ScriptScheduler). Having the client drive either
    meant schedule state was managed from outside the service that owns the row.
    """

    cron_schedule: str | None = Field(
        default=None,
        max_length=100,
        description="5-field cron, or null to turn the schedule off.",
    )
    schedule_timezone: str = Field(default="UTC", min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_schedule(self) -> "ScriptScheduleRequest":
        """Reject schedule states the scheduler cannot execute."""
        try:
            zoneinfo.ZoneInfo(self.schedule_timezone)
        except (KeyError, zoneinfo.ZoneInfoNotFoundError) as e:
            raise ValueError(f"Unknown IANA timezone: {self.schedule_timezone}") from e

        if self.cron_schedule is not None:
            fields = self.cron_schedule.split()
            if len(fields) != 5 or not croniter.is_valid(self.cron_schedule):
                raise ValueError("cron_schedule must be a valid 5-field cron")
        return self


class ScriptResponse(BaseModel):
    """A script as returned by the API."""

    id: str
    workspace_id: str
    name: str
    description: str
    code: str
    params: dict[str, Any]
    sdk_scopes: list[str]
    version: str
    cron_schedule: str | None
    schedule_timezone: str
    schedule_enabled: bool
    schedule_context: dict[str, Any] | None
    provenance: dict[str, Any] | None
    last_execution_id: str | None
    last_run_at: datetime | None
    schedule_suspended_at: datetime | None = Field(
        default=None,
        description="When the scheduler auto-suspended this schedule for too many "
        "consecutive failures; null if not auto-suspended. Distinguishes an "
        "auto-suspend from a user disabling the schedule (both leave "
        "schedule_enabled false).",
    )
    schedule_suspend_reason: str | None = Field(
        default=None, description="Why the schedule was auto-suspended."
    )
    next_run_at: datetime | None = Field(
        default=None,
        description="Next scheduled fire time (aware UTC), server-computed from "
        "the cron; null when unscheduled or the cron is invalid.",
    )
    steps: list[str] = Field(
        default_factory=list,
        description="Deterministic plain-English summary of what the script does, "
        "derived server-side from the code's AST (for non-coders); ordered by run "
        "order. Empty when the code is empty or unparseable.",
    )
    graph: ScriptGraph = Field(
        default_factory=ScriptGraph,
        description="The same steps as a dataflow graph (nodes + edges, derived "
        "server-side from the AST) so the viewport can draw the flow without "
        "parsing Python. Empty when the code is empty or unparseable.",
    )
    created_at: datetime | None
    updated_at: datetime | None

    @classmethod
    def from_script(cls, s: Script, *, derive_steps: bool = True) -> "ScriptResponse":
        """Project a stored script onto the API shape.

        ONE AST pass covers both projections: a graph node's label IS the flat
        step (same walk, same limit), so ``steps`` is read off the graph rather
        than re-parsing the body.

        ``derive_steps=False`` skips that pass entirely. Parsing is synchronous
        CPU on the request thread and scales with body size (~6ms for a 2.5KB
        script), so deriving it for every row of an unbounded list costs ~600ms
        at 100 scripts — on a list the UI polls every 15s and which renders
        neither projection. Only the detail view reads them.
        """
        if not derive_steps:
            return cls(**s.model_dump(), next_run_at=next_run_at(s))
        graph = summarize_graph(s.code)
        return cls(
            **s.model_dump(),
            next_run_at=next_run_at(s),
            steps=[n.label for n in graph.nodes],
            graph=graph,
        )


class ScriptSummaryResponse(BaseModel):
    """Lean script metadata returned by the polling list endpoint."""

    id: str
    workspace_id: str
    name: str
    description: str
    cron_schedule: str | None
    schedule_timezone: str
    schedule_enabled: bool
    schedule_suspended_at: datetime | None
    schedule_suspend_reason: str | None
    last_execution_id: str | None
    last_run_at: datetime | None
    next_run_at: datetime | None
    created_at: datetime | None
    updated_at: datetime | None

    @classmethod
    def from_script(cls, script: Script) -> "ScriptSummaryResponse":
        """Project a stored script without source or delegation credentials."""
        return cls(
            id=script.id,
            workspace_id=script.workspace_id,
            name=script.name,
            description=script.description,
            cron_schedule=script.cron_schedule,
            schedule_timezone=script.schedule_timezone,
            schedule_enabled=script.schedule_enabled,
            schedule_suspended_at=script.schedule_suspended_at,
            schedule_suspend_reason=script.schedule_suspend_reason,
            last_execution_id=script.last_execution_id,
            last_run_at=script.last_run_at,
            next_run_at=next_run_at(script),
            created_at=script.created_at,
            updated_at=script.updated_at,
        )


class ScheduledScriptResponse(BaseModel):
    """Scheduler-only projection needed to enqueue a due script."""

    id: str
    workspace_id: str
    cron_schedule: str
    schedule_timezone: str
    schedule_context: dict[str, Any]


@router.post(
    "/scripts",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("write"))],
)
async def write_script(
    request: Request,
    body: ScriptWriteRequest,
    context: RequestContext = Depends(get_request_context),
) -> ScriptResponse:
    """Create or replace a script in the caller's workspace."""
    scripts = _get_scripts(request)
    warden = _get_warden(request)
    if not await check_script_grant(warden, context, body.id, "write"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"No write grant for script {body.id}",
        )
    script = new_script_row(
        script_id=body.id,
        workspace_id=context.workspace_id,
        name=body.name,
        description=body.description,
        code=body.code,
        params=body.params,
        version=body.version,
        sdk_version=SANDBOX_SDK_VERSION,
        provenance=body.provenance,
    )
    try:
        await scripts.put(script)
    except Exception:
        logger.exception(f"Failed to persist script {body.id}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist script",
        )
    stored = await scripts.get(context.workspace_id, body.id)
    return ScriptResponse.from_script(stored or script)


@router.get("/scripts")
async def list_scripts(
    request: Request,
    context: RequestContext = Depends(get_request_context),
    cursor: str | None = Query(default=None, description="Opaque pagination cursor"),
    limit: int = Query(default=50, ge=1, le=100),
    name: str | None = Query(
        default=None,
        description=(
            "Exact-name filter. Returns the single most-recently-edited match (0 "
            "or 1 item), so a save-by-name flow can resolve an existing script's "
            "id."
        ),
    ),
) -> PaginatedResponse[ScriptSummaryResponse]:
    """List lean script summaries owned by the caller's active workspace."""
    scripts = _get_scripts(request)
    # Name lookup is a distinct, single-result path — a save-by-name resolver, not
    # a paginated browse — so it short-circuits the cursor/limit machinery.
    if name is not None:
        try:
            match = await scripts.get_by_name(context.workspace_id, name)
        except Exception:
            logger.exception("Failed to look up script by name")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to look up script by name",
            )
        return PaginatedResponse[ScriptSummaryResponse](
            items=[ScriptSummaryResponse.from_script(match)] if match else [],
            next_cursor=None,
            has_more=False,
        )
    try:
        offset = decode_cursor(cursor)
        rows = await scripts.list(
            [context.workspace_id],
            limit=limit + 1,
            offset=offset,
        )
    except Exception:
        logger.exception("Failed to list scripts")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list scripts",
        )
    has_more = len(rows) > limit
    page = rows[:limit]
    return PaginatedResponse[ScriptSummaryResponse](
        items=[ScriptSummaryResponse.from_script(script) for script in page],
        next_cursor=encode_cursor(offset + limit) if has_more else None,
        has_more=has_more,
    )


@router.get("/scripts/scheduled")
async def list_scheduled_scripts(
    request: Request,
    context: RequestContext = Depends(get_request_context),
    cursor: str | None = Query(default=None, description="Opaque pagination cursor"),
    limit: int = Query(default=100, ge=1, le=100),
) -> PaginatedResponse[ScheduledScriptResponse]:
    """Return the scheduler's cross-workspace execution projection."""
    if not _has_scope(context, "scheduler:read"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Scheduled script discovery requires a service token",
        )
    scripts = _get_scripts(request)
    offset = decode_cursor(cursor)
    rows = await scripts.list_scheduled(None, limit=limit + 1, offset=offset)
    has_more = len(rows) > limit
    page = rows[:limit]
    items = [
        ScheduledScriptResponse(
            id=script.id,
            workspace_id=script.workspace_id,
            cron_schedule=script.cron_schedule or "",
            schedule_timezone=script.schedule_timezone,
            schedule_context=script.schedule_context or {},
        )
        for script in page
        if script.cron_schedule and script.schedule_context
    ]
    return PaginatedResponse[ScheduledScriptResponse](
        items=items,
        next_cursor=encode_cursor(offset + limit) if has_more else None,
        has_more=has_more,
    )


@router.get("/scripts/{script_id}")
async def get_script(
    script_id: str,
    request: Request,
    context: RequestContext = Depends(get_request_context),
) -> ScriptResponse:
    """Fetch a single script by id.

    Authorizes a ``read`` grant on the script, which both enforces access and
    emits the corresponding Warden audit event.

    That audit event is NO LONGER a per-run marker for scheduled runs. It used to
    be: the worker fetched every script through this endpoint, so one ``read``
    under ``delegate_id="entmoot-scheduler"`` meant exactly one submission. The
    worker reads its own store now, so a scheduled run produces no audit event
    here. The 1:1 signal for "the scheduler submitted this script for this window"
    is the deterministic execution id (``sched-<sha256(ws:script:window)[:32]>``) in
    ``execution_records`` — same guarantee, and it does not depend on a
    cross-service HTTP call existing.
    """
    scripts = _get_scripts(request)
    warden = _get_warden(request)
    script = await scripts.get(context.workspace_id, script_id)
    if script is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Script {script_id} not found",
        )
    if not await check_script_grant(
        warden,
        context,
        script_id,
        "read",
        workspace_id=script.workspace_id,
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"No read grant for script {script_id}",
        )
    return ScriptResponse.from_script(script)


@router.patch(
    "/scripts/{script_id}/schedule", dependencies=[Depends(require_scope("write"))]
)
async def update_script_schedule(
    script_id: str,
    request: Request,
    body: ScriptScheduleRequest,
    context: RequestContext = Depends(get_request_context),
) -> ScriptResponse:
    """Attach, change, or remove a script's cron schedule.

    A single compare-and-swap write server-side (ScriptScheduler): a
    ``cron_schedule`` records the schedule and its derived owner; ``null`` turns
    the schedule off. No credential is minted or revoked — a scheduled run's
    authority is derived from its owner's live membership at execution time.
    """
    scripts = _get_scripts(request)
    warden = _get_warden(request)
    if not await check_script_grant(warden, context, script_id, "write"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"No write grant for script {script_id}",
        )
    scheduler = _get_scheduler(request)
    try:
        if body.cron_schedule:
            await scheduler.schedule(
                context,
                script_id,
                cron_schedule=body.cron_schedule,
                schedule_timezone=body.schedule_timezone,
            )
        else:
            await scheduler.unschedule(context, script_id)
    except ScheduleError as e:
        if e.conflict:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
        if "not found" in str(e):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e)
        )
    stored = await scripts.get(context.workspace_id, script_id)
    if stored is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Script {script_id} not found",
        )
    return ScriptResponse.from_script(stored)


@router.delete(
    "/scripts/{script_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_scope("write"))],
)
async def delete_script(
    script_id: str,
    request: Request,
    context: RequestContext = Depends(get_request_context),
) -> None:
    """Delete a script under an optimistic-concurrency guard.

    The caller supplies no CAS token: the server observes the script row's
    current ``updated_at`` and passes it as the delete's compare-and-swap, so a
    concurrent reschedule (which advances ``updated_at``) cannot slip between the
    read and the delete. Any monitors the script declared are removed by the
    ``alerts`` FK cascade.
    """
    scripts = _get_scripts(request)
    warden = _get_warden(request)
    if not await check_script_grant(warden, context, script_id, "write"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"No write grant for script {script_id}",
        )
    scheduler = _get_scheduler(request)
    # CAS the delete against the row's observed updated_at.
    expected_updated_at = await scheduler.schedule_cas_token(context, script_id)
    deleted = await scripts.delete(
        context.workspace_id,
        script_id,
        expected_updated_at=expected_updated_at,
    )
    if not deleted:
        if await scripts.get(context.workspace_id, script_id) is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Script schedule changed concurrently; reload and retry",
            )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Script {script_id} not found",
        )


def _has_scope(context, required: str) -> bool:
    """Whether the authenticated token carries one exact service scope."""
    scopes = getattr(context, "scopes", None) or []
    return required in scopes


__all__ = ["router"]
