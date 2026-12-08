"""Execution lifecycle manager for the exec:{id} Valkey hash.

Centralizes all reads and writes to the execution state hash,
enforcing a valid state machine and owning the CancellationToken.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from fangorn.entmoot.application.cancellation import CancellationToken
from fangorn.entmoot.domain.models.agent import ExecutionStatus
from fangorn.entmoot.domain.text_truncation import truncate_keep_tail

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from fangorn.entmoot.domain.interfaces import IKeyValueStore

_COMPLETED_TTL = 24 * 3600
_NON_COMPLETED_TTL = 7 * 24 * 3600

# Cap on the produced-dataset refs stored on a completed execution hash. A
# script run's outputs must be accessible from its terminal status (so
# ``run.output`` works) WITHOUT bloating the hash with full row data — store a
# handful of compact identity refs, not every field the harvester captured.
_MAX_OUTPUT_REFS = 20


def _compact_output_refs(refs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Slim harvested output refs to compact ``{id, title?, name?}`` entries.

    The ScriptExecutor harvests full result dicts (id + location + schema +
    sample fields); persisting those verbatim would bloat the execution hash.
    Keep at most :data:`_MAX_OUTPUT_REFS` refs and only their identity fields —
    enough for ``run.output`` / ``run.outputs`` to name what a run produced.
    """
    compact: list[dict[str, Any]] = []
    for ref in refs:
        if len(compact) >= _MAX_OUTPUT_REFS:
            break
        if not isinstance(ref, dict):
            continue
        ref_id = ref.get("id")
        if not ref_id:
            continue
        entry: dict[str, Any] = {"id": ref_id}
        for key in ("title", "name"):
            value = ref.get(key)
            if value is not None:
                entry[key] = value
        compact.append(entry)
    return compact


_VALID_TRANSITIONS: dict[ExecutionStatus, set[ExecutionStatus]] = {
    ExecutionStatus.QUEUED: {
        ExecutionStatus.RUNNING,
        ExecutionStatus.CANCELLING,
        ExecutionStatus.FAILED,
    },
    ExecutionStatus.RUNNING: {
        ExecutionStatus.COMPLETED,
        ExecutionStatus.FAILED,
        ExecutionStatus.CANCELLING,
        ExecutionStatus.CANCELLED,
    },
    ExecutionStatus.AWAITING_TRAINING: {
        ExecutionStatus.FAILED,
        ExecutionStatus.CANCELLED,
    },
    ExecutionStatus.CANCELLING: {
        ExecutionStatus.CANCELLED,
        ExecutionStatus.FAILED,
        ExecutionStatus.COMPLETED,
    },
    ExecutionStatus.COMPLETED: set(),
    ExecutionStatus.FAILED: set(),
    ExecutionStatus.CANCELLED: set(),
}


class IllegalTransitionError(ValueError):
    """Raised when a status transition violates the state machine."""

    def __init__(
        self,
        execution_id: str,
        from_status: ExecutionStatus,
        to_status: ExecutionStatus,
    ) -> None:
        self.execution_id = execution_id
        self.from_status = from_status
        self.to_status = to_status
        super().__init__(
            f"Illegal transition for exec:{execution_id}: "
            f"{from_status.value} -> {to_status.value}"
        )


