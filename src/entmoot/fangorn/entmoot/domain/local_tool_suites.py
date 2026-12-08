"""The catalogue of verbs entmoot serves in-process, as composable suites.

One verb has three faces: the tool name the gateway vocabulary uses, the SDK call
an author writes in the sandbox, and the handler that runs it. They were declared
independently — names in ``application/local_tools``, names again in each
``sandbox/sdk`` namespace, and again in the invoker's deny-list — which is three
copies of one contract and a live drift risk. A handler keyed ``ClearAlert``
against an SDK calling ``ClearAlertState`` fails only at run time, in a saved
script, on a cron.

So the pairing lives here once, and every consumer derives from it:

* ``application/local_tools/`` binds each ``tool`` to the suite method that serves it
* ``infrastructure/sandbox/sdk/`` invokes ``tool`` for the matching ``sdk`` verb
* the invoker derives its deny-list and its thrash-guard exemptions

This module is in the domain layer because both the application handlers and the
infrastructure SDK need it, and infrastructure must not import application. It is
pure data — no behaviour, no dependencies beyond pydantic.

The ``entmoot-local_`` prefix names the server that serves these verbs — this
process, no network hop — matching the existing ``entmoot-internal_`` convention.
Renaming a verb stays affordable because every surface that quotes it (the SDK
modules, the invoker's deny-list, the eval datasets' ``expected_tools``) follows
from this table.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from fangorn.entmoot.domain.models.build import BUILD_STATUS_MAX_WAIT_S


class LocalTool(BaseModel):
    """One locally-served verb and the SDK call that reaches it."""

    tool: str = Field(description="Qualified tool name, as the gateway would use")
    sdk: str = Field(description="SDK representation, e.g. 'scripts.write'")
    scope: str = Field(
        description=(
            "The scope the caller's token must carry, as on the REST twin: "
            "'write' for a person's change, 'execute' for what running code "
            "produces, 'read' for a read."
        ),
    )
    denied_to_saved_scripts: bool = Field(
        default=False,
        description=(
            "Refused when the caller is a saved script. A script that can reach "
            "the lifecycle verbs can invoke another script (no recursion guard "
            "exists) or mint new cron work on every run."
        ),
    )
    repeatable_effect: bool = Field(
        default=False,
        description=(
            "Side-effecting, so exempt from the identical-call thrash guard. The "
            "guard assumes a repeated call returns the earlier result, which is "
            "false when running the verb again is the point."
        ),
    )
    mutates: bool = Field(
        default=False,
        description=(
            "Changes state other verbs read: 'the same arguments return the "
            "same result' stops being true the moment something is written. The "
            "invoker invalidates its cached results on dispatch of anything NOT "
            "declared read-only, so this flag's real job is to keep the two "
            "read verbs out of that set."
        ),
    )
    polled: bool = Field(
        default=False,
        description=(
            "Reports state that moves without the caller acting, so an "
            "identical repeat is a fresh read. Exempt from the identical-call "
            "guard, which would otherwise replay a stale answer; still counted "
            "against the total budget."
        ),
    )


SCRIPTS_SUITE: tuple[LocalTool, ...] = (
    LocalTool(tool="entmoot-local_ListScripts", sdk="scripts.list", scope="read"),
    LocalTool(tool="entmoot-local_GetScript", sdk="scripts.get", scope="read"),
    LocalTool(
        tool="entmoot-local_SaveScript",
        sdk="scripts.write",
        scope="write",
        denied_to_saved_scripts=True,
        mutates=True,
    ),
    LocalTool(
        tool="entmoot-local_ExecuteScript",
        sdk="scripts.invoke",
        scope="execute",
        denied_to_saved_scripts=True,
        repeatable_effect=True,
        mutates=True,
    ),
    LocalTool(
        tool="entmoot-local_ScheduleScript",
        sdk="scripts.schedule",
        scope="write",
        denied_to_saved_scripts=True,
        mutates=True,
    ),
    LocalTool(
        tool="entmoot-local_UnscheduleScript",
        sdk="scripts.unschedule",
        scope="write",
        denied_to_saved_scripts=True,
        mutates=True,
    ),
    # No SDK verb: the viewport deletes over REST, and a saved script must not be
    # able to delete scripts at all. Still served locally for the agent's chat
    # sandbox via the generic tools.call bridge.
    LocalTool(
        tool="entmoot-local_DeleteScript",
        sdk="",
        scope="write",
        denied_to_saved_scripts=True,
        mutates=True,
    ),
)
"""Script lifecycle. Read verbs stay open to saved scripts; writes do not."""

ALERTS_SUITE: tuple[LocalTool, ...] = (
    LocalTool(
        tool="entmoot-local_SetAlertState",
        sdk="alerts.alarm",
        scope="execute",
        mutates=True,
    ),
    LocalTool(
        tool="entmoot-local_ClearAlertState",
        sdk="alerts.clear",
        scope="execute",
        mutates=True,
    ),
    LocalTool(
        tool="entmoot-local_GetAlertState", sdk="alerts.get", scope="read", polled=True
    ),
)
"""Monitor state. Deliberately NOT denied to saved scripts — a script declaring
its own monitor state mid-run is the whole point of the alerts model."""

AUTOML_SUITE: tuple[LocalTool, ...] = (
    LocalTool(
        tool="entmoot-local_SubmitBuild",
        sdk="automl.submit",
        scope="execute",
        denied_to_saved_scripts=True,
        mutates=True,
    ),
    LocalTool(
        tool="entmoot-local_GetBuildStatus",
        sdk="automl.status",
        scope="read",
        denied_to_saved_scripts=True,
        polled=True,
    ),
    LocalTool(
        tool="entmoot-local_CancelBuild",
        sdk="automl.cancel",
        scope="execute",
        denied_to_saved_scripts=True,
        mutates=True,
    ),
)
"""Capability builds. Denied to saved scripts: a build belongs to a chat
conversation, and a cron has nobody watching the infrastructure it creates."""

UI_SUITE: tuple[LocalTool, ...] = (
    LocalTool(
        tool="entmoot-local_GetMapState", sdk="ui.state", scope="read", polled=True
    ),
)
"""What the user's maps show, as the browser reported it. Polled: the browser
reports again as it applies actions and loads data, so an identical repeat is a
fresh read, not a replay."""

LOCAL_TOOL_SUITES: dict[str, tuple[LocalTool, ...]] = {
    "scripts": SCRIPTS_SUITE,
    "alerts": ALERTS_SUITE,
    "automl": AUTOML_SUITE,
    "ui": UI_SUITE,
}
"""Suites, keyed by the SDK namespace they surface under."""

LOCAL_TOOL_NAMES: frozenset[str] = frozenset(
    spec.tool for suite in LOCAL_TOOL_SUITES.values() for spec in suite
)
"""Every verb served in-process rather than through the gateway."""

SCRIPT_DENIED_TOOLS: tuple[str, ...] = tuple(
    spec.tool
    for suite in LOCAL_TOOL_SUITES.values()
    for spec in suite
    if spec.denied_to_saved_scripts
)
"""Verbs a saved script must not reach. Enforced at the invoker, the single
chokepoint every sandbox call funnels through, so it covers the curated
namespaces AND the generic ``tools.call`` bridge."""

LOCAL_TOOL_SCOPES: dict[str, str] = {
    spec.tool: spec.scope for suite in LOCAL_TOOL_SUITES.values() for spec in suite
}
"""The scope each locally-served verb needs, enforced once at dispatch."""

REPEATABLE_EFFECT_TOOLS: frozenset[str] = frozenset(
    spec.tool
    for suite in LOCAL_TOOL_SUITES.values()
    for spec in suite
    if spec.repeatable_effect
)
"""Verbs exempt from the identical-call thrash guard (still under the total
budget, so runaway protection is unaffected)."""

POLLED_LOCAL_TOOLS: frozenset[str] = frozenset(
    spec.tool for suite in LOCAL_TOOL_SUITES.values() for spec in suite if spec.polled
)
"""Status reads whose answer changes between identical calls."""

READ_ONLY_LOCAL_TOOLS: frozenset[str] = frozenset(
    spec.tool
    for suite in LOCAL_TOOL_SUITES.values()
    for spec in suite
    if not spec.mutates
)
"""Locally-served verbs that change nothing, so a cached result stays valid.

