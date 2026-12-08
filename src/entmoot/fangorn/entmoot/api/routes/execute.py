"""Unified execution API — submit, poll, subscribe, cancel.

POST /executions               — submit any execution type, returns 202
GET  /executions/{id}/status   — poll execution state
GET  /executions/{id}/events   — SSE stream or JSON array (?format=json)
POST /executions/{id}/cancel   — cooperative cancellation
POST /executions/{id}/map-snapshots/{request_id} — browser reply to ui.snapshot()
PUT  /executions/{id}/ui-state — the browser reports what its maps now show

Executions run asynchronously: POST returns 202 immediately with an
execution_id and an events_url. It never returns the result. To get output,
subscribe to events_url (Server-Sent Events) or poll the status endpoint.

Submitting needs the scope its execution kind declares
(``ExecutionType.required_scope``): ``read`` for a turn on a chat the caller
owns, ``execute`` plus the script's ``execute`` grant for a script run, as the
in-process ``scripts.invoke`` verb asks. Status and events read the caller's own
executions and every script run in the workspace. Cancelling a run, answering
its map snapshot and reporting its UI state need ``read`` and act only on an
execution the caller started.
"""

import json
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from fastapi.responses import StreamingResponse

from fangorn.entmoot.api.admin_errors import builtin_agent_errors
from fangorn.entmoot.api.dependencies import AppDependencies, get_dependencies
from fangorn.entmoot.api.services.invocation import InvocationService
from fangorn.entmoot.application.buffer import EventBuffer
from fangorn.entmoot.application.builtin_agents import BUILTIN_AGENT_MODES
from fangorn.entmoot.application.job_handoff import (
    JOB_STREAM,
    job_fields,
    stash_auth_token,
)
from fangorn.entmoot.application.lifecycle import (
    ExecutionLifecycle,
    IllegalTransitionError,
)
from fangorn.entmoot.application.map_snapshots import MapSnapshotInbox
from fangorn.entmoot.application.resource_grants import check_script_grant
from fangorn.entmoot.application.system_prompt import SystemPromptService
from fangorn.entmoot.application.ui_state import UIStateService, ui_state_ttl
from fangorn.entmoot.domain.execution_access import can_read_execution
from fangorn.entmoot.domain.interfaces import (
    ModelNotDiscoveredError,
    ModelNotSelectableError,
)
from fangorn.entmoot.domain.model_governance import filter_allowed_refs
from fangorn.entmoot.domain.models.agent import (
    ExecutionMode,
    ExecutionRecord,
    ExecutionStatus,
)
from fangorn.entmoot.domain.models.chat import chat_title
from fangorn.entmoot.domain.models.execution import (
    AgentExecutionParams,
    CancelResponse,
    ExecutionStateResponse,
    ExecutionSubmission,
    ExecutionSubmissionResponse,
    ScriptExecutionParams,
)
from fangorn.entmoot.domain.models.job import AgentJob
from fangorn.entmoot.domain.models.llm import ModelRef
from fangorn.entmoot.domain.models.map_snapshot import (
    MapSnapshotAccepted,
    MapSnapshotSubmission,
)
from fangorn.entmoot.domain.models.map_state import UIStateReport
from fangorn.entmoot.domain.models.script_job import ScriptJobPayload
from fangorn.entmoot.infrastructure.clients.event_store import ValkeyEventStore
from fangorn.entmoot.utils import nanoid
from fangorn.heartwood import RequestContext
from fangorn.heartwood.logging import logger
from fangorn.heartwood.streaming.serialization import (
    deserialize_event,
    format_event_for_sse,
)
from fangorn.warden.client import get_request_context
from fangorn.warden.client.fastapi import require_scope

router = APIRouter(tags=["executions"])

# Idle keepalive cadence for the per-execution SSE stream. Matches the
# workspace stream (workspace.py) — short enough to stay under Envoy's
# connectionIdleTimeout (300s) and browser EventSource read timeouts during a
# silent long-running tool call.
HEARTBEAT_INTERVAL = 15.0


