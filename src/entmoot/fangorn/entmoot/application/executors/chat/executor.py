"""Chat executor — runs a Strands agent, publishing events to the buffer.

Events flow through the injected EventBuffer which handles both
SSE streaming (Valkey pub/sub) and persistence (EventPersistence).
The executor never calls stores directly.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from fangorn.entmoot.application.local_tools import LocalToolHandler
    from fangorn.entmoot.domain.interfaces.agent_context_provider import (
        IAgentContextProvider,
    )
    from fangorn.entmoot.domain.interfaces.map_snapshot_inbox import IMapSnapshotInbox
    from fangorn.entmoot.domain.interfaces.session_store import ISessionStore
    from fangorn.entmoot.domain.interfaces.tool_policy import IToolPolicy
    from fangorn.entmoot.domain.models.call_log import CallLogEntry
    from fangorn.entmoot.domain.models.map_state import UIStateSnapshot
    from fangorn.entmoot.infrastructure.sandbox.session_execution_log import (
        SessionExecutionLog,
    )
    from fangorn.entmoot.infrastructure.sandbox.session_namespace import (
        SessionNamespaceStore,
    )
    from fangorn.heartwood.models import Message

from strands import Agent
from strands.vended_plugins.context_offloader import ContextOffloader

from fangorn.entmoot.application.buffer import EventBuffer
from fangorn.entmoot.application.executors.chat.artifact_eviction import (
    ArtifactCodeEvictionHooks,
)
from fangorn.entmoot.application.executors.chat.context_hooks import (
    ContextDegradationHooks,
)
from fangorn.entmoot.application.executors.chat.context_util import (
    with_platform_context,
)
from fangorn.entmoot.application.executors.chat.hooks import ModelIOLoggingHooks
from fangorn.entmoot.application.executors.chat.message_offload import (
    offload_oversized_user_messages,
)
from fangorn.entmoot.application.executors.chat.pinning import (
    UserMessagePinningHooks,
    pin_user_messages,
)
from fangorn.entmoot.application.executors.chat.prompts_util import (
    MAP_SNAPSHOT_GUIDANCE,
    MAP_STATE_GUIDANCE,
    not_carried_note,
)
from fangorn.entmoot.application.executors.chat.roles import ROLE_ONLY_SCOPES
from fangorn.entmoot.application.executors.chat.skills_util import (
    build_chat_skills_plugin,
    skill_scoped_namespaces,
)
from fangorn.entmoot.application.executors.chat.spawn import create_chat_spawn_tool
from fangorn.entmoot.application.executors.model_selection import resolve_model_selector
from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.interfaces import ILLMModelFactory, IOffloadStorage
from fangorn.entmoot.domain.interfaces.tool_gateway import IToolGateway
from fangorn.entmoot.domain.map_state_render import render_map_state
from fangorn.entmoot.domain.models.agent_context import AgentContext
from fangorn.entmoot.domain.models.client_capability import ClientCapability
from fangorn.entmoot.domain.models.execution import ToolErrorSummary
from fangorn.entmoot.domain.models.execution_request import AgentExecutionRequest
from fangorn.entmoot.domain.models.llm import ModelSelector
from fangorn.entmoot.domain.models.sandbox import SandboxConfig, TurnStop
from fangorn.entmoot.infrastructure.clients.bedrock_transcript import (
    messages_to_bedrock,
)
from fangorn.entmoot.infrastructure.llm import LLMModelFactory
from fangorn.entmoot.infrastructure.observability.toolconfig_hook import (
    ToolConfigSizeHook,
)
from fangorn.entmoot.infrastructure.sandbox.factory import SandboxFactory
from fangorn.entmoot.infrastructure.sandbox.sdk.builds import BuildsNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    CHAT_DENIAL_REASON,
    CHAT_DENIED_TOOL_PATTERNS,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.notes import ValkeyNotesBoard
from fangorn.entmoot.infrastructure.sandbox.sdk.workspace_object import WorkspaceObject
from fangorn.entmoot.infrastructure.sandbox.sdk_registry import (
    MLOPS_SCOPES,
    describe_scoped_catalog,
    # nosemgrep: python.django.security.injection.sql.sql-injection-using-db-cursor-execute.sql-injection-db-cursor-execute
    # nosemgrep: python.django.security.injection.sql.sql-injection-using-db-cursor-execute.sql-injection-db-cursor-execute
)
from fangorn.entmoot.infrastructure.sandbox.session_key import SessionKey
from fangorn.entmoot.utils import chat_parts_to_messages
from fangorn.heartwood.exceptions import ErrorCode, FangornError, SessionError
from fangorn.heartwood.logging import logger
from fangorn.heartwood.streaming.events import (
    ContentEvent,
    ErrorEvent,
    ResponseEndEvent,
    UIActionEvent,
)

# Browser effects belong to the lead agent. Workers return workspace objects
# and summaries to the lead; letting an ephemeral worker move the user's UI
# would race sibling workers and bypass the lead's accepted-action tracking.
# Citations are the lead's too: they annotate the answer the lead writes, and
# reference numbers are assigned per response by the lead's invoker. So is
# following the conversation's capability build, whose outcome the lead reports.
# nosemgrep: python.django.security.injection.sql.sql-injection-using-db-cursor-execute.sql-injection-db-cursor-execute
_CHAT_LEAD_ONLY_SCOPES = frozenset({"ui", "documents", "builds"})

_OFFLOAD_MAX_RESULT_TOKENS_AGENTIC = 8_000
_OFFLOAD_MAX_RESULT_TOKENS_AUTO = 1_500
_OFFLOAD_PREVIEW_TOKENS = 750

# What the user reads when the lead's sandbox ends the turn early.
_TURN_STOP_MESSAGES: dict[TurnStop, str] = {
    TurnStop.TOOL_BUDGET_EXHAUSTED: (
        "\n\n[I reached my tool-call limit for this turn, so I'm stopping here "
        "rather than continuing to query. The results above are what I gathered; "
        "ask me to continue and I'll pick up from here.]"
    ),
    TurnStop.BUILD_STILL_RUNNING: (
        "\n\n[The build is still running, so I'm stopping here instead of "
        "checking it again. Ask me about it later and I'll report how it went.]"
    ),
}

_SDK_PROMPT_PREAMBLE = (
    "\n\n<sdk_reference>\n"
    "The SDK below is pre-imported into every ``execute_python`` call (do not\n"
    "import it). These are the methods available this session — names and\n"
    "one-line descriptions.\n\n"
    "External tools are live objects you introspect like any Python library —\n"
    "``dir(X)`` lists them, reach for the natural word (``X.earthquakes``\n"
    "resolves via the tool's own description, even if that word isn't in its\n"
    "name; an unknown or ambiguous name raises and names the real candidates,\n"
    "so never guess blind), ``help(X.<name>)`` shows its fields, and\n"
    "``X.<name>(...)`` calls it. Two such namespaces this session:\n"
    "  - ``data.sources`` — external data (earthquakes, weather, transit, …);\n"
    "    a call returns a chainable WorkspaceObject (``.sql()``, ``.summarize()``)\n"
    "    and takes ``where=``/``location=``/``layer=``. With many sources,\n"
    "    ``data.sources.groups()`` browses them by provider instead of a flat list;\n"
    '    ``data.sources.search("earthquake")`` ranks matches when you have a\n'
    '    concept but not the name (finds a source described as "seismic").\n'
    "  - ``capabilities`` — deployed ML models; a call takes the model's own\n"
    "    fields (``capabilities.weather(temperature=22.1, …)``) and returns a\n"
    "    prediction. If none are registered, say so — do not invent one.\n\n"
)
_SDK_PROMPT_EPILOGUE = (
    "\n\nReminders:\n"
    "  - Use ``print()`` to surface intermediate values to yourself.\n"
    "  - Discover tools by introspection — ``dir(data.sources)`` / "
    "``dir(capabilities)``,\n"
    "    then ``help(X.<name>)`` before calling. Never guess or invent a name.\n"
    "  - Use ``help(<namespace>)`` to see a namespace's methods and signatures.\n"
    "</sdk_reference>\n"
)

# Cap the call log surfaced on the terminal event: it is a diagnostic/audit
# signal, not the payload, and a long analysis turn can make hundreds of nested
# SDK calls. Keep the most recent ones (the tail is what the agent's final
# answer rests on) and trim each entry's result so a single big preview can't
# bloat the event.
_CALL_LOG_MAX_ENTRIES = 200
_CALL_LOG_RESULT_MAX_CHARS = 2000


_GENERIC_ERROR_MESSAGE = (
    "I encountered an error processing your request. Please try again."
)


def _user_error_message(exc: Exception) -> str:
    """Map an execution failure to an actionable message for the chat surface.

    Bedrock/infra failures otherwise reach the user as the generic "please try
    again" — misleading when retrying cannot help (expired credentials, denied
    model access). This classification lives only here, the single error
    boundary, so it is not duplicated across the codebase.
    """
    text = f"{type(exc).__name__}: {exc}".lower()
    if "expiredtoken" in text or "security token" in text and "expired" in text:
        return (
            "The workspace's cloud credentials have expired, so the model call "
            "was rejected. This needs an operator to refresh them — retrying "
            "will not help until then."
        )
    if "accessdenied" in text or "not authorized to perform" in text:
        return (
            "The service is not authorized to call the model (access denied). "
            "An operator needs to grant model access — retrying will not help."
        )
    if "throttl" in text or "too many requests" in text:
        return (
            "The model is rate-limiting requests right now. Wait a few seconds "
            "and try again."
        )
    return _GENERIC_ERROR_MESSAGE


def _cluster_failure_of(
    namespaces: dict[str, Any],
) -> "Callable[[], str | None] | None":
    """Read which build the lead found, this turn, failed because of the cluster.

    None when the lead has no ``builds`` namespace, so it follows no builds.
    """
    builds = namespaces.get("builds")
    if not isinstance(builds, BuildsNamespace):
        return None
    return lambda: builds.cluster_failure


def _result_dict(entry: "CallLogEntry") -> dict[str, Any]:
    """Best-effort parse of a call-log entry's result into a dict (else {})."""
    result = getattr(entry, "result", None)
    if isinstance(result, dict):
        return result
    if isinstance(result, str):
        try:
            parsed = json.loads(result)
            return parsed if isinstance(parsed, dict) else {}
        except (json.JSONDecodeError, TypeError):
            return {}
    return {}


