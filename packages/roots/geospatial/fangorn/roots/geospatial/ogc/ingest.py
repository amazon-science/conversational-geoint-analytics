"""Bounded connector ingest: hard limits, cursor checks and the result status.

Fangorn is an analysis platform, not a mirror of external services, so what a
connector brings in is bounded at three scopes:

- **One call** — the tool's own row cap (``max_features``) and the page byte
  cap (``fangorn.roots.core.paging``). Reaching it returns ``partial`` with a cursor.
- **One dataset, across continuations** — :class:`IngestLimits`. Reaching it
  returns ``limit_reached`` with no cursor. A query that matches more than a
  dataset may hold is continued like any other until the limit stops it; its
  status says so up front, so the agent can narrow it instead.
- **One execution** — enforced by Xylem, which sees every tool result.

The dataset limits are deployment settings. The agent cannot change them, and
a cursor cannot reset them: the rows and bytes a dataset holds are read from
storage on every continuation, never from the cursor. The row limit is exact
(each call's budget is what remains of it); the byte limit is measured between
calls, so one call can overshoot it by at most its own per-call bound.

A connector runs a query through :func:`run_bounded_ingest`, handing it three
connector-specific callables (count, resolve a sort property, write the pages);
the cursor checks, limits, cursor issue and the status line are the same for
every connector. See ``docs/adrs/2026/q4/bounded-connector-ingest.md``.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, nullcontext
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated

from mcp.types import TextContent
from pydantic import BaseModel, Field, SkipValidation
from pydantic_settings import SettingsConfigDict

from fangorn.heartwood.config.base import BaseLoadableSettings
from fangorn.heartwood.exceptions import ErrorCode, FangornError
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import IngestCursor, InvalidCursorError
from fangorn.roots.core.storage.continuation import ContinuationState
from fangorn.roots.geospatial.ogc.ingest_status import IngestStatus

if TYPE_CHECKING:
    from fangorn.roots.core.storage.base import BaseStorage


class IngestLimits(BaseLoadableSettings):
    """Hard limits on what one dataset may accumulate across continuations.

    Environment Variables:
        ROOTS_INGEST_DATASET_MAX_ROWS: Rows one dataset may hold (default 10000)
        ROOTS_INGEST_DATASET_MAX_BYTES: Stored bytes one dataset may hold
            (default 200 MB)
    """

    model_config = SettingsConfigDict(
        env_prefix="ROOTS_INGEST_", extra="ignore", hide_input_in_errors=True
    )

    dataset_max_rows: int = Field(
        default=10_000,
        ge=1,
        description=(
            "Rows one dataset may hold across a query and its continuations. "
            "A query matching more is continued until it reaches this, with "
            "dataset_max_rows on its status; the call that reaches it returns "
            "limit_reached with no cursor."
        ),
    )
    dataset_max_bytes: int = Field(
        default=200_000_000,
        ge=1,
        description=(
            "Bytes of stored data one dataset may hold. Checked between calls, "
            "so one call may overshoot it by at most its own row and page caps."
        ),
    )


class IngestQuery(BaseModel):
    """The query a connector tool runs: what a cursor records and resumes."""

    layer: str = Field(description="Layer or collection read")
    location: str | None = Field(default=None, description="Spatial filter (WKT)")
    filter_expression: str | None = Field(default=None, description="Attribute filter")


class IngestPlan(BaseModel):
    """What one call fetches and where it writes, decided before any fetch."""

    query: IngestQuery
    dataset_id: str = Field(description="Dataset written: this call's, or the cursor's")
    offset: int = Field(ge=0, description="Rows the dataset already holds")
    budget: int = Field(ge=1, description="Rows this call may fetch")
    sort_by: str | None = Field(default=None, description="Property pages order by")
    anchor: str | None = Field(
        default=None,
        description="Id of the feature just before offset, for a cursor call",
    )
    continuation: ContinuationState | None = Field(
        default=None, description="The existing dataset, for a cursor call"
    )


class WriteOutcome(BaseModel):
    """What a connector's page writer did with a plan."""

    # Passed through untouched, so not re-validated: a connector's response
    # is storage's own, and tests stand mocks in for it.
    response: Annotated[list[TextContent], SkipValidation] = Field(
        description="The storage response"
    )
    added: int = Field(ge=0, description="Rows written")
    last_id: str | None = Field(
        default=None,
        description=(
            "Id of the last feature written, which the next cursor anchors on; "
            "None when the source's features carry no id"
        ),
    )
    source_changed: bool = Field(
        default=False,
        description=(
            "Paging stopped because the source changed ahead of the offset "
            "(``PagingStats.source_changed``); the rows written are consistent"
        ),
    )


