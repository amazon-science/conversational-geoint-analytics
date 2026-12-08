"""PostgreSQL-backed audit log store.

Records authorization decisions as immutable entries.
Writes are non-blocking — failures are logged but do not affect authorization.
"""

import asyncio
import json
from typing import Any

import asyncpg

from fangorn.heartwood.logging import logger
from fangorn.warden.audit import generate_audit_id
from fangorn.warden.models.audit import AuditEvent

#: Rows unwrapped per transaction by :meth:`PostgresAuditStore.repair_legacy_metadata`.
#: Measured at ~60 ms a batch on a 2M-row table, far inside the pool's 10 s
#: command timeout.
REPAIR_BATCH_SIZE = 1000

#: Pause between repair batches, so the background repair yields the pool and
#: the database to authorization traffic.
REPAIR_PAUSE_SECONDS = 0.05

# The next batch of double-encoded rows after a keyset position, locked so a
# second replica repairing concurrently skips them rather than waiting. Walks the
# partial index 20261026001201 builds (id WHERE jsonb_typeof(metadata) =
# 'string'), so a table with nothing left to repair costs one empty index probe.
# ``repairable``: the scalar's text is a JSON object — the only shape json.dumps
# of the metadata dict produced. Anything else, arrays included, is left as found
# and the reader keeps mapping it to {}.
_LEGACY_BATCH_SQL = """
    SELECT id,
           CASE WHEN pg_input_is_valid(metadata #>> '{}', 'jsonb')
                THEN jsonb_typeof((metadata #>> '{}')::jsonb) = 'object'
                ELSE false
           END AS repairable
      FROM authorization_audit_log
     WHERE jsonb_typeof(metadata) = 'string'
       AND id > $1
     ORDER BY id
     LIMIT $2
       FOR UPDATE SKIP LOCKED
"""

_UNWRAP_SQL = """
    UPDATE authorization_audit_log
       SET metadata = (metadata #>> '{}')::jsonb
     WHERE id = ANY($1::varchar[])
"""