def _extract_references(entries: "list[CallLogEntry]") -> list[dict[str, str]]:
    """Derive linkable artifacts a turn produced from its sandbox call log.

    Scans successful tool calls for registered capabilities, deployed endpoints,
    and MLflow runs so the terminal event can carry click-through references
    instead of leaving them buried in prose. Best-effort and de-duplicated;
    a parse miss simply yields fewer references, never an error.
    """
    refs: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(kind: str, label: str, ref: str) -> None:
        if not ref or (kind, ref) in seen:
            return
        seen.add((kind, ref))
        refs.append({"kind": kind, "label": label, "ref": ref})

    for entry in entries:
        if getattr(entry, "is_error", False):
            continue
        tool = (getattr(entry, "tool_name", "") or "").lower()
        data = _result_dict(entry)
        if "registercapability" in tool or (data.get("status") == "registered"):
            name = data.get("name") or data.get("capability_name") or ""
            add("capability", str(name), str(name))
        if "deploy" in tool:
            ep = data.get("endpoint_name") or data.get("endpoint") or ""
            add("endpoint", str(ep), str(ep))
        run = data.get("mlflow_run_id") or data.get("run_id") or ""
        if run:
            add("mlflow_run", str(run), str(run))
    return refs


def _empty_turn_fallback(entries: "list[CallLogEntry]") -> str:
    """A resumable summary for a completed turn that produced no assistant text.

    Some models end a turn on a tool call without a closing message; without
    this the user sees a spinner resolve to an empty bubble. Name what ran (from
    the call log) and invite continuation.
    """
    tools = [
        t
        for t in ((getattr(e, "tool_name", "") or "").split("_")[-1] for e in entries)
        if t
    ]
    if tools:
        uniq = list(dict.fromkeys(tools))[:5]
        ran = ", ".join(uniq)
        return (
            f"I ran {len(entries)} step(s) ({ran}) but stopped before writing a "
            "summary. Reply **continue** and I'll pick up from here."
        )
    return (
        "I stopped before writing a response. Reply **continue** and I'll pick "
        "up from here."
    )