async def _load_lifecycle(
    execution_id: str,
    context: RequestContext,
    deps: AppDependencies,
) -> ExecutionLifecycle:
    """Load an execution the caller may read; any other answers 404."""
    valkey = deps.valkey_client
    if not valkey:
        raise HTTPException(status_code=503, detail="Service temporarily unavailable")

    try:
        lifecycle = await ExecutionLifecycle.from_hash(valkey, execution_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Execution not found") from None

    state = lifecycle.raw_state
    if not can_read_execution(
        context,
        workspace_id=lifecycle.workspace_id,
        user_id=state.get("user_id"),
        script_id=state.get("script_id"),
    ):
        raise HTTPException(status_code=404, detail="Execution not found")

    return lifecycle


async def _load_own_lifecycle(
    execution_id: str,
    context: RequestContext,
    deps: AppDependencies,
) -> ExecutionLifecycle:
    """Load an execution the caller started; another user's answers 404."""
    lifecycle = await _load_lifecycle(execution_id, context, deps)
    if lifecycle.raw_state.get("user_id") != context.principal_id:
        raise HTTPException(status_code=404, detail="Execution not found")
    return lifecycle


async def _claim_chat(
    chat_id: str,
    params: AgentExecutionParams,
    context: RequestContext,
    deps: AppDependencies,
) -> None:
    """Claim the turn's chat for the caller; another user's answers 404.

    The turn reads that chat's history and carried sandbox state, and writes its
    messages there. A turn with no ``session_id`` is saved as a chat named by its
    execution id, so it claims that id. A chat id no session has yet becomes the
    caller's here, once the submission is valid and before its job is queued, so
    no later turn of another user can claim it and a refused first turn leaves
    no empty chat behind.

    Args:
        chat_id: The turn's ``session_id``, or its execution id without one.
        params: The turn; its last message titles a new chat.
        context: The caller.
        deps: The service's dependencies.

    Raises:
        HTTPException: 404 when another user or workspace holds the chat; 503
            when the chat store is not configured.
    """
    store = deps.session_store
    if store is None:
        raise HTTPException(status_code=503, detail="Chat store unavailable")
    if not await store.claim_chat(
        chat_id,
        user_id=context.principal_id,
        workspace_id=context.workspace_id,
        title=chat_title(params.messages[-1].content),
    ):
        raise HTTPException(status_code=404, detail="Chat not found")


@router.post("/executions", status_code=202, response_model=ExecutionSubmissionResponse)
async def submit_execution(
    body: ExecutionSubmission,
    request: Request,
    context: RequestContext = Depends(get_request_context),
    deps: AppDependencies = Depends(get_dependencies),
) -> ExecutionSubmissionResponse:
    """Submit a chat turn or a script run, with the scope its kind requires."""
    require_scope(body.resolved_type.required_scope)(request)
    valkey = deps.valkey_client
    if not valkey:
        raise HTTPException(status_code=503, detail="Service temporarily unavailable")
    session_id = getattr(body.params, "session_id", None)
    if isinstance(body.params, ScriptExecutionParams) and not await check_script_grant(
        deps.warden_client, context, body.params.script_id, "execute"
    ):
        raise HTTPException(
            status_code=403,
            detail=f"No execute grant for script {body.params.script_id}",
        )

    execution_id = nanoid()

    try:
        fields = await _build_job_fields(body, execution_id, context, deps)
        if isinstance(body.params, AgentExecutionParams):
            await _claim_chat(
                body.params.session_id or execution_id, body.params, context, deps
            )

        response_id: str | None = None
        # Stamp script_id on the execution hash for script runs so
        # GET /executions/{id}/status reports it — the interactive ExecuteScript
        # path, symmetric with the scheduler's enqueue (which already sets it).
        script_id = (
            body.params.script_id
            if isinstance(body.params, ScriptExecutionParams)
            else None
        )
        # The map as the turn was sent, so ui.state() has an answer before the
        # browser reports. Written before the job is queued, and best-effort:
        # a failed write costs the agent the mid-turn read, not the turn.
        if (
            isinstance(body.params, AgentExecutionParams)
            and body.params.ui_state is not None
        ):
            try:
                await _ui_state_service(deps).seed(execution_id, body.params.ui_state)
            except Exception as e:
                logger.warning(f"Failed to store UI state for {execution_id}: {e}")

        await ExecutionLifecycle.create_and_enqueue(
            valkey,
            execution_id,
            execution_type=body.resolved_type.value,
            workspace_id=context.workspace_id,
            user_id=context.principal_id,
            response_id=response_id,
            session_id=session_id,
            script_id=script_id,
            stream_key=JOB_STREAM,
            job_fields=fields,
        )

        # Persist initial execution record to Postgres so it's immediately
        # visible in listExecutions (before the worker picks it up).
        if deps.agent_store:
            input_messages: list[dict] = []
            if isinstance(body.params, AgentExecutionParams) and body.params.messages:
                last_msg = body.params.messages[-1]
                input_messages = [{"role": "user", "content": last_msg.content}]

            record = ExecutionRecord(
                id=execution_id,
                user_id=context.principal_id,
                workspace_id=context.workspace_id,
                session_id=session_id,
                started_at=datetime.now(tz=UTC),
                status=ExecutionStatus.QUEUED,
                execution_mode=body.resolved_type.executor_mode.value,
                input_messages=input_messages,
                script_id=script_id,
            )
            try:
                await deps.agent_store.create_execution(record)
            except Exception as e:
                logger.warning(f"Failed to persist initial execution record: {e}")

    except HTTPException:
        raise
    except Exception:
        logger.opt(exception=True).error(f"Failed to submit execution {execution_id}")
        raise

    logger.info(
        f"Execution {execution_id} submitted: type={body.resolved_type.value} "
        f"workspace={context.workspace_id}"
    )

    return ExecutionSubmissionResponse(
        execution_id=execution_id,
        events_url=f"/api/v1/executions/{execution_id}/events",
    )


@router.get("/executions/{execution_id}/status", response_model=ExecutionStateResponse)
async def get_execution_status(
    execution_id: str,
    context: RequestContext = Depends(get_request_context),
    deps: AppDependencies = Depends(get_dependencies),
) -> ExecutionStateResponse:
    lifecycle = await _load_lifecycle(execution_id, context, deps)

    state = lifecycle.raw_state
    events_url = (
        None if lifecycle.is_terminal else f"/api/v1/executions/{execution_id}/events"
    )

    # Hash values are raw strings; ExecutionStateResponse's field validators own
    # decoding them (output_refs is JSON-encoded by lifecycle.complete, duration_ms
    # is a stringified int) and degrade a malformed value to None so a bad cached
    # value cannot 500 a status poll.
    return ExecutionStateResponse(
        execution_id=execution_id,
        status=lifecycle.status,
        execution_type=state.get("execution_type"),
        script_id=state.get("script_id"),
        created_at=state.get("created_at"),
        started_at=state.get("started_at"),
        completed_at=state.get("completed_at"),
        duration_ms=state.get("duration_ms"),
        output_summary=state.get("output_summary"),
        output_refs=state.get("output_refs"),
        error=state.get("error"),
        resolved_model_ref=state.get("resolved_model_ref"),
        attempted_model_refs=state.get("attempted_model_refs", []),
        events_url=events_url,
    )


@router.get("/executions/{execution_id}/events")
async def stream_events(
    execution_id: str,
    output_format: str = Query(default="sse", alias="format", pattern="^(sse|json)$"),
    after: int = Query(default=0, ge=0),
    context: RequestContext = Depends(get_request_context),
    deps: AppDependencies = Depends(get_dependencies),
):
    lifecycle = await _load_lifecycle(execution_id, context, deps)

    valkey = deps.valkey_client
    response_id = lifecycle.response_id or execution_id
    event_store = ValkeyEventStore(valkey)
    buffer = EventBuffer(store=event_store)

    if output_format == "json":
        buffered = await buffer.read_events(
            response_id=response_id,
            start_sequence=after + 1 if after else 0,
            filter_by="emit",
        )
        if not buffered:
            return []
        return [e.to_sse()["data"] for e in buffered]

    channel = buffer.channel_key(response_id)

    # Subscribe BEFORE reading the buffer. subscribe() returns only after the
    # server confirms, so any event published from here on is queued for this
    # client and the buffer read that follows is coherent with the stream.
    pubsub = await valkey.subscribe(channel)

    buffered = await buffer.read_events(
        response_id=response_id,
        start_sequence=after + 1 if after else 0,
        filter_by="emit",
    )

    already_complete = any(e.get_event_type_name() == "response_end" for e in buffered)
    # If the execution already reached a terminal state, don't wait on pubsub —
    # nothing more will be published. This also covers the expired-buffer case:
    # the event buffer has a short TTL, so a terminal build revisited later has
    # an empty replay; without this the client would hang on pubsub for the full
    # silence timeout ("Waiting for events…" forever) instead of closing cleanly.
    if already_complete or lifecycle.is_terminal:
        await pubsub.unsubscribe(channel)
        await pubsub.aclose()
        pubsub = None

    # Overall budget before we give up on a genuinely dead execution.
    silence_timeout = float(deps.config.worker_job_timeout)
    # A slow tool (e.g. a multi-minute spatial-analytics build) can leave
    # the stream event-silent for minutes. Without periodic bytes, Envoy's
    # connectionIdleTimeout (300s) and the browser's EventSource both drop the
    # connection and the UI must be refreshed. Emit a keepalive on this shorter
    # interval — carrying the last "processing" status so the client also sees
    # the execution is still working, not stalled.
    heartbeat_interval = float(HEARTBEAT_INTERVAL)

    async def event_stream():
        seen_seq = {e.sequence for e in buffered}
        last_status_message: str | None = None
        idle_elapsed = 0.0
        try:
            for event in buffered:
                yield format_event_for_sse(event)
                if event.get_event_type_name() == "response_end":
                    return

            if pubsub is None:
                return

            while True:
                # NEVER wrap listener.__anext__() in asyncio.wait_for here:
                # wait_for CANCELS the pending __anext__ on timeout, which
                # terminates the async generator — the next iteration then
                # raises StopAsyncIteration and the stream silently dies after
                # the FIRST idle heartbeat. get_message(timeout=...) returns
                # None on idle without cancelling anything.
                raw_message = await pubsub.get_message(
                    ignore_subscribe_messages=True,
                    timeout=heartbeat_interval,
                )
                if raw_message is None:
                    idle_elapsed += heartbeat_interval
                    if idle_elapsed >= silence_timeout:
                        logger.warning(
                            f"SSE stream {execution_id} timed out after "
                            f"{silence_timeout}s of silence"
                        )
                        break
                    # Keepalive as an SSE comment (invisible to EventSource's
                    # message handler) so the connection stays warm through a
                    # silent long-running tool. Echo the last processing status
                    # as the comment text so a tail on the wire still shows work.
                    hb = last_status_message or "processing"
                    yield f": heartbeat {hb}\n\n"
                    continue

                idle_elapsed = 0.0
                if raw_message["type"] != "message":
                    continue
                try:
                    data = raw_message["data"]
                    if isinstance(data, bytes):
                        data = data.decode("utf-8")
                    event = deserialize_event(data)
                    if event.sequence in seen_seq:
                        continue
                    seen_seq.add(event.sequence)

                    # Remember the latest processing status so idle heartbeats
                    # can echo "still working on <X>" rather than a bare ping.
                    if event.get_event_type_name() == "status":
                        last_status_message = (
                            getattr(event, "message", None) or last_status_message
                        )

                    yield format_event_for_sse(event)

                    if event.get_event_type_name() == "response_end":
                        break
                except Exception as e:
                    logger.error(f"Error processing SSE event for {execution_id}: {e}")
                    continue
        finally:
            if pubsub is not None:
                await pubsub.unsubscribe(channel)
                await pubsub.aclose()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "X-Execution-Id": execution_id,
        },
    )


