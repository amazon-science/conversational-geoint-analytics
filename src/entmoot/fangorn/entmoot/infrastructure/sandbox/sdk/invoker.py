"""Async-to-sync bridge for SDK tool invocations.

The SDKToolInvoker runs inside a ThreadPoolExecutor thread (the sandbox
uses plain exec, not RestrictedPython). It uses
asyncio.run_coroutine_threadsafe() to schedule async gateway calls on
the main event loop, then blocks on the future result.
"""

import asyncio
import difflib
import functools
import inspect
import json
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from copy import deepcopy
from typing import TYPE_CHECKING, Any, TypeVar

from pydantic import BaseModel

from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.interfaces.tool_gateway import IToolGateway
from fangorn.entmoot.domain.local_tool_suites import (
    POLLED_LOCAL_TOOLS,
    READ_ONLY_LOCAL_TOOLS,
    REPEATABLE_EFFECT_TOOLS,
    SCRIPT_DENIED_TOOLS,
)
from fangorn.entmoot.domain.models.call_log import CallLogEntry
from fangorn.entmoot.domain.models.client_capability import ClientCapability
from fangorn.entmoot.domain.models.sandbox import TurnStop
from fangorn.entmoot.domain.tool_policy import ToolRateLimitedError
from fangorn.heartwood import RequestContext
from fangorn.heartwood.exceptions import ErrorCode, is_retryable
from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp.http_auth_middleware import set_request_context
from fangorn.heartwood.models import (
    PaginatedResponse,
    ResolvedCitation,
    ServerRegistration,
    ToolInvocationResult,
    ToolSearchResult,
)
from fangorn.heartwood.streaming.events import (
    BaseEvent,
    CitationEvent,
    StatusEvent,
    ToolCallEvent,
    ToolReturnEvent,
    UIActionEvent,
)
from fangorn.heartwood.utils.naming import decode_qualified_name

_T = TypeVar("_T")

if TYPE_CHECKING:
    from fangorn.entmoot.domain.interfaces.local_tools import ILocalToolHandler
    from fangorn.entmoot.domain.interfaces.map_snapshot_inbox import IMapSnapshotInbox
    from fangorn.entmoot.domain.interfaces.tool_policy import IToolPolicy
    from fangorn.entmoot.domain.models.map_snapshot import MapSnapshotSubmission

_THRASH_GUARD_MARKER = "[sandbox-thrash-guard]"

# Prefixes of the errors ``invoke`` raises into the sandbox cell. The eval
# harness parses them out of cell stdout to count tool failures, so build every
# message with ``format_sdk_tool_failure`` rather than an inline f-string.
SDK_TOOL_FAILED = "SDK tool failed"
SDK_TOOL_TIMED_OUT = "SDK tool timed out"
SDK_TOOL_ERROR = "SDK tool error"

_POLL_EXEMPT_TOOLS: frozenset[str] = frozenset({
    "roots-mlops-training_GetTrainingJobStatus",
    # ml.deploy() polls this on a fixed cadence while it waits for the endpoint
    # to become READY — a cheap K8s GET with identical args each time, so it
    # must be exempt from the identical-call refusal and the call budget (same
    # as job-status polling), or the readiness wait would trip the thrash guard.
    "roots-mlops-kserve_GetEndpoint",
})


_TOOL_LOOKUP_CODES = frozenset({ErrorCode.TOOL_NOT_FOUND, ErrorCode.SERVER_NOT_FOUND})


def _may_be_wrong_tool_name(error_code: str | None) -> bool:
    """Whether an error could mean the call named a tool that does not exist.

    A tool that ran and answered "not found" about its own argument (a dataset
    id, say) carries its own code; suggesting a different tool name for it would
    send the agent after the wrong fix.
    """
    if not error_code:
        return True
    try:
        return ErrorCode(error_code) in _TOOL_LOOKUP_CODES
    except ValueError:
        return True


def _error_class_tag(error_code: str | None) -> str:
    """Render ``" [CODE, retryable]"``, ``" [CODE, not retryable]"`` or ``" [CODE]"``.

    Retryability is stated only when the code settles it (``is_retryable``);
    a catch-all or unrecognised code gets the bare ``[CODE]`` so the agent is not
    told to give up on, or keep hammering, a failure nobody classified.
    """
    if not error_code:
        return ""
    retryable = is_retryable(error_code)
    if retryable is None:
        return f" [{error_code}]"
    return f" [{error_code}, {'retryable' if retryable else 'not retryable'}]"


def format_sdk_tool_failure(
    prefix: str,
    qualified_name: str,
    detail: str,
    error_code: str | None = None,
) -> str:
    """Render a failed SDK tool call as ``<prefix> (<tool>) [CODE, …]: <detail>``.

    The bracketed class is present only when the tool reported a code, so the
    agent can tell a transient failure worth retrying from one that needs a
    different approach.

    Args:
        prefix: One of ``SDK_TOOL_FAILED``, ``SDK_TOOL_TIMED_OUT``,
            ``SDK_TOOL_ERROR``.
        qualified_name: The tool's qualified name.
        detail: Error text, or the timeout for ``SDK_TOOL_TIMED_OUT``.
        error_code: The ``ErrorCode`` value the tool reported, if any.

    Returns:
        The message raised into the sandbox cell.
    """
    return f"{prefix} ({qualified_name}){_error_class_tag(error_code)}: {detail}"


def catalog_full(func: Callable[..., Any]) -> Callable[..., Any]:
    """Mark an SDK verb whose docstring must ship whole in the catalogue.

    Most verb descriptions are budgeted to a paragraph boundary; a verb whose
    docstring states a CONTRACT the agent must satisfy (``ml.train``'s training
    requirements) opts out so a truncated one never fails at run time. The opt-out
    lives here as an attribute rather than an inline docstring marker so no
    agent-facing surface — the catalogue, ``help(namespace)`` or ``help(verb)`` —
    ever renders the marker text.
    """
    func._catalog_full = True  # type: ignore[attr-defined]
    return func


# Side-effecting verbs exempt from the IDENTICAL-arguments guard only — each run
# is a new execution against live data, so "the result will be identical" is
# untrue for them. The total budget still bounds them (see ``_guard_thrash``).
_REPEATABLE_EFFECT_TOOLS: frozenset[str] = REPEATABLE_EFFECT_TOOLS

# Gateway verbs that change NOTHING a later call could read. The sandbox cannot
# ask: roots declares readOnlyHint in MCPToolAnnotations but the gateway does not
# forward it, so the classification lives here alongside the other gateway
# policy sets (_POLL_EXEMPT_TOOLS, _MODEL_AUTHORING_PATTERNS).
#
# Read-only is the list because writes cannot be enumerated: a
# ``data.sources.<slug>()`` fetch takes its tool name from the catalogue at run
# time and persists a dataset, so no static set of writers can be complete. An
# omission here costs one extra dispatch; an omission from a writer list would
# serve the agent pre-write state and call it current.
_GATEWAY_READ_ONLY_TOOLS: frozenset[str] = frozenset({
    "roots-platform-analytics_SummarizeDataset",
    "roots-platform-artifacts_GetArtifact",
    "roots-mlops-capabilities_ListCapabilities",
    "roots-mlops-capabilities_ListCapabilityVersions",
    "roots-mlops-kserve_GetEndpoint",
    "roots-mlops-kserve_ListEndpoints",
    "roots-mlops-training_GetExperiment",
    "roots-mlops-training_GetRegisteredModel",
    "roots-mlops-training_GetRun",
    "roots-mlops-training_GetTrainingJobStatus",
    "roots-mlops-training_GetTrainingMetrics",
    "roots-mlops-training_ListExperiments",
    "roots-mlops-training_ListRegisteredModels",
    "roots-mlops-training_ListRuns",
    "xylem-workspace_GetDatasetSchema",
    "xylem-workspace_ListWorkspaceDatasets",
    "xylem-workspace_ResolveCitations",
    "xylem-workspace_SearchDatasets",
    # Drives the client's view, not workspace state, so no enumeration goes stale.
    "xylem-workspace_UIAction",
})

# Every verb whose result survives another call. Anything else is treated as a
# write (see ``_invalidate_after_write``).
_READ_ONLY_TOOLS: frozenset[str] = READ_ONLY_LOCAL_TOOLS | _GATEWAY_READ_ONLY_TOOLS

_MODEL_AUTHORING_PATTERNS: tuple[str, ...] = (
    "roots-mlops-training_",
    "roots-mlops-kserve_",
    "RegisterCapability",
    "EvaluateCapabilityVersion",
    "PublishCapabilityVersion",
    "DeleteCapability",
    "DeleteEndpoint",
)

# Tools a saved script must not reach. Script lifecycle verbs are recursive and
# self-scheduling with no recursion guard anywhere, so a script must not spawn or
# schedule further scripts; read verbs (ListScripts/GetScript) stay allowed.
SCRIPT_DENIED_TOOL_PATTERNS: tuple[str, ...] = (
    *SCRIPT_DENIED_TOOLS,
    *_MODEL_AUTHORING_PATTERNS,
)
SCRIPT_DENIAL_REASON = (
    "Script-lifecycle and model-authoring verbs are denied here — an unattended "
    "run must not mint infrastructure."
)

# Chat builds a model only through the model-builder's build, never by calling
# the training and serving tools itself. DeleteCapability stays allowed so a user
# can remove a capability from a conversation.
CHAT_DENIED_TOOL_PATTERNS: tuple[str, ...] = tuple(
    pattern for pattern in _MODEL_AUTHORING_PATTERNS if pattern != "DeleteCapability"
)
CHAT_DENIAL_REASON = (
    "Chat does not train, deploy or register models itself. Build a capability "
    "with the automl skill, which hands the build to a model-builder worker."
)

# The capabilities server's own management verbs. They carry the ``capabilities``
# tool_group at the server level but are not deployed models, so enumeration and
# search exclude them from the ``capabilities`` namespace.
_CAPABILITY_MANAGEMENT_TOOLS: frozenset[str] = frozenset({
    "RegisterCapability",
    "EvaluateCapabilityVersion",
    "PublishCapabilityVersion",
    "DeleteCapability",
    "DeleteEndpoint",
    "ListCapabilities",
    "ListCapabilityVersions",
})