def _attach_call_log(event: "ResponseEndEvent", entries: "list[CallLogEntry]") -> None:
    """Fold the (already-drained) sandbox invoker call log onto a terminal event.

    The code-native agent runs its real MCP tool calls inside ``execute_python``
    via the SDK invoker, so they never appear as top-level tool events — the
    stream only shows ``execute_python`` itself. Stamping the call log into
    ``metadata["call_log"]`` gives clients, audit, and integration tests
    visibility into what actually ran nested in the sandbox.
    """
    if not entries:
        return
    if len(entries) > _CALL_LOG_MAX_ENTRIES:
        entries = entries[-_CALL_LOG_MAX_ENTRIES:]

    serialized: list[dict[str, Any]] = []
    for entry in entries:
        record = entry.model_dump(mode="json")
        result = record.get("result")
        if not isinstance(result, str):
            result = json.dumps(result, default=str)
        if len(result) > _CALL_LOG_RESULT_MAX_CHARS:
            result = result[:_CALL_LOG_RESULT_MAX_CHARS] + "…"
        record["result"] = result
        serialized.append(record)

    metadata = dict(event.metadata or {})
    metadata["call_log"] = serialized
    event.metadata = metadata


def _stamp_tool_errors(
    event: "ResponseEndEvent",
    entries: "list[CallLogEntry]",
    *,
    response_id: str = "",
    warn: bool = False,
    max_tools: int = EntmootConfig.model_fields["chat_tool_error_max_tools"].default,
    detail_max_chars: int = EntmootConfig.model_fields[
        "chat_tool_error_detail_max_chars"
    ].default,
) -> None:
    """Fold any tool-error summary onto a terminal event.

    Both terminal paths — normal completion and the budget/cutoff break — need
    the identical ``had_tool_errors``/``tool_errors`` stamp, so it lives in one
    place beside :func:`_attach_call_log`. ``warn`` additionally logs the summary
    (the completion path does; the budget path does not).
    """
    summary = ToolErrorSummary.from_call_log(
        entries, max_tools=max_tools, detail_max_chars=detail_max_chars
    )
    if summary is None:
        return
    event.metadata = {
        **(event.metadata or {}),
        "had_tool_errors": True,
        "tool_errors": summary.model_dump(),
    }
    if warn:
        logger.warning(
            "Turn completed with tool errors",
            response_id=response_id,
            errored_calls=summary.count,
            tools=summary.tools,
        )


def _is_known_spatial(result: dict[str, Any]) -> bool:
    """Whether a workspace-object receipt declares a spatial dimension.

    The receipt carries the object's ``dimensions`` (a ``WorkspaceRef``
    projection); one that omits them is not known to be spatial.
    """
    dimensions = result.get("dimensions")
    return isinstance(dimensions, dict) and dimensions.get("spatial") is not None


def _dataset_to_surface(entries: "list[CallLogEntry]") -> str | None:
    """The dataset the auto-surface net should plot for a turn, if any.

    Scans the call log for successful tool results that describe a persisted
    workspace object (an ``id`` + a locator — the same heuristic the SDK uses to
    decide whether to wrap a result as a WorkspaceObject). Used only by the
    auto-surface safety net below. Looser than ``output_refs_from_call_log``,
    which counts only persisted outputs: this picks something to show the user,
    so a dataset the turn merely read is an acceptable pick.

    The net plots on the map, so the newest dataset known to be spatial wins
    over newer ones: a turn that fetches points and then aggregates
    them with SQL would otherwise surface the aggregate, which the browser
    refuses to plot, and leave the map empty. With no known-spatial dataset the
    newest one is picked, as before, and the browser makes the final check.
    """
    newest: str | None = None
    for entry in reversed(entries):
        if entry.is_error:
            continue
        result = entry.result
        if not WorkspaceObject.looks_like_object(result):
            continue
        dataset_id = result.get("id")
        if not isinstance(dataset_id, str):
            continue
        if _is_known_spatial(result):
            return dataset_id
        if newest is None:
            newest = dataset_id
    return newest