Stated as the read side deliberately. A write falsifies the identical-call guard's
premise for every OTHER signature, and the invoker cannot enumerate its writers:
``data.sources.<slug>()`` builds its gateway tool name from the catalogue at run
time and every such fetch persists a dataset. So the invoker treats anything not
named read-only as a write — an unlisted READ costs one extra dispatch, while an
unlisted WRITE hands the agent pre-write state and asserts it is current."""


EXECUTE_WAIT_SECONDS: float = 300.0
"""How long ``scripts.invoke`` blocks for a terminal status before giving up.

On expiry the handler returns the last state seen (``running``) WITH the execution
id, so the caller can poll — it does not raise, because a long run is not a failed
run.
"""

EXECUTE_INVOKE_TIMEOUT: float = EXECUTE_WAIT_SECONDS + 30.0
"""The bridge timeout the SDK must request for that verb.

Strictly greater than the wait, and that ordering is the whole point. The invoker's
sync->async bridge raises ``TimeoutError`` and CANCELS the coroutine when its own
timeout fires first — which discards the execution id the graceful return exists to
hand back, and leaves the agent free to re-invoke a side-effecting verb (it is
exempt from the identical-call guard), double-running the script.

They were equal: a 300s poll budget under a 300s bridge timeout, so the graceful
path was unreachable by construction. ``test_the_bridge_outlives_the_wait`` pins
the ordering.
"""

AUTOML_STATUS_INVOKE_TIMEOUT: float = BUILD_STATUS_MAX_WAIT_S + 30.0
"""Bridge timeout for ``automl.status``. Exceeds the build service's wait cap for
the same reason ``EXECUTE_INVOKE_TIMEOUT`` does: the bridge must not cancel a wait
that is about to return normally. Both sit below the sandbox step budget, since
the call runs inside one ``execute_python`` step."""


MAP_STATE_WAIT_CEILING_S: float = 60.0
"""Upper bound of ``EntmootConfig.map_state_wait_s`` (10 s by default), the
longest ``ui.state()`` waits for the browser. The configured wait is passed in
where the tool suite is built; this ceiling only sizes the bridge timeout."""

MAP_STATE_INVOKE_TIMEOUT: float = MAP_STATE_WAIT_CEILING_S + 30.0
"""Bridge timeout for ``ui.state()``; exceeds any configurable wait for the
reason ``EXECUTE_INVOKE_TIMEOUT`` does."""


def tool_for(sdk_verb: str) -> str:
    """The tool name an SDK verb invokes, e.g. ``scripts.write`` -> SaveScript.

    Raises:
        KeyError: If no suite declares that verb — a typo in an SDK module fails
            at import rather than at run time inside a saved script.
    """
    for suite in LOCAL_TOOL_SUITES.values():
        for spec in suite:
            if spec.sdk and spec.sdk == sdk_verb:
                return spec.tool
    raise KeyError(f"No local tool is declared for SDK verb '{sdk_verb}'")


__all__ = [
    "ALERTS_SUITE",
    "AUTOML_STATUS_INVOKE_TIMEOUT",
    "AUTOML_SUITE",
    "LOCAL_TOOL_NAMES",
    "LOCAL_TOOL_SCOPES",
    "LOCAL_TOOL_SUITES",
    "MAP_STATE_INVOKE_TIMEOUT",
    "MAP_STATE_WAIT_CEILING_S",
    "POLLED_LOCAL_TOOLS",
    "READ_ONLY_LOCAL_TOOLS",
    "REPEATABLE_EFFECT_TOOLS",
    "SCRIPTS_SUITE",
    "SCRIPT_DENIED_TOOLS",
    "UI_SUITE",
    "LocalTool",
    "tool_for",
]
