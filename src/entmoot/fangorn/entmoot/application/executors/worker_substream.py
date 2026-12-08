"""Worker sub-stream mechanism behind the ``spawn`` tool.

A lead agent fans out goal-scoped worker subagents that stream their own events
into the shared buffer. Worker *policy* belongs to the caller; the *mechanism*
is here, and it is subtle:

* an ``asyncio.Semaphore`` caps concurrency,
* each worker runs on its own task under a FRESH OpenTelemetry root context so
  Strands' per-cycle spans don't re-enter the lead's still-open ``use_span``
  token across task boundaries (the "Failed to detach context" /
  "generator already executing" corruption),
* a per-worker single-thread pool backs the sandbox and is torn down after,
* the worker's stream is republished (source-tagged). Its own
  ``ResponseEndEvent`` stays off the lead's stream (only the lead ends a
  turn) but is read for the terminal status and stop reason that land on
  the ``WorkerResult``. ``ContentEvent`` is accumulated into a trailing
  summary, and any exception converted to an ``ErrorEvent`` + failed
  ``WorkerResult`` so one worker can't crash the lead.

This module owns that mechanism; the caller supplies only a ``build_agent``
callback saying how to construct its worker, plus the :class:`SpawnBudget` that
caps how many sub-streams a turn may open.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from opentelemetry import context as otel_context

from fangorn.entmoot.application.executors.strands_adapter import stream_agent_response
from fangorn.entmoot.domain.models.spawn import WorkerResult
from fangorn.heartwood.logging import logger
from fangorn.heartwood.streaming.events import (
    ContentEvent,
    ErrorEvent,
    ResponseEndEvent,
    WorkerEndEvent,
    WorkerStartEvent,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from strands import Agent

    from fangorn.entmoot.domain.models.sandbox import TurnStop
    from fangorn.heartwood.streaming.events import BaseEvent

    PublishFn = Callable[[BaseEvent], Awaitable[None]]
    BuildAgentFn = Callable[
        [ThreadPoolExecutor], tuple[Agent, Callable[[], TurnStop | None] | None]
    ]

_GOAL_PREVIEW = 200

_TRIMMED_MARKER = "[earlier output trimmed]\n"
"""Leads a summary whose start was cut, so the lead knows text is missing."""


def trim_summary(text: str, tail: int) -> str:
    """Keep the last ``tail`` chars of a worker's output, starting on a whole line.

    The tail is kept because a worker's answer comes at the end of its stream.
    A plain slice can start mid-line, so the partial first line is dropped and a
    marker says text was cut. If the kept text has no line break, the slice
    stands as is.

    Args:
        text: The worker's concatenated content.
        tail: How many trailing chars to keep.

    Returns:
        ``text`` unchanged when it fits, else its trimmed tail behind the marker.
    """
    if len(text) <= tail:
        return text
    kept = text[-tail:]
    if text[-tail - 1] != "\n":
        newline = kept.find("\n")
        if newline != -1 and newline + 1 < len(kept):
            kept = kept[newline + 1 :]
    return _TRIMMED_MARKER + kept


class SpawnBudget:
    """Per-response spawn budget: caps total rounds and total workers.

    The ``spawn`` tool is built once per response, so one instance accumulates
    across every ``spawn`` call the lead makes in that response.
    """

    def __init__(self, *, max_rounds: int, max_total_workers: int) -> None:
        self._max_rounds = max_rounds
        self._max_total_workers = max_total_workers
        self.rounds = 0
        self.workers = 0

    @property
    def exhausted(self) -> bool:
        """True once either the round or total-worker ceiling is reached."""
        return (
            self.rounds >= self._max_rounds or self.workers >= self._max_total_workers
        )

    @property
    def workers_left(self) -> int:
        """How many more workers this response may run."""
        return max(0, self._max_total_workers - self.workers)

    def charge(self, worker_count: int) -> int:
        """Record a spawn round of ``worker_count`` workers.

        Returns the worker ordinal BASE (the total before this round), so a
        caller can assign per-worker ordinals that stay unique across rounds
        (round 2's first worker isn't round 1's "#1").
        """
        base = self.workers
        self.rounds += 1
        self.workers += worker_count
        return base


async def run_worker_substream(
    *,
    role: str,
    goal: str,
    build_agent: BuildAgentFn,
    publish: PublishFn,
    semaphore: asyncio.Semaphore,
    stream_corr_id: str,
    response_id: str,
    summary_tail: int,
    source_id: str | None = None,
) -> WorkerResult:
    """Run one spawned worker to completion as an isolated event sub-stream.

    The caller owns worker CONSTRUCTION (via ``build_agent``, which receives the
    worker's dedicated thread pool and returns the agent plus its OWN stop
    predicate) and the concurrency cap (``semaphore``); this owns the OTEL
    isolation, the stream republish, the summary/error bookkeeping, and teardown.

    Args:
        role: Worker role (stamped as ``event.source``).
        goal: The worker's task; also the prompt handed to ``stream_agent_response``.
        build_agent: Builds the worker ``Agent`` given its thread pool and returns
            ``(agent, must_stop)`` — the second a zero-arg predicate scoped to
            THIS worker's invoker (or None to disable the hard-stop). Returned
            by the builder because the worker's invoker only exists post-build and
            must be per-worker (a factory-wide check would stop siblings).
        publish: ``EventBuffer.publish`` — republishes each worker event.
        semaphore: Concurrency cap shared across a spawn round.
        stream_corr_id: First correlation id for ``stream_agent_response``
            (the chat ``session_id``).
        response_id: Turn response id for emitted events.
        summary_tail: Trailing chars of concatenated content kept as the summary.
        source_id: Per-instance id stamped as ``event.source_id`` — an
            execution-unique ordinal keeps duplicate roles in separate UI boxes.

    Returns:
        A ``WorkerResult``: ``completed``, ``incomplete`` (the worker's own
        final stop was not clean) or ``stopped`` (hard-stopped), each with a
        trimmed summary and the ``stop_reason``; or ``failed`` with the error
        message. Never raises — a worker failure is reported,
        not propagated, so it can't crash the lead.
    """

    async def _publish_tagged(event: BaseEvent) -> None:
        """Stamp this worker's identity on an event and publish it.

        ``source_id`` is always stamped so a UI can route the whole sub-stream
        to one box. ``source`` is only assigned when the event has none: nested
        SDK calls made inside ``execute_python`` arrive with ``source`` already
        set to the enclosing step's tool id (parent lineage), which must
        survive so clients can keep nesting them under their sandbox step.
        """
        if event.source is None:
            event.source = role
        event.source_id = source_id
        await publish(event)

    async with semaphore:
        otel_token = otel_context.attach(otel_context.Context())
        pool: ThreadPoolExecutor | None = None
        final_text: list[str] = []
        status = "completed"
        stop_reason: str | None = None
        try:
            pool = ThreadPoolExecutor(max_workers=1)
            await _publish_tagged(
                WorkerStartEvent(
                    response_id=response_id, role=role, goal=goal[:_GOAL_PREVIEW]
                )
            )
            worker, must_stop = build_agent(pool)
            async for event in stream_agent_response(
                worker, goal, stream_corr_id, response_id
            ):
                if isinstance(event, ResponseEndEvent):
                    if event.status == "incomplete":
                        status = "incomplete"
                        reason = event.metadata.get("stop_reason")
                        stop_reason = str(reason) if reason else None
                    continue
                if isinstance(event, ContentEvent):
                    final_text.append(event.content)
                await _publish_tagged(event)
                hard_stop = must_stop() if must_stop is not None else None
                if hard_stop is not None:
                    status = "stopped"
                    stop_reason = hard_stop.value
                    logger.warning(
                        "Spawn worker hard-stopped",
                        role=role,
                        response_id=response_id,
                    )
                    break
            return WorkerResult(
                role=role,
                goal=goal,
                status=status,
                stop_reason=stop_reason,
                summary=trim_summary("".join(final_text), summary_tail),
            )
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        except Exception as e:  # noqa: BLE001 — report, don't crash the lead
            status = "failed"
            logger.exception("Spawn worker failed", role=role, response_id=response_id)
            logger.error(
                "Spawn worker exception detail",
                role=role,
                response_id=response_id,
                exc_type=type(e).__name__,
                exc_repr=repr(e)[:1000],
            )
            await _publish_tagged(
                ErrorEvent(
                    response_id=response_id,
                    error_type=type(e).__name__,
                    message=str(e),
                )
            )
            return WorkerResult(role=role, goal=goal, status="failed", error=str(e))
        finally:
            await _publish_tagged(
                WorkerEndEvent(response_id=response_id, role=role, status=status)
            )
            if pool is not None:
                pool.shutdown(wait=False)
            otel_context.detach(otel_token)


__all__ = ["SpawnBudget", "run_worker_substream", "trim_summary"]
