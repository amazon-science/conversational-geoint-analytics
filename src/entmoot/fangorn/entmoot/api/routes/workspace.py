"""Workspace-level event streaming.

GET /workspace/{workspace_id}/events — long-lived SSE stream for ambient
workspace notifications (scheduled execution lifecycle, alerts, etc.)

This is distinct from the per-execution stream (GET /executions/{id}/events)
which carries detailed execution output and terminates on response_end.

When to use which:
- Execution stream: "I have an execution ID and want to watch it run."
- Workspace stream: "What's happening in my workspace?"
"""

import time

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from fangorn.entmoot.api.dependencies import AppDependencies, get_dependencies
from fangorn.entmoot.infrastructure.clients.event_store import ValkeyEventStore
from fangorn.heartwood import RequestContext
from fangorn.heartwood.logging import logger
from fangorn.heartwood.streaming import ActivityPublisher
from fangorn.heartwood.streaming.serialization import (
    deserialize_event,
    format_event_for_sse,
)
from fangorn.warden.client import get_request_context

router = APIRouter(tags=["workspace"])

HEARTBEAT_INTERVAL = 15.0


@router.get("/workspace/{workspace_id}/events")
async def stream_workspace_events(
    workspace_id: str,
    after: int = Query(default=0, ge=0),
    types: str | None = Query(
        default=None,
        description="Comma-separated event type filter",
    ),
    context: RequestContext = Depends(get_request_context),
    deps: AppDependencies = Depends(get_dependencies),
):
    """Long-lived SSE stream for workspace-level activity events.

    Streams scheduled execution lifecycle events and alert notifications.
    The connection stays open indefinitely with periodic heartbeats.
    Subscribe once at workspace load; filter by type as needed.
    """
    if workspace_id != context.workspace_id:
        raise HTTPException(
            status_code=403,
            detail="Workspace ID does not match authenticated context",
        )

    valkey = deps.valkey_client
    if not valkey:
        raise HTTPException(status_code=503, detail="Service temporarily unavailable")

    type_filter: set[str] | None = None
    if types:
        type_filter = {t.strip() for t in types.split(",") if t.strip()}

    event_store = ValkeyEventStore(valkey)
    publisher = ActivityPublisher(store=event_store, workspace_id=workspace_id)

    # Subscribe before reading to close the race window. subscribe() waits for
    # the server's confirmation, so nothing published after it is missed.
    channel = publisher.channel_key()
    pubsub = await valkey.subscribe(channel)

    buffered = await publisher.read_events(
        start_sequence=after + 1 if after else 0,
        filter_types=type_filter,
    )

    async def event_stream():
        seen_seq = {e.sequence for e in buffered}
        try:
            for event in buffered:
                yield format_event_for_sse(event)

            # Heartbeat on a WALL-CLOCK deadline, not "get_message returned
            # None". A busy channel whose frames are all discarded by the
            # type filter never has an idle read — an idle-read heartbeat
            # sends zero bytes in that state and the connection dies at the
            # proxy/client read timeout even though the stream is healthy.
            heartbeat_deadline = time.monotonic() + HEARTBEAT_INTERVAL
            while True:
                remaining = heartbeat_deadline - time.monotonic()
                if remaining <= 0:
                    yield ": heartbeat\n\n"
                    heartbeat_deadline = time.monotonic() + HEARTBEAT_INTERVAL
                    continue

                # NEVER wrap listener.__anext__() in asyncio.wait_for here:
                # wait_for CANCELS the pending __anext__ on timeout, killing
                # the generator — the stream would silently die after the
                # first idle heartbeat (see execute.py). get_message returns
                # None on idle without cancelling the subscription.
                raw_message = await pubsub.get_message(
                    ignore_subscribe_messages=True,
                    timeout=remaining,
                )
                if raw_message is None:
                    continue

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

                    if type_filter and event.get_event_type_name() not in type_filter:
                        continue

                    yield format_event_for_sse(event)
                    # Data bytes are their own keepalive.
                    heartbeat_deadline = time.monotonic() + HEARTBEAT_INTERVAL
                except Exception as e:
                    logger.error(f"Error processing workspace event: {e}")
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
            "X-Workspace-Id": workspace_id,
        },
    )