class IngestRefusedError(FangornError):
    """A connector refused a query or continuation before fetching anything."""

    error_code = ErrorCode.VALIDATION_ERROR


def snapshot_now() -> str:
    """The ``snapshot_at`` stamp for a query's first page.

    Returns:
        The current UTC time, ISO-8601, to the second.
    """
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


async def open_cursor(
    token: str,
    *,
    server: str,
    layer: str | None,
    workspace_id: str,
    storage: "BaseStorage",
    limits: IngestLimits,
) -> tuple[IngestCursor, "ContinuationState"]:
    """Validate a continuation cursor against the caller and the stored dataset.

    The gateway has already refused a cursor into a dataset the caller cannot
    write; this re-checks what the connector alone can see. Nothing in the
    cursor is trusted: its workspace must be the caller's, its dataset must
    exist there, and its offset must equal the rows the dataset holds, so a
    stale or edited cursor cannot skip, repeat or overwrite rows.

    Args:
        token: The cursor string the agent passed.
        server: This connector's source name; the cursor must be its own.
        layer: The layer this tool reads, or None for a tool that takes the
            layer as an argument (the cursor's is used).
        workspace_id: The caller's workspace, from the request context.
        storage: Dataset storage.
        limits: The dataset limits.

    Returns:
        The decoded cursor and the dataset's stored state.

    Raises:
        IngestRefusedError: If the cursor is malformed, foreign, stale, or its
            dataset is missing or already at a limit.
    """
    try:
        cursor = IngestCursor.decode(token)
    except InvalidCursorError as e:
        raise IngestRefusedError(str(e)) from e
    if cursor.server != server or (layer is not None and cursor.layer != layer):
        raise IngestRefusedError(
            "This cursor belongs to a different tool; pass it to the tool that "
            "returned it."
        )
    if cursor.workspace_id != workspace_id:
        raise IngestRefusedError(
            "This cursor belongs to another workspace.",
            error_code=ErrorCode.PERMISSION_DENIED,
        )
    if not storage.supports_continuation:
        raise IngestRefusedError(
            "This deployment cannot continue a query; narrow it instead."
        )
    state = await storage.open_continuation(workspace_id, cursor.dataset_id)
    if state is None:
        raise IngestRefusedError(
            f"The dataset this cursor continues ({cursor.dataset_id}) no longer "
            "exists; re-run the query.",
            error_code=ErrorCode.DATASET_NOT_FOUND,
        )
    if state.rows != cursor.offset:
        raise IngestRefusedError(
            f"This cursor is stale: the dataset holds {state.rows} rows, the "
            f"cursor resumes at {cursor.offset}. Use the cursor from the most "
            "recent result."
        )
    if state.rows >= limits.dataset_max_rows or state.bytes >= limits.dataset_max_bytes:
        raise IngestRefusedError(
            "This dataset has reached its size limit; work with the rows it "
            "holds or narrow the query.",
            error_code=ErrorCode.UPSTREAM_TOO_LARGE,
        )
    return cursor, state


def row_budget(max_features: int, held_rows: int, limits: IngestLimits) -> int:
    """Rows this call may fetch: its own cap, within what the dataset has left.

    Args:
        max_features: The call's row cap.
        held_rows: Rows the dataset already holds (0 for a first call).
        limits: The dataset limits.

    Returns:
        The call's row budget, at least 1 (``open_cursor`` refuses a full one).
    """
    return max(1, min(max_features, limits.dataset_max_rows - held_rows))