class ChatExecutor:
    """Executes user chat via Strands agent with streaming events.

    The executor is stateless — all state flows through the request
    and the injected EventBuffer. Multiple workers can run ChatExecutors
    concurrently.
    """

    def __init__(
        self,
        tool_gateway: IToolGateway,
        workspace_id: str,
        effect_tool_timeout: float = EntmootConfig.model_fields[
            "chat_effect_tool_timeout"
        ].default,
        llm_model_factory: ILLMModelFactory | None = None,
        debug: bool = EntmootConfig.model_fields["debug"].default,
        mlops_enabled: bool = EntmootConfig.model_fields["mlops_enabled"].default,
        sandbox_sdk_scopes: list[str] | None = None,
        sandbox_timeout_ms: int = EntmootConfig.model_fields[
            "chat_sandbox_timeout_ms"
        ].default,
        worker_sandbox_timeout_ms: int = EntmootConfig.model_fields[
            "chat_worker_sandbox_timeout_ms"
        ].default,
        max_spawn_rounds: int = EntmootConfig.model_fields[
            "chat_max_spawn_rounds"
        ].default,
        max_total_workers: int = EntmootConfig.model_fields[
            "chat_max_total_workers"
        ].default,
        sandbox_knobs: Mapping[str, int] | None = None,
        sandbox_catalog_description_max_chars: int = EntmootConfig.model_fields[
            "sandbox_catalog_description_max_chars"
        ].default,
        max_parallel_workers: int = EntmootConfig.model_fields[
            "chat_max_parallel_workers"
        ].default,
        worker_summary_tail: int = EntmootConfig.model_fields[
            "chat_worker_summary_tail"
        ].default,
        worker_max_handed_back_datasets: int = EntmootConfig.model_fields[
            "chat_worker_max_handed_back_datasets"
        ].default,
        context_manager: str = EntmootConfig.model_fields[
            # nosemgrep: python.django.security.injection.sql.sql-injection-using-db-cursor-execute.sql-injection-db-cursor-execute
            "chat_context_manager"
        ].default,
        model_context_window: int = EntmootConfig.model_fields[
            # nosemgrep: python.django.security.injection.sql.sql-injection-using-db-cursor-execute.sql-injection-db-cursor-execute
            "model_context_window"
        ].default,
        tool_error_max_tools: int = EntmootConfig.model_fields[
            "chat_tool_error_max_tools"
        ].default,
        tool_error_detail_max_chars: int = EntmootConfig.model_fields[
            "chat_tool_error_detail_max_chars"
        ].default,
        offload_storage: IOffloadStorage | None = None,
        user_message_offload_tokens: int = EntmootConfig.model_fields[
            "chat_user_message_offload_tokens"
        ].default,
        session_namespace_store: "SessionNamespaceStore | None" = None,
        session_execution_log: "SessionExecutionLog | None" = None,
        message_store: "ISessionStore | None" = None,
        local_tools: "LocalToolHandler | None" = None,
        agent_context: "IAgentContextProvider | None" = None,
        tool_policy: "IToolPolicy | None" = None,
        map_snapshots: "IMapSnapshotInbox | None" = None,
    ) -> None:
        self._tool_gateway = tool_gateway
        # Platform per-user tool-call rate limits, applied by every invoker the
        # sandbox factory builds. None applies no limits.
        self._tool_policy = tool_policy
        self._agent_context = agent_context
        # Mailbox for the browser's replies to ui.snapshot(). None in tests and
        # one-shot paths, where ui.snapshot() reports that no browser can answer.
        self._map_snapshots = map_snapshots
        # Serves the script/alert lifecycle verbs from this process. None in tests
        # and any caller without a store, in which case those calls fall through
        # to the gateway exactly as before.
        self._local_tools = local_tools
        # ``workspace_id`` is accepted for a stable constructor contract, but the
        # executor is stateless: the workspace scope that matters flows per-turn
        # via ``request.context`` (RequestContext), so nothing here stores it.
        self._effect_tool_timeout = effect_tool_timeout
        self._llm_model_factory = llm_model_factory or LLMModelFactory()
        self._debug = debug
        self._sandbox_sdk_scopes = sandbox_sdk_scopes or list(
            # nosemgrep: python.django.security.injection.sql.sql-injection-using-db-cursor-execute.sql-injection-db-cursor-execute
            EntmootConfig.model_fields["chat_sandbox_sdk_scopes"].default_factory()
        )
        if not mlops_enabled:
            self._sandbox_sdk_scopes = [
                s for s in self._sandbox_sdk_scopes if s not in MLOPS_SCOPES
            ]
        self._sandbox_timeout_ms = sandbox_timeout_ms
        self._worker_sandbox_timeout_ms = worker_sandbox_timeout_ms
        self._max_spawn_rounds = max_spawn_rounds
        self._max_total_workers = max_total_workers
        self._sandbox_knobs = dict(sandbox_knobs or {})
        self._sandbox_catalog_description_max_chars = (
            sandbox_catalog_description_max_chars
        )
        self._max_parallel_workers = max_parallel_workers
        # nosemgrep: python.django.security.injection.sql.sql-injection-using-db-cursor-execute.sql-injection-db-cursor-execute
        self._worker_summary_tail = worker_summary_tail
        self._worker_max_handed_back_datasets = worker_max_handed_back_datasets
        self._context_manager = context_manager
        self._model_context_window = model_context_window
        # Durable storage for context-offloaded payloads (#583). When present,
        self._offload_storage = offload_storage
        self._user_message_offload_tokens = user_message_offload_tokens
        self._tool_error_max_tools = tool_error_max_tools
        self._tool_error_detail_max_chars = tool_error_detail_max_chars
        # nosemgrep: python.django.security.injection.sql.sql-injection-using-db-cursor-execute.sql-injection-db-cursor-execute
        self._session_namespace_store = session_namespace_store
        # nosemgrep: python.django.security.injection.sql.sql-injection-using-db-cursor-execute.sql-injection-db-cursor-execute
        self._session_execution_log = session_execution_log
        # nosemgrep: python.django.security.injection.sql.sql-injection-using-db-cursor-execute.sql-injection-db-cursor-execute
        self._message_store = message_store

    async def run(
        self,
        request: AgentExecutionRequest,
        buffer: EventBuffer,
    ) -> None:
        """Execute a chat job, publishing all events to the buffer."""
        # nosemgrep: python.django.security.injection.sql.sql-injection-using-db-cursor-execute.sql-injection-db-cursor-execute
        await buffer.execute(
            self._execute(request, buffer),
            request.execution_timeout,
            request.execution_id,
        )

    async def _load_store_history(
        self,
        session_id: str | None,
        current_message_id: str | None,
        response_id: str,
    ) -> "list[Message] | None":
        """Rebuild prior-turn history from the message store (#704).

        The server owns the full transcript — every ``tool-call`` and
        ``tool-return`` part — which a text-only client (the UI's
        ``buildMessagesFromTree``) drops before resending. Loading it here means
        dataset ids, SQL table names, and SDK return shapes from earlier turns
        reach the model instead of being rediscovered each turn.

        Returns heartwood ``Message`` objects for every turn *before* the
        current one, or ``None`` to signal a *legitimate stateless caller* — no
        message store wired (tests / direct API) or no session — for
        which ``request.messages`` is the intended source, not a degradation.
        An empty list means the store was consulted and the session has no prior
        turns (a first turn).

        For a real chat session, a store that is present but *fails* to yield the
        branch (the ``get_conversation_path`` call raises, or returns an empty
        path because the current turn never persisted) is NOT silently degraded:
        we raise so the turn errors loudly and the client can start a fresh
        session, rather than quietly feeding the model no history and resurrecting
        the exact rediscovery bug this fix removes (MR review, #704). The old
        request-transcript fallback would now be near-empty anyway — the UI sends
        only the current message — so a silent fallback is strictly worse than a
        clear error.

        Branch-aware: history is the conversation *path* from the root to the
        current turn (``get_conversation_path`` walks ``parent_id``), NOT every
        message in the session. A session can fork — regenerating a reply
        creates a sibling branch (#490) — so a flat load would leak abandoned
        branches into context. The current turn's ``parent_id`` selects the
        branch, exactly as the UI's ``buildMessagesFromTree`` does client-side.

        The current turn is already persisted — ``buffer.initialize`` publishes
        the ``UserMessageEvent`` and awaits its ``create_message`` before
        ``run()`` — so it is the path's anchor and is excluded from the replay
        here; strands re-appends it as the prompt, and replaying it from the
        store too would duplicate it.
        """
        # Legitimate stateless callers (no store wired, or no session id): they
        # were never server-backed, so request.messages IS the source. This is
        # the documented contract, not a degradation — keep it silent.
        if self._message_store is None or not session_id:
            return None
        # A real chat turn always carries a message_id (the worker assigns one);
        # its absence means we cannot anchor the branch, which for a session-ful
        # turn is a failure, not a stateless call.
        if not current_message_id:
            raise SessionError(
                "Cannot load chat history: current turn has no message id to "
                "anchor the conversation branch",
                error_code=ErrorCode.SESSION_UNRECOVERABLE,
            )
        try:
            path = await self._message_store.get_conversation_path(
                session_id, current_message_id
            )
        except Exception as e:  # noqa: BLE001 — convert to a typed, surfaced error
            logger.error(
                "Chat history load failed; erroring the turn rather than "
                "silently dropping history",
                response_id=response_id,
                error=str(e),
            )
            raise SessionError(
                "Failed to load conversation history from the session store",
                error_code=ErrorCode.SESSION_UNRECOVERABLE,
            ) from e

        # An empty path means the current turn isn't in the store — its
        # persistence lagged or failed, so the branch can't be resolved. Do NOT
        # feed the model an empty history silently (that is the regression this
        # fixes); error so the client can retry / start a new session.
        if not path:
            raise SessionError(
                "Conversation history unavailable: the current turn is not yet "
                "persisted, so prior-turn context cannot be rebuilt",
                error_code=ErrorCode.SESSION_UNRECOVERABLE,
            )

        # Drop the current turn (the anchor, newest on the path) so strands'
        # re-append is the only copy. The path is root→current, ascending.
        idx = next(
            (i for i, m in enumerate(path) if m.message_id == current_message_id),
            None,
        )
        path = path[:idx] if idx is not None else path

        if not path:
            return []
        # chat_parts_to_messages consumes {kind, parts} dicts, so serialise the
        # store models first (as the pre-cutover route did). It also skips
        # nested SDK sub-calls (parts tagged with a parent ``source``) so only
        # the top-level execute_python/spawn/UIAction calls the model actually
        # emitted are replayed as toolUse/toolResult pairs.
        return chat_parts_to_messages([m.model_dump(mode="json") for m in path])

    async def _execute(
        self,
        request: AgentExecutionRequest,
        buffer: EventBuffer,
    ) -> None:
        """Core execution logic."""
        response_id = request.execution_id
        session_id = request.session_id or response_id
        model_selector = resolve_model_selector(request, self._llm_model_factory)
        # The persisted ExecutionRecord reads duration from the TERMINAL event's
        # metadata (persistence._flush: ``meta.get("duration_ms", 0)``), so a
        # terminal without it records every chat turn as 0ms — which is what the
        # history/run views then display.
        start_time = time.perf_counter()

        if not request.messages:
            await buffer.publish(
                ErrorEvent(
                    response_id=response_id,
                    error_type="InvalidRequest",
                    message="No messages provided",
                    chat_id=session_id,
                )
            )
            await buffer.publish(
                ResponseEndEvent(
                    response_id=response_id,
                    status="error",
                    metadata={
                        "error": "No messages provided",
                        "duration_ms": int((time.perf_counter() - start_time) * 1000),
                    },
                    chat_id=session_id,
                )
            )
            return

        try:
            # Oversized user messages are offloaded to durable storage and
            # replaced by pinned stubs before any downstream processing, so
            # both the history conversion and the current-turn text below see
            # the bounded form (#583). Requires storage: the stub's retrieval
            # tool only exists when a ContextOffloader is attached.
            offload_enabled = self._offload_storage is not None

            async def _maybe_offload(
                msgs: "list[Message]", label: str
            ) -> "list[Message]":
                if not offload_enabled:
                    return msgs
                offloaded, count = await offload_oversized_user_messages(
                    msgs,
                    self._offload_storage.for_session(session_id),
                    self._user_message_offload_tokens,
                )
                if count:
                    logger.info(
                        "Offloaded oversized user messages",
                        response_id=response_id,
                        count=count,
                        source=label,
                    )
                return offloaded

            # Current-turn text: taken from the (offloaded) request transcript so
            # an oversized current paste is bounded. message_id survives the
            # offload copy, so it still identifies this turn in the store.
            messages = await _maybe_offload(request.messages, "request")
            user_msg = messages[-1]
            user_text = (
                user_msg.content
                if isinstance(user_msg.content, str)
                else str(user_msg.content)
            )
            # Only on the live turn text: the persisted message stays the
            # user's words, so a later turn carries its own, current state.
            user_text = turn_text_with_map_state(user_text, request.ui_state)

            history = await self._load_store_history(
                request.session_id, user_msg.message_id, response_id
            )
            if history is not None:
                history_source = "store"
                bedrock_messages = messages_to_bedrock(
                    await _maybe_offload(history, "store")
                )
            else:
                # Stateless (non-chat) caller only: no server session to rebuild.
                history_source = "request"
                bedrock_messages = messages_to_bedrock(messages[:-1])

            # Pin the user's own messages so no context-reduction path can
            # evict them (#583). Applied to the converted history here; the
            # current-turn message (appended inside strands) is pinned by
            # UserMessagePinningHooks in _create_agent. Re-applied every turn
            # by design — the agent is rebuilt from the resent transcript.
            pinned_count = pin_user_messages(bedrock_messages)

            logger.debug(
                f"Chat {response_id}: {len(bedrock_messages)} history messages "
                f"total ({history_source}), {pinned_count} user messages pinned"
            )

            # Timing signal for turn-latency triage: agent construction cost.
            # Steady-state this is ~0.1s; a large value flags a cold worker
            # paying the one-time heavy-import cost (mitigated by the sandbox
            # preload at worker startup).
            _t_setup = time.monotonic()
            (
                agent,
                sandbox_factory,
                lead_stop_reason,
            ) = await self._create_agent(
                request=request,
                model_selector=model_selector,
                system_prompt=request.agent.system_prompt,
                messages=bedrock_messages,
                buffer=buffer,
            )
            logger.debug(
                "Chat agent constructed",
                response_id=response_id,
                setup_ms=int((time.monotonic() - _t_setup) * 1000),
            )

            # Imported here (not at module top) as a testability seam: the chat
            # test suites patch ``strands_adapter.stream_agent_response`` to feed
            # a fake event stream, which only works if the name is resolved from
            # its source module at call time rather than bound into this module
            # at import.
            from fangorn.entmoot.application.executors.strands_adapter import (  # noqa: PLC0415
                stream_agent_response,
            )

            # Time-to-first-event = first model token; the main component of
            # perceived latency. Logged once per turn for latency triage.
            _t_stream_start = time.monotonic()
            _logged_first_event = False
            turn_emitted_text = False

            try:
                async for event in stream_agent_response(
                    agent, user_text, session_id, response_id
                ):
                    if not _logged_first_event:
                        _logged_first_event = True
                        logger.debug(
                            "Chat first event",
                            response_id=response_id,
                            ttfe_ms=int((time.monotonic() - _t_stream_start) * 1000),
                        )

                    if (
                        isinstance(event, ContentEvent)
                        and (event.content or "").strip()
                    ):
                        turn_emitted_text = True

                    if (
                        request.cancellation_token
                        and await request.cancellation_token.is_cancelled()
                    ):
                        break

                    stop = lead_stop_reason()
                    if stop is not None:
                        logger.warning(
                            "Chat sandbox ended the turn — stopping stream",
                            response_id=response_id,
                            stop_reason=stop.value,
                        )
                        await buffer.publish(
                            ContentEvent(
                                response_id=response_id,
                                content=_TURN_STOP_MESSAGES[stop],
                                chat_id=session_id,
                            )
                        )
                        end_event = ResponseEndEvent(
                            response_id=response_id,
                            status="completed",
                            metadata={
                                "stop_reason": stop.value,
                                # Every terminal carries the turn's duration —
                                # the persisted ExecutionRecord reads it from
                                # here and nowhere else, so a stopped turn
                                # would otherwise be recorded as 0ms.
                                "duration_ms": int(
                                    (time.perf_counter() - start_time) * 1000
                                ),
                            },
                            chat_id=session_id,
                        )
                        stop_call_log = self._drain_call_log(sandbox_factory)
                        _attach_call_log(end_event, stop_call_log)
                        _stamp_tool_errors(
                            end_event,
                            stop_call_log,
                            response_id=response_id,
                            max_tools=self._tool_error_max_tools,
                            detail_max_chars=self._tool_error_detail_max_chars,
                        )
                        await buffer.publish(end_event)
                        break

                    if isinstance(event, ResponseEndEvent):
                        if (
                            request.cancellation_token
                            and await request.cancellation_token.is_cancelled()
                        ):
                            break
                        call_log = self._drain_call_log(sandbox_factory)
                        _attach_call_log(event, call_log)
                        # Surface in-content tool failures on the terminal, so a
                        # turn whose tools all errored isn't reported as success.
                        _stamp_tool_errors(
                            event,
                            call_log,
                            response_id=response_id,
                            warn=True,
                            max_tools=self._tool_error_max_tools,
                            detail_max_chars=self._tool_error_detail_max_chars,
                        )
                        # Stamp how long the turn took onto the terminal the
                        # agent produced — this is the ONLY duration the
                        # persisted ExecutionRecord ever sees.
                        event.metadata = {
                            **(event.metadata or {}),
                            "duration_ms": int(
                                (time.perf_counter() - start_time) * 1000
                            ),
                        }
                        references = _extract_references(call_log)
                        if references:
                            event.metadata["references"] = references
                        if event.status == "completed" and not turn_emitted_text:
                            await buffer.publish(
                                ContentEvent(
                                    response_id=response_id,
                                    content=_empty_turn_fallback(call_log),
                                    chat_id=session_id,
                                )
                            )
                        sdk_surfaced_dataset = (
                            sandbox_factory.lead_has_surfaced_dataset()
                        )
                        if not sdk_surfaced_dataset:
                            await self._auto_surface_dataset(
                                call_log, response_id, buffer
                            )

                    await buffer.publish(event)
            finally:
                # Persist this turn's user variables for the next turn of this
                # session (#701) BEFORE cleanup clears the namespace. Snapshots
                # only when a session store is wired; best-effort (never raises).
                await sandbox_factory.snapshot_session_namespace()
                # Release the per-turn sandbox thread pools so a long-lived
                # worker doesn't accumulate threads across chat turns.
                sandbox_factory.cleanup()

        except Exception as e:
            error_detail = str(e).replace("{", "{{").replace("}", "}}")
            logger.debug(f"ChatExecutor {response_id} error detail: {error_detail}")
            logger.error(
                f"ChatExecutor failed for {response_id}: {type(e).__name__}: {error_detail}"
            )

            error_code = (
                e.error_code.value
                if isinstance(e, FangornError) and e.error_code
                else None
            )
            user_message = _user_error_message(e)

            await buffer.publish(
                ErrorEvent(
                    response_id=response_id,
                    error_type=type(e).__name__,
                    message=user_message,
                    error_code=error_code,
                    chat_id=session_id,
                )
            )
            metadata: dict[str, Any] = {
                "error": user_message,
                "duration_ms": int((time.perf_counter() - start_time) * 1000),
            }
            if error_code:
                metadata["error_code"] = error_code
            await buffer.publish(
                ResponseEndEvent(
                    response_id=response_id,
                    status="error",
                    metadata=metadata,
                    chat_id=session_id,
                )
            )

    def _drain_call_log(self, sandbox_factory: SandboxFactory) -> "list[CallLogEntry]":
        """Drain the sandbox call log once; never let a drain failure end a turn."""
        try:
            return sandbox_factory.drain_call_logs()
        except Exception:  # noqa: BLE001 — diagnostics must not break the response
            logger.debug("Failed to drain sandbox call log for terminal event")
            return []

    async def _auto_surface_dataset(
        self,
        call_log: "list[CallLogEntry]",
        response_id: str,
        buffer: EventBuffer,
    ) -> None:
        """Plot a created dataset the agent forgot to surface (safety net).

        The map/table only show datasets the agent explicitly surfaces via
        ``ui.show(dataset)``. When the agent creates data in ``execute_python``
        but omits that call, the user sees an empty map even though the response
        claims otherwise. This net fires only when the agent surfaced nothing
        itself, and plots at most one dataset, preferring the most-recent spatial
        one (see ``_dataset_to_surface``).
        Emits the same ``UIActionEvent`` the UI already consumes. Best-effort.
        """
        try:
            dataset_id = _dataset_to_surface(call_log)
            if not dataset_id:
                return
            logger.debug(
                "Chat auto-surfacing dataset the agent left unplotted",
                response_id=response_id,
                dataset_id=dataset_id,
            )
            await buffer.publish(
                UIActionEvent(
                    response_id=response_id,
                    action="set_active_dataset",
                    params={"dataset_id": dataset_id},
                    # This net bypasses the UIAction tool, so nothing has
                    # checked that the dataset is spatial. Flag it so the
                    # browser runs its own permissive check before plotting.
                    validated=False,
                )
            )
        except Exception:  # noqa: BLE001 — a surfacing miss must not fail the turn
            logger.debug("Chat auto-surface dataset failed", response_id=response_id)

    async def _agent_context_for(
        self, request: "AgentExecutionRequest"
    ) -> AgentContext:
        """The workspace's platform skills and context blocks.

        Fails closed: a chat agent never runs without them because a dependency
        was left unwired.
        """
        if self._agent_context is None:
            raise RuntimeError("ChatExecutor has no agent context provider")
        return await self._agent_context.effective(request.context.workspace_id)

    async def _create_agent(
        self,
        request: "AgentExecutionRequest",
        model_selector: ModelSelector,
        system_prompt: str,
        messages: list[dict[str, Any]],
        buffer: EventBuffer,
    ) -> tuple["Agent", "SandboxFactory", "Callable[[], TurnStop | None]"]:
        """Create the code-native chat Strands Agent.

        The agent works through code, not a wall of MCP tool schemas. It gets a
        deliberately tiny native tool surface:

        * ``execute_python`` — a persistent notebook sandbox exposing the SDK,
          the path for data work, analysis, computation, and validated UI
          actions over exact WorkspaceObject handles;
        * ``spawn`` — free-form worker fan-out for parallel decomposition, which
          also keeps the lead's context clean (workers return only summaries).

        Every other capability (data fetch, SQL, geo, spatial analytics, the long
        tail of ESRI/OGC servers) is reached code-natively through the SDK inside
        ``execute_python``, so hundreds of tool schemas never enter the context
        window. Tools are pre-loaded on the current event loop before Agent
        construction to avoid Strands' ToolRegistry.process_tools() calling
        run_async() for ToolProviders — that creates a temporary event loop which
        poisons the httpx connection pool (connections bound to the dead loop).
        """

        model = self._llm_model_factory.create_model(model_selector)
        agent_context = await self._agent_context_for(request)

        response_id = request.execution_id

        # "agentic"/"auto" both hand off to the strands facade (Summarizing +
        # ContextOffloader); they differ only in the per-result offload
        # threshold applied below.

        hooks = [
            ContextDegradationHooks(),
            UserMessagePinningHooks(),
            ArtifactCodeEvictionHooks(),
            ToolConfigSizeHook(
                execution_id=request.execution_id,
                context_window=self._model_context_window,
            ),
        ]
        if self._debug:
            hooks.append(ModelIOLoggingHooks())

        chat_scopes = list(self._sandbox_sdk_scopes)

        session_execution_ids: list[str] = [response_id]
        if self._session_execution_log is not None and request.session_id:
            log_key = SessionKey(
                workspace_id=request.context.workspace_id,
                user_id=request.context.principal_id,
                session_id=request.session_id,
            )
            await self._session_execution_log.record(log_key, response_id)
            recorded = await self._session_execution_log.list(log_key)
            if recorded:
                session_execution_ids = recorded

        notes_board = ValkeyNotesBoard(
            store=buffer.store,
            loop=asyncio.get_running_loop(),
            workspace_id=request.context.workspace_id,
            user_id=request.context.principal_id,
            session_id=request.session_id or response_id,
            response_id=response_id,
            publish=buffer.publish,
        )

        # What this turn actually serves: what the client declared, minus any
        # capability this deployment cannot back (no snapshot mailbox without
        # Valkey). One set, used for the SDK reference, help(), the prompt
        # rules and the calls themselves, so they cannot disagree.
        served = served_capabilities(
            request.client_capabilities,
            has_map_snapshot_inbox=self._map_snapshots is not None,
            has_map_state_store=(
                self._local_tools is not None and self._local_tools.serves_map_state
            ),
        )
        sandbox_factory = SandboxFactory(
            gateway=self._tool_gateway,
            loop=asyncio.get_running_loop(),
            request_context=request.context,
            # The lead and every worker build models only through a build, so the
            # training and serving tools are closed to them (see the patterns).
            denied_patterns=CHAT_DENIED_TOOL_PATTERNS,
            denial_reason=CHAT_DENIAL_REASON,
            # Chat gets typed, chainable WorkspaceObject handles back from SDK
            # calls (lowers hallucination; enables data.query(...).summarize()).
            wrap_objects=True,
            notes_board=notes_board,
            # Some SDK calls legitimately run for minutes (e.g. spatial
            # analytics like build_kde / detect_route_deviations), so grant the
            # longer effect-tool budget rather than the tight 120s invoker
            # default, which would truncate them.
            invoke_timeout=self._effect_tool_timeout,
            # Thrash guards (#611): bound sandbox tool calls independent of
            # max_iterations. Applied to the lead AND every spawned worker's
            # invoker (they share this factory), so a worker can't loop either.
            **self._sandbox_knobs,
            # Script/alert verbs resolve against the local stores instead of
            # routing out to a roots MCP server and back into this service.
            local_tools=self._local_tools,
            tool_policy=self._tool_policy,
            # Lets the lead's ui.snapshot() wait for the browser's capture —
            # only when the submitting client is a browser that will answer.
            map_snapshots=(
                self._map_snapshots if ClientCapability.MAP_SNAPSHOT in served else None
            ),
            client_capabilities=served,
            # Surface the lead agent's SDK tool calls as typed ToolCall/ToolReturn
            # events on the response stream (opted in per-invoker below). Spawned
            # workers share this factory but leave emit_events off, so their calls
            # stay in their own source-tagged sub-stream.
            publish=buffer.publish,
            response_id=response_id,
            session_store=self._session_namespace_store,
            session_key=(
                SessionKey(
                    workspace_id=request.context.workspace_id,
                    user_id=request.context.principal_id,
                    session_id=request.session_id,
                )
                if self._session_namespace_store is not None and request.session_id
                else None
            ),
            # This conversation's execution ids (all turns), so a saved
            # artifact's lineage spans the whole session (see above).
            session_execution_ids=session_execution_ids,
        )
        namespaces = sandbox_factory.build_namespaces(
            [scope for scope in chat_scopes if scope not in ROLE_ONLY_SCOPES],
            notes_author="lead",
            # Lead agent: surface its SDK tool calls as typed stream events.
            emit_events=True,
        )

        extra_tools: list[Any] = [
            # Lead executor: seeded with this session's prior-turn variables and
            # registered for snapshot at turn end (#701). Falls back to a fresh,
            # non-persistent tool when no session store is wired.
            await sandbox_factory.create_lead_execute_python_tool(
                sandbox_config=SandboxConfig.for_data_science(
                    max_execution_time_ms=self._sandbox_timeout_ms,
                ),
                sdk_namespaces=namespaces,
            ),
            create_chat_spawn_tool(
                sandbox_factory=sandbox_factory,
                llm_model_factory=self._llm_model_factory,
                model_selector=model_selector,
                publish=buffer.publish,
                session_id=request.session_id or request.execution_id,
                response_id=request.execution_id,
                allowed_scopes=[
                    scope
                    for scope in chat_scopes
                    if scope not in _CHAT_LEAD_ONLY_SCOPES | ROLE_ONLY_SCOPES
                ],
                role_scopes=[
                    scope for scope in chat_scopes if scope in ROLE_ONLY_SCOPES
                ],
                worker_sandbox_config=SandboxConfig.for_data_science(
                    max_execution_time_ms=self._worker_sandbox_timeout_ms,
                ),
                max_parallel=self._max_parallel_workers,
                max_rounds=self._max_spawn_rounds,
                max_total_workers=self._max_total_workers,
                summary_tail=self._worker_summary_tail,
                max_handed_back_datasets=self._worker_max_handed_back_datasets,
                catalog_description_max_chars=(
                    self._sandbox_catalog_description_max_chars
                ),
                tool_error_max_tools=self._tool_error_max_tools,
                tool_error_detail_max_chars=self._tool_error_detail_max_chars,
                agent_context=agent_context,
                cluster_failure=_cluster_failure_of(namespaces),
            ),
        ]

        core_scopes = frozenset(namespaces) - skill_scoped_namespaces(
            agent_context.skills, namespaces
        )
        # Offer the SDK methods this turn can serve, and only those.
        sdk_reference = describe_scoped_catalog(
            core_scopes, self._sandbox_catalog_description_max_chars, served
        )
        effective_system_prompt = with_platform_context(
            system_prompt, agent_context.context_blocks
        )
        if sdk_reference:
            effective_system_prompt = (
                effective_system_prompt
                + _SDK_PROMPT_PREAMBLE
                + sdk_reference
                + _SDK_PROMPT_EPILOGUE
            )
        effective_system_prompt += not_carried_note(sandbox_factory.not_carried_names)
        if ClientCapability.MAP_SNAPSHOT in served:
            effective_system_prompt += MAP_SNAPSHOT_GUIDANCE
        if ClientCapability.MAP_STATE in served:
            effective_system_prompt += MAP_STATE_GUIDANCE

        # Skills give the agent on-demand playbooks (spatial analytics, plan
        # workflow) without bloating the prompt: only name+description sit in
        # context until the agent activates one via the ``skills`` tool.
        skills_plugin = build_chat_skills_plugin(agent_context.skills, namespaces)

        # Assemble the plugin list. Skills first; a durable-storage offloader is
        # appended below when applicable. Kept as a concrete list (not the inline
        # ``[x] if x else None``) so the offloader can be appended cleanly.
        plugins: list[Any] = [skills_plugin] if skills_plugin else []

        agent_kwargs: dict[str, Any] = {
            "model": model,
            "tools": extra_tools,
            "system_prompt": effective_system_prompt,
            "messages": messages,
            "callback_handler": None,
            "hooks": hooks,
        }
        # Facade path: strands composes a SummarizingConversationManager +
        # a ContextOffloader. We hand it the facade string for the
        # conversation manager, but pre-empt the offloader with our own
        # durable-storage one when storage is injected.
        agent_kwargs["context_manager"] = self._context_manager

        if self._offload_storage is not None:
            # Pre-empt the facade's in-memory offloader with a durable,
            # session-scoped one: strands only auto-appends its default
            # when no ContextOffloader is present in ``plugins``. Same
            # thresholds as the facade (see module constants); references
            # embed the session id so payloads resolve on any worker.
            max_result_tokens = (
                _OFFLOAD_MAX_RESULT_TOKENS_AGENTIC
                if self._context_manager == "agentic"
                else _OFFLOAD_MAX_RESULT_TOKENS_AUTO
            )
            session_storage = self._offload_storage.for_session(
                request.session_id or request.execution_id
            )
            plugins.append(
                ContextOffloader(
                    storage=session_storage,
                    max_result_tokens=max_result_tokens,
                    preview_tokens=_OFFLOAD_PREVIEW_TOKENS,
                )
            )

        # strands treats a falsy ``plugins`` as "no plugins", so pass None when
        # empty to keep the call identical to the pre-change behavior.
        agent_kwargs["plugins"] = plugins or None
        agent = Agent(**agent_kwargs)

        # The lead's #611 hard-stop must check the LEAD's own invoker, not the
        # factory-wide any() — a spawned worker exhausting its budget must not
        # stop the lead's stream (they share this factory).
        def _lead_stop_reason() -> TurnStop | None:
            return sandbox_factory.stop_reason_for(namespaces)

        return agent, sandbox_factory, _lead_stop_reason


