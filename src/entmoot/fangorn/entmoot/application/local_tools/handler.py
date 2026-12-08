"""Composes the local tool suites into the one handler the invoker dispatches to.

The suites own the verbs; this owns everything that must be true of *every* local
call regardless of suite — the trace span, the scope each verb declares, the error
normalisation, and the single registry that decides whether a call is served
locally at all.

Adding a suite is a line in ``_suites`` plus its entry in
``domain/local_tool_suites``. There is no dispatch chain to extend, so a new verb
cannot be declared and then silently not served.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fangorn.entmoot.application.builds import BuildRequestError
from fangorn.entmoot.application.local_tools.alerts import AlertToolSuite
from fangorn.entmoot.application.local_tools.automl import AutomlToolSuite
from fangorn.entmoot.application.local_tools.map_state import MapStateToolSuite
from fangorn.entmoot.application.local_tools.results import err
from fangorn.entmoot.application.local_tools.scripts import ScriptToolSuite
from fangorn.entmoot.application.script_scheduling import ScheduleError, ScriptScheduler
from fangorn.entmoot.domain.local_tool_suites import LOCAL_TOOL_SCOPES
from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.observability import trace_mcp_call

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from fangorn.entmoot.application.builds import BuildService
    from fangorn.entmoot.domain.interfaces.alert_store import AlertStore
    from fangorn.entmoot.domain.interfaces.script_store import ScriptStore
    from fangorn.heartwood import RequestContext
    from fangorn.heartwood.models import ToolInvocationResult
    from fangorn.warden.client import WardenClient

_LOCAL_TRACE_SERVER = "entmoot-local"
"""``mcp.server`` on the span for a locally-served verb.

Deliberately the same string the verbs are prefixed with, so a span and a tool name
answer "where did this run?" the same way: in this process, no network hop.
"""

# Verbs whose handler also wants the calling execution's id, to stamp provenance
# (a saved script records the run that authored it), lineage (a monitor records
# the run that declared it) or ownership (a build belongs to the calling turn's
# conversation). Kept as a set rather than a uniform signature so the other
# handlers are not forced to accept an argument they ignore.
_WANTS_EXECUTION_ID: frozenset[str] = frozenset({
    "entmoot-local_SaveScript",
    "entmoot-local_SetAlertState",
    "entmoot-local_SubmitBuild",
    "entmoot-local_GetBuildStatus",
    "entmoot-local_CancelBuild",
    "entmoot-local_GetMapState",
})


class LocalToolHandler:
    """Serves script, alert, build and map-state verbs without leaving the process."""

    def __init__(
        self,
        scripts: "ScriptStore",
        alerts: "AlertStore",
        *,
        sdk_version: str = "",
        valkey: Any | None = None,
        builds: "BuildService | None" = None,
        map_state_wait_s: float | None = None,
        warden: "WardenClient | None" = None,
    ) -> None:
        """Create the handler.

        Args:
            scripts: Local script store.
            alerts: Local alert store.
            sdk_version: SDK surface stamped into a saved script's provenance.
            valkey: Job queue, for submitting a run and reading its status, and
                the store the browser's map state is reported to. When None
                those verbs are refused with an actionable error rather than
                silently doing nothing.
            builds: Capability build service. When None the build verbs are
                refused the same way.
            map_state_wait_s: Longest ``ui.state()`` waits for the browser
                (``EntmootConfig.map_state_wait_s``); None uses its default.
            warden: Answers the per-script grant a script verb needs, as the
                script routes ask it. When None those verbs are refused.
        """
        scheduler = ScriptScheduler(scripts)
        self._serves_map_state = valkey is not None
        self._suites = (
            ScriptToolSuite(
                scripts,
                scheduler,
                sdk_version=sdk_version,
                valkey=valkey,
                warden=warden,
            ),
            AlertToolSuite(alerts),
            AutomlToolSuite(builds),
            MapStateToolSuite(valkey)
            if map_state_wait_s is None
            else MapStateToolSuite(valkey, wait_s=map_state_wait_s),
        )
        self._registry: dict[str, "Callable[..., Awaitable[ToolInvocationResult]]"] = {}
        for suite in self._suites:
            self._registry.update(suite.bindings())

    @property
    def serves_map_state(self) -> bool:
        """Whether ``ui.state()`` can be answered (the state store is wired)."""
        return self._serves_map_state

    def handles(self, qualified_name: str) -> bool:
        """Whether this handler serves ``qualified_name`` in-process."""
        return qualified_name in self._registry

    async def invoke(
        self,
        qualified_name: str,
        arguments: dict[str, Any],
        context: "RequestContext",
        *,
        execution_id: str | None = None,
    ) -> "ToolInvocationResult":
        """Dispatch one local tool call.

        Returns a ToolInvocationResult in every case — including failure — so the
        caller's handling is identical to a gateway round-trip.

        Traced with the same span the gateway path produced via xylem's MCP
        connector, so pulling these verbs in-process does not make the calls that
        now do the DB writes and queue submissions invisible.
        """
        with trace_mcp_call(
            server=_LOCAL_TRACE_SERVER,
            tool=qualified_name,
            context=context,
        ):
            return await self._dispatch(
                qualified_name, arguments, context, execution_id
            )

    async def _dispatch(
        self,
        qualified_name: str,
        arguments: dict[str, Any],
        context: "RequestContext",
        execution_id: str | None,
    ) -> "ToolInvocationResult":
        """Route to the bound handler and normalise failures into tool errors."""
        handler = self._registry.get(qualified_name)
        if handler is None:
            return err(f"Unknown local tool: {qualified_name}")
        scope = LOCAL_TOOL_SCOPES[qualified_name]
        if not context.has_scope(scope):
            logger.warning(
                f"Local tool {qualified_name}: {scope} scope missing for "
                f"{context.principal_id}",
                qualified_name=qualified_name,
                principal_id=context.principal_id,
                workspace_id=context.workspace_id,
                execution_id=execution_id,
            )
            return err(
                f"Missing required scope: {scope}", code=ErrorCode.SCOPE_NOT_GRANTED
            )
        try:
            if qualified_name in _WANTS_EXECUTION_ID:
                return await handler(arguments, context, execution_id)
            return await handler(arguments, context)
        except (ScheduleError, BuildRequestError) as e:
            return err(str(e))
        except Exception as e:
            logger.exception(f"Local tool {qualified_name} failed")
            return err(f"{qualified_name} failed: {e}")


__all__ = ["LocalToolHandler"]