def decide_status(
    *,
    added: int,
    held_before: int,
    budget: int,
    matched: int | None,
    stored_bytes: int | None,
    limits: IngestLimits,
    next_cursor: IngestCursor | None,
    snapshot_at: str,
    source_changed: bool = False,
) -> IngestStatus:
    """Say how complete a written result is, and issue a cursor if it is not.

    More rows exist when the count says so, or — uncounted — when the call
    filled its whole budget. A dataset at a hard limit gets no cursor. A query
    that matched more than a dataset may hold still gets one; its status
    carries the limit so the agent knows the cursor cannot reach every match.

    Args:
        added: Rows this call wrote.
        held_before: Rows the dataset held before this call.
        budget: The call's row budget (:func:`row_budget`).
        matched: The query's counted matches, or None.
        stored_bytes: The dataset's stored bytes after the write, or None when
            unmeasured.
        limits: The dataset limits.
        next_cursor: The cursor resuming after this call's rows, or None when
            the backend cannot continue.
        snapshot_at: When the query's first page was fetched.
        source_changed: Paging stopped because the source changed ahead of
            the offset (:attr:`WriteOutcome.source_changed`).

    Returns:
        The status block for the tool's result.
    """
    total = held_before + added
    more = total < matched if matched is not None else added >= budget
    over_limit = matched is not None and matched > limits.dataset_max_rows
    base = {
        "rows": added,
        "total_rows": total,
        "matched": matched,
        "dataset_max_rows": limits.dataset_max_rows if over_limit else None,
        "snapshot_at": snapshot_at,
    }
    if source_changed:
        # Resuming at an offset over a changed source would skip or repeat
        # features, so there is no cursor: a fresh query is the way on.
        return IngestStatus(status="partial", reason="source_changed", **base)
    if not more:
        return IngestStatus(status="complete", **base)
    if added == 0:
        # Counted, short of the count, and the server sent nothing more (its
        # data changed, or it caps offsets): not complete, and no cursor,
        # since resuming at the same offset would get nothing again.
        return IngestStatus(status="partial", reason="source_ended", **base)
    if total >= limits.dataset_max_rows:
        return IngestStatus(status="limit_reached", reason="dataset_rows", **base)
    if stored_bytes is not None and stored_bytes >= limits.dataset_max_bytes:
        return IngestStatus(status="limit_reached", reason="dataset_bytes", **base)
    return IngestStatus(
        status="partial",
        reason="row_cap",
        cursor=next_cursor.encode() if next_cursor else None,
        ordering=next_cursor.ordering if next_cursor else None,
        **base,
    )


def log_status(status: IngestStatus, *, layer: str, dataset_id: str) -> None:
    """Emit the ``roots.ingest.*`` event for a result that is not complete.

    Args:
        status: The decided status.
        layer: The layer queried.
        dataset_id: The dataset written.
    """
    if status.status == "complete":
        return
    event = (
        "roots.ingest.limit"
        if status.status == "limit_reached"
        else ("roots.ingest.partial")
    )
    logger.info(
        event,
        reason=status.reason,
        layer=layer,
        dataset_id=dataset_id,
        rows=status.rows,
        total_rows=status.total_rows,
        matched=status.matched,
        has_cursor=status.cursor is not None,
    )


# One lock per dataset being continued, held from the cursor check through the
# write, so two calls with the same cursor cannot both append, and a failing
# call's rollback cannot remove rows another call committed. Entries are
# reference-counted and dropped when no call holds or awaits them.
_CONTINUATION_LOCKS: dict[tuple[str, str], tuple[asyncio.Lock, int]] = {}


@asynccontextmanager
async def _continuation_lock(key: tuple[str, str]) -> AsyncIterator[None]:
    """Serialize continuations of one dataset within this process.

    Args:
        key: ``(workspace_id, dataset_id)`` of the dataset continued.

    Yields:
        Once this call holds the dataset's lock.
    """
    lock, users = _CONTINUATION_LOCKS.get(key, (asyncio.Lock(), 0))
    _CONTINUATION_LOCKS[key] = (lock, users + 1)
    try:
        async with lock:
            yield
    finally:
        lock, users = _CONTINUATION_LOCKS[key]
        if users <= 1:
            del _CONTINUATION_LOCKS[key]
        else:
            _CONTINUATION_LOCKS[key] = (lock, users - 1)


def _continuation_key(cursor: str | None, workspace_id: str) -> tuple[str, str] | None:
    """The dataset a cursor call appends to, or None for a first call.

    An undecodable cursor yields None: :func:`open_cursor` refuses it.
    """
    if not cursor:
        return None
    try:
        return (workspace_id, IngestCursor.decode(cursor).dataset_id)
    except InvalidCursorError:
        return None