class PostgresAuditStore:
    """Immutable authorization audit log backed by PostgreSQL."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool
        # Strong references to in-flight background writes. asyncio holds only a
        # weak reference to a task, so a bare create_task can be garbage-collected
        # before it runs — the reference has to live somewhere.
        self._pending: set[asyncio.Task] = set()

    def record_decision_background(self, **kwargs: Any) -> None:
        """Record a decision without blocking the caller's response.

        Both authorization endpoints need this, and both had wired it themselves.
        It belongs on the store so the semantics — reference retention, and what
        happens when the write fails — are the same everywhere and a new caller
        cannot get them wrong.

        `record_decision` already catches and logs its own failures, so the
        callback here is a backstop for anything that escapes it rather than the
        primary error path.
        """
        task = asyncio.create_task(self.record_decision(**kwargs))
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)
        task.add_done_callback(self._log_unexpected_failure)

    @staticmethod
    def _log_unexpected_failure(task: asyncio.Task) -> None:
        """Surface an exception that escaped `record_decision`'s own handler.

        Skips cancellation: `task.exception()` re-raises `CancelledError`, and a
        cancelled audit write at shutdown is not a failure worth logging.
        """
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.opt(exception=exc).error(
                f"Audit write raised outside record_decision's own handler "
                f"({type(exc).__name__}: {exc})"
            )

    async def record_decision(
        self,
        principal_id: str,
        decision: str,
        principal_type: str | None = None,
        workspace_id: str | None = None,
        action: str | None = None,
        resource: str | None = None,
        reason: str | None = None,
        delegate_id: str | None = None,
        execution_id: str | None = None,
        request_id: str | None = None,
        metadata: dict | None = None,
    ) -> None:
        """Record an authorization decision.

        This method MUST NOT raise — audit failures should never break
        authorization. Errors are logged and swallowed.

        Args:
            principal_id: Who requested access.
            decision: "allowed" or "denied".
            principal_type: Type of principal.
            workspace_id: Workspace context.
            action: Action attempted.
            resource: Resource accessed.
            reason: Explanation of decision.
            delegate_id: Delegate ID.
            execution_id: Execution ID from token.
            request_id: Warden request ID.
            metadata: Additional context dict.
        """
        try:
            audit_id = generate_audit_id()
            async with self._pool.acquire() as conn:
                await conn.execute(
                    """INSERT INTO authorization_audit_log
                       (id, principal_id, principal_type, workspace_id, action,
                        resource, decision, reason, delegate_id,
                        execution_id, request_id, metadata)
                       VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)""",
                    audit_id,
                    principal_id,
                    principal_type,
                    workspace_id,
                    action,
                    resource,
                    decision,
                    reason,
                    delegate_id,
                    execution_id,
                    request_id,
                    metadata or {},
                )
        except Exception:
            logger.exception(
                f"Failed to record audit event for {principal_id} "
                f"({decision}), request {request_id}"
            )

    async def repair_legacy_metadata(
        self,
        *,
        batch_size: int = REPAIR_BATCH_SIZE,
        pause_seconds: float = REPAIR_PAUSE_SECONDS,
    ) -> int:
        """Unwrap double-encoded metadata rows into the objects they carry.

        Every row the previous image wrote holds a jsonb string scalar
        (``'"{...}"'``), and the audit log is unbounded, so the repair is not a
        migration: one UPDATE in the pre-upgrade hook rewrote the whole table in
        a single transaction (43 s and +60% on disk at 2M rows, against Helm's
        hook timeout). It runs here instead, keyed on ``id`` in short
        transactions, after the service is up. Rows a previous-image pod writes
        later (rollout window, ``helm rollback``) are picked up by the next
        start.

        Args:
            batch_size: Rows examined per transaction.
            pause_seconds: Sleep between batches.

        Returns:
            How many rows were repaired.
        """
        repaired = 0
        after = ""
        while True:
            async with self._pool.acquire() as conn, conn.transaction():
                batch = await conn.fetch(_LEGACY_BATCH_SQL, after, batch_size)
                if not batch:
                    return repaired
                ids = [r["id"] for r in batch if r["repairable"]]
                if ids:
                    status = await conn.execute(_UNWRAP_SQL, ids)
                    repaired += int(status.rsplit(" ", 1)[-1])
            after = batch[-1]["id"]
            await asyncio.sleep(pause_seconds)

    async def run_legacy_metadata_repair(self) -> None:
        """:meth:`repair_legacy_metadata` as a startup background task.

        Logs what it did and never raises: a failed repair leaves rows the
        reader still unwraps, and must not take the service down.
        """
        try:
            repaired = await self.repair_legacy_metadata()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Audit-log metadata repair failed; retried next start")
            return
        if repaired:
            logger.info(
                f"Audit-log metadata repair: unwrapped {repaired} double-encoded rows"
            )

    async def query_events(
        self,
        workspace_id: str | None = None,
        principal_id: str | None = None,
        decision: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[AuditEvent], int]:
        """Query audit events with optional filters.

        Args:
            workspace_id: Filter by workspace.
            principal_id: Filter by principal.
            decision: Filter by decision (allowed/denied).
            limit: Max results (clamped to 100).
            offset: Pagination offset.

        Returns:
            Tuple of (events, total_count).
        """
        limit = min(max(1, limit), 100)
        offset = max(0, offset)

        where_clauses: list[str] = []
        params: list = []
        param_idx = 1

        if workspace_id is not None:
            where_clauses.append(f"workspace_id = ${param_idx}")
            params.append(workspace_id)
            param_idx += 1

        if principal_id is not None:
            where_clauses.append(f"principal_id = ${param_idx}")
            params.append(principal_id)
            param_idx += 1

        if decision is not None:
            where_clauses.append(f"decision = ${param_idx}")
            params.append(decision)
            param_idx += 1

        where_sql = "WHERE " + " AND ".join(where_clauses) if where_clauses else ""

        async with self._pool.acquire() as conn:
            total = await conn.fetchval(  # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli
                f"SELECT COUNT(*) FROM authorization_audit_log {where_sql}",  # nosec B608  # nosemgrep: python.lang.security.audit.formatted-sql-query  -- field names from hardcoded whitelist, values are parameterized
                *params,
            )

            rows = await conn.fetch(  # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli
                f"""SELECT id, event_time, principal_id, principal_type,
                           workspace_id, action, resource, decision, reason,
                           delegate_id, execution_id, request_id,
                           metadata
                    FROM authorization_audit_log
                    {where_sql}
                    ORDER BY event_time DESC
                    LIMIT ${param_idx} OFFSET ${param_idx + 1}""",  # nosec B608  # nosemgrep: python.lang.security.audit.formatted-sql-query  -- field names from hardcoded whitelist, values are parameterized
                *params,
                limit,
                offset,
            )

            events = [_row_to_event(row) for row in rows]
            return (events, total or 0)


def _legacy_metadata(value: Any) -> Any:
    """Unwrap a double-encoded metadata row the repair has not reached yet.

    Before the shared codec, this store dumped metadata *and* the pool's codec
    encoded the result, so every row held a jsonb string scalar.
    :meth:`PostgresAuditStore.repair_legacy_metadata` unwraps them in the
    background after startup, and pods on the previous image keep writing them
    through a rollout and after a ``helm rollback``; until a row is repaired it
    would otherwise fail ``AuditEvent`` validation and 500 the audit API.

    Any other value that is not an object — a jsonb array, number or boolean
    written outside Warden — maps to ``{}`` for the same reason.

    Args:
        value: The ``metadata`` column as the jsonb codec decoded it.

    Returns:
        The metadata dict, ``None`` for a SQL or JSON null, or ``{}``.
    """
    if value is None or isinstance(value, dict):
        return value
    if not isinstance(value, str):
        return {}
    try:
        decoded = json.loads(value)
    except ValueError:
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _row_to_event(row: asyncpg.Record) -> AuditEvent:
    return AuditEvent(
        id=row["id"],
        event_time=row["event_time"],
        principal_id=row["principal_id"],
        principal_type=row["principal_type"],
        workspace_id=row["workspace_id"],
        action=row["action"],
        resource=row["resource"],
        decision=row["decision"],
        reason=row["reason"],
        delegate_id=row["delegate_id"],
        execution_id=row["execution_id"],
        request_id=row["request_id"],
        metadata=_legacy_metadata(row["metadata"]) or {},
    )