def _in_group(result: "ToolSearchResult", tool_group: str) -> bool:
    """Keep a tool for a ``tool_group`` enumeration/search.

    The gateway's ``tool_group`` filter is "global (NULL) OR this group", so
    drop any NULL-group server that rides along. For the capabilities group,
    also drop the server's own management verbs (Register/Delete/List) — they
    carry the group at the server level but are not capabilities, so they must
    not appear in ``dir(capabilities)`` or the resolver.
    """
    if result.server is None or result.server.tool_group != tool_group:
        return False
    if (
        tool_group == _CAPABILITY_TOOL_GROUP
        and result.tool is not None
        and result.tool.name in _CAPABILITY_MANAGEMENT_TOOLS
    ):
        return False
    return True


# tool_group the platform stamps on external data-connector servers (esri/ogc);
# ``list_sources`` enumerates it as ``data.sources``. Must match the helm literal.
_DATA_SOURCE_TOOL_GROUP = "data-layers"

# tool_group the platform stamps on the capabilities server (deployed models, no
# first-class SDK method); ``list_capabilities`` enumerates it as the
# ``capabilities`` namespace. Must match the helm literal.
_CAPABILITY_TOOL_GROUP = "capabilities"

# Keys surfaced from a dataset-shaped result on the stream; excludes row data,
# geojson, and previews so a ToolReturnEvent stays light. ``mime_type`` lets the
# client pick an artifact renderer without a metadata fetch.
_COMPACT_RESULT_KEYS = (
    "id",
    "title",
    "rows",
    "size",
    "structure",
    "kind",
    "mime_type",
)
_COMPACT_TEXT_MAX = 280

# Cap on a single recorded string argument. The recorded copy feeds the stream,
# the call log, and the suspend snapshot — none of which read the payload — so an
# oversized value (base64 DataFrame, long WKT) is truncated to a marker.
_COMPACT_ARG_MAX = 2_000

# Fields kept when a dataset REFERENCE rides in as an argument. Passing a
# WorkspaceObject handle serializes the whole ref — schema, extent, table format
# — so a two-line `analytics.sql` records hundreds of lines of metadata the
# gateway re-resolves from the id anyway. These are the fields a reader
# actually uses.
_COMPACT_REF_KEYS = ("id", "title", "table_name")

# A ref is recognised by its workspace-object shape — an id PLUS an object-only
# field — so an unrelated dict argument that happens to carry an ``id`` is left
# untouched.
_REF_MARKER_KEYS = ("table_name", "structure", "mime_type")

# UI actions that explicitly put a dataset in front of the user. The invoker
# tracks accepted actions from the SDK so chat's automatic fallback does not
# override an explicit choice. Keep this narrower than all dataset-bearing
# actions: changing a layer style alone does not make a dataset visible.
_DATASET_SURFACING_UI_ACTIONS: frozenset[str] = frozenset({
    "set_active_dataset",
    "open_dataset",
    "filter_dataset",
})


def _compact_arg_ref(value: Any) -> Any:
    """Reduce a dataset-ref argument to its identifying fields; pass others through."""
    if not isinstance(value, dict) or not isinstance(value.get("id"), str):
        return value
    if not any(key in value for key in _REF_MARKER_KEYS):
        return value
    return {key: value[key] for key in _COMPACT_REF_KEYS if key in value}


def _compact_log_args(arguments: dict[str, Any]) -> dict[str, Any]:
    """Shrink bulky argument values for anything that RECORDS a call.

    Returns a shallow copy with any string value longer than
    ``_COMPACT_ARG_MAX`` replaced by a short ``<N chars elided>`` marker, and any
    dataset ref (or list of them) reduced to ``_COMPACT_REF_KEYS``. The real
    ``arguments`` still reach the gateway unchanged — only the recorded copy
    (stream event, call log) is compacted, so neither carries a multi-MB payload
    (workspace.save's base64 parquet) or a full dataset schema per call.
    """
    compact: dict[str, Any] = {}
    for key, value in arguments.items():
        if isinstance(value, str) and len(value) > _COMPACT_ARG_MAX:
            compact[key] = f"<{len(value)} chars elided>"
        elif isinstance(value, list):
            compact[key] = [_compact_arg_ref(item) for item in value]
        else:
            compact[key] = _compact_arg_ref(value)
    return compact


def _compact_result(serialized: Any, datastore_ref: str | None) -> Any:
    """Reduce a tool result to a light stream payload.

    A WorkspaceObject/dataset dict → its ref fields (id/title/rows/…); a text
    dict → a truncated snippet; anything else → a small marker. Never emits
    row data, GeoJSON, or previews onto the SSE stream.
    """
    if isinstance(serialized, dict):
        compact = {k: serialized[k] for k in _COMPACT_RESULT_KEYS if k in serialized}
        if compact:
            if datastore_ref and "id" not in compact:
                compact["id"] = datastore_ref
            return compact
        text = serialized.get("text")
        if isinstance(text, str):
            return {"text": text[:_COMPACT_TEXT_MAX]}
        if datastore_ref:
            return {"id": datastore_ref}
        return {"ok": True}
    if isinstance(serialized, list):
        return {"count": len(serialized)}
    if isinstance(serialized, str):
        return {"text": serialized[:_COMPACT_TEXT_MAX]}
    return {"ok": True}


def _looks_empty(serialized: Any) -> bool:
    """True if a round-tripped tool result carries no usable data.

    A source/query that returned zero rows is a common, legitimate reason to
    re-issue a call (retry a transiently-empty feed, re-check after adjusting a
    filter), so the thrash guard treats it like an error rather than a
    productive repeat. Recognizes the dataset-receipt shape (a persisted object
    reporting a row count of 0 under ``rows``/``size``) and empty collections;
    anything ambiguous is treated as NON-empty so a real result is never
    mislabeled (the total-call budget remains the backstop either way).
    """
    if serialized is None:
        return True
    if isinstance(serialized, (list, str)):
        return len(serialized) == 0
    if isinstance(serialized, dict):
        for count_key in ("rows", "size", "count", "row_count"):
            if count_key in serialized:
                try:
                    return int(serialized[count_key]) == 0
                except (TypeError, ValueError):
                    return False
    return False


class _ReplayCachedResult(Exception):  # noqa: N818 — control signal, not an error
    """Internal: the identical guard has a cached result to replay instead."""

    def __init__(self, result: Any, tool: str, seen: int) -> None:
        self.result = result
        self.tool = tool
        self.seen = seen
        super().__init__(f"replaying cached result for {tool}")


def _attach_notice(payload: Any, notice: str) -> None:
    """Attach a runtime note to a tool result, whatever shape it took.

    Sets ``note`` on a dict payload or a pydantic handle (``extra="allow"``
    captures it as ``model_extra``). The handle's own ``repr`` is compact, so it
    prints the note through ``sdk/notices.notice_suffix``; a result that is
    neither (a DataFrame from ``analytics.sql``) is announced by its framer. Best-effort: a
    payload that accepts neither is left alone rather than failing the call — the
    note is guidance, never load-bearing.
    """
    try:
        if isinstance(payload, dict):
            existing = payload.get("note")
            payload["note"] = f"{existing}\n{notice}" if existing else notice
        else:
            setattr(payload, "note", notice)
    except Exception:  # noqa: BLE001 — guidance must never break a good call
        logger.debug("Could not attach loop notice to result")


def _encoded_size(serialized: Any, ceiling: int) -> int:
    """Encoded byte length, abandoned once it passes ``ceiling``.

    The exact size only matters for a result small enough to cache. Encoding the
    rest in full was pure waste on the path this cache sits on — xylem lifts whole
    SQL result sets onto the handle, so a multi-MB inline result paid a complete
    ``json.dumps`` plus the transient string on every call to be thrown away. The
    encode is CPU-bound and holds the GIL, so a worker running several executions
    paid it across all of them.

    Returns ``ceiling + 1`` for anything larger, which is all the caller needs.
    """
    size = 0
    for chunk in json.JSONEncoder(default=str).iterencode(serialized):
        size += len(chunk)
        if size > ceiling:
            return ceiling + 1
    return size


class SDKToolError(RuntimeError):
    """A tool that ran and reported an error, with the code it classified it as.

    A ``RuntimeError`` like every other failed call, so sandbox code sees no
    difference. A caller that acts on the kind of failure reads ``error_code``
    (a ``heartwood`` ``ErrorCode`` value, or None) rather than matching the text.
    """

    def __init__(self, message: str, *, error_code: str | None = None) -> None:
        super().__init__(message)
        self.error_code = error_code


class BridgeRefusedError(RuntimeError):
    """The sync→async bridge refused to schedule a call (closed loop or loop thread).

    A programming or lifecycle error rather than a tool failure. Tool-call
    callers (``invoke``, the gateway searches) re-raise it unwrapped instead of
    reporting it as the call failing; best-effort callers (event publish,
    artifact lineage) log and drop it.
    """


def guard_not_on_loop_thread(loop: asyncio.AbstractEventLoop, operation: str) -> None:
    """Fail fast if the sync bridge is entered from ``loop``'s own thread.

    The bridge (``run_coroutine_threadsafe(coro, loop).result()``) is only
    valid from a DIFFERENT thread than the one driving ``loop``: it schedules
    ``coro`` onto the loop and blocks the calling thread for the result. Called
    from the loop thread itself, ``.result()`` parks the very thread that must
    run ``coro`` — a self-deadlock the caller only escapes at the timeout, with
    the coroutine never starting.

    This is a programming-error invariant, not a runtime condition: SDK calls
    must originate inside ``execute_python`` (a worker thread) or another
    non-loop thread. If this fires, loop-thread code is driving discovery/
    invocation synchronously (e.g. ``dir(ns)`` during prompt building) — that
    must be fixed at the call site (describe with a bare invoker, or hop to a
    thread) rather than reaching the bridge. Raising immediately turns a silent
    hang into a loud, located failure.

    Args:
        loop: The loop the bridge would schedule onto.
        operation: Caller label for the error message.

    Raises:
        BridgeRefusedError: If called on ``loop``'s thread.
    """
    try:
        on_loop = asyncio.get_running_loop() is loop
    except RuntimeError:
        on_loop = False
    if on_loop:
        raise BridgeRefusedError(
            f"SDK {operation} was called on the event-loop thread — the sync "
            "gateway bridge would self-deadlock. SDK calls must run off the "
            "loop (inside execute_python or another worker thread); do not "
            "trigger live enumeration (dir()/list_*) from loop-thread code."
        )


