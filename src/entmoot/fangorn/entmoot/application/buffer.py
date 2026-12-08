"""Durable event buffer using sorted sets via IEventStore."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Coroutine
from typing import TYPE_CHECKING, Any, Literal

from fangorn.entmoot.domain.models.execution_request import (
    AgentExecutionRequest,
    ExecutionRequest,
)
from fangorn.entmoot.domain.models.llm import IModelRoutingSession, ModelRef
from fangorn.heartwood.logging import logger
from fangorn.heartwood.streaming.events import (
    BaseEvent,
    ErrorEvent,
    ResponseEndEvent,
    ResponseStartEvent,
    UserMessageEvent,
)
from fangorn.heartwood.streaming.protocols import IEventStore
from fangorn.heartwood.streaming.serialization import deserialize_event, serialize_event

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    EventHandler = Callable[[BaseEvent], Awaitable[None]]

STREAM_BUFFER_PREFIX = "fangorn:stream:buffer"
RESPONSE_CHANNEL_PREFIX = "fangorn:response"

_STREAM_BUFFER_TTL_S = 3600


class EventBuffer:
    """Durable event buffer using sorted sets.

    Events are stored with their sequence numbers as scores, allowing
    efficient range queries for resumption. Works with any IEventStore
    implementation (entmoot's ValkeyClient, fangorn-api's ValkeyClient, etc.).
    """

    FALLBACK_ERROR_SEQUENCE = 999_998
    FALLBACK_END_SEQUENCE = 999_999

    def __init__(
        self,
        store: IEventStore,
        max_size: int = 10000,
        persistence: "EventHandler | None" = None,
    ):
        self.store = store
        self.ttl = _STREAM_BUFFER_TTL_S
        self.max_size = max_size
        self._persistence = persistence
        self.saw_response_end = False
        self.response_end_status: str | None = None
        self._routing_session: IModelRoutingSession | None = None
        self._seq = 0

    @staticmethod
    def buffer_key(response_id: str) -> str:
        """Get the key for a response buffer."""
        return f"{STREAM_BUFFER_PREFIX}:{response_id}"

    @staticmethod
    def channel_key(response_id: str) -> str:
        """Get the pub/sub channel for a response."""
        return f"{RESPONSE_CHANNEL_PREFIX}:{response_id}"

    async def store_event(self, event: BaseEvent) -> bool:
        """Store an event in the buffer."""
        if not event.response_id:
            logger.warning("Cannot store event without response_id")
            return False

        if event.sequence is None:
            logger.warning(
                f"Cannot store event without sequence number: {type(event).__name__}"
            )
            return False

        try:
            key = self.buffer_key(event.response_id)
            event_json = serialize_event(event)

            await self.store.zadd(key, {event_json: event.sequence})
            await self.store.expire(key, self.ttl)
            await self.store.zremrangebyrank(key, 0, -(self.max_size + 1))

            logger.debug(
                f"Stored event in buffer: response_id={event.response_id}, "
                f"sequence={event.sequence}, type={type(event).__name__}"
            )
            return True

        except Exception as e:
            logger.error(
                f"Error storing event in buffer for {event.response_id}: {e}",
                exc_info=True,
            )
            return False

    async def publish_event(self, event: BaseEvent) -> None:
        """Publish an event to the response pub/sub channel."""
        if not event.response_id:
            return

        try:
            channel = self.channel_key(event.response_id)
            event_json = serialize_event(event)
            await self.store.publish(channel, event_json)
        except Exception as e:
            logger.error(f"Error publishing event for {event.response_id}: {e}")

    def next_sequence(self) -> int:
        """Return the next monotonic sequence number."""
        self._seq += 1
        return self._seq

    async def publish(self, event: BaseEvent) -> None:
        """Store, persist, and emit an event through the standard pipeline.

        Assigns a monotonic sequence number to the event before storing.
        This is the primary method executors should use.

        Persistence runs BEFORE the pub/sub emit: the client refetches chat
        history when it sees response_end (or user_message on a fast refresh),
        so the durable write must be visible by then or the just-completed
        exchange vanishes from the refetch. Cheap for non-terminal events
        (in-memory accumulate); UserMessageEvent/ResponseEndEvent pay their
        DB write here, which is exactly the barrier. A persistence failure
        still emits — a Postgres blip must not kill the live stream.
        """
        event.sequence = self.next_sequence()
        if event.get_event_type_name() == "response_end":
            self.saw_response_end = True
            self.response_end_status = getattr(event, "status", None)
            metadata = getattr(event, "metadata", None)
            bound_ref = (
                self._routing_session.bound_ref if self._routing_session else None
            )
            if isinstance(bound_ref, ModelRef):
                metadata = {
                    **(metadata or {}),
                    "model_id": bound_ref.model_id,
                }
                event = event.model_copy(update={"metadata": metadata})
        await self.store_event(event)
        if event.persist and self._persistence:
            try:
                await self._persistence(event)
            except Exception as e:
                logger.error(f"Persistence error for {event.response_id}: {e}")
        if event.emit:
            await self.publish_event(event)

    async def initialize(self, request: ExecutionRequest) -> None:
        """Publish start-of-execution events.

        For AgentExecutionRequest with messages: publishes UserMessageEvent
        then ResponseStartEvent.

        For all other request types: publishes ResponseStartEvent only.

        Sequence numbers are assigned automatically by publish().
        """
        if isinstance(request, AgentExecutionRequest):
            self._routing_session = request.routing_session
        else:
            self._routing_session = None
        chat_id = request.session_id or request.execution_id
        model_ref = self._initial_model_ref(request)
        model_name = model_ref.model_id if model_ref is not None else ""
        if not model_name and isinstance(request, AgentExecutionRequest):
            model_name = request.agent.model_id or ""

        if isinstance(request, AgentExecutionRequest) and request.messages:
            last = request.messages[-1]
            user_parts: list[dict[str, Any]] = (
                [{"part_kind": "text", "content": last.content}]
                if isinstance(last.content, str)
                else []
            )
            request_id = last.message_id or ""

            await self.publish(
                UserMessageEvent(
                    response_id=request_id,
                    chat_id=chat_id,
                    parent_id=last.parent_id,
                    parts=user_parts,
                    model_name=model_name,
                )
            )

            await self.publish(
                ResponseStartEvent(
                    response_id=request.execution_id,
                    request_id=request_id,
                    chat_id=chat_id,
                    task=request.agent.execution_mode.value,
                    model_id=model_name,
                )
            )
            return

        task = ""
        if isinstance(request, AgentExecutionRequest):
            task = request.agent.execution_mode.value
        else:
            task = request.type.value

        await self.publish(
            ResponseStartEvent(
                response_id=request.execution_id,
                request_id="",
                chat_id=chat_id,
                task=task,
                model_id=model_name,
            )
        )

    @staticmethod
    def _initial_model_ref(request: ExecutionRequest) -> ModelRef | None:
        """Return the candidate advertised before provider output binds."""
        if isinstance(request, AgentExecutionRequest):
            session = request.routing_session
            bound = session.bound_ref if session else None
            if isinstance(bound, ModelRef):
                return bound

            candidates = request.model_candidates
            if candidates:
                return candidates[0]

        return None

    async def execute(
        self,
        coro: Coroutine[Any, Any, None],
        timeout: float | None = None,
        response_id: str = "",
    ) -> None:
        """Run a coroutine with optional timeout, emitting clean error events on expiry.

        If *timeout* is set, wraps *coro* with ``asyncio.wait_for``.
        On ``TimeoutError``, publishes ``ErrorEvent`` + ``ResponseEndEvent``
        so the persistence handler flushes correctly.

        Args:
            coro: The executor work to run.
            timeout: Graceful execution timeout in seconds (None = no limit).
            response_id: Used for error events if the timeout fires.
        """
        if timeout is not None:
            start_time = time.perf_counter()
            try:
                await asyncio.wait_for(coro, timeout=timeout)
            except asyncio.TimeoutError:
                if not self.saw_response_end:
                    msg = f"Execution timed out after {timeout}s"
                    # persistence reads duration_ms off the terminal; without
                    # it the ExecutionRecord of a timed-out run reads 0ms.
                    duration_ms = int((time.perf_counter() - start_time) * 1000)
                    await self.publish(
                        ErrorEvent(
                            response_id=response_id,
                            error_type="TimeoutError",
                            message=msg,
                        )
                    )
                    await self.publish(
                        ResponseEndEvent(
                            response_id=response_id,
                            status="error",
                            metadata={"error": msg, "duration_ms": duration_ms},
                        )
                    )
        else:
            await coro

    async def read_events(
        self,
        response_id: str,
        start_sequence: int | None = None,
        end_sequence: int | None = None,
        filter_by: Literal["emit", "persist"] | None = None,
    ) -> list[BaseEvent]:
        """Read events from the buffer with optional filtering."""
        try:
            key = self.buffer_key(response_id)
            min_score = start_sequence if start_sequence is not None else 0
            max_score = end_sequence if end_sequence is not None else "+inf"

            event_jsons = await self.store.zrangebyscore(key, min_score, max_score)

            if not event_jsons:
                return []

            events = []
            for event_json in event_jsons:
                try:
                    if isinstance(event_json, bytes):
                        event_json = event_json.decode("utf-8")
                    event = deserialize_event(event_json)
                    events.append(event)
                except Exception as e:
                    logger.error(f"Error deserializing event: {e}")
                    continue

            if filter_by == "emit":
                events = [e for e in events if e.emit]
            elif filter_by == "persist":
                events = [e for e in events if e.persist]

            return events

        except Exception as e:
            logger.error(
                f"Error reading events from buffer for {response_id}: {e}",
                exc_info=True,
            )
            return []