@router.put(
    "/executions/{execution_id}/ui-state",
    status_code=204,
    dependencies=[Depends(require_scope("read"))],
)
async def report_ui_state(
    execution_id: str,
    body: UIStateReport,
    context: RequestContext = Depends(get_request_context),
    deps: AppDependencies = Depends(get_dependencies),
) -> None:
    """Record what the user's maps show after applying this execution's actions.

    The browser calls this as it applies the turn's UI actions; ``ui.state()``
    in the sandbox reads it back. Only the user who submitted the execution may
    report, and only while it runs.
    """
    lifecycle = await _load_own_lifecycle(execution_id, context, deps)
    if lifecycle.is_terminal:
        raise HTTPException(
            status_code=409, detail=f"Execution already {lifecycle.status.value}"
        )
    await _ui_state_service(deps).report(
        execution_id, body.applied_ui_actions, body.state
    )


@router.post(
    "/executions/{execution_id}/cancel",
    response_model=CancelResponse,
    dependencies=[Depends(require_scope("read"))],
)
async def cancel_execution(
    execution_id: str,
    context: RequestContext = Depends(get_request_context),
    deps: AppDependencies = Depends(get_dependencies),
) -> CancelResponse:
    """Ask an execution the caller started to stop."""
    lifecycle = await _load_own_lifecycle(execution_id, context, deps)

    if lifecycle.is_terminal:  # nosec B105
        raise HTTPException(  # nosec B105
            status_code=409,
            detail=f"Execution already {lifecycle.status.value}",
        )

    try:
        await lifecycle.request_cancel()
    except IllegalTransitionError:
        raise HTTPException(
            status_code=409,
            detail=f"Execution already {lifecycle.status.value}",
        )

    logger.info(f"Execution {execution_id} cancellation requested")

    return CancelResponse(
        execution_id=execution_id,
        status=lifecycle.status,
        message="Cancellation requested",
    )


