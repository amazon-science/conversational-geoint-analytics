"""Execution history endpoints.

Provides endpoints for querying agent execution history:
- GET /executions — List executions with optional filters
- GET /executions/{id} — Get execution details by ID

Execution records come from two sources with clear precedence:
1. Postgres — durable execution history
2. Valkey — current nonterminal state for queued/running worker jobs

A member reads their own executions and every script run in their workspace.
Another user's turn answers 404, as a missing one does.

Requirements:
    - 5.2: Support filtering by agent, user, workspace, time range, status
    - 5.3: Provide timeline of all actions taken during execution
"""

import base64
import json
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from fangorn.entmoot.domain.execution_access import can_read_execution
from fangorn.entmoot.domain.models.agent import ExecutionRecord, ExecutionStatus
from fangorn.heartwood import RequestContext
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import PaginatedResponse
from fangorn.warden.client import get_request_context

router = APIRouter()


def _get_store(request: Request):
    """Get agent store from app state."""
    if not hasattr(request.app.state, "agent_store"):
        raise HTTPException(
            status_code=503,
            detail="Agent store not initialized",
        )
    return request.app.state.agent_store


def _get_valkey(request: Request):
    """Get Valkey client from app state (may be None)."""
    return getattr(request.app.state, "valkey_client", None)


def _encode_cursor(offset: int) -> str:
    """Encode an offset as a cursor string."""
    return base64.urlsafe_b64encode(str(offset).encode()).decode()


def _decode_cursor(cursor: str | None) -> int:
    """Decode a cursor string to an offset."""
    if cursor is None:
        return 0
    try:
        return int(base64.urlsafe_b64decode(cursor.encode()).decode())
    except (ValueError, UnicodeDecodeError):
        return 0


@router.get("/executions")
async def list_executions(
    request: Request,
    context: RequestContext = Depends(get_request_context),
    status: ExecutionStatus | None = Query(
        default=None, description="Filter by execution status"
    ),
    start_time: datetime | None = Query(
        default=None, description="Filter by start time (after)"
    ),
    end_time: datetime | None = Query(
        default=None, description="Filter by start time (before)"
    ),
    cursor: str | None = Query(
        default=None, description="Cursor for pagination (opaque string)"
    ),
    script_id: str | None = Query(
        default=None,
        description="Filter to a single script's runs (scripts run-history feed).",
    ),
    limit: int = Query(
        default=50, ge=1, le=100, description="Maximum items to return (1-100)"
    ),
) -> PaginatedResponse[ExecutionRecord]:
    """List execution history with optional filters and pagination.

    Merges records from Postgres (sync invocations) and Valkey (async
    worker invocations), deduplicating by execution ID.
    """
    store = _get_store(request)
    valkey = _get_valkey(request)

    logger.debug(
        f"Listing executions: workspace={context.workspace_id} "
        f"status={status} script_id={script_id} limit={limit}"
    )

    try:
        offset = _decode_cursor(cursor)

        # Fetch current jobs from Valkey first. Terminal executions are durable
        # in Postgres; using only nonterminal hashes here lets the live state
        # override a stale queued row without replacing rich durable history.
        valkey_executions = []
        if valkey is not None:
            try:
                valkey_executions = await _list_from_valkey(
                    valkey,
                    context=context,
                    status=status,
                    started_after=start_time,
                    started_before=end_time,
                    script_id=script_id,
                )
            except Exception as e:
                logger.warning(f"Failed to list executions from Valkey: {e}")

        overlay_ids = tuple(record.id for record in valkey_executions)
        # A global offset can move by at most len(overlay) relative to the
        # Postgres ordering. Start that far back, merge the complete overlay,
        # then take the translated local slice. The extra row determines
        # has_more without ever loading the full execution history.
        pg_offset = max(0, offset - len(valkey_executions))
        pg_limit = limit + len(valkey_executions) + 1
        pg_executions = await store.list_executions(
            workspace_id=context.workspace_id,
            visible_to=context.principal_id,
            status=status,
            started_after=start_time,
            started_before=end_time,
            limit=pg_limit,
            offset=pg_offset,
            script_id=script_id,
            exclude_ids=overlay_ids,
        )

        all_executions = [*pg_executions, *valkey_executions]
        all_executions.sort(
            key=lambda execution: (execution.started_at, execution.id),
            reverse=True,
        )

        local_offset = offset - pg_offset
        paginated = all_executions[local_offset : local_offset + limit]
        has_more = local_offset + limit < len(all_executions)
        next_cursor = _encode_cursor(offset + limit) if has_more else None

        return PaginatedResponse[ExecutionRecord](
            items=paginated,
            next_cursor=next_cursor,
            has_more=has_more,
        )
    except Exception as e:
        logger.error(f"Failed to list executions: {e}")
        raise HTTPException(
            status_code=500,
            detail="Failed to retrieve execution history",
        )