async def run_bounded_ingest(
    *,
    server: str,
    query: IngestQuery,
    cursor: str | None,
    max_features: int,
    workspace_id: str,
    tool_call_id: str,
    storage: "BaseStorage",
    limits: IngestLimits,
    can_resume: bool,
    count: Callable[[IngestQuery], Awaitable[int | None]],
    resolve_sort: Callable[[str], Awaitable[str | None]],
    write: Callable[[IngestPlan], Awaitable[WriteOutcome]],
) -> list[TextContent]:
    """Run a connector query, or continue one, within the ingest limits.

    A first call counts the query and picks a property to order its pages by.
    A cursor call resumes where the cursor says, after :func:`open_cursor`
    checks it against the caller and the stored dataset, and appends to that
    dataset. Either way
    the result ends with an ``Ingest status`` line.

    Continuations of one dataset are serialized within this process
    (:func:`_continuation_lock`), with the offset check run under the lock: a
    second call with the same cursor is refused as stale rather than appending
    twice, and a failing call's rollback cannot remove another call's rows.
    Replicas of one connector are not coordinated.

    A cursor is issued only where its resume can be checked: it carries the id
    of the last feature written (``anchor``), which the next call must find
    just before its offset, or the layer is sorted on a unique property. A
    layer with neither gets a partial result with no cursor, and a cursor
    with neither (from before anchors) is refused.

    Args:
        server: The connector's source name, which its cursors carry.
        query: The query as the caller passed it.
        cursor: The ``ingest_cursor`` argument, or None for a first call.
        max_features: The call's row cap.
        workspace_id: The caller's workspace.
        tool_call_id: This call's id — the dataset a first call creates.
        storage: Dataset storage.
        limits: The dataset limits.
        can_resume: Whether a later call could resume this query: the storage
            appends to a dataset and the source pages at an offset. Without it
            a capped result is reported partial with no cursor.
        count: Counts the query's matches, or None if it cannot.
        resolve_sort: Finds a property of a layer that orders pages stably.
        write: Fetches and writes the planned pages, checking each page
            against the previous one's last feature (and the first against
            the plan's ``anchor``); says what it wrote.

    Returns:
        The storage response with the status line on its preview.

    Raises:
        IngestRefusedError: For an unusable cursor.
    """
    key = _continuation_key(cursor, workspace_id)
    async with _continuation_lock(key) if key else nullcontext():
        if cursor:
            if query.location is not None or query.filter_expression is not None:
                raise IngestRefusedError(
                    "An ingest_cursor continues its own query: pass it without "
                    "location or filter_expression."
                )
            prior, continuation = await open_cursor(
                cursor,
                server=server,
                layer=query.layer,
                workspace_id=workspace_id,
                storage=storage,
                limits=limits,
            )
            if prior.sort_by is None and prior.anchor is None:
                raise IngestRefusedError(
                    "This cursor cannot be continued safely: it does not record "
                    "where the previous call stopped, and this layer has no "
                    "stable sort. Re-run the query (narrower, if it is large)."
                )
            query = IngestQuery(
                layer=prior.layer,
                location=prior.location,
                filter_expression=prior.filter_expression,
            )
            plan = IngestPlan(
                query=query,
                dataset_id=prior.dataset_id,
                offset=continuation.rows,
                budget=row_budget(max_features, continuation.rows, limits),
                sort_by=prior.sort_by,
                anchor=prior.anchor,
                continuation=continuation,
            )
            matched, snapshot_at = prior.matched, prior.snapshot_at
        else:
            snapshot_at = snapshot_now()
            matched = await count(query)
            plan = IngestPlan(
                query=query,
                dataset_id=tool_call_id,
                offset=0,
                budget=row_budget(max_features, 0, limits),
                sort_by=await resolve_sort(query.layer) if can_resume else None,
            )

        outcome = await write(plan)
        response, added = outcome.response, outcome.added

        total = plan.offset + added
        next_cursor = None
        stored_bytes = None
        checkable = plan.sort_by is not None or outcome.last_id is not None
        if can_resume and added and checkable:
            after = await storage.open_continuation(workspace_id, plan.dataset_id)
            stored_bytes = after.bytes if after else None
            next_cursor = IngestCursor(
                server=server,
                layer=query.layer,
                location=query.location,
                filter_expression=query.filter_expression,
                sort_by=plan.sort_by,
                anchor=outcome.last_id,
                offset=total,
                matched=matched,
                workspace_id=workspace_id,
                dataset_id=plan.dataset_id,
                snapshot_at=snapshot_at,
            )
        status = decide_status(
            added=added,
            held_before=plan.offset,
            budget=plan.budget,
            matched=matched,
            stored_bytes=stored_bytes,
            limits=limits,
            next_cursor=next_cursor,
            snapshot_at=snapshot_at,
            source_changed=outcome.source_changed,
        )
        log_status(status, layer=query.layer, dataset_id=plan.dataset_id)
        return status.append_to(response)