@router.post(
    "/executions/{execution_id}/map-snapshots/{request_id}",
    response_model=MapSnapshotAccepted,
    dependencies=[Depends(require_scope("read"))],
)
async def submit_map_snapshot(
    execution_id: str,
    body: MapSnapshotSubmission,
    request_id: str = Path(pattern=r"^[0-9a-f]{32}$"),
    context: RequestContext = Depends(get_request_context),
    deps: AppDependencies = Depends(get_dependencies),
) -> MapSnapshotAccepted:
    """Deliver the browser's answer to an agent's ``ui.snapshot()`` request.

    The agent's sandbox is blocked waiting for this reply in a worker process;
    the image (or the browser's reason for having none) reaches the model in the
    same turn. Only the user who started the execution may answer it: the image
    is model input, so nobody else in the workspace may supply it.
    """
    lifecycle = await _load_own_lifecycle(execution_id, context, deps)
    if lifecycle.is_terminal:
        raise HTTPException(
            status_code=409,
            detail=f"Execution already {lifecycle.status.value}",
        )
    delivered = await MapSnapshotInbox(
        deps.valkey_client, ttl_s=deps.config.map_snapshot_ttl_s
    ).deliver(execution_id, request_id, body)
    logger.info(
        "Map snapshot reply received",
        execution_id=execution_id,
        request_id=request_id,
        delivered=delivered,
        has_image=body.image_base64 is not None,
    )
    return MapSnapshotAccepted(
        execution_id=execution_id, request_id=request_id, delivered=delivered
    )