def run_on_loop(
    loop: asyncio.AbstractEventLoop,
    coro: Any,
    *,
    timeout: float,
    operation: str,
) -> Any:
    """Run ``coro`` on ``loop`` from a sandbox thread and block for its result.

    The shared sync→async bridge. It refuses a closed loop (sandbox threads are
    not joined on shutdown, so a late call can outlive the run's loop), refuses
    the loop's own thread (see :func:`guard_not_on_loop_thread`), and cancels
    the scheduled coroutine on timeout so a hung call does not keep running on
    the loop after the caller has given up.

    Args:
        loop: The owning event loop.
        coro: The coroutine to run. Closed unstarted if the bridge refuses it.
        timeout: Seconds to wait for the result.
        operation: Caller label for error messages.

    Returns:
        The coroutine's result.

    Raises:
        BridgeRefusedError: If the loop is closed or this is the loop's thread.
        TimeoutError: If the result does not arrive within ``timeout``.
    """
    try:
        if loop.is_closed():
            raise BridgeRefusedError(
                f"SDK {operation} unavailable: this run's event loop has closed "
                "(the run was likely cancelled or already finished)."
            )
        guard_not_on_loop_thread(loop, operation)
    except BridgeRefusedError:
        coro.close()
        raise
    future = asyncio.run_coroutine_threadsafe(coro, loop)
    try:
        return future.result(timeout=timeout)
    except TimeoutError:
        future.cancel()
        raise


