"""Valkey Stream worker loop for async agent execution.

Consumes AgentJob messages from the entmoot:jobs Valkey Stream,
executes agents using the appropriate executor, and writes results
back to Valkey and Postgres.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import traceback
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx
from opentelemetry import propagate, trace
from opentelemetry.trace import Status, StatusCode

from fangorn.entmoot.application.buffer import EventBuffer
from fangorn.entmoot.application.builds import (
    BuildRunner,
    BuildService,
    BuildSessionLock,
    build_has_ended,
    record_result,
)
from fangorn.entmoot.application.capability_rollback import (
    CapabilityRollbackCancelled,
    CapabilityRollbackRunner,
)
from fangorn.entmoot.application.execution_lease import (
    ExecutionLease,
    validate_lease_timings,
)
from fangorn.entmoot.application.executors.factory import create_executor
from fangorn.entmoot.application.job_handoff import JOB_STREAM, resolve_auth_token
from fangorn.entmoot.application.lifecycle import ExecutionLifecycle
from fangorn.entmoot.application.local_tools import LocalToolHandler
from fangorn.entmoot.application.map_snapshots import MapSnapshotInbox
from fangorn.entmoot.application.persistence import EventPersistence, is_failure_status
from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.interfaces.agent_context_provider import (
    IAgentContextProvider,
)
from fangorn.entmoot.domain.interfaces.agent_store import IAgentStore
from fangorn.entmoot.domain.interfaces.llm_settings_store import ILLMSettingsStore
from fangorn.entmoot.domain.interfaces.tool_policy import IToolPolicy
from fangorn.entmoot.domain.model_governance import filter_allowed_refs
from fangorn.entmoot.domain.models.agent import (
    AgentDefinition,
    ExecutionMode,
    ExecutionStatus,
)
from fangorn.entmoot.domain.models.build import BuildCompleted
from fangorn.entmoot.domain.models.build_job import ModelBuildJobPayload
from fangorn.entmoot.domain.models.capability_rollback import (
    ROLLBACK_EXECUTION_TYPE,
    CapabilityRollbackJobPayload,
)
from fangorn.entmoot.domain.models.execution_request import (
    AgentExecutionRequest,
    ScriptExecutionRequest,
)
from fangorn.entmoot.domain.models.job import AgentJob
from fangorn.entmoot.domain.models.llm import IModelRoutingSession, ModelRef
from fangorn.entmoot.domain.models.script_job import ScriptJobPayload
from fangorn.entmoot.infrastructure.clients.event_store import ValkeyEventStore
from fangorn.entmoot.infrastructure.clients.valkey import ValkeyClient
from fangorn.entmoot.infrastructure.llm import LLMModelFactory, LLMNotConfiguredError
from fangorn.entmoot.infrastructure.sandbox.sdk_version import SANDBOX_SDK_VERSION
from fangorn.entmoot.infrastructure.sandbox.session_execution_log import (
    SessionExecutionLog,
)
from fangorn.entmoot.infrastructure.sandbox.session_namespace import (
    SessionNamespaceStore,
)
from fangorn.entmoot.utils import nanoid
from fangorn.heartwood import RequestContext
from fangorn.heartwood.enums import MessageRole
from fangorn.heartwood.exceptions import FangornError
from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp.http_auth_middleware import set_request_context
from fangorn.heartwood.models import Message
from fangorn.heartwood.models.delegation import (
    SCHEDULED_EXECUTION_SCOPES,
    SCHEDULED_EXECUTION_SERVICE_SCOPE,
    SCHEDULER_DELEGATE_ID,
    DelegatedRequestContext,
)
from fangorn.heartwood.observability.log_context import get_trace_context
from fangorn.heartwood.streaming import ActivityPublisher
from fangorn.heartwood.streaming.events import (
    ErrorEvent,
    ResponseEndEvent,
    ScheduledExecutionCompletedEvent,
    ScheduledExecutionStartedEvent,
)

if TYPE_CHECKING:
    from fangorn.entmoot.application.cancellation import CancellationToken

CONSUMER_GROUP = "entmoot-workers"
_RETIRED_JOB_TYPES: dict[str, str] = {
    "plan": (
        "Legacy plan execution is not supported after the flat-script cutover. "
        "Recreate the plan as a script and submit it again."
    ),
    "capability": (
        "Capability builds are no longer their own execution mode. Ask the chat "
        "agent to build the capability and it will run the same pipeline."
    ),
    "continuation": (
        "Suspended builds are no longer resumed by the platform. Ask the chat "
        "agent to build the capability again."
    ),
}

AUTOCLAIM_INTERVAL = 60  # seconds
# Milliseconds a message must sit idle before a peer reclaims it. This is the
# CRASH-DETECTION window, NOT a job-duration ceiling: the ExecutionLease makes
# reclaiming a *healthy* long job harmless (the peer fails to acquire the live
# lease and skips), so this is kept comfortably BELOW the job timeout to get
# fast takeover of a genuinely dead worker's job. (Before the lease this had to
# exceed job duration to avoid double-runs — that constraint is now the lease's
# job, and inverting it here is what makes crash recovery quick.)
AUTOCLAIM_MIN_IDLE = 300_000
MAX_DELIVERY_COUNT = 3  # dead-letter after this many failed deliveries

# A scheduled run can fail two ways, and they warrant different backstops. A
# TRANSIENT failure (an upstream API blip, a timeout) may succeed next tick, so
# it only counts toward the K-consecutive threshold. A PERMANENT failure — the
# referenced server or tool no longer resolves (renamed, removed, migrated to
# another server) — can NEVER succeed on retry, so it suspends on the first
# occurrence rather than churning K times first. These patterns match the tool
# gateway's "does not resolve" errors (a 404 on the server, a tool missing from
# the server it names, "no such server/tool") as they surface in the run's
# error message; they deliberately do NOT match generic "<dataset> not found"
# data errors, which are a per-run condition, not a dead reference.
_PERMANENT_TOOL_FAILURE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"returned\s+404", re.IGNORECASE),
    re.compile(r"not found on server", re.IGNORECASE),
    re.compile(r"\bserver\b[^.]*\bnot found\b", re.IGNORECASE),
    re.compile(r"\bno such (?:server|tool)\b", re.IGNORECASE),
    re.compile(r"sdk tool not found", re.IGNORECASE),
)


def is_permanent_tool_failure(error_msg: str | None) -> bool:
    """Whether ``error_msg`` names a tool/server that no longer resolves.

    A permanent failure is the strongest auto-suspend signal: a scheduled plan
    pointing at a renamed/removed/migrated tool fails identically on every fire,
    so there is no point waiting for K consecutive failures — one is proof. A
    transient error (returns False here) is only counted toward the threshold.

    Args:
        error_msg: The finalized run's error message, or None on success.

    Returns:
        True when the message matches a "server/tool does not resolve" pattern.
    """
    if not error_msg:
        return False
    return any(p.search(error_msg) for p in _PERMANENT_TOOL_FAILURE_PATTERNS)


def validate_autoclaim_timings(config: "EntmootConfig") -> None:
    """Assert autoclaim reclaim timing is consistent with job timeouts.

    With the ownership lease, min-idle is a crash-detection window and should
    sit below the hard job ceiling so a dead worker's job is retried promptly
    rather than after the full job lifetime. Fails fast at startup.

    Raises:
        ValueError: if the reclaim window is not below the job ceiling.
    """
    min_idle_s = AUTOCLAIM_MIN_IDLE / 1000
    job_ceiling_s = config.worker_job_timeout
    if min_idle_s >= job_ceiling_s:
        raise ValueError(
            f"AUTOCLAIM_MIN_IDLE ({min_idle_s}s) should be below the hard job "
            f"ceiling ({job_ceiling_s}s) so a crashed worker's job is reclaimed "
            f"promptly. The ExecutionLease already prevents a healthy long job "
            f"from being double-run, so min-idle no longer needs to exceed job "
            f"duration."
        )


@dataclass
class JobScope:
    """Yielded by _job_execution_scope — provides resolved context and span.

    ``context`` is None until the job has one. A scheduled run resolves its
    identity from Warden *inside* the scope, so the span and the log fields are
    already in place for that call and its failure path.
    """

    context: RequestContext | None
    span: trace.Span
    execution_id: str

    def bind_context(self, context: RequestContext) -> None:
        """Adopt a context resolved after the scope opened."""
        self.context = context
        set_request_context(context)


class WorkerLoop:
    """Consumes jobs from Valkey Stream and executes agents.

    Args:
        valkey_client: Valkey client for job queue and state.
        agent_store: Postgres store for writing execution records.
        xylem_client: Tool gateway client.
        config: Entmoot configuration.
        consumer_name: Unique name for this consumer instance.
    """

    def __init__(
        self,
        valkey_client: ValkeyClient,
        agent_store: IAgentStore,
        xylem_client: object,
        config: EntmootConfig,
        consumer_name: str = "worker-0",
        session_store: object | None = None,
        warden_http: httpx.AsyncClient | None = None,
        warden_client: object | None = None,
        offload_storage: object | None = None,
        script_store: object | None = None,
        alert_store: object | None = None,
        llm_settings_store: ILLMSettingsStore | None = None,
        agent_context: IAgentContextProvider | None = None,
        tool_policy: IToolPolicy | None = None,
    ) -> None:
        self._valkey = valkey_client
        self._store = agent_store
        self._xylem = xylem_client
        self._config = config
        # Scripts and the monitors their runs declare live in this service's
        # schema, so a script job reads its own row and stamps its own run
        # telemetry instead of paying an HTTP hop to xylem before it can start.
        #
        # Typed Optional only so non-script composition roots (the one-shot
        # tests that never enqueue a script job) need not build a pool.
        # A script job REQUIRES them: there is no HTTP fallback, because xylem no
        # longer serves /scripts at all — a fallback would 404 by construction.
        self._script_store = script_store
        self._alert_store = alert_store
        self._llm_settings_store = llm_settings_store
        self._agent_context = agent_context
        # Platform tool controls, enforced at every sandbox invoker this worker's
        # executors build. None (tests) applies none.
        self._tool_policy = tool_policy
        # Composition root owns the concrete model-provider adapter; executors
        # receive it through the ILLMModelFactory port. Passing the settings
        # store lets the openai_compatible adapter pick up an admin-stored
        # gateway override (LLMSettings.openai_gateway) without a worker
        # restart.
        self._llm_model_factory = LLMModelFactory(
            config, settings_store=llm_settings_store
        )
        # Surface a misconfigured LLM gateway once at worker startup.
        self._llm_model_factory.log_startup_warnings()
        self._consumer = consumer_name
        self._shutdown = False
        self._tracer = trace.get_tracer(__name__)
        self._session_store = session_store
        # Durable storage for context-offloaded payloads. Owned
        # by the composition root (worker_main constructs + initializes it);
        # threaded to chat executors so offload references resolve across
        # worker replicas and restarts. Optional: when None, chat falls back
        # to the strands facade's in-memory offloader.
        self._offload_storage = offload_storage
        # Cross-turn persistence of the chat sandbox namespace. Valkey-
        # backed so ANY replica serving a session's next turn rehydrates the
        # lead agent's user variables (no session→replica affinity) and reuse
        # survives restarts. The store carries the state, not the executor —
        # CHAT executors are per-job and not cached. Best-effort; disabled via
        # config.
        self._session_namespace_store: SessionNamespaceStore | None = None
        if config.chat_persist_session_namespace:
            self._session_namespace_store = SessionNamespaceStore(
                valkey=self._valkey,
                ttl_s=int(config.chat_session_namespace_ttl_s),
                max_bytes=config.chat_session_namespace_max_bytes,
            )
        # Per-session execution-id log for session-scoped artifact lineage. Rides
        # the same Valkey client + session TTL as the namespace store, but is a
        # separate, tiny record (id strings only) so provenance never depends on
        # the namespace slice's best-effort size/empty skip. Always built when
        # Valkey is available — it is cheap and correctness-relevant.
        self._session_execution_log: SessionExecutionLog | None = None
        if self._valkey is not None:
            self._session_execution_log = SessionExecutionLog(
                valkey=self._valkey,
                ttl_s=int(config.chat_session_namespace_ttl_s),
            )
        # Browser replies to ui.snapshot(), posted to the API and read here.
        self._map_snapshots: MapSnapshotInbox | None = (
            MapSnapshotInbox(
                self._valkey,
                ttl_s=config.map_snapshot_ttl_s,
                error_grace_s=config.map_snapshot_error_grace_s,
                wait_s=config.map_snapshot_wait_s,
            )
            if self._valkey is not None
            else None
        )
        # Set of stream msg_ids this consumer is actively processing.
        self._in_flight_msgs: set[str] = set()
        self._semaphore = asyncio.Semaphore(config.worker_concurrency)
        self._job_tasks: set[asyncio.Task] = set()
        # Lazily built in _local_tool_handler; stateless apart from the
        # stores it wraps, so one instance serves every job.
        self._local_tools: object | None = None
        self._warden_http = warden_http
        self._warden_client = warden_client
        # Cached service-scoped execution token used to authenticate the
        # worker's own calls to Warden (delegated-context resolution). The
        # worker acts as a trusted service, not as any single user, so it
        # mints a ``service``-scoped token via client credentials and reuses
        # it until shortly before expiry.
        self._service_token: str | None = None
        self._service_token_acquired_at: float = 0.0
        # Ownership leases for executions this consumer is actively running,
        # keyed by execution_id. Distinct from _in_flight_msgs (stream msg_ids,
        # same-consumer autoclaim dedup): the lease is the CROSS-consumer
        # exclusion that stops a peer re-running a still-live job.
        self._leases: dict[str, ExecutionLease] = {}

    @asynccontextmanager
    async def _job_execution_scope(
        self,
        *,
        execution_id: str,
        job_type: str,
        traceparent: str,
        workspace_id: str,
        context: RequestContext | None = None,
        span_attributes: dict[str, str] | None = None,
    ) -> AsyncIterator[JobScope]:
        """Unified context for all job execution paths.

        Handles OTEL span creation with traceparent linkage, RequestContext
        set/unset with guaranteed cleanup, and structured log correlation.

        ``workspace_id`` is taken separately from ``context`` so a scheduled run
        can open its scope BEFORE it has an identity: resolving that identity is
        an authorized call to Warden that can fail, and both halves of that story
        — the deny and the retirement it triggers — belong in one trace. Such a
        caller passes no context and calls ``JobScope.bind_context`` once Warden
        answers.
        """
        parent_ctx = (
            propagate.extract({"traceparent": traceparent}) if traceparent else None
        )
        attrs: dict[str, str] = {
            "fangorn.execution_id": execution_id,
            "fangorn.workspace_id": workspace_id,
            "fangorn.job_type": job_type,
        }
        if span_attributes:
            attrs.update(span_attributes)

        with self._tracer.start_as_current_span(
            f"entmoot.worker.{job_type}", context=parent_ctx, attributes=attrs
        ) as span:
            if context is not None:
                set_request_context(context)
            try:
                trace_ctx = get_trace_context()
                log_fields: dict[str, str] = {
                    "execution_id": execution_id,
                    "workspace_id": workspace_id,
                    "job_type": job_type,
                }
                if trace_ctx:
                    log_fields.update(trace_ctx)
                with logger.contextualize(**log_fields):
                    yield JobScope(
                        context=context, span=span, execution_id=execution_id
                    )
            finally:
                set_request_context(None)

    @staticmethod
    def _extract_error_code(exc: BaseException) -> str | None:
        """Extract structured error code from a FangornError, if present."""
        if isinstance(exc, FangornError) and exc.error_code:
            return (
                exc.error_code.value
                if hasattr(exc.error_code, "value")
                else str(exc.error_code)
            )
        return None

    async def _handle_scheduled_failure(
        self,
        *,
        workspace_id: str,
        script_id: str,
        execution_id: str,
        error_msg: str,
        activity: ActivityPublisher | None,
    ) -> None:
        """Feed a failed scheduled run into the auto-suspend backstop.

        Classifies the failure (permanent vs transient), records it against the
        script's consecutive-failure counter, and — only on the tick the schedule
        transitions into suspension — surfaces it: a WARNING log and, when the
        run has an activity stream, an ``ErrorEvent`` that reaches the UI's
        notification pipeline. A permanent failure (a referenced server/tool that
        no longer resolves) suspends immediately; a transient one only after the
        configured K consecutive failures.

        Bookkeeping is best-effort: a counter write that fails must not fail an
        already-finalized run, so a store error is logged and swallowed (the next
        failed run retries the count).

        Args:
            workspace_id: Owning workspace.
            script_id: Script whose scheduled run failed.
            execution_id: The failed run, used as the event's response id.
            error_msg: The run's error message (drives classification + reason).
            activity: The run's activity publisher, or None if it has no stream.
        """
        permanent = is_permanent_tool_failure(error_msg)
        threshold = 1 if permanent else self._config.schedule_suspend_threshold
        if permanent:
            reason = (
                "Auto-suspended: a referenced tool or server no longer resolves "
                "(permanent failure), so every scheduled run fails identically. "
                f"Last error: {error_msg[:200]}"
            )
        else:
            reason = (
                f"Auto-suspended after {threshold} consecutive failed scheduled "
                f"runs. Last error: {error_msg[:200]}"
            )
        try:
            suspended = await self._script_store.record_scheduled_failure(
                workspace_id,
                script_id,
                threshold=threshold,
                reason=reason,
                permanent=permanent,
            )
        except Exception as e:
            logger.warning(
                "Failed to record scheduled failure for auto-suspend",
                script_id=script_id,
                error=str(e),
            )
            return

        if not suspended:
            return

        # Surfaced, not silent: the schedule is now disabled with a stamped reason
        # (an inspectable plan status), logged at WARNING per script, and — when
        # the run has an activity stream — announced as an ErrorEvent so it
        # reaches the UI's notification pipeline.
        logger.warning(
            "Scheduled script AUTO-SUSPENDED",
            script_id=script_id,
            workspace_id=workspace_id,
            permanent=permanent,
            threshold=threshold,
            last_error=error_msg,
        )
        if activity:
            await activity.publish(
                ErrorEvent(
                    response_id=execution_id,
                    error_type="ScheduleAutoSuspended",
                    message=reason,
                    error_code="SCHEDULE_AUTO_SUSPENDED",
                    details={
                        "script_id": script_id,
                        "workspace_id": workspace_id,
                        "permanent": permanent,
                    },
                )
            )

    async def start(self) -> None:
        """Run the worker loop until shutdown signal."""
        # Fail fast at pod boot if the coordination timings are inconsistent,
        # rather than silently misbehaving under load (a lease that lapses
        # under a live owner reintroduces the duplicate-execution race).
        validate_lease_timings()
        validate_autoclaim_timings(self._config)

        await self._valkey.ensure_consumer_group(JOB_STREAM, CONSUMER_GROUP)

        # On startup: purge stale consumers and ACK their stuck messages.
        # This prevents message delivery to dead consumers and clears backlogs
        # left by previous worker pods (deploys, crashes, scaling events).
        await self._purge_stale_consumers()

        autoclaim_task = asyncio.create_task(self._autoclaim_loop())

        logger.info(
            f"Worker {self._consumer} started, "
            f"concurrency={self._config.worker_concurrency}, "
            f"consuming from {JOB_STREAM}"
        )

        try:
            while not self._shutdown:
                await self._poll_and_process()
        except asyncio.CancelledError:
            pass
        finally:
            if self._job_tasks:
                logger.info(
                    f"Worker {self._consumer} draining "
                    f"{len(self._job_tasks)} in-flight jobs..."
                )
                await asyncio.gather(*self._job_tasks, return_exceptions=True)
            autoclaim_task.cancel()
            try:
                await autoclaim_task
            except asyncio.CancelledError:
                pass
            logger.info(f"Worker {self._consumer} stopped")

    def request_shutdown(self) -> None:
        """Signal the worker loop to stop polling. In-flight jobs are drained."""
        self._shutdown = True

    async def aclose(self) -> None:
        """Release resources the worker owns beyond the drain in ``start``."""
        await self._llm_model_factory.aclose()

    @staticmethod
    async def _race_executor_with_cancellation(
        executor_coro: Coroutine[Any, Any, None],
        cancellation_token: CancellationToken | None,
        timeout: float,
    ) -> bool:
        """Run the executor racing the durable cancellation signal.

        The executor coroutine and ``cancellation_token.wait()`` (a bounded
        poll of the durable ``cancel:{execution_id}`` key) run as sibling
        tasks under the existing job timeout. Whichever finishes first wins:

        - Executor wins: the waiter is cancelled and awaited; executor
          exceptions propagate unchanged.
        - Cancellation wins: the executor task is cancelled and awaited
          BEFORE finalization, so no content/tool events can be published
          after the terminal event. Task cancellation propagates through
          chat's ``asyncio.gather`` to spawned workers. The expected
          ``CancelledError`` is absorbed — cancellation is not an
          execution error.
        - Job timeout: both tasks are cancelled and awaited, then
          ``asyncio.TimeoutError`` is raised (same contract as the previous
          ``asyncio.wait_for`` call).

        Args:
            executor_coro: The ``executor.run(request, buffer)`` coroutine.
            cancellation_token: The execution's cancellation token; when
                None the executor runs under a plain ``wait_for``.
            timeout: Hard job timeout in seconds.

        Returns:
            True when cancellation interrupted the executor, False when the
            executor finished on its own.

        Raises:
            asyncio.TimeoutError: When the job timeout expires first.
            Exception: Whatever the executor itself raised.
        """
        if cancellation_token is None:
            await asyncio.wait_for(executor_coro, timeout=timeout)
            return False

        executor_task = asyncio.create_task(executor_coro)
        waiter_task = asyncio.create_task(cancellation_token.wait())
        try:
            done, _ = await asyncio.wait(
                {executor_task, waiter_task},
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                raise asyncio.TimeoutError
            if executor_task in done:
                # Executor finished (or raised) first — propagate its result.
                executor_task.result()
                return False
            # Cancellation won: stop the executor and wait for it to unwind
            # before the caller finalizes, so nothing publishes afterwards.
            executor_task.cancel()
            try:
                await executor_task
            except asyncio.CancelledError:  # nosec B110
                pass  # Expected — not an execution error.
            except Exception as e:  # noqa: BLE001 — cancellation still wins
                logger.warning(
                    f"Executor raised while unwinding from cancellation: {e}"
                )
            return True
        finally:
            for task in (executor_task, waiter_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(executor_task, waiter_task, return_exceptions=True)

    @staticmethod
    async def _finalize(
        lifecycle: ExecutionLifecycle,
        buffer: EventBuffer,
        response_id: str,
        error_msg: str | None,
        *,
        error_code: str | None = None,
        duration_ms: int = 0,
        tool_call_count: int = 0,
        output_summary: str = "",
        token_usage: dict[str, Any] | None = None,
        output_refs: list[dict[str, Any]] | None = None,
        was_cancelled: bool | None = None,
    ) -> None:
        """Write terminal status, emit fallback event, clean up token.

        ``was_cancelled`` is the executor-race interruption signal (chat/agent
        path only): True = interrupted, False = finished on its own, None =
        this path doesn't race (script) so defer to the cancel key.

        ``output_refs`` (script runs) is the list of datasets the run produced,
        harvested by the executor — persisted onto the completed hash so
        ``GET /status`` can hand them back once the event buffer TTLs out.
        """
        cancelled = await lifecycle.is_cancelled()
        # Stamp the cancel message only when a cancel key is set AND the turn
        # did not finish uninterrupted — the SAME predicate as resolve_final
        # (the two must agree). A turn only counts as finished if it produced a
        # real response_end on a racing path; the executor breaking on its OWN
        # cancel check (was_cancelled=False, no terminal) is still a cancel.
        finished_uninterrupted = buffer.saw_response_end and was_cancelled is not None
        if cancelled and not finished_uninterrupted:
            error_msg = "Execution cancelled by user"

        await lifecycle.resolve_final(
            error_msg,
            error_code=error_code,
            duration_ms=duration_ms,
            tool_call_count=tool_call_count,
            output_summary=output_summary,
            token_usage=token_usage,
            output_refs=output_refs,
            was_cancelled=was_cancelled,
            saw_response_end=buffer.saw_response_end,
            announce=None
            if buffer.saw_response_end
            else _terminal_event(
                buffer,
                response_id,
                error_msg=error_msg,
                error_code=error_code,
                duration_ms=duration_ms,
            ),
        )
        await lifecycle.cleanup()

    async def _ensure_and_start(
        self,
        execution_id: str,
        execution_type: str,
    ) -> ExecutionLifecycle | None:
        """Hydrate lifecycle from hash and transition to RUNNING.

        Returns None if the execution was already started or terminal,
        indicating the caller should skip processing.
        """
        # Cross-consumer ownership gate. XAUTOCLAIM can redeliver a healthy
        # long-running job to a peer consumer; without this a peer would
        # re-run the whole agent loop (duplicate artifacts + duplicate-key
        # crash on flush). The lease is the exclusion ExecutionStatus can't
        # provide: start() is idempotent on RUNNING for genuine crash
        # recovery, but can't tell a dead owner from a live-but-slow one.
        # A live owner keeps renewing the lease, so a peer's acquire() fails.
        lease = ExecutionLease(self._valkey, execution_id, self._consumer)
        if not await lease.acquire():
            logger.info(
                f"{execution_type.title()} job {execution_id} skipped: "
                f"lease held by another consumer (still running elsewhere)"
            )
            return None
        self._leases[execution_id] = lease
        lease.start_heartbeat()

        lifecycle = await ExecutionLifecycle.from_hash(
            self._valkey,
            execution_id,
        )
        if not await lifecycle.start():
            if lifecycle.status == ExecutionStatus.CANCELLING:
                error_msg = "Execution cancelled by user"
                buffer = EventBuffer(store=ValkeyEventStore(self._valkey))
                await lifecycle.resolve_final(
                    error_msg,
                    announce=_terminal_event(
                        buffer,
                        lifecycle.response_id or execution_id,
                        error_msg=error_msg,
                        error_code=None,
                        duration_ms=0,
                    ),
                )
                await lifecycle.cleanup()
            logger.info(
                f"{execution_type.title()} job {execution_id} skipped: "
                f"already {lifecycle.status.value}"
            )
            # Nothing will run under this lease — drop it so a legitimate
            await self._release_lease(execution_id)
            return None
        return lifecycle

    async def _fail_lifecycle(
        self, execution_id: str, reason: str, execution_type: str
    ) -> None:
        """Transition a QUEUED lifecycle to FAILED on early-exit paths.

        Used when context resolution fails before _ensure_and_start is
        reached. Without this, the lifecycle hash created by
        create_and_enqueue stays QUEUED until TTL expiry. Like every terminal
        write, its ``response_end`` is stored before the FAILED status.
        """
        try:
            lc = await ExecutionLifecycle.from_hash(
                self._valkey,
                execution_id,
            )
            if lc.is_terminal:
                return
            await lc.resolve_final(
                reason[:500],
                announce=_terminal_event(
                    EventBuffer(store=ValkeyEventStore(self._valkey)),
                    execution_id,
                    error_msg=reason[:500],
                    error_code=None,
                    duration_ms=0,
                ),
            )
            logger.warning(
                f"{execution_type.title()} job {execution_id} failed before start: "
                f"{reason}"
            )
        except Exception as e:
            logger.warning(
                f"Could not fail {execution_type} lifecycle {execution_id}: {e}"
            )

    async def _poll_and_process(self) -> None:
        """Claim one message and dispatch as a concurrent task.

        Acquires a semaphore slot before polling — when all slots are
        occupied this pod stops issuing XREADGROUP, allowing other
        consumers to claim messages (backpressure/fairness).
        """
        await self._semaphore.acquire()

        try:
            messages = await self._valkey.xreadgroup(
                group=CONSUMER_GROUP,
                consumer=self._consumer,
                stream=JOB_STREAM,
                count=1,
                block=1000,
            )
        except Exception as e:
            logger.error(f"Worker {self._consumer} XREADGROUP failed: {e}")
            self._semaphore.release()
            await asyncio.sleep(1)
            return

        if not messages:
            self._semaphore.release()
            return

        for _, entries in messages:
            for msg_id, fields in entries:
                task = asyncio.create_task(self._run_and_release(msg_id, fields))
                self._job_tasks.add(task)
                task.add_done_callback(self._job_tasks.discard)

    async def _run_and_release(self, msg_id: str, fields: dict[str, str]) -> None:
        """Execute a job and release the semaphore slot on completion."""
        try:
            await self._process_job(msg_id, fields)
        except Exception as e:
            logger.exception(
                f"Worker {self._consumer} unhandled error in job {msg_id}: {e}"
            )
        finally:
            # Drop any ownership lease this job acquired — always, even on
            # crash/timeout — so the execution stops being "owned" the moment
            # this worker is done with it. execution_id lives on the stream
            # fields for every job type.
            execution_id = fields.get("execution_id")
            if execution_id:
                await self._release_lease(execution_id)
            self._semaphore.release()

    async def _release_lease(self, execution_id: str) -> None:
        """Stop the heartbeat and release the lease for an execution, if held."""
        lease = self._leases.pop(execution_id, None)
        if lease is not None:
            try:
                await lease.release()
            except Exception as e:
                logger.warning(
                    f"Worker {self._consumer} failed to release lease "
                    f"for {execution_id}: {e}"
                )

    async def _process_job(self, msg_id: str, fields: dict[str, str]) -> None:
        """Execute a single job — routes to agent or script.

        Deduplicates against ``_in_flight_msgs`` so XAUTOCLAIM reclaiming
        a long-running job back to this same consumer doesn't trigger a
        second dispatch for it.
        """
        if msg_id in self._in_flight_msgs:
            logger.info(f"Worker {self._consumer} skipping in-flight message {msg_id}")
            return

        self._in_flight_msgs.add(msg_id)
        try:
            job_type = fields.get("job_type", "agent")
            payload_json = fields.get("payload", "")
            if job_type in _RETIRED_JOB_TYPES:
                await self._reject_retired_job_type(msg_id, job_type, fields)
                return
            if job_type == "script":
                await self._process_script_job(msg_id, fields, payload_json)
                return
            if job_type == "model_build":
                await self._process_model_build_job(msg_id, fields, payload_json)
                return
            if job_type == ROLLBACK_EXECUTION_TYPE:
                await self._process_capability_rollback_job(
                    msg_id, fields, payload_json
                )
                return
            await self._process_agent_job(msg_id, fields, payload_json)
        finally:
            self._in_flight_msgs.discard(msg_id)

    async def _process_script_job(
        self, msg_id: str, fields: dict[str, str], payload_json: str
    ) -> None:
        execution_id = fields.get("execution_id", "unknown")
        logger.info(f"Worker {self._consumer} processing script job {execution_id}")

        try:
            payload = ScriptJobPayload.model_validate_json(payload_json)
        except Exception as e:
            logger.error(f"Worker: invalid script payload for {execution_id}: {e}")
            await self._fail_lifecycle(
                execution_id, f"Invalid script payload: {e}", "script"
            )
            await self._valkey.xack(JOB_STREAM, CONSUMER_GROUP, msg_id)
            return

        delegated_ctx_json = fields.get("delegated_context", "")

        # The scope opens BEFORE the identity is resolved. A scheduled run asks
        # Warden to mint its token, and that call can be refused (owner lost
        # access, workspace archived) — the deny and the auto-suspend it triggers
        # are two halves of one story, so both belong under this span with the
        # ids bound for logging.
        async with self._job_execution_scope(
            execution_id=execution_id,
            job_type="script",
            traceparent=payload.traceparent,
            workspace_id=payload.workspace_id,
        ) as scope:
            if delegated_ctx_json:
                context = await self._resolve_delegated_context(
                    execution_id,
                    delegated_ctx_json,
                    script_id=payload.script_id,
                    workspace_id=payload.workspace_id,
                    user_id=payload.user_id,
                )
                if context is None:
                    # Resolution fails every tick once authority is gone, so feed
                    # auto-suspend to take the dead schedule out of the scan set
                    # instead of failing forever.
                    await self._fail_lifecycle(
                        execution_id,
                        "Delegated context resolution failed",
                        "script",
                    )
                    await self._handle_scheduled_failure(
                        workspace_id=payload.workspace_id,
                        script_id=payload.script_id,
                        execution_id=execution_id,
                        error_msg=(
                            "Delegated context resolution failed: the "
                            "schedule's owner no longer has access to the "
                            "workspace, or the workspace was archived."
                        ),
                        activity=None,
                    )
                    await self._valkey.xack(JOB_STREAM, CONSUMER_GROUP, msg_id)
                    return
            else:
                try:
                    context = payload.get_request_context()
                    context = await self._resolve_auth_token(context, fields)
                except Exception as e:
                    logger.error(
                        f"Script job {execution_id}: invalid request_context: {e}"
                    )
                    await self._fail_lifecycle(
                        execution_id, f"Invalid request_context: {e}", "script"
                    )
                    await self._valkey.xack(JOB_STREAM, CONSUMER_GROUP, msg_id)
                    return

            scope.bind_context(context)
            is_scheduled = bool(delegated_ctx_json)
            activity: ActivityPublisher | None = None
            start_time = time.perf_counter()

            lifecycle = await self._ensure_and_start(execution_id, "script")
            if not lifecycle:
                await self._valkey.xack(JOB_STREAM, CONSUMER_GROUP, msg_id)
                return

            if is_scheduled:
                activity = ActivityPublisher(
                    store=ValkeyEventStore(self._valkey),
                    workspace_id=context.workspace_id,
                )
                await activity.publish(
                    ScheduledExecutionStartedEvent(
                        response_id=payload.execution_id,
                        execution_type="script",
                        source_id=payload.script_id,
                        workspace_id=context.workspace_id,
                    )
                )

            try:
                # Local read. This was a GET to xylem on EVERY run — a
                # synchronous network hop before a job could begin, plus a
                # failure mode (xylem unreachable) that had nothing to do with
                # the script. The row is in this service's schema now.
                script = await self._script_store.get(
                    context.workspace_id, payload.script_id
                )
                if script is None:
                    raise ValueError(f"Script {payload.script_id} not found")
            except Exception as e:
                logger.error(
                    f"Script job {execution_id}: failed to fetch script "
                    f"{payload.script_id}: {e}"
                )
                error_code = self._extract_error_code(e)
                await lifecycle.resolve_final(
                    str(e)[:500],
                    error_code=error_code,
                    announce=_terminal_event(
                        EventBuffer(store=ValkeyEventStore(self._valkey)),
                        execution_id,
                        error_msg=str(e)[:500],
                        error_code=error_code,
                        duration_ms=int((time.perf_counter() - start_time) * 1000),
                        error_type=type(e).__name__,
                    ),
                )
                # A scheduled run already emitted a Started event above; emit the
                # matching terminal event so the activity stream isn't left with a
                # scheduled run stuck "running" (e.g. script deleted between
                # scheduler discovery and worker pickup).
                if activity:
                    duration_ms = int((time.perf_counter() - start_time) * 1000)
                    await activity.publish(
                        ScheduledExecutionCompletedEvent(
                            response_id=payload.execution_id,
                            execution_type="script",
                            source_id=payload.script_id,
                            status="failed",
                            duration_ms=duration_ms,
                        )
                    )
                await self._valkey.xack(JOB_STREAM, CONSUMER_GROUP, msg_id)
                return

            executor_mode = ExecutionMode.SCRIPT
            persistence = EventPersistence(
                agent_store=self._store,
                session_store=self._session_store,
                user_id=context.principal_id,
                workspace_id=context.workspace_id,
                execution_mode=executor_mode.value,
                script_id=payload.script_id,
            )
            buffer = EventBuffer(
                store=ValkeyEventStore(self._valkey),
                persistence=persistence.handle,
            )
            request = ScriptExecutionRequest(
                context=context,
                execution_id=payload.execution_id,
                script=script,
                parameter_overrides=payload.parameter_overrides,
                execution_timeout=self._config.execution_timeout,
                cancellation_token=lifecycle.cancellation_token,
            )

            await buffer.initialize(request)

            job_timeout = self._config.worker_job_timeout
            error_msg: str | None = None
            error_code: str | None = None
            # Per-job executor with its own thread pool (not cached/shared) so
            # concurrent script jobs run in parallel and a hung script can't wedge
            # the worker; closed in the finally below.
            executor = self._create_executor(executor_mode)
            try:
                await asyncio.wait_for(
                    executor.run(request, buffer),
                    timeout=job_timeout,
                )
            except asyncio.TimeoutError:
                error_msg = f"Script execution timed out after {job_timeout}s"
                error_code = "TIMEOUT"
                logger.error(f"Script job {execution_id} {error_msg}")
            except Exception as e:
                error_msg = str(e)
                error_code = self._extract_error_code(e)
                logger.exception(f"Script job {execution_id} failed: {e}")
            finally:
                # Release the per-job thread pool (a hung script's thread is
                # abandoned, not awaited — shutdown(wait=False)).
                executor.close()
                # A failed run must not be recorded completed. is_failure_status
                # covers failed/error — matching the ExecutionRecord mapping in
                # persistence. A run with no raised exception can still be a
                # failure if the executor reported a failing terminal status
                # (e.g. the script body raised and the executor caught it into a
                # failed ResponseEndEvent), so promote that into error_msg.
                if error_msg is None and is_failure_status(persistence.terminal_status):
                    error_msg = persistence.terminal_metadata.get(
                        "error", "Execution failed"
                    )

                # A FAILING script must be findable. Everything else about a
                # failed run is per-execution: the record, the events, the
                # terminal metadata. None of it is keyed by script_id, so "is
                # script X failing every night?" was unanswerable without knowing
                # which execution to look at — and nobody watches a 3am cron. Log
                # at WARNING with the script id, its schedule state and the error
                # so the failure is greppable/alertable per script.
                #
                # This MUST be gated on error_msg — a successful run
                # (error_msg is None, terminal_status "completed") is not a
                # failure. Logging it here as FAILED made every clean scheduled
                # run emit a bogus "Script run FAILED" warning and a failed
                # ScheduledExecutionCompletedEvent, so the UI showed working
                # monitors as failing on every tick.
                if error_msg is not None:
                    logger.warning(
                        "Script run FAILED",
                        script_id=payload.script_id,
                        execution_id=payload.execution_id,
                        scheduled=bool(delegated_ctx_json),
                        error=error_msg,
                    )

                if error_msg is None:
                    # A script now declares its own monitoring state DURING the run
                    # (alerts.alarm/ok in its body), so there is no post-run alert
                    # evaluation step: the monitor is already recorded by the time
                    # we get here. Just stamp the script's last run for the UI.
                    #
                    # Local write, so no service token is needed. The HTTP path
                    # required one purely to authenticate back to xylem, which
                    # meant a token-mint failure silently skipped the stamp and
                    # left the viewport showing a stale "last run".
                    await self._script_store.mark_run(
                        context.workspace_id,
                        payload.script_id,
                        payload.execution_id,
                    )
                elif is_scheduled and self._script_store is not None:
                    # A failed SCHEDULED run feeds the auto-suspend backstop.
                    # Manual runs are excluded on purpose: a human is watching one
                    # and can fix or delete the plan, whereas the pathology this
                    # guards is the unattended 3am cron that fails forever on a
                    # renamed/removed tool, churning workers and emitting a daily
                    # ErrorEvent nobody sees.
                    await self._handle_scheduled_failure(
                        workspace_id=context.workspace_id,
                        script_id=payload.script_id,
                        execution_id=payload.execution_id,
                        error_msg=error_msg,
                        activity=activity,
                    )
                # One wall-clock for this run, used by BOTH the activity event and
                # the lifecycle hash below. Without passing it to _finalize the
                # hash took the duration_ms=0 default, so GET /executions/{id}
                # /status (and scripts.invoke's ScriptRunResult, and the viewport's
                # run detail) reported "0ms" while the execution RECORD — built
                # from the terminal event metadata — had the real duration.
                duration_ms = int((time.perf_counter() - start_time) * 1000)
                if activity:
                    terminal_status = "completed" if error_msg is None else "failed"
                    if error_msg and "timed out" in error_msg:
                        terminal_status = "timed_out"
                    await activity.publish(
                        ScheduledExecutionCompletedEvent(
                            response_id=payload.execution_id,
                            execution_type="script",
                            source_id=payload.script_id,
                            status=terminal_status,
                            duration_ms=duration_ms,
                        )
                    )
                # The executor harvested the datasets this run produced onto the
                # terminal event metadata (output_refs). Thread them onto the
                # completed hash so scripts.invoke's ScriptRunResult can expose
                # run.output / run.outputs instead of the agent hunting the
                # produced dataset by hand (the recorded plans-as-code blocker).
                output_refs = persistence.terminal_metadata.get("output_refs")
                # Thread the script's PRINTED output through as well. The executor
                # puts it on the terminal event as ``final_content``; without
                # forwarding it here the run's own answer never reaches
                # ScriptRunResult.output_summary, so a script whose point is
                # ``print(count)`` came back with nothing to report and the caller
                # re-queried the output dataset for a value it already had. (The
                # chat path reads the same key from its terminal event; this
                # branch has its own finalize and was simply not passing it.)
                final_content = persistence.terminal_metadata.get("final_content")
                await self._finalize(
                    lifecycle,
                    buffer,
                    request.execution_id,
                    error_msg,
                    error_code=error_code,
                    output_refs=output_refs if isinstance(output_refs, list) else None,
                    output_summary=final_content
                    if isinstance(final_content, str)
                    else "",
                    duration_ms=duration_ms,
                )
                await self._valkey.xack(JOB_STREAM, CONSUMER_GROUP, msg_id)

    async def _process_model_build_job(
        self, msg_id: str, fields: dict[str, str], payload_json: str
    ) -> None:
        """Run a submitted capability build and record its result.

        The build is attributed to its own execution id rather than the turn
        that submitted it, so its roots calls carry the build's id.
        """
        execution_id = fields.get("execution_id", "unknown")
        try:
            payload = ModelBuildJobPayload.model_validate_json(payload_json)
        except Exception as e:
            # The session is unknown, so the lock is left to its TTL.
            await self._fail_lifecycle(
                execution_id, f"Invalid build payload: {e}", "model_build"
            )
            await self._valkey.xack(JOB_STREAM, CONSUMER_GROUP, msg_id)
            return

        lock = BuildSessionLock(self._valkey, payload.workspace_id, payload.session_id)
        try:
            context = await self._resolve_auth_token(
                payload.get_request_context(), fields
            )
        except Exception as e:
            await self._fail_lifecycle(
                execution_id, f"Invalid request_context: {e}", "model_build"
            )
            await lock.release(execution_id)
            await self._valkey.xack(JOB_STREAM, CONSUMER_GROUP, msg_id)
            return
        context = context.model_copy(update={"execution_id": execution_id})

        async with self._job_execution_scope(
            execution_id=execution_id,
            job_type="model_build",
            traceparent=payload.traceparent,
            workspace_id=payload.workspace_id,
            context=context,
        ):
            lifecycle = await self._ensure_and_start(execution_id, "model_build")
            if lifecycle is None:
                # A peer still running it keeps the lock; a build cancelled
                # before it started gives it up.
                current = await ExecutionLifecycle.from_hash(self._valkey, execution_id)
                if current.is_terminal:
                    await lock.release(execution_id)
                await self._valkey.xack(JOB_STREAM, CONSUMER_GROUP, msg_id)
                return

            start_time = time.perf_counter()
            runner = BuildRunner(
                self._xylem,
                train_timeout_s=self._config.automl_train_timeout_s,
                deploy_timeout_s=self._config.automl_deploy_timeout_s,
                local_tools=self._local_tool_handler(),
            )

            async def should_stop() -> bool:
                # A build reported lost while this worker still runs it is over.
                return await lifecycle.is_cancelled() or await build_has_ended(
                    self._valkey, execution_id
                )

            try:
                result = await runner.run(
                    execution_id, payload.spec, context, is_cancelled=should_stop
                )
                recorded = await record_result(
                    self._valkey,
                    lifecycle,
                    result,
                    duration_ms=int((time.perf_counter() - start_time) * 1000),
                )
                if not recorded and isinstance(result, BuildCompleted):
                    await runner.discard(result, context)
            finally:
                await lock.release(execution_id)
                await self._valkey.xack(JOB_STREAM, CONSUMER_GROUP, msg_id)

    async def _process_capability_rollback_job(
        self, msg_id: str, fields: dict[str, str], payload_json: str
    ) -> None:
        """Roll a capability back and record the new version, or why it failed.

        The result is the execution's ``output_summary`` and a failure its
        ``error``, both read by ``GET /executions/{id}/status``.
        """
        execution_id = fields.get("execution_id", "unknown")
        job_type = ROLLBACK_EXECUTION_TYPE
        try:
            payload = CapabilityRollbackJobPayload.model_validate_json(payload_json)
            context = await self._resolve_auth_token(
                payload.get_request_context(), fields
            )
        except Exception as e:
            await self._fail_lifecycle(
                execution_id, f"Invalid rollback job: {e}", job_type
            )
            await self._valkey.xack(JOB_STREAM, CONSUMER_GROUP, msg_id)
            return
        context = context.model_copy(update={"execution_id": execution_id})

        async with self._job_execution_scope(
            execution_id=execution_id,
            job_type=job_type,
            traceparent=payload.traceparent,
            workspace_id=payload.workspace_id,
            context=context,
            span_attributes={"fangorn.capability": payload.capability_name},
        ):
            try:
                lifecycle = await self._ensure_and_start(execution_id, job_type)
                if lifecycle is None:
                    return
                start_time = time.perf_counter()
                runner = CapabilityRollbackRunner(
                    self._xylem,
                    deploy_timeout_s=self._config.automl_deploy_timeout_s,
                )
                try:
                    result = await runner.run(
                        payload, context, is_cancelled=lifecycle.is_cancelled
                    )
                except CapabilityRollbackCancelled as e:
                    # Nothing was published, and the endpoint it deployed is gone.
                    logger.info(
                        f"Capability rollback {e}",
                        capability=payload.capability_name,
                        to_version=payload.to_version,
                    )
                    await lifecycle.resolve_final(
                        "Execution cancelled by user",
                        duration_ms=int((time.perf_counter() - start_time) * 1000),
                        was_cancelled=True,
                    )
                # A refusal or a failed step is a CapabilityRollbackError; any
                # other error fails the rollback the same way rather than
                # leaving it running.
                except Exception as e:  # noqa: BLE001
                    duration_ms = int((time.perf_counter() - start_time) * 1000)
                    logger.warning(
                        f"Capability rollback failed: {e}",
                        capability=payload.capability_name,
                        to_version=payload.to_version,
                        duration_ms=duration_ms,
                    )
                    await lifecycle.fail(
                        f"Rollback of {payload.capability_name} to version "
                        f"{payload.to_version} failed: {e}",
                        duration_ms=duration_ms,
                    )
                else:
                    logger.info(
                        "Capability rollback completed",
                        result=result.model_dump(mode="json"),
                    )
                    # The execution keeps 500 characters of summary, which a whole
                    # evaluation can pass; ListCapabilityVersions carries it.
                    await lifecycle.complete(
                        duration_ms=result.duration_ms,
                        output_summary=result.model_dump_json(exclude={"evaluation"}),
                    )
                await lifecycle.cleanup()
            finally:
                await self._valkey.xack(JOB_STREAM, CONSUMER_GROUP, msg_id)

    async def _reject_retired_job_type(
        self, msg_id: str, job_type: str, fields: dict[str, str]
    ) -> None:
        """Fail a job whose runtime no longer exists, instead of misrouting it.

        During a rolling deployment the stream can still hold an entry enqueued
        by the previous version. Falling through to the agent handler would fail
        payload validation and ACK without failing the lifecycle, leaving the
        execution QUEUED forever — so each retired type gets an actionable error
        and an explicit terminal state.
        """
        execution_id = fields.get("execution_id", "unknown")
        logger.warning(f"Rejecting retired {job_type} job {execution_id}")
        await self._fail_lifecycle(execution_id, _RETIRED_JOB_TYPES[job_type], job_type)
        await self._valkey.xack(JOB_STREAM, CONSUMER_GROUP, msg_id)

    async def _get_service_token(self) -> str | None:
        """Acquire (and cache) a service-scoped Warden execution token.

        The worker authenticates its own calls to Warden (resolving a
        scheduled script's delegated context) as a trusted service using its
        pod's projected ServiceAccount token, which Warden validates via
        Kubernetes TokenReview and signs a ``service``-scoped execution token
        for — no IdP client secret. Cached ~50 min and refreshed lazily.
        Returns None if acquisition fails (caller skips the job).
        """
        if (
            self._service_token  # nosec B105
            and (time.time() - self._service_token_acquired_at) < 3000
        ):
            return self._service_token

        if self._warden_client is None:
            logger.error(
                "Worker has no WardenClient configured — cannot acquire service token"  # nosec B105
            )
            return None

        try:
            # Secret-free: the worker authenticates with its pod's projected
            # ServiceAccount token, which Warden validates via TokenReview and
            # signs a service execution token for. No IdP client secret is held
            # by the worker. The delegated-execution call below is then
            # authorized by this ``service``-scoped token.
            self._service_token = await self._warden_client.acquire_service_token(
                scopes=[SCHEDULED_EXECUTION_SERVICE_SCOPE], workspace_id="system"
            )
            self._service_token_acquired_at = time.time()
            return self._service_token  # nosec B105
        except Exception as e:
            logger.error(
                f"Worker failed to acquire service token: {type(e).__name__}: {e}"
            )
            return None

    async def _resolve_delegated_context(
        self,
        execution_id: str,
        delegated_ctx_json: str,
        *,
        script_id: str,
        workspace_id: str,
        user_id: str,
    ) -> RequestContext | None:
        """Resolve a DelegatedRequestContext to a live RequestContext via Warden.

        The mint call authenticates as this workload (its own service
        credential) but asks for a token that acts as the schedule's OWNER, so
        the run's id is sent with it and stamped on the returned context: every
        authorization decision the run goes on to make is then audited under
        this run, against the owner, with the scheduler recorded as the
        delegate.

        Args:
            execution_id: This run's id — logged, sent to Warden as the token's
                audit anchor, and carried on the returned context.
            delegated_ctx_json: JSON-serialized DelegatedRequestContext.

        Returns:
            Live RequestContext with a fresh auth token, or None on failure.
        """
        try:
            delegated = DelegatedRequestContext.model_validate_json(delegated_ctx_json)
        except Exception as e:
            logger.error(f"Script job {execution_id}: invalid delegated_context: {e}")
            return None

        if (
            delegated.resource_type != "script"
            or delegated.resource_id != script_id
            or delegated.workspace_id != workspace_id
            or delegated.principal_id != user_id
            or delegated.delegate_id != SCHEDULER_DELEGATE_ID
            or set(delegated.scopes) != set(SCHEDULED_EXECUTION_SCOPES)
        ):
            logger.error(
                f"Script job {execution_id}: delegated context is not bound "
                "to its payload"
            )
            return None

        if not self._warden_http:
            logger.error(
                f"Script job {execution_id}: no warden HTTP client "
                "configured — cannot resolve delegated context"
            )
            return None

        service_token = await self._get_service_token()
        if not service_token:
            logger.error(
                f"Script job {execution_id}: no service token available — "
                "cannot resolve delegated context"
            )
            return None

        try:
            # Derived authority: Warden mints a token acting AS the schedule's
            # declared owner, authorized against the owner's CURRENT membership
            # in the (active) workspace — no persisted grant. A 403 here means
            # the owner lost access or the workspace was archived, so the
            # schedule is dead; the run fails and the auto-suspend threshold
            # takes the now-unauthorized schedule out of the scan set.
            response = await self._warden_http.post(
                "/api/v1/executions/scheduled",
                json={
                    "workspace_id": delegated.workspace_id,
                    "principal_id": delegated.principal_id,
                    "scopes": delegated.scopes,
                    "resource_type": "script",
                    "resource_id": script_id,
                    # This run's id, so Warden audits every decision the run
                    # makes under it — against the owner, not the service
                    # identity this call authenticates as.
                    "execution_id": execution_id,
                },
                headers={"Authorization": f"Bearer {service_token}"},
            )
            response.raise_for_status()
            data = response.json()
            expected = {
                "principal_id": delegated.principal_id,
                "workspace_id": delegated.workspace_id,
                "delegate_id": delegated.delegate_id,
                "resource_type": delegated.resource_type,
                "resource_id": delegated.resource_id,
            }
            if any(data.get(key) != value for key, value in expected.items()):
                logger.error(
                    f"Script job {execution_id}: Warden minted identity does not "
                    "match the stored scheduled context"
                )
                return None
            if set(data.get("scopes") or []) != set(delegated.scopes):
                logger.error(
                    f"Script job {execution_id}: Warden minted scopes do not match"
                )
                return None
            # A token bound to a DIFFERENT run would audit this run's decisions
            # under someone else's id, so a mismatch is fatal. An absent echo is
            # not: a Warden from the previous release ignores the field, and the
            # run then audits as it did before rather than refusing to start.
            minted_execution_id = data.get("execution_id")
            if minted_execution_id is not None and minted_execution_id != execution_id:
                logger.error(
                    f"Script job {execution_id}: Warden bound the token to "
                    f"execution {minted_execution_id}"
                )
                return None

            return RequestContext(
                principal_id=data["principal_id"],
                principal_type=delegated.principal_type,
                workspace_id=data["workspace_id"],
                scopes=data["scopes"],
                auth_token=data["token"],
                execution_id=execution_id,
                delegate_id=data["delegate_id"],
                is_delegated=True,
            )
        except httpx.HTTPStatusError as e:
            logger.error(
                f"Script job {execution_id}: Warden returned "
                f"{e.response.status_code} minting scheduled execution "
                "(owner may have lost access or the workspace was archived)"
            )
            return None
        except Exception as e:
            logger.error(
                f"Script job {execution_id}: failed to resolve "
                f"delegated context: {type(e).__name__}"
            )
            return None

    async def _resolve_auth_token(
        self, context: RequestContext, fields: dict[str, str]
    ) -> RequestContext:
        """Attach the token a stream entry points at; see ``job_handoff``."""
        return await resolve_auth_token(self._valkey, context, fields)

    async def _process_agent_job(
        self, msg_id: str, fields: dict[str, str], payload_json: str
    ) -> None:
        try:
            job = AgentJob.model_validate_json(payload_json)
        except Exception as e:
            logger.error(f"Worker: invalid job payload {msg_id}: {e}")
            # The stream fields carry the id even when the payload is garbage;
            # without this the execution stays QUEUED until its hash TTLs out.
            execution_id = fields.get("execution_id", "")
            if execution_id:
                await self._fail_lifecycle(
                    execution_id, f"Invalid job payload: {e}", "agent"
                )
            await self._valkey.xack(JOB_STREAM, CONSUMER_GROUP, msg_id)
            return

        logger.info(f"Worker {self._consumer} processing {job.execution_id}")

        try:
            context = job.get_request_context()
            context = await self._resolve_auth_token(context, fields)
        except Exception as e:
            logger.error(f"Worker: invalid request_context for {job.execution_id}: {e}")
            await self._fail_lifecycle(
                job.execution_id, f"Invalid request_context: {e}", "agent"
            )
            await self._valkey.xack(JOB_STREAM, CONSUMER_GROUP, msg_id)
            return

        try:
            agent = AgentDefinition.model_validate_json(job.agent_config)
        except Exception as e:
            logger.error(f"Worker: invalid agent config for {job.execution_id}: {e}")
            await self._fail_lifecycle(
                job.execution_id,
                f"Invalid agent config: {e}",
                "agent",
            )
            await self._valkey.xack(JOB_STREAM, CONSUMER_GROUP, msg_id)
            return

        try:
            model_candidates = await self._resolve_routing_candidates(
                job.model_candidates,
            )
            # Pick up any admin-stored provider override (e.g. the
            # openai_compatible gateway) before building the model: the worker
            # never runs discovery/probe, where the API process refreshes it.
            await self._llm_model_factory.refresh_provider_overrides()
            routing_session = self._create_routing_session(model_candidates)
        except LLMNotConfiguredError as error:
            await self._fail_unroutable_job(
                job.execution_id,
                msg_id,
                error,
                "agent",
            )
            return

        lifecycle = await self._ensure_and_start(job.execution_id, "agent")
        if not lifecycle:
            await self._valkey.xack(JOB_STREAM, CONSUMER_GROUP, msg_id)
            return

        span_attributes: dict[str, str] = {
            "entmoot.agent_id": agent.id,
            "entmoot.execution_mode": agent.execution_mode.value,
        }
        session_id = job.session_id or None
        parent_message_id = job.parent_message_id or None

        async with self._job_execution_scope(
            execution_id=job.execution_id,
            job_type="agent",
            traceparent=job.traceparent,
            workspace_id=context.workspace_id,
            context=context,
            span_attributes=span_attributes,
        ) as scope:
            await self._execute_agent(
                msg_id,
                job,
                agent,
                context,
                lifecycle,
                scope.span,
                session_id=session_id,
                parent_message_id=parent_message_id,
                model_candidates=model_candidates,
                routing_session=routing_session,
            )

    async def _execute_agent(
        self,
        msg_id: str,
        job: AgentJob,
        agent: AgentDefinition,
        context: RequestContext,
        lifecycle: ExecutionLifecycle,
        span: trace.Span,
        *,
        session_id: str | None = None,
        parent_message_id: str | None = None,
        model_candidates: list[ModelRef],
        routing_session: IModelRoutingSession,
    ) -> None:
        context = context.model_copy(
            update={
                "execution_id": job.execution_id,
                "is_delegated": True,
                "delegate_id": "entmoot-worker",
            }
        )
        set_request_context(context)

        executor = self._create_executor(
            agent.execution_mode, workspace_id=context.workspace_id
        )
        start_time = time.perf_counter()

        if job.messages_json:
            messages = [Message(**m) for m in json.loads(job.messages_json)]
        else:
            messages = [Message(role="user", content=job.message)]

        response_id = job.execution_id
        persistence = EventPersistence(
            agent_store=self._store,
            session_store=self._session_store,
            user_id=context.principal_id,
            workspace_id=context.workspace_id,
            execution_mode=agent.execution_mode.value,
        )
        buffer = EventBuffer(
            store=ValkeyEventStore(self._valkey),
            persistence=persistence.handle,
        )

        if messages and messages[-1].role == MessageRole.USER:
            last = messages[-1]
            # Regeneration reuses the ORIGINAL request's message id (validated
            # against chat/workspace/principal at submit time). The
            # UserMessageEvent then carries the same id and the session
            # store's ON CONFLICT (message_id) DO NOTHING suppresses the
            # duplicate insert, so the new response becomes a sibling under
            # the existing request instead of duplicating it.
            final_user_message_id = (
                job.regenerate_request_id or last.message_id or nanoid()
            )
            messages[-1] = Message(
                role=last.role,
                content=last.content,
                message_id=final_user_message_id,
                parent_id=parent_message_id,
            )

        request = AgentExecutionRequest(
            context=context,
            execution_id=response_id,
            session_id=session_id,
            agent=agent,
            messages=messages,
            execution_timeout=self._config.execution_timeout,
            cancellation_token=lifecycle.cancellation_token,
            model_candidates=model_candidates,
            routing_session=routing_session,
            client_capabilities=job.client_capabilities,
            ui_state=job.ui_state,
        )

        await buffer.initialize(request)

        job_timeout = self._config.worker_job_timeout
        error_msg: str | None = None
        error_code: str | None = None
        summary = ""
        token_usage: dict = {}
        tool_count = 0
        duration_ms = 0
        # None until the race resolves: if the executor raises before the race
        # returns, finalize defers to the durable cancel key (as before) rather
        # than assuming an uninterrupted completion.
        was_cancelled: bool | None = None
        try:
            # Race the executor against the durable cancellation signal so a
            # Stop reaches a blocked executor (e.g. a silent Bedrock stream)
            # in bounded time instead of only between iterations. When
            # cancellation wins the executor task is cancelled and awaited
            # before _finalize emits the single cancelled terminal event.
            was_cancelled = await self._race_executor_with_cancellation(
                executor.run(request, buffer),
                lifecycle.cancellation_token,
                job_timeout,
            )

            duration_ms = int((time.perf_counter() - start_time) * 1000)

            if was_cancelled:
                logger.info(
                    f"Worker {self._consumer}: {job.execution_id} cancelled "
                    f"by user after {duration_ms}ms"
                )
            else:
                events = await buffer.read_events(response_id)
                final_meta: dict = {}
                for evt in reversed(events):
                    if isinstance(evt, ResponseEndEvent):
                        final_meta = evt.metadata or {}
                        break

                summary = final_meta.get("final_content", "")[:500]
                token_usage = final_meta.get("usage", {})
                tool_count = len(final_meta.get("tool_calls") or [])

                span.set_status(Status(StatusCode.OK))
                logger.info(
                    f"Worker {self._consumer}: {job.execution_id} completed "
                    f"tools={tool_count} duration={duration_ms}ms"
                )

        except asyncio.TimeoutError:
            # Job-timeout race lost by both the executor and the cancellation
            # of a bare TimeoutError is empty, which resolve_final would
            # misread as success).
            error_msg = f"Execution timed out after {job_timeout}s"
            error_code = "TIMEOUT"
            duration_ms = int((time.perf_counter() - start_time) * 1000)
            logger.error(f"Worker: {job.execution_id} {error_msg}")
            span.set_status(Status(StatusCode.ERROR, error_msg))

        except Exception as e:
            error_msg = str(e)[:1000]
            error_code = self._extract_error_code(e)
            duration_ms = int((time.perf_counter() - start_time) * 1000)
            tb = traceback.format_exception(e)
            logger.error(f"Worker: {job.execution_id} failed: {e}\n{''.join(tb)}")
            span.record_exception(e)
            span.set_status(Status(StatusCode.ERROR, str(e)[:200]))

        finally:
            await self._record_routing_outcome(
                job.execution_id,
                routing_session,
            )
            await self._finalize(
                lifecycle,
                buffer,
                response_id,
                error_msg,
                error_code=error_code,
                duration_ms=duration_ms,
                tool_call_count=tool_count,
                output_summary=summary,
                token_usage=token_usage,
                was_cancelled=was_cancelled,
            )
            await self._valkey.xack(JOB_STREAM, CONSUMER_GROUP, msg_id)

    def _create_executor(self, mode: ExecutionMode, workspace_id: str = ""):
        """Create the appropriate executor for the given mode.

        Executors own a per-run thread pool, so they are built per job and MUST
        NOT be cached — see the SCRIPT note below.
        """
        # sized to worker_concurrency rather than 1, so sharing one executor would
        # no longer serialize jobs — but a per-job executor is still the safer
        # shape: a script that hangs its sandbox thread burns a thread for the
        # worker's lifetime (wait_for cancels the coroutine, not the thread), and
        # a per-job pool closed in _process_script_job's finally contains that to
        # the one job. Revisit if pool-construction cost ever shows up.
        return create_executor(
            mode=mode,
            tool_gateway=self._xylem,
            config=self._config,
            workspace_id=workspace_id,
            llm_model_factory=self._llm_model_factory,
            # Consumed by CHAT only: durable backing for context-offloaded
            # payloads so references survive across workers/turns.
            offload_storage=self._offload_storage,
            # Consumed by CHAT only: cross-turn sandbox variable persistence,
            # keyed per session on this worker replica.
            session_namespace_store=self._session_namespace_store,
            # Consumed by CHAT only: per-session execution-id log so a saved
            # artifact's lineage spans the whole conversation, not just the turn.
            session_execution_log=self._session_execution_log,
            # Consumed by CHAT only: source of truth for the conversation
            # transcript, so history (incl. tool state) is rebuilt server-side
            # instead of trusting the client to round-trip it.
            message_store=self._session_store,
            # Consumed by SCRIPT and CHAT: serves the script/alert lifecycle
            # verbs from this process instead of routing out to a roots MCP
            # server and back into this service.
            local_tools=self._local_tool_handler(),
            agent_context=self._agent_context,
            tool_policy=self._tool_policy,
            # Consumed by CHAT only: the browser's replies to ui.snapshot().
            map_snapshots=self._map_snapshots,
        )

    async def _resolve_routing_candidates(
        self,
        candidates: list[ModelRef],
        *,
        bound_ref: ModelRef | None = None,
    ) -> list[ModelRef]:
        """Resolve serialized routes and enforce the current platform policy.

        Fails closed: a worker with no settings store must not route unfiltered
        (the API path already 503s when the store is absent). Governance must
        never be silently disabled by an unwired dependency.

        A ``bound_ref`` (a continuation resuming an already-bound route) is
        evaluated alone: if policy de-permitted it while the build was
        suspended, resolution yields nothing and the resume fails closed rather
        than silently re-routing to a fallback. Enforcing the *current* policy
        on an already-committed model is the deliberate governance semantic —
        de-permitting a model stops in-flight builds bound to it, even at the
        cost of discarding completed training work.
        """
        if self._llm_settings_store is None:
            raise LLMNotConfiguredError("Platform LLM policy store is unavailable")
        settings = await self._llm_settings_store.get()

        if bound_ref is not None:
            resolved = [bound_ref]
        else:
            resolved = list(candidates) or list(settings.candidates)

        return filter_allowed_refs(resolved, settings.model_policy)

    async def _fail_unroutable_job(
        self,
        execution_id: str,
        msg_id: str,
        error: LLMNotConfiguredError,
        job_type: str,
    ) -> None:
        """Fail and acknowledge work that has no policy-permitted LLM route."""
        detail = f"LLM routing blocked by current platform policy: {error}"
        logger.warning(
            "Execution blocked by platform LLM policy",
            execution_id=execution_id,
            job_type=job_type,
        )
        await self._fail_lifecycle(execution_id, detail, job_type)
        await self._valkey.xack(JOB_STREAM, CONSUMER_GROUP, msg_id)

    def _create_routing_session(
        self,
        candidates: list[ModelRef],
        *,
        bound_ref: ModelRef | None = None,
        attempted: list[ModelRef] | None = None,
    ) -> IModelRoutingSession:
        """Create per-execution route state, with one-release job compatibility."""
        resolved = list(candidates)
        canonical_bound = None
        if bound_ref is not None:
            canonical_bound = next(
                (candidate for candidate in resolved if candidate.key == bound_ref.key),
                None,
            )
            if canonical_bound is None:
                raise LLMNotConfiguredError(
                    "The execution bound model is denied by platform policy"
                )
            resolved = [canonical_bound]
        session = self._llm_model_factory.create_routing_session(resolved)
        if canonical_bound is not None:
            session.bound_ref = canonical_bound
        if attempted:
            session.attempted = list(attempted)
        return session

    async def _record_routing_outcome(
        self,
        execution_id: str,
        routing_session: IModelRoutingSession,
    ) -> None:
        """Persist the attempted chain and bound model for audit and status."""
        attempted = list(routing_session.attempted)
        bound = routing_session.bound_ref
        if not attempted and bound is None:
            return
        try:
            await self._store.update_execution(
                execution_id,
                {
                    "attempted_model_refs": attempted,
                    "resolved_model_ref": bound,
                },
            )
        except Exception as error:
            logger.warning(
                "Failed to persist execution model route",
                execution_id=execution_id,
                error=str(error),
            )
        try:
            state: dict[str, str] = {
                "attempted_model_refs": json.dumps([
                    ref.model_dump(mode="json") for ref in attempted
                ])
            }
            if bound is not None:
                state["resolved_model_ref"] = bound.model_dump_json()
            await self._valkey.hset(f"exec:{execution_id}", state)
        except Exception as error:
            logger.warning(
                "Failed to persist model route in execution state",
                execution_id=execution_id,
                error=str(error),
            )

    def _local_tool_handler(self):
        """The in-process handler for script, alert and build verbs, or None.

        Built lazily and cached: it is stateless apart from the stores it wraps,
        so one instance serves every job. Returns None when the stores were not
        injected (tests), in which case those calls fall
        through to the gateway as before.
        """
        if self._script_store is None or self._alert_store is None:
            return None
        if self._local_tools is None:
            self._local_tools = LocalToolHandler(
                self._script_store,
                self._alert_store,
                sdk_version=SANDBOX_SDK_VERSION,
                # scripts.invoke enqueues onto the same stream this worker
                # consumes, so a fan-out is claimed by the fleet rather than run
                # inline by the caller.
                valkey=self._valkey,
                map_state_wait_s=self._config.map_state_wait_s,
                builds=BuildService(
                    self._valkey,
                    self._xylem,
                    train_timeout_s=self._config.automl_train_timeout_s,
                    deploy_timeout_s=self._config.automl_deploy_timeout_s,
                ),
                warden=self._warden_client,
            )
        return self._local_tools

    async def _fail_orphaned_execution(self, msg_id: str) -> None:
        """Transition an orphaned execution to FAILED before ACKing."""
        try:
            fields = await self._valkey.xrange_single(JOB_STREAM, msg_id)
            if not fields:
                return
            exec_id = fields.get("execution_id", "")
            if not exec_id:
                return
            lifecycle = await ExecutionLifecycle.from_hash(
                self._valkey,
                exec_id,
            )
            reason = "Execution orphaned: worker crashed before completion"
            await lifecycle.resolve_final(
                reason,
                announce=_terminal_event(
                    EventBuffer(store=ValkeyEventStore(self._valkey)),
                    exec_id,
                    error_msg=reason,
                    error_code=None,
                    duration_ms=0,
                ),
            )
        except Exception as e:
            logger.debug(f"Could not fail orphaned execution {msg_id}: {e}")

    async def _purge_stale_consumers(self) -> None:
        """Remove dead consumers and ACK their stuck messages on startup.

        Workers come and go (deploys, crashes, scaling). Dead consumers
        hold pending messages that never get processed. This runs once
        at startup to clear the backlog immediately rather than waiting
        for the slow autoclaim cycle.
        """
        try:
            consumers = await self._valkey.xinfo_consumers(JOB_STREAM, CONSUMER_GROUP)
            stale_count = 0
            acked_count = 0

            for c in consumers:
                name = c.get("name", "")
                idle = c.get("idle", 0)
                pending = c.get("pending", 0)

                if name == self._consumer or idle < AUTOCLAIM_MIN_IDLE:
                    continue

                if pending > 0:
                    pending_msgs = await self._valkey.xpending_range(
                        JOB_STREAM,
                        CONSUMER_GROUP,
                        count=pending,
                    )
                    for msg in pending_msgs:
                        if msg.get("consumer") == name:
                            msg_id = msg["message_id"]
                            await self._fail_orphaned_execution(msg_id)
                            await self._valkey.xack(JOB_STREAM, CONSUMER_GROUP, msg_id)
                            acked_count += 1

                await self._valkey.xgroup_delconsumer(JOB_STREAM, CONSUMER_GROUP, name)
                stale_count += 1

            if stale_count > 0 or acked_count > 0:
                logger.info(
                    f"Worker {self._consumer} startup cleanup: "
                    f"removed {stale_count} stale consumers, "
                    f"ACKed {acked_count} stuck messages"
                )
        except Exception as e:
            logger.warning(f"Startup consumer cleanup failed: {e}")

    async def _autoclaim_loop(self) -> None:
        """Periodically reclaim stuck messages and dead-letter poison messages.

        Messages delivered more than MAX_DELIVERY_COUNT times are ACKed and
        dropped — they're poison messages that consistently crash workers.
        """
        while not self._shutdown:
            try:
                await asyncio.sleep(AUTOCLAIM_INTERVAL)
                if self._shutdown:
                    break

                # Poison-check BEFORE autoclaim: a message reclaimed from a
                # crashed consumer is not yet in _in_flight_msgs, so autoclaiming
                # first would let this sweep XACK it away before this worker ever
                # tried it.
                await self._dead_letter_poison_messages()

                result = await self._valkey.xautoclaim(
                    JOB_STREAM,
                    CONSUMER_GROUP,
                    self._consumer,
                    min_idle=AUTOCLAIM_MIN_IDLE,
                    count=5,
                )
                claimed = result[1] if len(result) >= 2 else []
                if claimed:
                    logger.info(
                        f"Worker {self._consumer} autoclaimed "
                        f"{len(claimed)} stuck messages"
                    )
                    # XAUTOCLAIM transfers pending entries to this consumer
                    # but does NOT deliver them to the next XREADGROUP with
                    # id=">". Without dispatching them here they sit in the
                    # consumer's pending list forever. Process each claimed
                    # message the same way _poll_and_process would.
                    for msg_id, fields in claimed:
                        try:
                            await self._process_job(msg_id, fields)
                        except Exception as exc:
                            logger.exception(
                                f"Worker {self._consumer} failed to process "
                                f"autoclaimed message {msg_id}: {exc}"
                            )
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning(f"Worker autoclaim failed: {e}")

    async def _dead_letter_poison_messages(self) -> None:
        """ACK and drop messages that have exceeded MAX_DELIVERY_COUNT.

        Scans only this consumer's pending entries — the unfiltered
        XPENDING range returns entries for every consumer in the
        group, and the ``_in_flight_msgs`` guard is local to this
        worker. In a multi-worker deployment that meant Worker A
        could dead-letter a long job that Worker B was still
        running: Worker B's autoclaim-to-self increments
        ``times_delivered`` past the threshold during a long build,
        Worker A sees the pending entry (not in its in-flight set),
        and silently XACKs it — killing the live build.

        Scoping the scan to ``consumername=self._consumer`` lets the
        ``_in_flight_msgs`` check correctly protect this worker's
        live jobs. Messages stuck on a crashed consumer get reclaimed
        by XAUTOCLAIM first, transferring ownership; the new owner
        then dead-letters them on a subsequent sweep if they keep
        failing.
        """
        try:
            pending = await self._valkey.xpending_range(
                JOB_STREAM,
                CONSUMER_GROUP,
                count=20,
                consumername=self._consumer,
            )

            for msg in pending:
                msg_id = msg["message_id"]
                if msg.get("times_delivered", 0) < MAX_DELIVERY_COUNT:
                    continue
                if msg_id in self._in_flight_msgs:
                    # Genuinely in-flight job whose delivery counter
                    # ticked up from autoclaim-to-self; not poison.
                    continue
                deliveries = msg.get("times_delivered", 0)
                logger.warning(
                    f"Dead-lettering poison message {msg_id}: "
                    f"{deliveries} deliveries on consumer={self._consumer}"
                )
                await self._valkey.xack(JOB_STREAM, CONSUMER_GROUP, msg_id)
        except Exception as e:
            logger.warning(f"Dead-letter check failed: {e}")


def _terminal_event(
    buffer: EventBuffer,
    response_id: str,
    *,
    error_msg: str | None,
    error_code: str | None,
    duration_ms: int,
    error_type: str | None = None,
) -> Callable[[ExecutionStatus], Awaitable[None]]:
    """Publish the ``response_end`` a run did not emit itself, for its status.

    Handed to ``resolve_final`` as its ``announce``, so the event is stored
    before the terminal status a client polls for. ``duration_ms`` rides on the
    event because persistence reads it from the terminal. With ``error_type``
    an ``error`` event goes first, the pair a failing run body publishes. Best
    effort: the status is written either way, and an event that fails to
    publish is logged.
    """

    async def publish(status: ExecutionStatus) -> None:
        metadata: dict[str, Any] = {"duration_ms": duration_ms}
        if error_msg:
            metadata["error"] = error_msg
        if error_code:
            metadata["error_code"] = error_code
        try:
            if error_type:
                await buffer.publish(
                    ErrorEvent(
                        response_id=response_id,
                        error_type=error_type,
                        message=error_msg or "",
                        error_code=error_code,
                    )
                )
            await buffer.publish(
                ResponseEndEvent(
                    response_id=response_id, status=status.value, metadata=metadata
                )
            )
        except Exception as exc:
            logger.warning(
                f"Terminal event for {response_id} was not published: {exc!r}"
            )

    return publish