@router.get("/executions/{execution_id}", response_model=ExecutionRecord)
async def get_execution(
    request: Request,
    execution_id: str,
    context: RequestContext = Depends(get_request_context),
) -> ExecutionRecord:
    """Get execution details by ID.

    A valid nonterminal Valkey record overlays a stale durable row. Terminal
    detail always comes from Postgres, where output, tool calls, and errors are
    persisted completely.
    """
    store = _get_store(request)
    valkey = _get_valkey(request)

    # Current worker state takes precedence while the execution is live.
    if valkey is not None:
        try:
            state = await valkey.hgetall(f"exec:{execution_id}")
            if state:
                state_workspace = state.get("workspace_id")
                if state_workspace and state_workspace != context.workspace_id:
                    raise HTTPException(
                        status_code=404,
                        detail=f"Execution '{execution_id}' not found",
                    )
                try:
                    record = _valkey_state_to_record(state)
                except Exception as e:
                    logger.warning(
                        f"Skipping unparseable Valkey execution record "
                        f"{execution_id}: {e}"
                    )
                else:
                    if record.id != execution_id or not record.workspace_id:
                        logger.warning(
                            f"Skipping mismatched Valkey execution record "
                            f"{execution_id}"
                        )
                    elif not _is_readable(record, context):
                        raise HTTPException(
                            status_code=404,
                            detail=f"Execution '{execution_id}' not found",
                        )
                    elif not record.status.is_terminal:
                        return record
        except HTTPException:
            raise
        except Exception as e:
            logger.warning(f"Failed to get execution {execution_id} from Valkey: {e}")

    # Durable history is authoritative once an execution is terminal.
    try:
        execution = await store.get_execution(execution_id)
    except Exception as e:
        logger.error(f"Failed to get execution {execution_id} from Postgres: {e}")
        execution = None

    if execution:
        if not _is_readable(execution, context):
            raise HTTPException(
                status_code=404,
                detail=f"Execution '{execution_id}' not found",
            )
        return execution

    raise HTTPException(
        status_code=404,
        detail=f"Execution '{execution_id}' not found",
    )


def _is_readable(record: ExecutionRecord, context: RequestContext) -> bool:
    """Whether the caller may read this execution record."""
    return can_read_execution(
        context,
        workspace_id=record.workspace_id,
        user_id=record.user_id,
        script_id=record.script_id,
    )


async def _list_from_valkey(
    valkey,
    *,
    context: RequestContext,
    status: ExecutionStatus | None,
    started_after: datetime | None,
    started_before: datetime | None,
    script_id: str | None = None,
) -> list[ExecutionRecord]:
    """List nonterminal execution overlays from Valkey with in-memory filtering."""
    entries = await valkey.scan_hashes("exec:")
    records = []
    for _, state in entries:
        if not can_read_execution(
            context,
            workspace_id=state.get("workspace_id"),
            user_id=state.get("user_id"),
            script_id=state.get("script_id"),
        ):
            continue
        if status and state.get("status") != status.value:
            continue
        try:
            record_status = ExecutionStatus(state.get("status", "running"))
        except ValueError:
            continue
        if record_status.is_terminal:
            continue
        # Script filter (the run-history feed) — the hash carries script_id.
        if script_id and state.get("script_id") != script_id:
            continue
        started_at_str = state.get("started_at")
        if started_at_str:
            try:
                started = datetime.fromisoformat(started_at_str)
                if started_after and started < started_after:
                    continue
                if started_before and started > started_before:
                    continue
            except ValueError:
                pass
        # Per-record resilience: a single malformed record must not blank the
        # entire listing (it previously raised out of the whole scan).
        try:
            records.append(_valkey_state_to_record(state))
        except Exception as e:
            logger.warning(
                f"Skipping unparseable Valkey execution record "
                f"{state.get('execution_id', '?')}: {e}"
            )
    return records


def _valkey_state_to_record(state: dict) -> ExecutionRecord:
    """Convert a Valkey execution state dict to an ExecutionRecord."""
    started_at = datetime.now(UTC)
    if state.get("started_at"):
        try:
            started_at = datetime.fromisoformat(state["started_at"])
        except ValueError:
            pass

    completed_at = None
    if state.get("completed_at"):
        try:
            completed_at = datetime.fromisoformat(state["completed_at"])
        except ValueError:
            pass

    # token_usage may be a dict (current writers) or a JSON string (older
    # records). Coerce so a legacy string record doesn't fail validation and,
    # with it, blank the whole executions listing.
    token_usage = state.get("token_usage", {})
    if isinstance(token_usage, str):
        try:
            token_usage = json.loads(token_usage)
        except (ValueError, TypeError):
            token_usage = {}
    if not isinstance(token_usage, dict):
        token_usage = {}

    return ExecutionRecord(
        id=state.get("execution_id", ""),
        user_id=state.get("user_id", "system"),
        workspace_id=state.get("workspace_id", ""),
        session_id=state.get("session_id"),
        script_id=state.get("script_id"),
        started_at=started_at,
        completed_at=completed_at,
        status=ExecutionStatus(state.get("status", "running")),
        execution_mode=state.get("execution_mode"),
        input_messages=[],
        duration_ms=int(state["duration_ms"]) if state.get("duration_ms") else None,
        tool_call_count=int(state.get("tool_call_count", "0")),
        token_usage=token_usage,
        error=state.get("error"),
    )