class SDKToolInvoker:
    """Bridges sync sandbox calls to async IToolGateway.invoke_tool().

    The RequestContext must be passed at construction time because
    ContextVar values don't propagate from ThreadPoolExecutor threads
    to tasks created via run_coroutine_threadsafe.
    """

    def __init__(
        self,
        gateway: IToolGateway,
        loop: asyncio.AbstractEventLoop,
        timeout: float = 120.0,
        request_context: RequestContext | None = None,
        wrap_objects: bool = False,
        denied_patterns: tuple[str, ...] = (),
        denial_reason: str = SCRIPT_DENIAL_REASON,
        publish: "Callable[[BaseEvent], Awaitable[None]] | None" = None,
        response_id: str | None = None,
        max_identical_calls: int = EntmootConfig.model_fields[
            "sandbox_max_identical_calls"
        ].default,
        max_total_calls: int = EntmootConfig.model_fields[
            "sandbox_max_total_calls"
        ].default,
        replay_max_bytes: int = EntmootConfig.model_fields[
            "sandbox_replay_max_bytes"
        ].default,
        replay_cache_max_bytes: int = EntmootConfig.model_fields[
            "sandbox_replay_cache_max_bytes"
        ].default,
        repeat_effect_notice_floor: int = EntmootConfig.model_fields[
            "sdk_repeat_effect_notice_floor"
        ].default,
        tool_name_hint_max_matches: int = EntmootConfig.model_fields[
            "sdk_tool_name_hint_max_matches"
        ].default,
        max_replays_per_signature: int = EntmootConfig.model_fields[
            "sandbox_max_replays_per_signature"
        ].default,
        session_execution_ids: list[str] | None = None,
        local_tools: "ILocalToolHandler | None" = None,
        tool_policy: "IToolPolicy | None" = None,
        map_snapshots: "IMapSnapshotInbox | None" = None,
        client_capabilities: frozenset[ClientCapability] = frozenset(),
    ) -> None:
        self._gateway = gateway
        self._loop = loop
        # Mailbox for the browser's replies to ui.snapshot(). None where no
        # browser can answer (saved and scheduled script runs).
        self._map_snapshots = map_snapshots
        # What the turn's client can answer, decided once by the executor.
        self._client_capabilities = client_capabilities
        # Images an SDK call attached for the model, keyed by the
        # execute_python step that made the call; drained into that step's
        # tool result. The owner is bound on the sandbox thread running the
        # cell (``bind_cell``), not read from ``_parent_tool_id``: Strands
        # dispatches concurrent cells, whose set/clear of that shared field
        # interleave. A timed-out cell is abandoned so a late image is dropped.
        self._attached_images: list[tuple[str | None, dict[str, Any]]] = []
        self._attached_images_lock = threading.Lock()
        self._cell = threading.local()
        self._abandoned_cells: set[str | None] = set()
        # Every execution id of this chat session (all turns), for session-scoped
        # artifact lineage: record_artifact_lineage hands these to Xylem so an
        # artifact credits the whole conversation's data, not just the turn it was
        # saved in. Empty → this invoker's own execution only.
        self._session_execution_ids = session_execution_ids or []
        self._local_tools = local_tools
        # Platform tool controls: each principal's calls are charged to shared
        # per-minute allowances (per tool, per server, global). None applies none.
        self._tool_policy = tool_policy
        self._call_log: list[CallLogEntry] = []
        self._timeout = timeout
        self._request_context = request_context
        self._max_identical_calls = max_identical_calls
        self._max_total_calls = max_total_calls
        self._replay_max_bytes = replay_max_bytes
        self._call_signatures: dict[tuple[str, str], int] = {}
        self._unproductive_counts: dict[tuple[str, str], int] = {}
        self._tool_name_hint_max_matches = tool_name_hint_max_matches
        self._repeat_effect_notice_at = max(
            repeat_effect_notice_floor, max_identical_calls
        )
        self._pending_notices: dict[tuple[str, str], str] = {}
        self._replay_cache_bytes = replay_cache_max_bytes
        self._replayable: OrderedDict[tuple[str, str], Any] = OrderedDict()
        self._replay_sizes: dict[tuple[str, str], int] = {}
        self._replay_bytes = 0
        self._max_replays_per_signature = max_replays_per_signature
        self._replays_served: dict[tuple[str, str], int] = {}
        self._total_calls = 0
        self._budget_exhausted = False
        self._turn_stop: TurnStop | None = None
        self._publish = publish
        self._response_id = response_id
        self._parent_tool_id: str | None = None
        self._surfaced_dataset = False
        self._citation_numbers: dict[tuple[str, str], int] = {}
        self._wrap_objects = wrap_objects
        self._denied_patterns = denied_patterns
        self._denial_reason = denial_reason

    @property
    def budget_exhausted(self) -> bool:
        """True once this invoker refused a call for exceeding the total budget."""
        return self._budget_exhausted

    def end_turn(self, reason: TurnStop) -> None:
        """Ask the executor to end this agent's turn after the current tool call.

        For a namespace whose refusal the agent keeps retrying: the executor
        stops the stream, since another refusal would only cost another
        model round-trip.
        """
        self._turn_stop = reason

    @property
    def stop_reason(self) -> TurnStop | None:
        """Why this agent's turn must end now, or None to carry on."""
        if self._budget_exhausted:
            return TurnStop.TOOL_BUDGET_EXHAUSTED
        return self._turn_stop

    @property
    def workspace_id(self) -> str | None:
        """The session's workspace id, if a request context is bound.

        Tolerates a partially-constructed invoker: ``coerce_ref`` is a pure
        normalizer that callers legitimately reach through an instance built with
        ``__new__`` (no ``__init__``), so reading the context must not raise.
        """
        context = getattr(self, "_request_context", None)
        return context.workspace_id if context else None

    @property
    def has_surfaced_dataset(self) -> bool:
        """Whether Xylem accepted a dataset-surfacing UI action."""
        return self._surfaced_dataset

    def set_parent_tool_id(self, tool_use_id: str | None) -> None:
        """Set (or clear with None) the enclosing execute_python step's id."""
        self._parent_tool_id = tool_use_id

    @property
    def response_id(self) -> str | None:
        """The turn's execution id this invoker's events are published under."""
        return getattr(self, "_response_id", None)

    @property
    def can_request_map_snapshot(self) -> bool:
        """Whether a browser can be asked for a map snapshot in this run."""
        return (
            ClientCapability.MAP_SNAPSHOT in self._client_capabilities
            and self._map_snapshots is not None
            and self._publish is not None
            and bool(self._response_id)
        )

    @property
    def client_capabilities(self) -> frozenset[ClientCapability]:
        """What this turn's client can answer, as the executor decided it.

        Empty for spawned workers and script runs, which have no browser.
        """
        return self._client_capabilities

    @property
    def map_snapshot_wait_s(self) -> float:
        """How long ``ui.snapshot()`` waits for the browser (0 without a mailbox)."""
        return self._map_snapshots.wait_s if self._map_snapshots is not None else 0.0

    def wait_for_map_snapshot(
        self, request_id: str, timeout_s: float
    ) -> "MapSnapshotSubmission | None":
        """Block this sandbox thread until the browser answers ``request_id``.

        Args:
            request_id: The id the ``capture_map_snapshot`` action carried.
            timeout_s: Seconds to wait for the browser.

        Returns:
            The browser's reply, or None when none arrived in time (or no
            mailbox is configured).
        """
        if self._map_snapshots is None or not self._response_id:
            return None
        try:
            return run_on_loop(
                self._loop,
                self._map_snapshots.wait_for(self._response_id, request_id, timeout_s),
                # The mailbox enforces timeout_s; the margin only stops a hung
                # store from parking the sandbox thread.
                timeout=timeout_s + 5.0,
                operation="map snapshot wait",
            )
        except TimeoutError:
            return None

    def bind_cell(self, tool_use_id: str | None) -> None:
        """Bind the calling sandbox thread to execute_python step ``tool_use_id``.

        Called on the thread that runs the cell, so images it attaches are
        owned by that step whatever other cells do to ``_parent_tool_id``.
        """
        self._cell.owner = tool_use_id

    def abandon_cell(self, tool_use_id: str | None) -> None:
        """Drop step ``tool_use_id``'s images, now and if it attaches any later.

        For a timed-out cell: its thread keeps running, and an image it
        attaches after its result was returned must not ride another result.
        """
        with self._attached_images_lock:
            self._abandoned_cells.add(tool_use_id)
            self._attached_images = [
                (owner, b) for owner, b in self._attached_images if owner != tool_use_id
            ]

    def attach_image(self, image_format: str, data: bytes) -> bool:
        """Attach an image to the running execute_python step's tool result.

        The model sees it in the same turn, beside the cell's printed output.

        Args:
            image_format: Bedrock image format (``jpeg`` or ``png``).
            data: The encoded image.

        Returns:
            False if the step was abandoned (timed out) and the image dropped.
        """
        owner = getattr(self._cell, "owner", self._parent_tool_id)
        block = {"image": {"format": image_format, "source": {"bytes": data}}}
        with self._attached_images_lock:
            if owner in self._abandoned_cells:
                return False
            self._attached_images.append((owner, block))
        return True

    def take_attached_images(self, tool_use_id: str | None) -> list[dict[str, Any]]:
        """Remove and return the images attached during step ``tool_use_id``."""
        with self._attached_images_lock:
            taken = [b for owner, b in self._attached_images if owner == tool_use_id]
            self._attached_images = [
                (owner, b) for owner, b in self._attached_images if owner != tool_use_id
            ]
        return taken

    def emit_ui_action(
        self, action: str, params: dict[str, Any], *, validated: bool = True
    ) -> bool:
        """Publish one Xylem-accepted UI action and update surfacing state.

        This is intentionally separate from :meth:`invoke`: the generic
        ToolCall/ToolReturn events describe the MCP round trip, while the
        ``UIActionEvent`` is an effect that must be emitted only after the
        UIAction tool validates the requested action. The UI SDK namespace is
        the sole caller and passes the exact params it sent to Xylem.

        Args:
            action: Accepted UI action name.
            params: Accepted action parameters, excluding ``action``.
            validated: False for an action that did not go through Xylem's
                UIAction tool. ``ui.snapshot()``'s ``capture_map_snapshot`` is
                one: a read request with nothing for Xylem to validate.

        Returns:
            Whether the event reached the stream (see :meth:`_emit`).
        """
        if (
            action in _DATASET_SURFACING_UI_ACTIONS
            and isinstance(params.get("dataset_id"), str)
            and params["dataset_id"]
        ):
            self._surfaced_dataset = True
        return self._emit(
            UIActionEvent(
                response_id=self._response_id or "",
                action=action,
                params=params,
                source=self._parent_tool_id,
                validated=validated,
            )
        )

    def emit_citation(self, citation: ResolvedCitation) -> int | None:
        """Publish one Xylem-validated citation as a ``CitationEvent``.

        Like :meth:`emit_ui_action`, this is separate from :meth:`invoke`: the
        ToolCall/ToolReturn pair describes the MCP round trip, while the
        ``CitationEvent`` is the answer's citation and is persisted with the
        chat. The ``documents`` namespace is the sole caller and passes only
        citations ``ResolveCitations`` returned, so the geometry is Xylem's,
        never the model's.

        Citing the same block again in a response reuses its reference number
        and publishes nothing, so a reload does not restore duplicate markers.

        Unlike other events, a citation that did not reach the stream is a
        failure: the model would write a ``[n]`` marker with no persisted
        ``CitationPart`` behind it. The reference number is recorded only after
        the publish succeeds, so a failed citation takes no number and a retry
        publishes it.

        Args:
            citation: A citation as returned by ``ResolveCitations``.

        Returns:
            The citation's reference number within this response, or ``None``
            if it could not be published (no sink, or the publish failed or
            timed out).
        """
        key = (citation.dataset_id, citation.block_id)
        if key in self._citation_numbers:
            return self._citation_numbers[key]
        number = len(self._citation_numbers) + 1
        published = self._emit(
            CitationEvent(
                response_id=self._response_id or "",
                document_id=citation.document_id,
                document_title=citation.document_title,
                text=citation.text or "",
                page=citation.page,
                citation_id=f"{citation.dataset_id}:{citation.block_id}",
                reference_number=number,
                dataset_id=citation.dataset_id,
                block_id=citation.block_id,
                bbox=citation.bbox,
            )
        )
        if not published:
            logger.warning(
                "Citation was not published; not recording it",
                dataset_id=citation.dataset_id,
                block_id=citation.block_id,
            )
            return None
        self._citation_numbers[key] = number
        return number

    def publish_status(self, message: str) -> None:
        """Surface a coarse progress note as a StatusEvent from the sandbox.

        Long SDK operations (a training-job poll, a serving-endpoint wait) block
        one ``execute_python`` step for minutes; without a signal the UI shows a
        silent spinner. This publishes a live status line. Best-effort; no-op
        when no publish sink is configured.
        """
        self._emit(
            StatusEvent(
                response_id=self._response_id or "",
                status="processing",
                message=message,
            )
        )

    def _emit(self, event: "BaseEvent") -> bool:
        """Publish a stream event from this sandbox thread, best-effort.

        Bridges to the owning loop with run_coroutine_threadsafe (same pattern
        as the gateway call). Event surfacing must never break a tool call, so
        failures are swallowed. No-op when no publish sink is configured.

        Returns:
            Whether the event was handed to the sink. Most callers ignore it
            (a missed progress event is harmless); a caller whose event is the
            record of something the model is about to claim, like a citation,
            must check it.
        """
        if self._publish is None:
            return False
        try:
            run_on_loop(
                self._loop, self._publish(event), timeout=5.0, operation="event publish"
            )
        except Exception as e:  # noqa: BLE001 - event surfacing is non-critical
            logger.debug(f"SDK event publish failed: {e}")
            return False
        return True

    def _is_denied(self, qualified_name: str) -> bool:
        return any(pattern in qualified_name for pattern in self._denied_patterns)

    def _guard_denied(self, qualified_name: str) -> None:
        """Reject a call to a denied tool before it reaches the gateway.

        Raises:
            PermissionError: If ``qualified_name`` matches a denied pattern.
        """
        if self._is_denied(qualified_name):
            logger.warning(
                f"Denied tool blocked: {qualified_name}",
                workspace_id=(
                    self._request_context.workspace_id
                    if self._request_context
                    else None
                ),
                principal_id=(
                    self._request_context.principal_id
                    if self._request_context
                    else None
                ),
                execution_id=(
                    self._request_context.execution_id
                    if self._request_context
                    else None
                ),
            )
            raise PermissionError(
                f"Tool '{qualified_name}' is not permitted from the sandbox. "
                f"{self._denial_reason}"
            )

    def _guard_rate(self, qualified_name: str) -> None:
        """Charge this call to the principal's per-minute allowance.

        Job-status polling (``_POLL_EXEMPT_TOOLS``) is exempt, as it is from the
        thrash guard: it is the runtime waiting, not the agent calling.

        Raises:
            ToolRateLimitedError: If the principal is over their allowance.
        """
        if self._tool_policy is None or qualified_name in _POLL_EXEMPT_TOOLS:
            return
        context = self._request_context
        try:
            run_on_loop(
                self._loop,
                self._tool_policy.check_rate(
                    context.principal_id if context else None, qualified_name
                ),
                timeout=self._timeout,
                operation=f"rate-limit({qualified_name})",
            )
        except ToolRateLimitedError as refused:
            # Logged here, not in the policy: the policy runs on the loop with no
            # span, so only this side holds the ids that tie a refusal to the
            # execution it happened in (same reason the replay log carries them).
            logger.warning(
                "Tool-call rate limit reached",
                tool=qualified_name,
                scope=refused.scope,
                limit=refused.limit,
                workspace_id=context.workspace_id if context else None,
                principal_id=context.principal_id if context else None,
                execution_id=context.execution_id if context else None,
            )
            raise

    def _signature(
        self, qualified_name: str, arguments: dict[str, Any]
    ) -> tuple[str, str]:
        """Stable (tool, canonical-args) key for thrash tracking.

        Canonicalizes args so key order / equal values collapse to one signature;
        falls back to a repr key for a non-JSON-serializable arg (still counted).
        """
        try:
            canonical = json.dumps(arguments, sort_keys=True, default=str)
        except (TypeError, ValueError):
            canonical = repr(sorted(arguments.items())) if arguments else ""
        return (qualified_name, canonical)

    def _mark_outcome(
        self, qualified_name: str, arguments: dict[str, Any], *, productive: bool
    ) -> None:
        """Record whether a dispatched call's result was usable (thrash-guard).

        A productive call (real, non-empty result) clears the signature's
        exemption so a subsequent identical repeat is treated as thrash again;
        an unproductive one (error/empty) earns one diagnostic retry. Repeated
        unproductive calls after that are no-progress thrash.
        """
        key = self._signature(qualified_name, arguments)
        if productive:
            self._unproductive_counts.pop(key, None)
            return
        self._unproductive_counts[key] = self._unproductive_counts.get(key, 0) + 1
        # Drop any cached success for this signature. The tool has since failed or
        # gone empty, so replaying the old result would tell the agent the source
        # is fine and hand it data the source is no longer returning.
        self._forget_replay(key)

    def _guard_thrash(self, qualified_name: str, arguments: dict[str, Any]) -> None:
        """Refuse a call that would extend a no-progress loop.

        Sandbox tool calls don't count against the agent's ``max_iterations``, so
        a stuck agent can otherwise issue hundreds of calls until the execution
        timeout. Two bounds, both execution-scoped (one invoker per execution):

        - **identical repeat**: the same ``(tool, arguments)`` invoked
          ``max_identical_calls`` times can't yield anything new — refuse it and
          tell the model to change approach or use what it already has. EXCEPTION:
          if the last dispatch of that signature ERRORED or returned an EMPTY
          result, one re-issue is legitimate diagnosis of a broken/empty source
          (e.g. re-fetching a source that transiently returned 0 rows, or after a
          validation error). Further identical unproductive calls are refused.
        - **total budget**: an absolute ceiling on sandbox calls catches a
          runaway that varies an argument each time (so it dodges the identical
          guard) — e.g. re-querying with a tweaked filter forever. Counts EVERY
          call, productive or not.

        Job-status polling (``_POLL_EXEMPT_TOOLS``) is exempt from BOTH bounds:
        ``ml.train(wait=True)`` polls ``GetTrainingJobStatus`` on a fixed cadence
        while a training Job runs — a ~25 min job is ~100 identical polls. That
        is benign waiting, not agent progress, and it is bounded independently by
        ``ml.train``'s own hard poll timeout, so it is neither a no-progress loop
        (identical guard) nor a runaway (total budget). Counting it against the
        budget would let one long training job trip the ceiling and hard-stop the
        worker mid-wait — the opposite of "don't hold the worker hostage". It
        cannot be a runaway vector: it's an internal, fixed-name poll the agent
        doesn't drive freely.

        Side-effecting verbs (``_REPEATABLE_EFFECT_TOOLS``) are exempt from the
        IDENTICAL guard but still counted against the total budget: re-running a
        saved script with the same id is the literal meaning of "run it again",
        and each run is a new execution against live data, so "the result will be
        identical" is simply untrue for them. Agent-driven status reads
        (``POLLED_LOCAL_TOOLS``) get the same treatment, without the re-run
        notice, because their answer changes while the caller waits.

        Anything not in ``_READ_ONLY_TOOLS`` clears every other signature's count
        and cached result on the way out, because "identical arguments, identical
        result" is no longer true of anything once state changed.

        Raises ``RuntimeError`` so it surfaces to the model as a tool error it
        must react to (not a silent cap). Counting happens here, before dispatch,
        so a refused call never reaches the gateway.
        """
        if qualified_name in _POLL_EXEMPT_TOOLS:
            return
        self._total_calls += 1
        if self._total_calls > self._max_total_calls:
            self._budget_exhausted = True
            logger.warning(
                "Sandbox tool-call budget exhausted",
                tool=qualified_name,
                total_calls=self._total_calls,
                budget=self._max_total_calls,
            )
            raise RuntimeError(
                f"{_THRASH_GUARD_MARKER} Sandbox tool-call budget exhausted "
                f"({self._max_total_calls} calls this execution). This signals a "
                "no-progress loop — stop calling tools and answer with what you "
                "have, or explain what is blocking you. Do not keep retrying."
            )
        key = self._signature(qualified_name, arguments)
        seen = self._call_signatures.get(key, 0) + 1
        self._call_signatures[key] = seen
        unproductive_retry = self._unproductive_counts.get(key, 0) == 1
        if (
            seen >= self._max_identical_calls
            and not unproductive_retry
            and qualified_name not in _REPEATABLE_EFFECT_TOOLS
            and qualified_name not in POLLED_LOCAL_TOOLS
        ):
            # A signature has no cached result when every dispatch errored, the
            # result exceeded the replay ceiling, or the cache evicted it.
            #
            # Replaying is bounded per signature, not just by the total ceiling: a
            # replay returns a whole result plus a notice, so an agent that keeps
            # asking adds MORE context per iteration than a refusal does. After
            # the allowance the refusal returns, which is what actually makes it
            # change approach.
            replays = self._replays_served.get(key, 0)
            if key in self._replayable and replays < self._max_replays_per_signature:
                self._replays_served[key] = replays + 1
                self._replayable.move_to_end(key)
                raise _ReplayCachedResult(self._replayable[key], qualified_name, seen)
            raise RuntimeError(
                f"{_THRASH_GUARD_MARKER} Refusing to call {qualified_name} again — "
                f"it has already been called {seen} times this execution with "
                "identical arguments, so the result will be identical. Reuse the "
                "earlier result, change the arguments, or take a different "
                "approach. Do not repeat this call."
            )
        # Bound the repeatable-effect exemption with a warning (not a refusal): a
        # legitimate re-run must still work, but a fire-and-forget verb re-issued
        # to read a result never converges, so name the real recovery.
        if (
            qualified_name in _REPEATABLE_EFFECT_TOOLS
            and seen == self._repeat_effect_notice_at
        ):
            logger.warning(
                "Repeatable-effect tool re-run with identical arguments",
                tool=qualified_name,
                count=seen,
            )
            self._pending_notices[key] = (
                f"NOTE: {qualified_name} has now run {seen} times this execution "
                "with identical arguments. Each run is a real execution, so this "
                "is allowed — but if you are re-running to obtain a result, that "
                "will not work: a fire-and-forget run returns before the result "
                "exists and there is no way to poll it. Re-run with wait=True "
                "(the default) to get the outcome, then read output_summary / "
                "output / outputs from the result you already hold."
            )
        # Last, so this call's own guard decision above is made on its real count.
        if qualified_name not in _READ_ONLY_TOOLS:
            self._invalidate_after_write(key)

    def _invalidate_after_write(self, writing_key: tuple[str, str]) -> None:
        """Forget every other signature's count and cached result.

        The identical-call guard and its replay cache both rest on "the same
        arguments return the same result", which a write falsifies. Without this,
        ``workspace.datasets()`` -> ``save()`` -> ``datasets()`` -> ``save()`` ->
        ``datasets()`` serves the third enumeration what the second one saw — which predates the second save
        — and the replay notice tells the agent that IS the current state. A save
        that landed then reads as a save that did not.

        The writing signature's own count survives, so a write repeated with
        identical arguments is still caught. The total budget is untouched: it
        bounds a runaway, which a write does not excuse.
        """
        self._call_signatures = {
            key: seen
            for key, seen in self._call_signatures.items()
            if key == writing_key
        }
        self._unproductive_counts = {
            key: count
            for key, count in self._unproductive_counts.items()
            if key == writing_key
        }
        self._replays_served = {
            key: count
            for key, count in self._replays_served.items()
            if key == writing_key
        }
        for key in [key for key in self._replayable if key != writing_key]:
            self._forget_replay(key)

    def invoke(
        self,
        qualified_name: str,
        arguments: dict[str, Any],
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Invoke an MCP tool synchronously from the sandbox.

        Args:
            qualified_name: Fully qualified MCP tool name
            arguments: Tool arguments
            timeout: Override the default timeout for this call.

        Returns:
            Dict with tool result (artifact metadata or text content)

        Raises:
            PermissionError: If the tool matches a denied pattern.
        """
        self._guard_denied(qualified_name)
        try:
            self._guard_thrash(qualified_name, arguments)
        except _ReplayCachedResult as replay:
            # The replay returns before the dispatch path's CallLogEntry and
            # ToolCall/ToolReturn pair, so this line is the only record of a
            # value the agent visibly acts on — carry the same context those
            # sinks would have.
            logger.info(
                "Replaying cached result for an identical repeat call",
                tool=replay.tool,
                count=replay.seen,
                workspace_id=self.workspace_id,
                # invoke runs on the sandbox thread pool with no OTEL context, so
                # there is no span to join on — without this the replay cannot be
                # tied to the execution it happened in.
                execution_id=(
                    self._request_context.execution_id
                    if self._request_context
                    else None
                ),
            )
            return self._finalize(
                deepcopy(replay.result),
                f"NOTE: this is the result {replay.tool} already returned earlier "
                "in this execution — the arguments were identical, so it was "
                "served from memory rather than called again. Reuse this value "
                "instead of re-requesting it; change the arguments if you need "
                "something different.",
            )
        # After the replay branch: a cached answer reaches no backend, so it is
        # not charged against the allowance.
        self._guard_rate(qualified_name)
        tool_call_id = f"cedar-{uuid.uuid4().hex[:12]}"
        start = time.monotonic()
        effective_timeout = timeout if timeout is not None else self._timeout

        logged_arguments = _compact_log_args(arguments)

        if self._publish is not None:
            self._emit(
                ToolCallEvent(
                    response_id=self._response_id or "",
                    tool_name=qualified_name,
                    tool_args=logged_arguments,
                    tool_id=tool_call_id,
                    source=self._parent_tool_id,
                )
            )

        async def _invoke_with_context() -> ToolInvocationResult:
            if self._request_context is not None:
                set_request_context(self._request_context)
            # Local lifecycle verbs are served in-process but still pass through
            # every guard above.
            if (
                self._local_tools is not None
                and self._request_context is not None
                and self._local_tools.handles(qualified_name)
            ):
                return await self._local_tools.invoke(
                    qualified_name,
                    arguments,
                    self._request_context,
                    execution_id=self._response_id,
                )
            return await self._gateway.invoke_tool(
                qualified_name=qualified_name,
                arguments=arguments,
                tool_call_id=tool_call_id,
            )

        # Phase 1 — cross the sync→async bridge, catching transport failures only.
        # A tool that ran and returned an error result is a successful round-trip,
        # handled in phase 2; keeping them apart avoids double-logging one failure.
        # run_on_loop cancels a timed-out call so it doesn't leak on the loop.
        try:
            result: ToolInvocationResult = run_on_loop(
                self._loop,
                _invoke_with_context(),
                timeout=effective_timeout,
                operation=f"invoke({qualified_name})",
            )
        except BridgeRefusedError:
            raise
        except TimeoutError:
            self._log_error(
                tool_call_id,
                qualified_name,
                logged_arguments,
                f"Tool call timed out after {effective_timeout}s",
                start,
            )
            raise TimeoutError(
                format_sdk_tool_failure(
                    SDK_TOOL_TIMED_OUT, qualified_name, f"{effective_timeout}s"
                )
            ) from None
        except Exception as e:
            logger.error(
                f"SDK tool invocation failed: {e}",
                tool=qualified_name,
                duration_ms=int((time.monotonic() - start) * 1000),
            )
            self._log_error(
                tool_call_id, qualified_name, logged_arguments, str(e), start
            )
            failure_code = getattr(e, "error_code", None)
            failure_code = str(failure_code) if failure_code else None
            name_hint = (
                self._tool_name_hint(qualified_name, str(e))
                if _may_be_wrong_tool_name(failure_code)
                else ""
            )
            raise SDKToolError(
                format_sdk_tool_failure(
                    SDK_TOOL_FAILED,
                    qualified_name,
                    f"{e}{name_hint}",
                    failure_code,
                ),
                error_code=failure_code,
            ) from e

        # Phase 2 — the call round-tripped: serialize once, log one entry, then
        # branch on the tool's own error flag.
        duration_ms = int((time.monotonic() - start) * 1000)
        serialized = result.to_serializable()
        self._call_log.append(
            CallLogEntry(
                id=tool_call_id,
                tool_name=qualified_name,
                arguments=logged_arguments,
                result=serialized,
                is_error=result.is_error,
                duration_ms=duration_ms,
                datastore_ref=result.datastore_ref,
            )
        )

        productive = not (result.is_error or _looks_empty(serialized))
        self._mark_outcome(
            qualified_name,
            arguments,
            productive=productive,
        )
        # Cache only productive results: replaying an error or an empty page would
        # hand back the very thing the agent is escaping.
        if productive:
            self._remember_for_replay(qualified_name, arguments, serialized)

        if self._publish is not None:
            self._emit(
                ToolReturnEvent(
                    response_id=self._response_id or "",
                    tool_name=qualified_name,
                    tool_id=tool_call_id,
                    result=_compact_result(serialized, result.datastore_ref),
                    source=self._parent_tool_id,
                )
            )

        if result.is_error:
            error_text = result.get_error_text()
            hint_timeout = effective_timeout - (time.monotonic() - start)
            hint = self._schema_hint_for_error(
                qualified_name,
                error_text,
                timeout=hint_timeout,
            )
            if not hint and _may_be_wrong_tool_name(result.error_code):
                hint = self._tool_name_hint(qualified_name, error_text)
            raise SDKToolError(
                format_sdk_tool_failure(
                    SDK_TOOL_ERROR,
                    qualified_name,
                    f"{error_text}{hint}",
                    result.error_code,
                ),
                error_code=result.error_code,
            )

        # A pending loop notice rides back on this call's result, where the agent
        # is deciding what to do next.
        notice = self._pending_notices.pop(
            self._signature(qualified_name, arguments), None
        )

        return self._finalize(serialized, notice, fallback_text=result.get_text_content)

    def _remember_for_replay(
        self, qualified_name: str, arguments: dict[str, Any], serialized: Any
    ) -> None:
        """Cache a result so an identical repeat replays instead of being refused.

        Bounded twice over, because the cache exists to save a round trip and must
        never outgrow the notebook it serves: a single oversized result is declined
        outright, and the cache as a whole evicts least-recently-used entries to
        stay inside its byte budget. An unserializable result is simply not cached.
        """
        ceiling = min(self._replay_max_bytes, self._replay_cache_bytes)
        try:
            size = _encoded_size(serialized, ceiling)
        except (TypeError, ValueError):
            return
        if size > ceiling:
            logger.debug(
                "Result too large to cache for replay",
                tool=qualified_name,
                size_bytes=size,
                limit_bytes=ceiling,
            )
            return
        key = self._signature(qualified_name, arguments)
        self._forget_replay(key)
        while self._replayable and self._replay_bytes + size > self._replay_cache_bytes:
            evicted, _ = self._replayable.popitem(last=False)
            self._replay_bytes -= self._replay_sizes.pop(evicted, 0)
            logger.debug(
                "Evicted a replay cache entry to stay inside the byte budget",
                tool=qualified_name,
                evicted=evicted[0],
                entries=len(self._replayable),
            )
        # Store a copy: the same object is handed to the agent, and a notice is
        # attached to it, so keeping the caller's object would let agent-side
        # mutation rewrite what the next replay returns.
        self._replayable[key] = deepcopy(serialized)
        self._replay_sizes[key] = size
        self._replay_bytes += size

    def _forget_replay(self, key: tuple[str, str]) -> None:
        """Drop a signature's cached result, keeping the byte accounting exact."""
        self._replay_bytes -= self._replay_sizes.pop(key, 0)
        self._replayable.pop(key, None)

    def _finalize(
        self,
        serialized: Any,
        notice: str | None,
        *,
        fallback_text: Callable[[], str] | None = None,
    ) -> Any:
        """Shape a raw serialized result into what callers actually receive.

        The single place that decides the RETURN SHAPE of ``invoke``: a dict may
        become a chainable ``WorkspaceObject``, a list becomes ``{"items": ...}``,
        anything else becomes ``{"text": ...}``. The replay path routes through
        here too, so a replayed result has the same shape as the first call —
        handle reuse (``.save()`` / ``.sql()`` / ``.id``) is exactly what replay
        exists to serve.
        """
        if isinstance(serialized, dict):
            wrapped = self._maybe_wrap(serialized)
            if notice is not None:
                _attach_notice(wrapped, notice)
            return wrapped
        if isinstance(serialized, list):
            payload: dict[str, Any] = {"items": serialized}
        elif serialized is not None:
            payload = {"text": str(serialized)}
        else:
            payload = {"text": fallback_text() if fallback_text else ""}
        if notice is not None:
            _attach_notice(payload, notice)
        return payload

    def _maybe_wrap(self, result: dict[str, Any]) -> Any:
        """Wrap a dataset-shaped result as a WorkspaceObject when enabled.

        No-op (returns the raw dict) unless ``wrap_objects`` is set and the
        result looks like a persisted workspace object. Imported lazily to
        avoid a module import cycle (WorkspaceObject type-hints the invoker).
        """
        if not self._wrap_objects:
            return result
        from fangorn.entmoot.infrastructure.sandbox.sdk.workspace_object import (  # noqa: PLC0415
            WorkspaceObject,
        )

        if WorkspaceObject.looks_like_object(result):
            return WorkspaceObject.from_result(result, self)
        return result

    @staticmethod
    def _extract_result_id(result: Any) -> str | None:
        """Pull the ``id`` from a tool result (dict or WorkspaceObject)."""
        if isinstance(result, dict):
            ident = result.get("id")
        else:
            ident = getattr(result, "id", None)
        return ident if isinstance(ident, str) and ident.strip() else None

    def record_artifact_lineage(self, artifact_result: Any) -> None:
        """Record lineage for a just-saved artifact (best-effort, non-fatal).

        Called by ``artifacts.write`` / ``artifacts.update`` AFTER the artifact
        persists. Sends the artifact id plus this chat session's execution ids:
        Xylem derives the parents from the datasets those executions actually
        read (recorded as each call handed the data back), so
        provenance is a query over recorded fact — never the sandbox's or an
        LLM's to supply, and never "all workspace datasets". Passing the whole
        session's ids (not just this turn's) means an artifact authored in a
        later turn still credits datasets fetched earlier in the conversation.

        Runs on the owning loop via the same sync→async bridge as every gateway
        call. Deliberately swallows every failure: the artifact is already saved
        and lineage is provenance bookkeeping, so a lineage error must not turn a
        successful save into a tool error the model has to react to. Does NOT go
        through ``invoke``, so it never counts against the thrash budget or emits
        a stream event.
        """
        artifact_id = self._extract_result_id(artifact_result)
        if not artifact_id:
            return

        async def _run() -> None:
            if self._request_context is not None:
                set_request_context(self._request_context)
            await self._gateway.record_artifact_lineage(
                artifact_id, self._session_execution_ids
            )

        try:
            run_on_loop(
                self._loop, _run(), timeout=30.0, operation="record_artifact_lineage"
            )
        except Exception as e:  # noqa: BLE001 - lineage is best-effort
            logger.warning(f"artifact lineage record failed ({artifact_id}): {e}")

    def list_sources(self, *, timeout: float | None = None) -> list[ToolSearchResult]:
        """Enumerate external data-source tools available this session.

        This is deterministic ENUMERATION, not search: it lists the full set of
        external data sources (the ESRI/OGC feature tools) so the SDK can expose
        them as introspectable objects the agent reasons over directly —
        ``dir(data.sources)`` — instead of keyword-guessing a registry.

        A data source is a tool on a server whose ``tool_group`` is
        ``data-layers`` — the structural classification the platform stamps on
        external data connectors (esri/ogc), as opposed to the in-platform
        compute servers (analytics, spatial-analytics, …) which carry no group.
        This is the honest discriminator: ``open_world_hint``/``external`` is
        set on nearly every tool (it defaults True and compute servers don't
        override it), so it does NOT separate sources from operations —
        verified against the live registry. ``tool_group`` does.

        Uses the gateway's ``enumerate_tools`` (a plain scoped listing), NOT
        ``search_tools`` — the default discovery path deliberately never touches
        the full-text/embedding search machinery. enumerate returns the full
        authorized set in one call with no LIMIT/cursor, so the catalogue can't
        be silently truncated. The ``tool_group`` filter is "global (NULL) OR
        this group", so we still drop any NULL-group server that slips through.

        Returns:
            The full list of ToolSearchResult for external data-source tools,
            unranked. Empty when none are registered.
        """
        return self._enumerate_tool_group(
            _DATA_SOURCE_TOOL_GROUP,
            timeout=timeout,
        )

    def list_capabilities(
        self,
        *,
        timeout: float | None = None,
    ) -> list[ToolSearchResult]:
        """Enumerate capability tools the session is authorized for.

        The capability sibling of ``list_sources``: deterministic ENUMERATION,
        not search. ML capabilities (deployed models) are registered as tools on
        the ``capabilities`` server; they are dynamically registered and have no
        first-class SDK method, so the ``capabilities`` namespace exposes them as
        introspectable objects the agent reasons over directly —
        ``dir(capabilities)`` — instead of keyword-guessing a registry (the gap
        that made a code-native agent invent tool names).

        A capability is a tool on a server whose ``tool_group`` is
        ``capabilities`` — the structural marker the platform stamps on the
        capabilities server, distinct from ``data-layers`` (external data
        sources) and from the ungrouped in-platform compute servers. The
        capabilities server's own management tools (Register/Delete/
        ListCapabilities) share the group at the server level, so
        ``_enumerate_tool_group`` filters them out (see
        ``_CAPABILITY_MANAGEMENT_TOOLS``) — ``dir(capabilities)`` shows only
        deployed models, never the authoring verbs.

        Returns:
            The full list of ToolSearchResult for capability tools, unranked.
            Empty when none are registered.
        """
        return self._enumerate_tool_group(
            _CAPABILITY_TOOL_GROUP,
            timeout=timeout,
        )

    def _enumerate_tool_group(
        self,
        tool_group: str,
        *,
        timeout: float | None = None,
    ) -> list[ToolSearchResult]:
        """Enumerate the authorized tools whose server carries ``tool_group``.

        The shared engine behind ``list_sources`` / ``list_capabilities``:
        deterministic listing via the gateway's ``enumerate_tools`` (never
        ``search_tools`` — no ranking, embeddings, or truncation). The gateway's
        ``tool_group`` filter matches "global (NULL) OR this group", so we
        re-filter to drop any NULL-group server that slips through, and drop the
        capabilities server's own management tools so they never surface as
        capabilities (see ``_CAPABILITY_MANAGEMENT_TOOLS``).
        """

        async def _list_with_context() -> list[ToolSearchResult]:
            if self._request_context is not None:
                set_request_context(self._request_context)
            results = await self._gateway.enumerate_tools(tool_group=tool_group)
            return [r for r in results if _in_group(r, tool_group)]

        return self._run_gateway_search(
            _list_with_context,
            f"enumerate:{tool_group}",
            timeout=timeout,
        )

    def search_group(
        self,
        query: str,
        tool_group: str,
        *,
        limit: int = 20,
        timeout: float | None = None,
    ) -> list[ToolSearchResult]:
        """RANKED search within one ``tool_group`` — the fallback to enumeration.

        See :meth:`search_group_page`; this returns just the hits, for callers
        that do not need to know whether more matched.
        """
        return self.search_group_page(
            query, tool_group, limit=limit, timeout=timeout
        ).items

    def search_group_page(
        self,
        query: str,
        tool_group: str,
        *,
        limit: int = 20,
        timeout: float | None = None,
    ) -> PaginatedResponse[ToolSearchResult]:
        """RANKED search within one ``tool_group``, saying whether it was capped.

        The search sibling of :meth:`_enumerate_tool_group`, backing the
        namespaces' ``search()``. Where enumeration lists the full set for the
        agent to reason over directly (the default path), this hits the
        gateway's ``search_tools`` — the ranked full-text query that closes the
        lexical gap ``dir()`` leans on the LLM to bridge (``"earthquake"``
        matching a source described only as ``"seismic"``).

        Semantic when tool embeddings are enabled (``tool_search_embeddings_
        enabled``), and it **degrades to lexical-only** when they are not — so
        ``search`` is always useful and never worse than the pre-introspection
        surface. Results are ranked by relevance; the ``tool_group`` filter is
        "global (NULL) OR this group", so we re-filter to the exact group like
        enumeration does (and drop the capabilities management tools the same
        way, so ``search()`` never surfaces an authoring verb either).

        Args:
            query: The natural-language / keyword query to rank tools against.
            tool_group: Restrict the search to this structural group.
            limit: Maximum ranked hits to return.

        Returns:
            Ranked hits for the group, best match first, and ``has_more`` when
            matches beyond ``limit`` were left out. Empty when nothing matches.
        """

        async def _search_with_context() -> PaginatedResponse[ToolSearchResult]:
            if self._request_context is not None:
                set_request_context(self._request_context)
            page = await self._gateway.search_tools_page(
                query=query, tool_group=tool_group, limit=limit
            )
            return PaginatedResponse[ToolSearchResult](
                items=[r for r in page.items if _in_group(r, tool_group)],
                has_more=page.has_more,
            )

        return self._run_gateway_call(
            _search_with_context,
            f"search:{tool_group}",
            timeout=timeout,
        )

    def list_unavailable_servers(
        self,
        tool_group: str,
        *,
        timeout: float | None = None,
    ) -> list[ServerRegistration]:
        """Registered servers of ``tool_group`` that are currently unreachable.

        A server whose introspection failed has no tools, so enumeration never
        lists it and the agent would read the silence as "no such source".
        Best-effort: an older gateway, or a failed lookup, yields no servers
        rather than breaking discovery.

        The gateway's ``tool_group`` filter is "global (NULL) OR this group", so
        ungrouped servers are dropped here, the same rule ``_in_group`` applies
        to enumeration and search. Otherwise a down ungrouped server would be
        named under every namespace.
        """

        async def _list_with_context() -> list[ServerRegistration]:
            if self._request_context is not None:
                set_request_context(self._request_context)
            servers = await self._gateway.list_unavailable_servers(
                tool_group=tool_group
            )
            return [s for s in servers if s.tool_group == tool_group]

        try:
            return self._run_gateway_call(
                _list_with_context,
                f"unavailable:{tool_group}",
                timeout=timeout,
            )
        except BridgeRefusedError:
            raise
        except Exception as e:  # noqa: BLE001 - a note must never break discovery
            logger.warning(f"Could not list unavailable servers: {e}")
            return []

    def describe(
        self,
        qualified_name: str,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Fetch the full input schema + description for one tool at runtime.

        Bridges to the gateway the same way ``invoke`` does. This is the
        on-demand path: the agent scans cheap one-liners via ``search`` first,
        then calls this only for the tool it intends to invoke.

        Args:
            qualified_name: Fully qualified MCP tool name.

        Returns:
            Dict ``{"qualified_name", "description", "input_schema"}``.

        Raises:
            PermissionError: If the tool matches a denied pattern.
            RuntimeError: If the tool cannot be found in the registry.
        """
        self._guard_denied(qualified_name)
        server_id, tool_name = decode_qualified_name(qualified_name)

        async def _describe_with_context() -> list[ToolSearchResult]:
            if self._request_context is not None:
                set_request_context(self._request_context)
            return await self._gateway.search_tools(
                server_id=server_id,
                tool_names=[tool_name],
                limit=1,
            )

        results = self._run_gateway_search(
            _describe_with_context,
            "describe",
            timeout=timeout,
        )
        for r in results:
            if r.tool.qualified_name == qualified_name:
                # Trim the prose description to its lead; the input_schema carries
                # the actionable per-field detail describe is for.
                return {
                    "qualified_name": r.tool.qualified_name,
                    "description": _lead(r.tool.description),
                    "input_schema": r.tool.input_schema,
                }
        raise RuntimeError(f"SDK tool not found ({qualified_name})")

    def _schema_hint_for_error(
        self,
        qualified_name: str,
        error_text: str,
        *,
        timeout: float | None = None,
    ) -> str:
        """Append the tool's input schema to a validation-shaped error.

        Turns the common "guess args → validation error → separately
        catalog.describe → retry" loop into a single self-healing step: the
        agent sees the missing/invalid fields AND the full schema inline, so it
        can fix the call in the same reasoning turn. Only fires on
        validation/argument errors (so we don't add a gateway round-trip to
        unrelated failures), and never masks the original error if the schema
        lookup itself fails.
        """
        lowered = error_text.lower()
        looks_like_validation = any(
            marker in lowered
            for marker in (
                "validation error",
                "field required",
                "missing",
                "unexpected keyword",
                "input should be",
                "extra fields",
            )
        )
        if not looks_like_validation or (timeout is not None and timeout <= 0):
            return ""
        try:
            if timeout is None:
                described = self.describe(qualified_name)
            else:
                described = self.describe(qualified_name, timeout=timeout)
        except Exception:
            return ""
        schema = described.get("input_schema") or {}
        props = schema.get("properties") or {}
        required = schema.get("required") or []
        if not props:
            return ""
        lines = [f"\n\nSchema for {qualified_name} (call it with these args):"]
        if required:
            lines.append(f"  required: {', '.join(required)}")
        for name, spec in props.items():
            typ = spec.get("type", "any") if isinstance(spec, dict) else "any"
            desc = spec.get("description", "") if isinstance(spec, dict) else ""
            first = desc.splitlines()[0] if desc else ""
            req = " (required)" if name in required else ""
            lines.append(f"  - {name}: {typ}{req} {first}".rstrip())
        return "\n".join(lines)

    def _tool_name_hint(self, qualified_name: str, error_text: str) -> str:
        """Name the real tool when a call used a wrong qualified name.

        The qualified-name format is ``server-id_ToolName`` and the server id is
        split off at the FIRST underscore, so an agent that writes the server with
        underscores instead of hyphens (``ogc_server_noaa_QueryFeature``) resolves
        to server ``ogc`` — which does not exist. The bare error names a server the
        agent never asked for and gives it nothing to correct, so it retries the
        same malformed shape.

        Search the registry for the tool half and name the real qualified names.
        When no server has it, the tool name was guessed, so name the addressed
        server's own tools instead (``_server_tools_hint``). Best-effort: returns
        "" if the lookup fails or nothing plausible matches, so the original
        error still surfaces unchanged.
        """
        lowered = error_text.lower()
        if not ("not found" in lowered or "unknown tool" in lowered):
            return ""
        # The tool half is the last CamelCase-looking segment of the name.
        segments = qualified_name.split("_")
        candidates = [seg for seg in segments if seg and seg[:1].isupper()]
        needle = candidates[-1] if candidates else segments[-1]
        if not needle:
            return ""
        try:

            async def _lookup() -> list[ToolSearchResult]:
                if self._request_context is not None:
                    set_request_context(self._request_context)
                return await self._gateway.search_tools(
                    tool_names=[needle],
                    limit=self._tool_name_hint_max_matches,
                )

            found = self._run_gateway_search(_lookup, "name-hint", timeout=None)
        except Exception:  # noqa: BLE001 — a hint must never mask the real error
            return ""
        names = [
            r.tool.qualified_name
            for r in found
            if getattr(getattr(r, "tool", None), "qualified_name", None)
        ]
        if not names:
            return self._server_tools_hint(qualified_name)
        listed = "\n".join(f"  - {n}" for n in names)
        return (
            f"\n\nNo tool is registered as '{qualified_name}'. A qualified name is "
            f"`server-id_ToolName`, and the server id is split off at the FIRST "
            f"underscore — so writing the server with underscores instead of "
            f"hyphens resolves to the wrong server. Tools matching "
            f"'{needle}':\n{listed}\n"
            "Prefer the SDK namespaces (data.sources, geo, analytics) over raw "
            "tool names; they build the qualified name for you."
        )

    def _server_tools_hint(self, qualified_name: str) -> str:
        """Name the addressed server's tools closest to a guessed tool name.

        An agent that knows the server but not the operation otherwise guesses
        one name per call. Lists at most ``tool_name_hint_max_matches`` of the
        server's tools, closest first. Best-effort: returns "" if the server
        lists no tools or the lookup fails.
        """
        try:
            server_id, tool_name = decode_qualified_name(qualified_name)

            async def _enumerate() -> list[ToolSearchResult]:
                if self._request_context is not None:
                    set_request_context(self._request_context)
                return await self._gateway.enumerate_tools(server_id=server_id)

            listed = self._run_gateway_search(
                _enumerate, "server-tools-hint", timeout=None
            )
        except Exception:  # noqa: BLE001
            return ""
        by_name = {r.tool.name.lower(): r.tool.qualified_name for r in listed}
        closest = difflib.get_close_matches(
            tool_name.lower(),
            list(by_name),
            n=self._tool_name_hint_max_matches,
            cutoff=0.0,
        )
        if not closest:
            return ""
        names = "\n".join(f"  - {by_name[name]}" for name in closest)
        return (
            f"\n\nServer '{server_id}' has no tool '{tool_name}'. Its tools "
            f"closest to that name:\n{names}"
        )

    def _run_gateway_search(
        self,
        coro_factory: "Callable[[], Awaitable[list[ToolSearchResult]]]",
        operation: str,
        *,
        timeout: float | None = None,
    ) -> list[ToolSearchResult]:
        """Run a gateway search coroutine on the main loop and block for it."""
        return self._run_gateway_call(coro_factory, operation, timeout=timeout)

    def _run_gateway_call(
        self,
        coro_factory: "Callable[[], Awaitable[_T]]",
        operation: str,
        *,
        timeout: float | None = None,
    ) -> _T:
        """Run a read-only gateway coroutine on the main loop and block for it.

        Mirrors ``invoke``'s context propagation and error handling for the
        read-only discovery calls.
        """
        effective_timeout = timeout if timeout is not None else self._timeout
        try:
            return run_on_loop(
                self._loop,
                coro_factory(),
                timeout=effective_timeout,
                operation=operation,
            )
        except BridgeRefusedError:
            raise
        except TimeoutError:
            raise TimeoutError(
                f"SDK tool {operation} timed out after {effective_timeout}s"
            ) from None
        except Exception as e:
            logger.error(f"SDK tool {operation} failed: {e}")
            raise RuntimeError(f"SDK tool {operation} failed: {e}") from e

    def coerce_ref(
        self,
        value: "str | BaseModel | dict[str, Any] | None",
    ) -> "str | dict[str, Any]":
        """Normalize a caller-supplied dataset reference.

        Accepts a bare ID string, a ``WorkspaceRef`` / ``WorkspaceObject``
        pydantic instance, a dict that carries an ``id`` key, or a ``sql()``
        result DataFrame (whose persisted handle is on ``.attrs['dataset']``).
        Returns either the ID string unchanged or a ``model_dump(exclude_none=
        True)`` dict — both shapes the Xylem gateway's
        ``_resolve_dataset_arguments`` accepts.

        Raises:
            ValueError: If ``value`` is empty, None, or a dict without an
                ``id`` key.
        """
        if value is None:
            raise ValueError(
                "Dataset reference is None. Pass a dataset ID or WorkspaceRef."
            )
        if isinstance(value, str):
            if not value:
                raise ValueError(
                    "Dataset reference is an empty string. Pass a dataset ID."
                )
            return value
        if isinstance(value, BaseModel):
            return value.model_dump(exclude_none=True)
        # A sql() result DataFrame carries its persisted handle on
        # ``.attrs['dataset']``; resolve that. Duck-typed to avoid importing pandas.
        attrs = getattr(value, "attrs", None)
        if isinstance(attrs, dict) and attrs.get("dataset") is not None:
            return self.coerce_ref(attrs["dataset"])
        if isinstance(value, dict):
            if "id" not in value:
                raise ValueError(
                    "Dataset dict is missing required 'id' key. "
                    "Pass a dataset ID or WorkspaceRef instead."
                )
            # Backfill the session workspace_id a WorkspaceRef projection omits:
            # tools require it on their dataset parameter, so an unwrapped dict
            # handed straight to the next tool would fail "workspace_id required".
            if not value.get("workspace_id") and self.workspace_id:
                return {**value, "workspace_id": self.workspace_id}
            return value
        raise ValueError(
            f"Unsupported dataset reference type: {type(value).__name__}. "
            "Expected str | WorkspaceRef | WorkspaceObject | dict, or a sql() "
            "result DataFrame (its dataset handle is on .attrs['dataset'])."
        )

    def _log_error(
        self,
        tool_call_id: str,
        qualified_name: str,
        arguments: dict[str, Any],
        error: str,
        start: float,
    ) -> None:
        """Append a single error entry to the call log (transport-failure path)."""
        self._call_log.append(
            CallLogEntry(
                id=tool_call_id,
                tool_name=qualified_name,
                arguments=arguments,
                result={"error": error},
                is_error=True,
                duration_ms=int((time.monotonic() - start) * 1000),
            )
        )
        # A transport failure is unproductive, so a re-issue is exempt from the
        # identical-call cap; the total budget still bounds it.
        self._mark_outcome(qualified_name, arguments, productive=False)

    def peek_call_log(self) -> list[CallLogEntry]:
        """Return a copy of the accumulated tool call records, leaving them in place.

        For a reader that needs the calls before the turn ends (a spawned worker's
        outputs, handed back to its lead) without taking them from the execution
        record, which drains every invoker at turn end.
        """
        return list(self._call_log)

    def drain_call_log(self) -> list[CallLogEntry]:
        """Drain and return all accumulated tool call records."""
        log = list(self._call_log)
        self._call_log.clear()
        return log


class SandboxNamespace:
    """Base class for SDK namespaces injected into the sandbox.

    Controls what the agent sees when it inspects namespace objects.
    ``__dir__`` hides private attributes so the LLM doesn't discover
    ``_invoker`` through introspection. ``__repr__`` lists available
    SDK methods so the agent knows what to call.

    This is a discoverability guard, not a security boundary — the
    sandbox uses plain exec, so a determined agent could still access
    internals by name. The goal is to make the SDK methods the obvious
    and easiest path.
    """

    def __dir__(self) -> list[str]:
        return [name for name in super().__dir__() if not name.startswith("_")]

    def __repr__(self) -> str:
        methods = [name for name in dir(self) if callable(getattr(self, name))]
        cls = type(self).__name__
        return f"<{cls}: {', '.join(methods)}>"

    def __getattr__(self, name: str) -> Any:
        """Suggest close method names when the agent guesses a wrong one.

        ``__getattr__`` runs only when normal lookup fails, so this fires for a
        non-existent method (e.g. the agent guessing ``spatial.reconstruct_tracks``
        when the method is ``segment_tracks``). A bare ``AttributeError`` sends
        the agent guessing again; instead we list the real public methods and,
        when one is close, name it — turning a dead-end into a one-step fix,
        mirroring the signature self-heal for mis-called args below.
        """
        if name.startswith("_"):
            raise AttributeError(name)
        # ``dir(self)`` already hides private names via __dir__.
        methods = [m for m in dir(self) if not m.startswith("_")]
        cls = type(self).__name__
        close = difflib.get_close_matches(name, methods, n=3, cutoff=0.6)
        msg = f"'{cls}' has no method '{name}'."
        if close:
            msg += f" Did you mean: {', '.join(close)}?"
        msg += f" Available: {', '.join(sorted(methods))}."
        raise AttributeError(msg)

    def __getattribute__(self, name: str) -> Any:
        """Wrap public SDK methods so a mis-called signature self-documents.

        When the agent guesses a method's arguments wrong — a wrong/missing
        keyword or arity — Python raises a bare ``TypeError`` at arg-binding
        time, *before* the call reaches the gateway, so the invoker's
        ``_schema_hint_for_error`` self-heal never fires. The agent then guesses
        again, and each failed guess is a permanent tool-pair in the context.
        This wrapper turns that dead-end into a single self-healing step: the
        raised error carries the method's real signature and one-line doc, so
        the model can fix the call on the next turn instead of re-guessing. It
        fires only on binding ``TypeError``s (message names this method), so a
        ``TypeError`` from *inside* the method body is passed through untouched.
        """
        attr = super().__getattribute__(name)
        if name.startswith("_") or not callable(attr):
            return attr

        @functools.wraps(attr)
        def _guided(*args: Any, **kwargs: Any) -> Any:
            try:
                return attr(*args, **kwargs)
            except TypeError as exc:
                if name not in str(exc):
                    # TypeError from inside the body, not arg binding — re-raise
                    # as-is rather than mislabel it with a signature hint.
                    raise
                try:
                    sig = inspect.signature(attr)
                except (TypeError, ValueError):
                    raise
                doc = _first_line(inspect.getdoc(attr) or "")
                hint = f"\n\nCorrect signature: {name}{sig}"
                if doc:
                    hint += f"\n{doc}"
                raise TypeError(f"{exc}{hint}") from None

        return _guided


def _first_line(text: str) -> str:
    """Return the first non-empty line of a tool description.

    Keeps the catalog's ``search`` results to crisp one-liners so the agent
    can scan many tools without pulling full descriptions into context.
    """
    if not text:
        return ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


_DESCRIBE_LEAD_MAX = 600


def _lead(text: str) -> str:
    """Return the lead of a tool description for ``describe`` output.

    Keeps the opening paragraph (up to a cap) and drops the long prose guide
    that follows — the ``input_schema`` returned alongside carries the
    actionable per-field detail, so the multi-KB narrative is redundant and
    would re-enter context on every describe call.
    """
    if not text:
        return ""
    para = text.strip().split("\n\n", 1)[0].strip()
    if len(para) <= _DESCRIBE_LEAD_MAX:
        return para
    return para[:_DESCRIBE_LEAD_MAX].rstrip() + " …"