async def _validate_regenerate_request(
    params: AgentExecutionParams,  # nosec B105
    context: RequestContext,
    deps: AppDependencies,  # nosec B105
) -> str:
    """Validate a regenerate_request_id before the job is enqueued.

    Proves the referenced message is a request message the caller owns —  # nosec B105
    joined through its session to the submitted chat, the authenticated
    workspace, and the authenticated principal — and that its text content  # nosec B105
    matches the submitted terminal user message. Only then may the worker
    reuse the ID for the final user message (idempotent re-insert).  # nosec B105

    Args:
        params: Agent params carrying regenerate_request_id.
        context: Authenticated request context.
        deps: App dependencies (session store).

    Returns:
        The validated request message ID.

    Raises:
        HTTPException: 422 when validation fails or the store is unavailable.
    """
    request_id = params.regenerate_request_id or ""
    chat_id = params.session_id or ""
    if not chat_id:
        raise HTTPException(
            status_code=422,
            detail="regenerate_request_id requires a session_id",
        )

    store = deps.session_store
    if store is None:
        raise HTTPException(
            status_code=503,
            detail="Chat store unavailable — cannot validate regeneration",
        )

    message = await store.get_scoped_request_message(
        request_id,
        chat_id=chat_id,
        user_id=context.principal_id,
        workspace_id=context.workspace_id,
    )
    if message is None:
        raise HTTPException(
            status_code=422,
            detail=(
                "regenerate_request_id does not reference a request message "
                "in this chat for the current workspace and user"
            ),
        )

    stored_text = "\n".join(
        part.content
        for part in message.parts
        if part.part_kind == "text" and part.content
    ).strip()
    submitted_text = params.messages[-1].content.strip()
    if stored_text != submitted_text:
        raise HTTPException(
            status_code=422,
            detail=(
                "regenerate_request_id content does not match the submitted "
                "terminal user message"
            ),
        )

    return request_id