def served_capabilities(
    declared: list[ClientCapability],
    *,
    has_map_snapshot_inbox: bool,
    has_map_state_store: bool = False,
) -> frozenset[ClientCapability]:
    """The client capabilities this turn can actually serve.

    Args:
        declared: What the submitting client said it can answer.
        has_map_snapshot_inbox: Whether a snapshot mailbox is wired (it needs
            Valkey); without one ``map_snapshot`` cannot be served.
        has_map_state_store: Whether ``ui.state()``'s state store is wired;
            without one ``map_state`` cannot be served.

    Returns:
        ``declared`` minus anything this deployment cannot back.
    """
    served = set(declared)
    if not has_map_snapshot_inbox:
        served.discard(ClientCapability.MAP_SNAPSHOT)
    if not has_map_state_store:
        served.discard(ClientCapability.MAP_STATE)
    return frozenset(served)


def turn_text_with_map_state(text: str, ui_state: UIStateSnapshot | None) -> str:
    """The turn's text for the model, with the user's maps when they show layers.

    Sent only when a map draws something: an empty block on every turn would
    pull unrelated answers toward the map, and ``ui.state()`` still reads the
    full (seeded) state on demand. The caller keeps the persisted message as
    the user's own words.

    Args:
        text: What the user typed this turn.
        ui_state: What the user's maps showed when they sent it, if reported.

    Returns:
        ``text``, followed by a ``<map_state as_of="turn start">`` block when
        some map shows a layer.
    """
    if ui_state is None or not ui_state.has_layers:
        return text
    return text + "\n\n" + render_map_state(ui_state, as_of="turn start")
