"""Infrastructure adapter implementing ``ISandboxFactory``.

Wires the concrete sandbox pieces — ``SDKToolInvoker``, ``build_scoped_namespaces``,
``InProcessCodeExecutor``, ``create_execute_python_tool`` — behind the
``ISandboxFactory`` port so the application layer never imports them directly.

Request-scoped: one instance per execution, holding the ``RequestContext`` and
event loop the invoker needs. It tracks every invoker it creates so
``drain_call_logs`` can aggregate their call logs (the signal output-reference
extraction consumes).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any, ClassVar

from fangorn.entmoot.domain.local_tool_suites import tool_for
from fangorn.entmoot.domain.models.client_capability import ClientCapability
from fangorn.entmoot.infrastructure.sandbox.interpreter import InProcessCodeExecutor
from fangorn.entmoot.infrastructure.sandbox.sdk.help import build_help
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    SCRIPT_DENIAL_REASON,
    SDKToolInvoker,
)
from fangorn.entmoot.infrastructure.sandbox.sdk_registry import (
    build_scoped_namespaces,
    unavailable_sdk_methods,
)
from fangorn.entmoot.infrastructure.sandbox.session_namespace import (
    detach_invokers,
    rebind_handles,
)
from fangorn.entmoot.infrastructure.sandbox.tool import create_execute_python_tool
from fangorn.heartwood.logging import logger

if TYPE_CHECKING:
    import asyncio
    from collections.abc import Awaitable, Callable, Mapping

    from fangorn.entmoot.config import EntmootConfig
    from fangorn.entmoot.domain.interfaces import ICodeExecutor
    from fangorn.entmoot.domain.interfaces.local_tools import ILocalToolHandler
    from fangorn.entmoot.domain.interfaces.map_snapshot_inbox import IMapSnapshotInbox
    from fangorn.entmoot.domain.interfaces.tool_gateway import IToolGateway
    from fangorn.entmoot.domain.interfaces.tool_policy import IToolPolicy
    from fangorn.entmoot.domain.models.call_log import CallLogEntry
    from fangorn.entmoot.domain.models.sandbox import SandboxConfig, TurnStop
    from fangorn.entmoot.infrastructure.sandbox.sdk.notes import NotesBoard
    from fangorn.entmoot.infrastructure.sandbox.session_key import SessionKey
    from fangorn.entmoot.infrastructure.sandbox.session_namespace import (
        SessionNamespaceStore,
    )
    from fangorn.heartwood import RequestContext
    from fangorn.heartwood.streaming.events import BaseEvent

    # Async publish sink onto the response stream's EventBuffer. Matches the
    # spawn tool's PublishFn; defined here to avoid an application-layer import.
    PublishFn = Callable[[BaseEvent], Awaitable[None]]

_SUBMIT_BUILD_TOOL = tool_for("automl.submit")


class SandboxFactory:
    """Builds per-request sandbox pieces over the in-process interpreter."""

    def __init__(
        self,
        gateway: IToolGateway,
        loop: asyncio.AbstractEventLoop,
        request_context: RequestContext,
        notes_board: NotesBoard | None = None,
        wrap_objects: bool = False,
        denied_patterns: tuple[str, ...] = (),
        denial_reason: str = SCRIPT_DENIAL_REASON,
        invoke_timeout: float | None = None,
        publish: PublishFn | None = None,
        response_id: str | None = None,
        max_identical_calls: int | None = None,
        max_total_calls: int | None = None,
        replay_max_bytes: int | None = None,
        replay_cache_max_bytes: int | None = None,
        tool_name_hint_max_matches: int | None = None,
        repeat_effect_notice_floor: int | None = None,
        max_replays_per_signature: int | None = None,
        session_store: SessionNamespaceStore | None = None,
        session_key: SessionKey | None = None,
        session_execution_ids: list[str] | None = None,
        local_tools: "ILocalToolHandler | None" = None,
        tool_policy: "IToolPolicy | None" = None,
        map_snapshots: "IMapSnapshotInbox | None" = None,
        client_capabilities: frozenset[ClientCapability] = frozenset(),
    ) -> None:
        self._gateway = gateway
        self._loop = loop
        self._context = request_context
        self._denied_patterns = denied_patterns
        self._denial_reason = denial_reason
        # Every execution id of THIS chat session (all turns so far, incl. the
        # current one), resolved once by the executor. Handed to each invoker so
        # ``record_artifact_lineage`` can ask Xylem for the datasets the whole
        # conversation consumed — session-scoped provenance, not just this turn.
        # None/empty → the invoker falls back to its own (per-turn) execution.
        self._session_execution_ids = session_execution_ids or []
        # Handler for script/alert lifecycle verbs, whose state this service owns.
        # Passed to every invoker this factory builds so those calls resolve
        # in-process instead of round-tripping out to a roots MCP server and back.
        self._local_tools = local_tools
        # Platform per-user tool-call rate limits, handed to every invoker so they
        # hold for the lead and for each spawned worker.
        self._tool_policy = tool_policy
        # Mailbox for browser replies to ui.snapshot(). Reaches only the
        # emitting invoker (the lead chat agent): it alone can send the browser
        # a capture request. None for saved-script runs, which have no browser.
        self._map_snapshots = map_snapshots
        # The turn's served capabilities; only the lead (emitting) invoker
        # gets them, since only the lead's client is a browser.
        self._client_capabilities = client_capabilities
        # Sandbox thrash guards, threaded to every invoker this factory builds.
        # None keeps the invoker's own defaults.
        self._max_identical_calls = max_identical_calls
        self._max_total_calls = max_total_calls
        self._replay_max_bytes = replay_max_bytes
        self._replay_cache_max_bytes = replay_cache_max_bytes
        self._tool_name_hint_max_matches = tool_name_hint_max_matches
        self._repeat_effect_notice_floor = repeat_effect_notice_floor
        self._max_replays_per_signature = max_replays_per_signature
        # Per-call timeout for the sync→async bridge in SDKToolInvoker. Chat
        # raises this above the 120s default because some SDK calls legitimately
        # run for minutes (e.g. spatial analytics like build_kde /
        # detect_route_deviations) and the tight default would truncate them.
        # None keeps the invoker default.
        self._invoke_timeout = invoke_timeout
        # Optional buffer publish so an invoker can surface each SDK tool call
        # as typed ToolCall/ToolReturn (+ progress StatusEvent) events on the
        # response stream. Only invokers built with ``emit_events=True`` get it
        # — the lead chat agent opts in; spawned workers (which share this
        # factory) stay aggregated in their own source-tagged sub-stream, so a
        # fan-out turn doesn't flood the stream. ``response_id`` reaches every
        # invoker regardless.
        self._publish = publish
        self._response_id = response_id
        self._invokers: list[SDKToolInvoker] = []
        # Maps id(namespaces dict) -> the invoker that backs it, so the
        # execute_python tool built over a namespace set can stamp parent
        # lineage onto that invoker's emitted events.
        self._invoker_by_namespaces: dict[int, SDKToolInvoker] = {}
        # Namespace set whose invoker publishes lead-agent stream events. Chat
        # builds exactly one such set; workers use emit_events=False.
        self._event_namespaces_id: int | None = None
        # ThreadPoolExecutors this factory created (when no pool was supplied),
        # tracked so ``cleanup`` can shut them down and avoid a per-turn leak.
        self._owned_pools: list[ThreadPoolExecutor] = []
        self._notes_board = notes_board
        # When True, SDK calls return chainable ``WorkspaceObject`` handles for
        self._wrap_objects = wrap_objects
        # Cross-turn namespace persistence. When both are set, the lead code
        # executor is SEEDED from the prior turn's user variables for this session
        # and REGISTERED so ``snapshot_session_namespace`` can persist this turn's
        # variables back. Only the lead executor participates —
        # spawned workers build their own ephemeral executors via the tool.
        self._session_store = session_store
        self._session_key = session_key
        # The lead executor (persistent path) whose user variables we snapshot
        # at turn end, and the invoker backing its handles (for rebind on seed).
        self._lead_executor: InProcessCodeExecutor | None = None
        self._lead_invoker: SDKToolInvoker | None = None
        # Names the prior turn's snapshot could not carry over (too big, or
        # unserialisable); the lead prompt tells the agent to rebuild them.
        self.not_carried_names: list[str] = []

    # Invoker settings this factory forwards when the caller supplies one, each
    # mapped to the EntmootConfig field that configures it. Each key is both the
    # constructor keyword and, prefixed with an underscore, the attribute holding
    # it.
    OVERRIDABLE_KNOBS: ClassVar[Mapping[str, str]] = {
        "max_identical_calls": "sandbox_max_identical_calls",
        "max_total_calls": "sandbox_max_total_calls",
        "replay_max_bytes": "sandbox_replay_max_bytes",
        "replay_cache_max_bytes": "sandbox_replay_cache_max_bytes",
        "tool_name_hint_max_matches": "sdk_tool_name_hint_max_matches",
        "repeat_effect_notice_floor": "sdk_repeat_effect_notice_floor",
        "max_replays_per_signature": "sandbox_max_replays_per_signature",
    }

    @classmethod
    def knobs_from(cls, config: EntmootConfig) -> dict[str, int]:
        """Read every overridable invoker setting from ``config``.

        The one place configured values become factory keywords, so chat and
        saved-script runs cannot drift apart on which settings they honour.

        Args:
            config: The service configuration.

        Returns:
            The settings, keyed by this factory's constructor keywords.
        """
        return {
            knob: getattr(config, field)
            for knob, field in cls.OVERRIDABLE_KNOBS.items()
        }

    def _new_invoker(
        self,
        *,
        emit_events: bool = False,
        denied_patterns: tuple[str, ...] | None = None,
    ) -> SDKToolInvoker:
        invoker_kwargs: dict[str, Any] = {
            "request_context": self._context,
            "wrap_objects": self._wrap_objects,
            "denied_patterns": (
                self._denied_patterns if denied_patterns is None else denied_patterns
            ),
            "denial_reason": self._denial_reason,
            "local_tools": self._local_tools,
            "tool_policy": self._tool_policy,
        }
        if self._invoke_timeout is not None:
            invoker_kwargs["timeout"] = self._invoke_timeout
        for keyword in self.OVERRIDABLE_KNOBS:
            value = getattr(self, f"_{keyword}")
            if value is not None:
                invoker_kwargs[keyword] = value
        # Every invoker carries the turn's id, which local tools key provenance
        # and build ownership on. Only an emitting invoker gets the publish sink.
        invoker_kwargs["response_id"] = self._response_id
        if emit_events and self._publish is not None:
            invoker_kwargs["publish"] = self._publish
            invoker_kwargs["map_snapshots"] = self._map_snapshots
            invoker_kwargs["client_capabilities"] = self._client_capabilities
        if self._session_execution_ids:
            invoker_kwargs["session_execution_ids"] = self._session_execution_ids
        invoker = SDKToolInvoker(self._gateway, self._loop, **invoker_kwargs)
        self._invokers.append(invoker)
        return invoker

    def build_namespaces(
        self,
        scopes: list[str],
        *,
        notes_author: str = "agent",
        emit_events: bool = False,
        alert_script_id: str | None = None,
        alert_execution_id: str | None = None,
    ) -> dict[str, Any]:
        """Create a fresh invoker and build the requested SDK namespaces.

        A ``help`` callable bound to these namespaces is injected alongside
        them, so the agent can introspect the live SDK (``help()`` /
        ``help(data)``) the way a Python author reflexively would — without a
        keyword search and without the full catalogue in context.

        ``emit_events`` opts this invoker into publishing per-call
        ToolCall/ToolReturn events to the response stream (lead chat agent);
        workers leave it False so their calls stay in their own sub-stream.

        ``alert_script_id`` / ``alert_execution_id`` bind the running script's
        identity into the ``alerts`` scope so ``alerts.alarm(...)`` records
        against it without the agent typing an id. Left ``None`` for chat (no
        saved script — declarations preview), set by the script executor.
        """
        # A build is submitted only through the automl namespace, so an agent
        # without it cannot submit one through tools.call either.
        invoker = self._new_invoker(
            emit_events=emit_events,
            denied_patterns=(
                self._denied_patterns
                if "automl" in scopes
                else (*self._denied_patterns, _SUBMIT_BUILD_TOOL)
            ),
        )
        namespaces = build_scoped_namespaces(
            scopes,
            invoker,
            notes_board=self._notes_board,
            notes_author=notes_author,
            alert_script_id=alert_script_id,
            alert_execution_id=alert_execution_id,
        )
        # Bind help over the SDK namespaces only (before adding itself, so
        # help() doesn't list help), then expose it in the sandbox.
        namespaces["help"] = build_help(
            dict(namespaces), omit=unavailable_sdk_methods(invoker.client_capabilities)
        )
        # Remember which invoker backs this namespace set so
        # create_execute_python_tool can stamp nested SDK events with the
        # enclosing step's tool_use_id (keyed by dict identity — the same
        # object flows from here into the tool builder).
        self._invoker_by_namespaces[id(namespaces)] = invoker
        if emit_events:
            self._event_namespaces_id = id(namespaces)
        return namespaces

    def create_code_executor(
        self,
        sandbox_config: SandboxConfig,
        sdk_namespaces: dict[str, Any],
    ) -> ICodeExecutor:
        """Create the code executor for one saved-script run.

        This is the SAME in-process executor chat's ``execute_python`` uses. A
        saved script is a persisted ``execute_python`` cell, so its execution
        semantics must not diverge based on whether the code was typed
        interactively or loaded from a row.

        A script-only hardened executor (spawned child with hard-kill, rlimits,
        an import audit hook, an environment wipe) is deliberately NOT used here:
        that would make interactive chat the less protected path. Any process
        boundary must land for both paths at once, not for scripts alone.

        The invoker lookup is retained: it validates that the namespaces were
        built by this factory, which is what binds SDK calls to the authenticated
        gateway and the live event loop.
        """
        invoker = self._invoker_by_namespaces.get(id(sdk_namespaces))
        if invoker is None:
            raise ValueError(
                "Code executor namespaces were not built by this SandboxFactory"
            )
        # The alerts scope was already bound to the running script's id at
        # build_namespaces time and that namespace object is passed straight
        # through, so the script identity needs no re-threading here — it is
        # never supplied by the agent's code.
        return InProcessCodeExecutor(sandbox_config, sdk_namespaces=sdk_namespaces)

    def create_execute_python_tool(
        self,
        sandbox_config: SandboxConfig,
        sdk_namespaces: dict[str, Any],
        thread_pool: ThreadPoolExecutor | None = None,
    ) -> Any:
        """Create the Strands ExecutePython tool bound to a code executor.

        When no ``thread_pool`` is supplied the tool creates its own; we create
        and TRACK it here so ``cleanup`` can shut it down. Otherwise every
        request leaks a ThreadPoolExecutor (and its worker thread) — a slow
        thread/memory leak on a long-lived worker process.
        """
        if thread_pool is None:
            thread_pool = ThreadPoolExecutor(max_workers=1)
            self._owned_pools.append(thread_pool)
        return create_execute_python_tool(
            sandbox_config=sandbox_config,
            sdk_namespaces=sdk_namespaces,
            thread_pool=thread_pool,
            invoker=self._invoker_by_namespaces.get(id(sdk_namespaces)),
        )

    async def create_lead_execute_python_tool(
        self,
        sandbox_config: SandboxConfig,
        sdk_namespaces: dict[str, Any],
        thread_pool: ThreadPoolExecutor | None = None,
    ) -> Any:
        """Build the LEAD agent's execute_python tool, seeded across turns.

        Same as :meth:`create_execute_python_tool`, but the backing executor is
        seeded with the prior turn's user variables for this session (loaded from
        the durable store — any replica can rehydrate) and is registered so
        :meth:`snapshot_session_namespace` can persist this turn's variables at
        turn end. Carried handles are rebound to THIS turn's invoker so chaining
        drives the live event loop, not the dead prior one.

        Async because the store round-trips Valkey. Falls back to a fresh,
        non-persistent tool when persistence is not configured — identical
        behaviour to the plain builder.
        """
        if self._session_store is None or self._session_key is None:
            return self.create_execute_python_tool(
                sandbox_config, sdk_namespaces, thread_pool
            )

        if thread_pool is None:
            thread_pool = ThreadPoolExecutor(max_workers=1)
            self._owned_pools.append(thread_pool)

        invoker = self._invoker_by_namespaces.get(id(sdk_namespaces))
        executor = InProcessCodeExecutor(sandbox_config, sdk_namespaces=sdk_namespaces)

        seed = await self._session_store.get(self._session_key)
        self.not_carried_names = await self._session_store.get_not_carried(
            self._session_key
        )
        if seed:
            # Rebind carried handles to THIS turn's invoker before seeding — the
            # stored handle was detached (dead loop), so it needs a live one.
            rebind_handles(seed, invoker)
            executor.set_variables(seed)
            logger.debug(
                "Chat session namespace seeded from prior turn",
                workspace_id=self._session_key.workspace_id,
                session_id=self._session_key.session_id,
                variable_count=len(seed),
            )

        self._lead_executor = executor
        self._lead_invoker = invoker

        return create_execute_python_tool(
            sandbox_config=sandbox_config,
            sdk_namespaces=sdk_namespaces,
            thread_pool=thread_pool,
            invoker=invoker,
            executor=executor,
        )

    async def snapshot_session_namespace(self) -> None:
        """Persist the lead executor's user variables for this session.

        Call once at turn end (before :meth:`cleanup`). Captures only the
        agent's user-defined variables, detaches request-scoped invokers from
        any handles (so the stored blob carries data, not a dead loop, and is
        picklable), and stores them under the session key. No-op when
        persistence is not configured or no lead executor was built. Never raises
        — a snapshot failure must not fail the turn; the next turn rebuilds.
        """
        if (
            self._session_store is None
            or self._session_key is None
            or self._lead_executor is None
        ):
            return
        try:
            variables = self._lead_executor.snapshot_user_variables()
            detach_invokers(variables)
            await self._session_store.put(
                self._session_key, variables, prior_not_carried=self.not_carried_names
            )
        except Exception:  # noqa: BLE001 — persistence is best-effort, never fatal
            logger.debug(
                "Chat session namespace snapshot failed (non-fatal)",
                workspace_id=self._session_key.workspace_id,
                session_id=self._session_key.session_id,
            )

    def cleanup(self) -> None:
        """Release per-request resources (thread pools) this factory created.

        Idempotent. Call in a ``finally`` after the execution so a long-lived
        worker doesn't accumulate pools/threads across turns. Pools passed in by
        the caller are the caller's to close and are left untouched.
        """
        for pool in self._owned_pools:
            pool.shutdown(wait=False)
        self._owned_pools.clear()

    def drain_call_logs(self) -> list[CallLogEntry]:
        """Drain and return the call logs of every invoker built so far."""
        logs: list[CallLogEntry] = []
        for invoker in self._invokers:
            logs.extend(invoker.drain_call_log())
        return logs

    def call_log_for(self, namespaces: dict[str, Any]) -> list[CallLogEntry]:
        """The calls made so far by the invoker behind THIS namespace set.

        Read without draining, so the turn's execution record still receives
        them. Empty when the namespaces are not a tracked SDK set.
        """
        invoker = self._invoker_by_namespaces.get(id(namespaces))
        return invoker.peek_call_log() if invoker is not None else []

    def stop_reason_for(self, namespaces: dict[str, Any]) -> TurnStop | None:
        """Why the agent behind THIS namespace set must end its turn, if it must.

        Scopes the sandbox hard-stop to one agent: each spawned worker builds its
        own namespaces (and its own invoker), so a worker must check only its
        OWN invoker, not the factory-wide ``any`` — otherwise worker A tripping
        its cap would stop healthy workers B/C mid-task (the factory is shared).
        Falls back to None when the namespaces aren't a tracked SDK set (e.g. a
        scope-less agent), which is correct: no invoker, nothing to stop for.
        """
        invoker = self._invoker_by_namespaces.get(id(namespaces))
        return invoker.stop_reason if invoker is not None else None

    def lead_has_surfaced_dataset(self) -> bool:
        """Whether the event-emitting lead namespace surfaced a dataset."""
        if self._event_namespaces_id is None:
            return False
        invoker = self._invoker_by_namespaces.get(self._event_namespaces_id)
        return invoker is not None and invoker.has_surfaced_dataset


__all__ = ["SandboxFactory"]