async def _build_job_fields(
    body: ExecutionSubmission,
    execution_id: str,
    context: RequestContext,  # nosec B105
    deps: AppDependencies,
) -> dict[str, str]:
    from opentelemetry import propagate  # noqa: PLC0415

    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    traceparent = carrier.get("traceparent", "")

    token_ref, ctx_json = await stash_auth_token(
        deps.valkey_client, execution_id, context
    )

    params = body.params

    if isinstance(params, AgentExecutionParams):
        if params.agent_id in BUILTIN_AGENT_MODES:
            with builtin_agent_errors():
                agent = await _system_prompt_service(deps).builtin_agent(
                    params.agent_id
                )
        else:
            service = InvocationService(deps)
            agent = await service.load_agent(
                params.agent_id, workspace_id=context.workspace_id
            )
            if not service.is_valid_agent(params.agent_id, agent):
                builtins = ", ".join(sorted(BUILTIN_AGENT_MODES))
                raise HTTPException(
                    status_code=404,
                    detail=(
                        f"Agent '{params.agent_id}' not found. Use a builtin "
                        f"mode ({builtins}) for zero-setup execution, or create "
                        "an agent via POST /agents and reference its id."
                    ),
                )
        # The worker executes agent.execution_mode, so capability-filter for
        # that mode — a hardcoded CHAT filter would bind a SEADS-incapable
        # model to a SEADS agent (or 503 a SEADS-only catalog).
        model_candidates = await _resolve_model_candidates(
            deps,
            mode=agent.execution_mode if agent else ExecutionMode.CHAT,
        )

        regenerate_request_id = ""
        if params.regenerate_request_id:
            regenerate_request_id = await _validate_regenerate_request(
                params, context, deps
            )

        messages_json = json.dumps([m.model_dump(mode="json") for m in params.messages])
        payload = AgentJob(
            execution_id=execution_id,
            workspace_id=context.workspace_id,
            user_id=context.principal_id,
            agent_config=agent.model_dump_json() if agent else "",
            message=params.messages[-1].content,
            messages_json=messages_json,
            request_context=ctx_json,
            traceparent=traceparent,
            session_id=params.session_id or "",
            parent_message_id=params.parent_message_id or "",
            regenerate_request_id=regenerate_request_id,
            model_candidates=model_candidates,
            client_capabilities=params.client_capabilities,
            ui_state=params.ui_state,
        )

    elif isinstance(params, ScriptExecutionParams):
        payload = ScriptJobPayload(
            execution_id=execution_id,
            script_id=params.script_id,
            workspace_id=context.workspace_id,
            user_id=context.principal_id,
            request_context=ctx_json,
            traceparent=traceparent,
            parameter_overrides=params.parameter_overrides,
        )

    else:
        raise HTTPException(
            status_code=422, detail=f"Unknown type: {body.resolved_type}"
        )

    return job_fields(payload, token_ref)


def _ui_state_service(deps: AppDependencies) -> UIStateService:
    """Map-state store whose entries outlive the longest configured execution."""
    return UIStateService(
        deps.valkey_client,
        ttl_seconds=ui_state_ttl(
            deps.config.worker_job_timeout, deps.config.execution_timeout
        ),
    )


def _system_prompt_service(deps: AppDependencies) -> SystemPromptService:
    """The base prompt service; fail closed rather than run the shipped prompt
    over an admin's override."""
    if deps.system_prompt_service is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="System prompt service not initialized",
        )
    return deps.system_prompt_service


async def _resolve_model_candidates(
    deps: AppDependencies,
    *,
    mode: ExecutionMode,
) -> list[ModelRef]:
    """Resolve and capability-filter one immutable execution route.

    A candidate whose catalog row records an invocation surface
    (``ref.api_surface``) is returned carrying it, so the worker builds it on the
    API it actually speaks; the surface rides on the ref itself and needs no
    separate channel.
    """
    store = deps.llm_settings_store
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "LLM_NOT_CONFIGURED",
                "message": "Platform LLM controls are unavailable",
            },
        )
    settings = await store.get()
    candidates = list(settings.candidates)

    unique: list[ModelRef] = []
    seen: set[str] = set()
    for ref in candidates:
        if ref.key not in seen:
            seen.add(ref.key)
            unique.append(ref)

    unique = filter_allowed_refs(unique, settings.model_policy)

    registry = deps.model_registry
    if registry is not None and unique:
        compatible = []
        for ref in unique:
            try:
                # The registry owns find + the selectable gate (and its
                # disabled_reasons); reuse it so this stays one decision path.
                # refresh_if_stale=False keeps this a cached read — discovery
                # never runs inline on the submission path.
                discovered = await registry.resolve(ref, refresh_if_stale=False)
            except ModelNotDiscoveredError:
                # A policy entry can predate the cached catalog refresh. Let the
                # provider make the authoritative availability decision.
                compatible.append(ref)
                continue
            except ModelNotSelectableError:
                continue
            capability = discovered.capabilities.chat
            if capability:
                # Always take the surface from the discovered (probed) ref, never
                # a caller-supplied one: an operator PUT could otherwise carry an
                # unverified surface into create_model. None clears it.
                compatible.append(
                    ref.model_copy(update={"api_surface": discovered.ref.api_surface})
                )
        unique = compatible

    if not unique:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "LLM_NOT_CONFIGURED",
                "message": (
                    f"No {mode.value.upper()}-compatible platform LLM route "
                    "is configured"
                ),
            },
        )
    return unique