class ExecutionLifecycle:
    """Manages the exec:{execution_id} Valkey hash lifecycle."""

    def __init__(
        self,
        valkey: "IKeyValueStore",
        execution_id: str,
        status: ExecutionStatus,
        *,
        workspace_id: str = "",
        response_id: str | None = None,
        raw_state: dict[str, str] | None = None,
    ) -> None:
        self._valkey = valkey
        self._execution_id = execution_id
        self._status = status
        self._workspace_id = workspace_id
        self._response_id = response_id
        self._raw_state = raw_state or {}
        self._token = CancellationToken(valkey, execution_id)
        self._key = f"exec:{execution_id}"

    @property
    def execution_id(self) -> str:
        return self._execution_id

    @property
    def status(self) -> ExecutionStatus:
        return self._status

    @property
    def is_terminal(self) -> bool:
        return self._status.is_terminal

    @property
    def hash_key(self) -> str:
        return self._key

    @property
    def workspace_id(self) -> str:
        return self._workspace_id

    @property
    def response_id(self) -> str | None:
        return self._response_id

    @property
    def raw_state(self) -> dict[str, str]:
        return self._raw_state

    @property
    def cancellation_token(self) -> CancellationToken:
        return self._token

    # -- Factory methods --

    @classmethod
    async def create(
        cls,
        valkey: "IKeyValueStore",
        execution_id: str,
        *,
        execution_type: str,
        workspace_id: str,
        user_id: str,
        response_id: str | None = None,
    ) -> "ExecutionLifecycle":
        """Create a new execution hash and return a lifecycle instance."""
        fields: dict[str, str] = {
            # Store the id as a field too, not just in the key — the history
            # route rebuilds records from hash contents alone (see
            # create_and_enqueue for the full rationale).
            "execution_id": execution_id,
            "status": ExecutionStatus.QUEUED.value,
            "execution_type": execution_type,
            "workspace_id": workspace_id,
            "user_id": user_id,
            "created_at": datetime.now(UTC).isoformat(),
        }
        if response_id:
            fields["response_id"] = response_id

        key = f"exec:{execution_id}"
        await valkey.hset(key, fields)
        await valkey.expire(key, _NON_COMPLETED_TTL)

        return cls(
            valkey,
            execution_id,
            ExecutionStatus.QUEUED,
            workspace_id=workspace_id,
            response_id=response_id,
        )

    @classmethod
    async def create_and_enqueue(
        cls,
        valkey: "IKeyValueStore",
        execution_id: str,
        *,
        execution_type: str,
        workspace_id: str,
        user_id: str,
        response_id: str | None = None,
        script_id: str | None = None,
        session_id: str | None = None,
        stream_key: str,
        job_fields: dict[str, str],
    ) -> "ExecutionLifecycle":
        """Create execution hash then enqueue job to stream.

        Uses separate commands instead of a pipeline to avoid CROSSSLOT
        errors with ElastiCache Serverless (cluster mode). The hash and
        stream keys map to different slots.
        """
        hash_fields: dict[str, str] = {
            # The execution id lives in the key (exec:{id}), but it must ALSO
            # be stored as a field: the history route reconstructs records from
            # the hash contents alone (scan_hashes → _valkey_state_to_record),
            # and without this field every listed record collapses to a blank
            "execution_id": execution_id,
            "status": ExecutionStatus.QUEUED.value,
            "execution_type": execution_type,
            "workspace_id": workspace_id,
            "user_id": user_id,
            "created_at": datetime.now(UTC).isoformat(),
        }
        if response_id:
            hash_fields["response_id"] = response_id
        # Record which script this execution ran, so a scheduled or enqueued
        # execution is traceable back to its script. Without this,
        # scheduler-submitted executions carry no script identity and cannot be
        # matched to the script that produced them.
        if script_id:
            hash_fields["script_id"] = script_id
        # The chat session that submitted this execution. The client's resume
        # path lists running executions and matches them to the open chat by
        # this field — without it, resume-after-refresh depends entirely on
        # localStorage surviving.
        if session_id:
            hash_fields["session_id"] = session_id

        await valkey.hset(f"exec:{execution_id}", hash_fields)
        await valkey.expire(f"exec:{execution_id}", _NON_COMPLETED_TTL)
        await valkey.xadd(stream_key, job_fields)

        return cls(
            valkey,
            execution_id,
            ExecutionStatus.QUEUED,
            workspace_id=workspace_id,
            response_id=response_id,
        )

    @classmethod
    async def from_hash(
        cls,
        valkey: "IKeyValueStore",
        execution_id: str,
    ) -> "ExecutionLifecycle":
        """Hydrate from an existing Valkey hash.

        Raises:
            KeyError: If the hash does not exist.
        """
        state = await valkey.hgetall(f"exec:{execution_id}")
        if not state:
            raise KeyError(f"exec:{execution_id}")

        status = ExecutionStatus(state.get("status", "queued"))
        return cls(
            valkey,
            execution_id,
            status,
            workspace_id=state.get("workspace_id", ""),
            response_id=state.get("response_id"),
            raw_state=state,
        )

    # -- State transitions --

    async def start(self) -> bool:
        """Transition QUEUED -> RUNNING.

        Idempotent: returns True if already RUNNING (crash recovery).
        Returns False if terminal or cancelling.
        """
        if self._status == ExecutionStatus.RUNNING:
            return True
        if self._status.is_terminal or self._status == ExecutionStatus.CANCELLING:
            return False
        self._transition(ExecutionStatus.RUNNING)
        await self._write_state({
            "status": ExecutionStatus.RUNNING.value,
            "started_at": datetime.now(UTC).isoformat(),
        })
        return True

    async def complete(
        self,
        *,
        duration_ms: int = 0,
        tool_call_count: int = 0,
        output_summary: str = "",
        token_usage: dict[str, Any] | None = None,
        output_refs: list[dict[str, Any]] | None = None,
    ) -> None:
        """RUNNING -> COMPLETED, CANCELLING -> CANCELLED.

        ``output_refs`` is the list of datasets this run produced (script runs
        only). They are compacted to identity fields and JSON-encoded onto the
        hash — same pattern as ``token_usage`` — so ``GET /status`` can project
        them back after the event buffer TTLs out.
        """
        await self._write_completion(
            self._completion_target(),
            duration_ms=duration_ms,
            tool_call_count=tool_call_count,
            output_summary=output_summary,
            token_usage=token_usage,
            output_refs=output_refs,
        )

    async def _write_completion(
        self,
        target: ExecutionStatus,
        *,
        duration_ms: int = 0,
        tool_call_count: int = 0,
        output_summary: str = "",
        token_usage: dict[str, Any] | None = None,
        output_refs: list[dict[str, Any]] | None = None,
    ) -> None:
        self._transition(target)

        fields: dict[str, str] = {
            "status": target.value,
            "completed_at": datetime.now(UTC).isoformat(),
            "duration_ms": str(duration_ms),
            "tool_call_count": str(tool_call_count),
        }
        if output_summary:
            fields["output_summary"] = truncate_keep_tail(output_summary, 500)
        if token_usage:
            fields["token_usage"] = json.dumps(token_usage, default=str)
        if output_refs:
            compact = _compact_output_refs(output_refs)
            if compact:
                fields["output_refs"] = json.dumps(compact, default=str)

        await self._write_state(fields)
        await self._set_ttl(target)

    async def fail(
        self, error: str, *, error_code: str | None = None, duration_ms: int = 0
    ) -> None:
        self._transition(ExecutionStatus.FAILED)
        fields: dict[str, str] = {
            "status": ExecutionStatus.FAILED.value,
            "completed_at": datetime.now(UTC).isoformat(),
            "duration_ms": str(duration_ms),
            "error": truncate_keep_tail(error, 1000),
        }
        if error_code:
            fields["error_code"] = error_code
        await self._write_state(fields)
        await self._set_ttl(ExecutionStatus.FAILED)

    async def request_cancel(self) -> None:
        self._transition(ExecutionStatus.CANCELLING)
        await self._token.request_cancel()
        await self._write_state({
            "status": ExecutionStatus.CANCELLING.value,
        })

    async def resolve_final(
        self,
        error_msg: str | None,
        *,
        error_code: str | None = None,
        duration_ms: int = 0,
        tool_call_count: int = 0,
        output_summary: str = "",
        token_usage: dict[str, Any] | None = None,
        output_refs: list[dict[str, Any]] | None = None,
        was_cancelled: bool | None = None,
        saw_response_end: bool = False,
        announce: Callable[[ExecutionStatus], Awaitable[None]] | None = None,
    ) -> None:
        """No-op if already terminal; otherwise pick completed/failed/cancelled.

        ``announce``, when given, is awaited with the chosen status before the
        status is written. A client polls the status and, once it is terminal,
        reads the event replay once; whatever ``announce`` publishes (the
        worker's fallback ``response_end``) is therefore stored before a reader
        can see the terminal status that sends it there. The status is written
        even when ``announce`` raises or its task is cancelled mid-publish.

        A late Stop must never reclassify a turn that actually FINISHED as
        cancelled, and a Stop that interrupted a turn must never read as
        finished. Once the cancel key is set, a turn counts as finished only if
        it emitted its real ``response_end`` on a path that races the executor
        against the cancel waiter, so the ``was_cancelled`` tri-state decides
        whether ``saw_response_end`` is trusted at all:

        * ``was_cancelled is False`` — the executor task won the race, which
          does not mean it completed: the chat executor checks the cancel key
          every event and breaks before publishing its ``response_end``. So
          defer to ``saw_response_end`` — terminal seen → finished; no
          terminal → CANCELLED.
        * ``was_cancelled is True`` — the cancel waiter won the race, which
          includes the unwind window after the executor had emitted its real
          ``response_end``. Same rule: terminal seen → finished (a late Stop
          landing after the terminal); no terminal → CANCELLED.
        * ``was_cancelled is None`` — this path doesn't race (script, under a
          plain ``wait_for``), so ``saw_response_end`` does NOT count and an
          accepted cancel wins: a script that ignored the Stop and ran to
          completion is still recorded CANCELLED, since a "200 accepted" cancel
          must not silently no-op.

        A turn cancelled before it finished is FAILED instead when
        ``error_msg`` is a real error rather than the cancel message. A finished
        turn, or one with no cancel key, is FAILED with an ``error_msg`` and
        otherwise COMPLETED (CANCELLED if this lifecycle is already
        CANCELLING).
        """
        if self.is_terminal:
            return

        target = await self._final_status(
            error_msg, was_cancelled=was_cancelled, saw_response_end=saw_response_end
        )
        try:
            if announce is not None:
                await announce(target)
        finally:
            if target == ExecutionStatus.FAILED:
                await self.fail(
                    error_msg or "", error_code=error_code, duration_ms=duration_ms
                )
            elif target == ExecutionStatus.CANCELLED:
                if self._status != ExecutionStatus.CANCELLING:
                    self._transition(ExecutionStatus.CANCELLING)
                    await self._write_state({
                        "status": ExecutionStatus.CANCELLING.value,
                    })
                await self._write_completion(target, duration_ms=duration_ms)
            else:
                await self._write_completion(
                    target,
                    duration_ms=duration_ms,
                    tool_call_count=tool_call_count,
                    output_summary=output_summary,
                    token_usage=token_usage,
                    output_refs=output_refs,
                )

    async def _final_status(
        self,
        error_msg: str | None,
        *,
        was_cancelled: bool | None,
        saw_response_end: bool,
    ) -> ExecutionStatus:
        """The one terminal status ``resolve_final`` announces and writes."""
        cancelled = await self._token.is_cancelled()
        # Once a cancel key is set, a turn is "finished uninterrupted" (→
        # COMPLETED) ONLY if it emitted its real response_end on a racing path.
        #
        # The key subtlety: ``was_cancelled is False`` does NOT by itself mean
        # the turn completed cleanly. The chat executor cooperatively checks
        # the cancel key every event (~50ms) and BREAKS when it sees it — which
        # makes the executor task "win" the race (was_cancelled=False) even
        # though it stopped *because* of the cancel, and it breaks BEFORE
        # publishing response_end (saw_response_end=False). That's the "Stop a
        # second in" case. So the real discriminator is saw_response_end:
        #   * saw_response_end + racing path (was_cancelled True/False) →
        #   * no saw_response_end → the turn was interrupted before its
        #     terminal, however the executor exited → CANCELLED.
        finished_uninterrupted = saw_response_end and was_cancelled is not None
        if cancelled and not finished_uninterrupted:
            if error_msg and error_msg != "Execution cancelled by user":
                return ExecutionStatus.FAILED
            return ExecutionStatus.CANCELLED
        if error_msg:
            return ExecutionStatus.FAILED
        return self._completion_target()

    def _completion_target(self) -> ExecutionStatus:
        """The status ``complete()`` writes: CANCELLED after a cancel, else COMPLETED."""
        if self._status == ExecutionStatus.CANCELLING:
            return ExecutionStatus.CANCELLED
        return ExecutionStatus.COMPLETED

    # -- Token delegation --

    async def is_cancelled(self) -> bool:
        return await self._token.is_cancelled()

    async def cleanup(self) -> None:
        await self._token.cleanup()

    # -- Internal --

    def _transition(self, to_status: ExecutionStatus) -> None:
        allowed = _VALID_TRANSITIONS.get(self._status, set())
        if to_status not in allowed:
            raise IllegalTransitionError(self._execution_id, self._status, to_status)
        self._status = to_status

    async def _write_state(self, fields: dict[str, str]) -> None:
        self._raw_state.update(fields)
        await self._valkey.hset(self._key, fields)

    async def _set_ttl(self, status: ExecutionStatus) -> None:
        ttl = (
            _COMPLETED_TTL
            if status == ExecutionStatus.COMPLETED
            else _NON_COMPLETED_TTL
        )
        await self._valkey.expire(self._key, ttl)
