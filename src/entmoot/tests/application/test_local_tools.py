"""Script and alert lifecycle verbs resolve in-process, not over the gateway.

These verbs used to be MCP tools on roots-aspen, so a sandbox call went
entmoot → xylem gateway → roots-aspen → back to entmoot or xylem. The state lives
in this process now, so the invoker serves them locally.

What matters and is asserted here:

* the gateway is **never** touched for a local verb (the hop is gone, not merely
  shortened);
* every invoker guarantee still applies — deny-list, thrash guards, call log,
  stream events — because dispatch happens inside the same bridge;
* ExecuteScript dispatches onto the Valkey stream rather than running the script
  inline, so the fleet claims it — but the call still blocks for a terminal
  status, which is the contract ``scripts.invoke`` advertises to the agent.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fangorn.entmoot.application.local_tools import (
    LOCAL_TOOL_NAMES,
    LocalToolHandler,
)
from fangorn.entmoot.domain.models.script import Script
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    SCRIPT_DENIED_TOOL_PATTERNS,
    SDKToolInvoker,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.results import ScheduleResult
from fangorn.heartwood import RequestContext
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models.delegation import SCHEDULED_EXECUTION_SCOPES


class _FakeScriptStore:
    """In-memory ScriptStore double keyed by (workspace_id, id)."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], Script] = {}

    async def put(self, script: Script) -> None:
        self.rows[(script.workspace_id, script.id)] = script

    async def get(self, workspace_id: str, script_id: str) -> Script | None:
        return self.rows.get((workspace_id, script_id))

    async def get_by_name(self, workspace_id: str, name: str) -> Script | None:
        for (ws, _), s in self.rows.items():
            if ws == workspace_id and s.name == name:
                return s
        return None

    async def list(self, workspace_ids: list[str], **_: Any) -> list[Script]:
        return [s for (ws, _), s in self.rows.items() if ws in workspace_ids]

    async def delete(self, workspace_id: str, script_id: str, **_: Any) -> bool:
        return self.rows.pop((workspace_id, script_id), None) is not None

    async def update_schedule(
        self, workspace_id: str, script_id: str, **fields: Any
    ) -> bool:
        fields.pop("expected_updated_at")
        row = self.rows[(workspace_id, script_id)]
        self.rows[(workspace_id, script_id)] = row.model_copy(update=fields)
        return True


class _FakeAlertStore:
    """In-memory AlertStore double recording declarations."""

    def __init__(self) -> None:
        self.declared: list[dict[str, Any]] = []
        self.cleared: list[tuple[str, str, str]] = []
        self.stored: list[Any] = []

    async def declare(
        self, workspace_id: str, script_id: str, name: str, **kw: Any
    ) -> Any:
        self.declared.append({
            "workspace_id": workspace_id,
            "script_id": script_id,
            "name": name,
            **kw,
        })
        return MagicMock(
            id=kw["alert_id"],
            name=name,
            state=kw["state"],
            reason=kw["reason"],
            state_changed_at=None,
        )

    async def delete_by_name(
        self, workspace_id: str, script_id: str, name: str
    ) -> bool:
        self.cleared.append((workspace_id, script_id, name))
        return True

    async def list_for_script(
        self, workspace_id: str, script_id: str, name: str | None = None
    ) -> list[Any]:
        return [
            a
            for a in self.stored
            if a.workspace_id == workspace_id
            and a.script_id == script_id
            and (name is None or a.name == name)
        ]


def _context(scopes: tuple[str, ...] = ("read", "write", "execute")) -> RequestContext:
    return RequestContext(
        principal_id="user-1",
        principal_type="user",
        workspace_id="ws-1",
        auth_token="token",
        scopes=list(scopes),
    )


def _warden(*, authorized: bool = True) -> MagicMock:
    warden = MagicMock()
    warden.check_resource_permission = AsyncMock(
        return_value=MagicMock(authorized=authorized)
    )
    return warden


def _handler(
    scripts: _FakeScriptStore | None = None,
    alerts: _FakeAlertStore | None = None,
    valkey: Any | None = None,
    warden: MagicMock | None = None,
) -> tuple[LocalToolHandler, _FakeScriptStore, _FakeAlertStore]:
    scripts = scripts or _FakeScriptStore()
    alerts = alerts or _FakeAlertStore()
    handler = LocalToolHandler(
        scripts,
        alerts,
        sdk_version="1.2.3",
        valkey=valkey,
        warden=warden or _warden(),
    )
    return handler, scripts, alerts


def _payload(result: Any) -> dict[str, Any]:
    """The JSON body a local tool returned."""
    return json.loads(result.content[0].text)


class TestSatisfiesTheDomainPort:
    """The handler must match ``ILocalToolHandler``.

    The invoker lives in infrastructure and may not import the application layer,
    so it depends on the port instead. If the implementation drifts from that
    shape the invoker still type-checks and the mismatch only surfaces at runtime
    as a call falling through to a gateway with no aspen server behind it.
    """

    def test_handler_is_an_ilocaltoolhandler(self):
        from fangorn.entmoot.domain.interfaces import ILocalToolHandler

        handler, _, _ = _handler()
        assert isinstance(handler, ILocalToolHandler)


class TestNoGatewayHop:
    """A local verb must not reach the gateway at all."""

    def test_save_script_never_calls_the_gateway(self):
        handler, scripts, _ = _handler()
        gateway = MagicMock()
        gateway.invoke_tool = AsyncMock(
            side_effect=AssertionError("gateway must not be called for a local tool")
        )
        loop = asyncio.new_event_loop()
        try:
            invoker = SDKToolInvoker(
                gateway=gateway,
                loop=loop,
                request_context=_context(),
                local_tools=handler,
            )
            result = _run_off_loop(
                loop,
                lambda: invoker.invoke(
                    "entmoot-local_SaveScript",
                    {"name": "Daily brief", "code": "x = 1"},
                ),
            )
        finally:
            loop.close()

        gateway.invoke_tool.assert_not_called()
        assert result["name"] == "Daily brief"
        # The row landed in the local store, not somewhere across a hop.
        assert len(scripts.rows) == 1
        stored = next(iter(scripts.rows.values()))
        assert stored.code == "x = 1"
        assert stored.provenance["sdk_version"] == "1.2.3"

    def test_non_local_tool_still_goes_to_the_gateway(self):
        """Only the script/alert verbs are intercepted; everything else routes."""
        handler, _, _ = _handler()
        gateway = MagicMock()
        gateway.invoke_tool = AsyncMock(
            return_value=MagicMock(
                is_error=False,
                datastore_ref=None,
                to_serializable=lambda: {"ok": True},
            )
        )
        loop = asyncio.new_event_loop()
        try:
            invoker = SDKToolInvoker(
                gateway=gateway,
                loop=loop,
                request_context=_context(),
                local_tools=handler,
            )
            _run_off_loop(
                loop,
                lambda: invoker.invoke("roots-gdelt_QueryEvents", {"q": "x"}),
            )
        finally:
            loop.close()
        gateway.invoke_tool.assert_awaited_once()


def _run_off_loop(loop: asyncio.AbstractEventLoop, fn):
    """Call a sync invoker method while ``loop`` runs on another thread.

    ``invoke`` bridges sync→async via run_coroutine_threadsafe and refuses to run
    on the loop thread itself, so the loop has to be driven from elsewhere.
    """
    import threading

    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:
        return fn()
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)


class TestExecuteScriptEnqueues:
    """Running a script is a Valkey job submission served in-process."""

    def test_execute_script_is_local(self):
        assert "entmoot-local_ExecuteScript" in LOCAL_TOOL_NAMES

    def test_lifecycle_verbs_are_local(self):
        for verb in (
            "entmoot-local_SaveScript",
            "entmoot-local_GetScript",
            "entmoot-local_ListScripts",
            "entmoot-local_DeleteScript",
            "entmoot-local_ScheduleScript",
            "entmoot-local_UnscheduleScript",
            "entmoot-local_SetAlertState",
            "entmoot-local_ClearAlertState",
            "entmoot-local_GetAlertState",
            "entmoot-local_ExecuteScript",
        ):
            assert verb in LOCAL_TOOL_NAMES


class TestNamesMatchTheSDK:
    """The verb table, the handlers, and the SDK must agree.

    These used to scan the SDK modules for ``"entmoot-local_..."`` literals and
    compare them to a second list of literals in the handler — a guard against two
    hand-maintained copies drifting. It caught a real mismatch (handler keyed
    ``ClearAlert``, SDK calling ``ClearAlertState``), and it is exactly why the
    names now live once, in ``domain/local_tool_suites``, with both sides deriving
    from them.

    So the drift these tests defended against is gone structurally. What still
    needs pinning is that the single table is fully WIRED: a verb can be declared
    and never bound to a handler, or bound and never reachable from the SDK, and
    neither fails loudly.
    """

    def test_every_declared_verb_is_bound_to_a_handler(self):
        """A declared verb nothing serves is a runtime dead end."""
        handler, _, _ = _handler()

        unbound = {name for name in LOCAL_TOOL_NAMES if not handler.handles(name)}
        assert not unbound, f"declared but not served: {unbound}"

    def test_no_handler_is_bound_to_an_undeclared_verb(self):
        """A bound handler outside the table is dead code the invoker never reaches.

        ``SDKToolInvoker`` decides whether to dispatch locally from
        ``handles()``, which reads the registry — so this is the same set from two
        directions, and asserting both makes the table authoritative.
        """
        from fangorn.entmoot.application.local_tools.alerts import AlertToolSuite
        from fangorn.entmoot.application.local_tools.automl import AutomlToolSuite
        from fangorn.entmoot.application.local_tools.map_state import MapStateToolSuite
        from fangorn.entmoot.application.local_tools.scripts import ScriptToolSuite

        bound: set[str] = set()
        for suite in (
            ScriptToolSuite(_FakeScriptStore(), MagicMock()),
            AlertToolSuite(_FakeAlertStore()),
            AutomlToolSuite(None),
            MapStateToolSuite(None),
        ):
            bound |= set(suite.bindings())

        assert bound == set(LOCAL_TOOL_NAMES), (
            f"bound but undeclared: {bound - set(LOCAL_TOOL_NAMES)}; "
            f"declared but unbound: {set(LOCAL_TOOL_NAMES) - bound}"
        )

    def test_every_sdk_verb_resolves_to_a_declared_tool(self):
        """``tool_for`` is what the SDK modules call, so a typo must not be silent.

        It raises KeyError on an unknown verb, which turns a mistyped SDK verb into
        an import-time failure instead of an AttributeError inside a saved script
        on a cron.
        """
        from fangorn.entmoot.domain.local_tool_suites import (
            LOCAL_TOOL_SUITES,
            tool_for,
        )

        declared = [
            spec for suite in LOCAL_TOOL_SUITES.values() for spec in suite if spec.sdk
        ]
        assert declared, "expected the table to declare SDK representations"
        for spec in declared:
            assert tool_for(spec.sdk) == spec.tool

        with pytest.raises(KeyError):
            tool_for("scripts.does_not_exist")

    def test_the_sdk_modules_actually_use_the_table(self):
        """Guards a regression to hardcoded literals in the SDK namespaces.

        If someone reintroduces ``_SAVE_SCRIPT_TOOL = "entmoot-local_SaveScript"``
        the two sides can drift again, and nothing else here would notice.
        """
        import re
        from pathlib import Path

        import fangorn.entmoot.infrastructure.sandbox.sdk as sdk_pkg

        # Resolved from the imported package, NOT relative to the CWD: pytest may
        # run from the repo root or the package dir, and a path that misses would
        # make this guard silently vacuous.
        sdk_dir = Path(sdk_pkg.__file__).parent
        offenders: list[str] = []
        for path in sdk_dir.glob("*.py"):
            text = path.read_text()
            for match in re.finditer(r'^\s*_\w+ = "(entmoot-local_\w+)"', text, re.M):
                offenders.append(f"{path.name}: {match.group(1)}")

        assert not offenders, (
            "SDK modules must resolve tool names via tool_for(), not redeclare "
            "them as literals:\n  " + "\n  ".join(offenders)
        )


class TestDenyListStillApplies:
    """Local dispatch must not route around the deny-list.

    A saved script may not reach the script lifecycle verbs — nothing guards
    recursion, so a script that can call ScheduleScript mints new cron work on
    every run. That boundary has to hold for local tools too, or moving them
    in-process would have quietly removed it.
    """

    def test_script_executor_deny_patterns_block_local_verbs(self):
        handler, _, _ = _handler()
        gateway = MagicMock()
        gateway.invoke_tool = AsyncMock()
        invoker = SDKToolInvoker(
            gateway=gateway,
            loop=MagicMock(),
            request_context=_context(),
            denied_patterns=SCRIPT_DENIED_TOOL_PATTERNS,
            local_tools=handler,
        )
        with pytest.raises(PermissionError):
            invoker.invoke("entmoot-local_ScheduleScript", {"script_id": "s1"})
        gateway.invoke_tool.assert_not_called()


class TestSaveScriptValidation:
    """The affordances that keep an agent out of a dead end."""

    @pytest.mark.asyncio
    async def test_empty_code_is_an_actionable_error_not_a_crash(self):
        handler, scripts, _ = _handler()
        result = await handler.invoke(
            "entmoot-local_SaveScript", {"name": "n", "code": "   "}, _context()
        )
        assert result.is_error
        assert "non-empty `code`" in result.error_message
        assert not scripts.rows

    @pytest.mark.asyncio
    async def test_save_with_existing_id_updates_in_place(self):
        handler, scripts, _ = _handler()
        first = await handler.invoke(
            "entmoot-local_SaveScript", {"name": "n", "code": "a = 1"}, _context()
        )
        script_id = _payload(first)["id"]
        assert _payload(first)["created"] is True

        second = await handler.invoke(
            "entmoot-local_SaveScript",
            {"name": "n2", "code": "a = 2", "script_id": script_id},
            _context(),
        )
        assert _payload(second)["created"] is False
        assert len(scripts.rows) == 1, "a re-save must not mint a second row"
        assert scripts.rows[("ws-1", script_id)].code == "a = 2"

    @pytest.mark.asyncio
    async def test_saved_script_cannot_reach_the_script_scopes(self):
        """``scripts`` is excluded from a saved script's SDK scopes."""
        handler, scripts, _ = _handler()
        await handler.invoke(
            "entmoot-local_SaveScript", {"name": "n", "code": "a = 1"}, _context()
        )
        stored = next(iter(scripts.rows.values()))
        assert "scripts" not in stored.sdk_scopes
        assert "ml" not in stored.sdk_scopes


class TestScheduleReplyReadsAsTheSDKResult:
    """The SDK's ScheduleResult must read what the schedule tools reply."""

    @pytest.mark.asyncio
    async def test_schedule_then_unschedule_round_trip(self):
        handler, _, _ = _handler()
        saved = await handler.invoke(
            "entmoot-local_SaveScript", {"name": "n", "code": "a = 1"}, _context()
        )
        script_id = _payload(saved)["id"]

        scheduled = ScheduleResult.model_validate(
            _payload(
                await handler.invoke(
                    "entmoot-local_ScheduleScript",
                    {"script_id": script_id, "cron_schedule": "0 * * * *"},
                    _context(),
                )
            )
        )
        unscheduled = ScheduleResult.model_validate(
            _payload(
                await handler.invoke(
                    "entmoot-local_UnscheduleScript",
                    {"script_id": script_id},
                    _context(),
                )
            )
        )

        assert (scheduled.script_id, scheduled.cron, scheduled.timezone) == (
            script_id,
            "0 * * * *",
            "UTC",
        )
        assert scheduled.enabled is True
        assert scheduled.next_run_at is not None
        assert "next_run=" in repr(scheduled)
        assert unscheduled.enabled is False

    @pytest.mark.asyncio
    async def test_a_local_timezone_schedule_reports_its_next_run_in_utc(self):
        """Perth is UTC+8: a daily 09:00 Perth run is next due at 01:00 UTC."""
        handler, _, _ = _handler()
        saved = await handler.invoke(
            "entmoot-local_SaveScript", {"name": "n", "code": "a = 1"}, _context()
        )

        scheduled = ScheduleResult.model_validate(
            _payload(
                await handler.invoke(
                    "entmoot-local_ScheduleScript",
                    {
                        "script_id": _payload(saved)["id"],
                        "cron_schedule": "0 9 * * *",
                        "schedule_timezone": "Australia/Perth",
                    },
                    _context(),
                )
            )
        )

        assert scheduled.timezone == "Australia/Perth"
        next_run = datetime.fromisoformat(str(scheduled.next_run_at))
        assert next_run.utcoffset() == timedelta(0)
        assert (next_run.hour, next_run.minute) == (1, 0)


class TestScriptRepliesCarryTheNextRun:
    """GetScript and ListScripts report the server's next fire time."""

    @pytest.mark.asyncio
    async def test_scheduled_scripts_carry_next_run_and_unscheduled_ones_none(self):
        handler, _, _ = _handler()
        ids = []
        for name in ("scheduled", "unscheduled"):
            saved = await handler.invoke(
                "entmoot-local_SaveScript", {"name": name, "code": "a = 1"}, _context()
            )
            ids.append(_payload(saved)["id"])
        await handler.invoke(
            "entmoot-local_ScheduleScript",
            {"script_id": ids[0], "cron_schedule": "0 6 * * *"},
            _context(),
        )

        got = [
            _payload(
                await handler.invoke(
                    "entmoot-local_GetScript", {"script_id": script_id}, _context()
                )
            )["next_run_at"]
            for script_id in ids
        ]
        listed = {
            row["id"]: row["next_run_at"]
            for row in _payload(
                await handler.invoke("entmoot-local_ListScripts", {}, _context())
            )["scripts"]
        }

        scheduled_next = datetime.fromisoformat(got[0])
        assert scheduled_next.utcoffset() == timedelta(0)
        assert (scheduled_next.hour, scheduled_next.minute) == (6, 0)
        assert got[1] is None
        assert listed == {ids[0]: got[0], ids[1]: None}


class TestEachVerbNeedsItsScope:
    """A local verb needs the scope its REST twin does, since it changes the same rows."""

    @pytest.fixture
    def valkey(self) -> AsyncMock:
        return AsyncMock()

    @pytest.fixture
    def seeded(self, valkey) -> tuple[LocalToolHandler, _FakeScriptStore]:
        handler, scripts, _ = _handler(valkey=valkey)
        scripts.rows[("ws-1", "script-1")] = Script(
            id="script-1", workspace_id="ws-1", name="Daily brief", code="x = 1"
        )
        return handler, scripts

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("tool", "arguments"),
        [
            ("entmoot-local_SaveScript", {"name": "Spawned", "code": "y = 2"}),
            ("entmoot-local_DeleteScript", {"script_id": "script-1"}),
            (
                "entmoot-local_ScheduleScript",
                {"script_id": "script-1", "cron_schedule": "0 9 * * *"},
            ),
            ("entmoot-local_UnscheduleScript", {"script_id": "script-1"}),
        ],
    )
    async def test_a_viewers_chat_turn_cannot_change_a_script(
        self, seeded, tool, arguments
    ):
        handler, scripts = seeded
        before = dict(scripts.rows)

        result = await handler.invoke(tool, arguments, _context(("user", "read")))

        assert result.is_error
        assert result.error_message == "Missing required scope: write"
        assert result.error_code == "SCOPE_NOT_GRANTED"
        assert scripts.rows == before

    @pytest.mark.asyncio
    async def test_a_read_only_token_cannot_invoke_a_script(self, seeded, valkey):
        handler, _ = seeded

        result = await handler.invoke(
            "entmoot-local_ExecuteScript",
            {"script_id": "script-1"},
            _context(("read",)),
        )

        assert result.is_error
        assert result.error_message == "Missing required scope: execute"
        assert not valkey.method_calls

    @pytest.mark.asyncio
    async def test_a_scheduled_run_cannot_delete_a_script(self, seeded):
        handler, scripts = seeded

        result = await handler.invoke(
            "entmoot-local_DeleteScript",
            {"script_id": "script-1"},
            _context(tuple(sorted(SCHEDULED_EXECUTION_SCOPES))),
        )

        assert result.error_message == "Missing required scope: write"
        assert ("ws-1", "script-1") in scripts.rows

    @pytest.mark.asyncio
    async def test_a_refusal_is_logged_with_who_and_where(self, seeded):
        """A refused local verb leaves a trace, as a refused passthrough does."""
        handler, _ = seeded
        records: list[dict] = []
        sink_id = logger.add(lambda m: records.append(m.record), level="WARNING")
        try:
            await handler.invoke(
                "entmoot-local_DeleteScript",
                {"script_id": "script-1"},
                _context(tuple(sorted(SCHEDULED_EXECUTION_SCOPES))),
                execution_id="exec-1",
            )
        finally:
            logger.remove(sink_id)

        (refused,) = [r for r in records if "scope missing" in r["message"]]
        assert refused["extra"]["qualified_name"] == "entmoot-local_DeleteScript"
        assert refused["extra"]["workspace_id"] == "ws-1"
        assert refused["extra"]["execution_id"] == "exec-1"

    @pytest.mark.asyncio
    async def test_a_scheduled_run_declares_alert_state(self):
        handler, _, alerts = _handler()

        result = await handler.invoke(
            "entmoot-local_SetAlertState",
            {"script_id": "s1", "name": "Dark vessel surge", "state": "alarm"},
            _context(tuple(sorted(SCHEDULED_EXECUTION_SCOPES))),
        )

        assert not result.is_error, result.error_message
        assert alerts.declared[0]["state"] == "alarm"


class TestAScriptVerbNeedsTheScriptsGrant:
    """A chat turn changes a script only with the grant its REST route asks for."""

    @pytest.fixture
    def warden(self) -> MagicMock:
        return _warden(authorized=False)

    @pytest.fixture
    def seeded(self, warden) -> tuple[LocalToolHandler, _FakeScriptStore]:
        handler, scripts, _ = _handler(valkey=AsyncMock(), warden=warden)
        scripts.rows[("ws-1", "script-1")] = Script(
            id="script-1", workspace_id="ws-1", name="Daily brief", code="x = 1"
        )
        return handler, scripts

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("tool", "arguments"),
        [
            (
                "entmoot-local_SaveScript",
                {"script_id": "script-1", "name": "Daily brief", "code": "y = 2"},
            ),
            ("entmoot-local_SaveScript", {"name": "Daily brief", "code": "y = 2"}),
            ("entmoot-local_DeleteScript", {"script_id": "script-1"}),
            (
                "entmoot-local_ScheduleScript",
                {"script_id": "script-1", "cron_schedule": "0 9 * * *"},
            ),
            ("entmoot-local_UnscheduleScript", {"script_id": "script-1"}),
        ],
        ids=["save-by-id", "save-by-name", "delete", "schedule", "unschedule"],
    )
    async def test_no_write_grant_changes_nothing(
        self, seeded, warden, tool, arguments
    ):
        handler, scripts = seeded
        before = dict(scripts.rows)

        result = await handler.invoke(tool, arguments, _context())

        assert result.is_error
        assert result.error_message == "No write grant for script script-1"
        assert scripts.rows == before
        asked = warden.check_resource_permission.await_args.kwargs
        assert (asked["resource_type"], asked["resource_id"], asked["action"]) == (
            "script",
            "script-1",
            "write",
        )

    @pytest.mark.asyncio
    async def test_no_execute_grant_runs_nothing(self, seeded, warden):
        handler, _ = seeded

        result = await handler.invoke(
            "entmoot-local_ExecuteScript", {"script_id": "script-1"}, _context()
        )

        assert result.error_message == "No execute grant for script script-1"
        assert warden.check_resource_permission.await_args.kwargs["action"] == (
            "execute"
        )

    @pytest.mark.asyncio
    async def test_no_read_grant_shows_no_code(self, seeded, warden):
        handler, _ = seeded

        result = await handler.invoke(
            "entmoot-local_GetScript", {"script_id": "script-1"}, _context()
        )

        assert result.error_message == "No read grant for script script-1"
        assert "x = 1" not in result.model_dump_json()
        assert warden.check_resource_permission.await_args.kwargs["action"] == "read"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("tool", "arguments"),
        [
            ("entmoot-local_SaveScript", {"name": "Daily brief", "code": "y = 2"}),
            ("entmoot-local_GetScript", {"script_id": "script-1"}),
            ("entmoot-local_ExecuteScript", {"script_id": "script-1"}),
        ],
        ids=["save", "get", "run"],
    )
    async def test_without_warden_every_script_verb_is_refused(self, tool, arguments):
        scripts = _FakeScriptStore()
        scripts.rows[("ws-1", "script-1")] = Script(
            id="script-1", workspace_id="ws-1", name="Daily brief", code="x = 1"
        )
        before = dict(scripts.rows)
        handler = LocalToolHandler(
            scripts, _FakeAlertStore(), sdk_version="1.2.3", valkey=AsyncMock()
        )

        result = await handler.invoke(tool, arguments, _context())

        assert result.error_code == "SERVICE_UNAVAILABLE"
        assert scripts.rows == before


class TestAlertDeclaration:
    """State is declared by a run, so the run's id rides along."""

    @pytest.mark.asyncio
    async def test_declare_records_state_and_execution_id(self):
        handler, _, alerts = _handler()
        result = await handler.invoke(
            "entmoot-local_SetAlertState",
            {
                "script_id": "s1",
                "name": "Dark vessel surge",
                "state": "alarm",
                "reason": "52 contacts",
            },
            _context(),
            execution_id="exec-9",
        )
        assert not result.is_error
        assert alerts.declared[0]["state"] == "alarm"
        assert alerts.declared[0]["execution_id"] == "exec-9"

    @pytest.mark.asyncio
    async def test_unknown_is_rejected_as_a_declaration(self):
        """'unknown' means "has not run", which a run can never report.

        Storing it would drop the monitor off the feed, which filters on
        state='alarm'.
        """
        handler, _, alerts = _handler()
        result = await handler.invoke(
            "entmoot-local_SetAlertState",
            {"script_id": "s1", "name": "m", "state": "unknown"},
            _context(),
        )
        assert result.is_error
        assert not alerts.declared

    @pytest.mark.asyncio
    async def test_blank_name_is_rejected(self):
        handler, _, alerts = _handler()
        result = await handler.invoke(
            "entmoot-local_SetAlertState",
            {"script_id": "s1", "name": "   ", "state": "ok"},
            _context(),
        )
        assert result.is_error
        assert not alerts.declared

    @pytest.mark.asyncio
    async def test_oversized_details_is_refused(self):
        """Evidence rides inline only while it stays small."""
        handler, _, alerts = _handler()
        result = await handler.invoke(
            "entmoot-local_SetAlertState",
            {
                "script_id": "s1",
                "name": "m",
                "state": "alarm",
                "details": {"rows": ["x" * 1000 for _ in range(100)]},
            },
            _context(),
        )
        assert result.is_error
        assert "exceeds" in result.error_message
        assert not alerts.declared

    @pytest.mark.asyncio
    async def test_clear_is_idempotent(self):
        handler, _, alerts = _handler()
        result = await handler.invoke(
            "entmoot-local_ClearAlertState",
            {"script_id": "s1", "name": "m"},
            _context(),
        )
        assert not result.is_error
        assert alerts.cleared == [("ws-1", "s1", "m")]


class TestScriptHealthAndAlertRead:
    """Script get/list expose schedule health; GetAlertState reads monitors."""

    _HEALTH = (
        "last_execution_id",
        "schedule_consecutive_failures",
        "schedule_suspended_at",
        "schedule_suspend_reason",
    )

    @pytest.mark.asyncio
    async def test_get_and_list_carry_the_health_fields(self):
        handler, scripts, _ = _handler()
        saved = await handler.invoke(
            "entmoot-local_SaveScript", {"name": "s", "code": "a = 1"}, _context()
        )
        script_id = _payload(saved)["id"]
        row = scripts.rows[("ws-1", script_id)]
        scripts.rows[("ws-1", script_id)] = row.model_copy(
            update={
                "last_execution_id": "exec-7",
                "schedule_consecutive_failures": 3,
                "schedule_suspended_at": datetime(2026, 1, 2, tzinfo=UTC),
                "schedule_suspend_reason": "3 failures",
            }
        )

        got = _payload(
            await handler.invoke(
                "entmoot-local_GetScript", {"script_id": script_id}, _context()
            )
        )
        listed = _payload(
            await handler.invoke("entmoot-local_ListScripts", {}, _context())
        )["scripts"][0]

        for reply in (got, listed):
            assert reply["last_execution_id"] == "exec-7"
            assert reply["schedule_consecutive_failures"] == 3
            assert reply["schedule_suspended_at"].startswith("2026-01-02")
            assert reply["schedule_suspend_reason"] == "3 failures"

    @pytest.mark.asyncio
    async def test_healthy_script_reports_zero_failures_and_no_suspension(self):
        handler, _, _ = _handler()
        saved = await handler.invoke(
            "entmoot-local_SaveScript", {"name": "s", "code": "a = 1"}, _context()
        )
        got = _payload(
            await handler.invoke(
                "entmoot-local_GetScript",
                {"script_id": _payload(saved)["id"]},
                _context(),
            )
        )
        assert got["schedule_consecutive_failures"] == 0
        assert got["schedule_suspended_at"] is None

    @pytest.mark.asyncio
    async def test_get_alert_state_returns_only_that_scripts_monitors(self):
        handler, _, alerts = _handler()
        alerts.stored = [
            MagicMock(
                id="a1",
                workspace_id="ws-1",
                script_id="s1",
                state="alarm",
                reason="bad",
                state_changed_at=None,
                last_run_at=None,
                last_execution_id="e1",
            ),
            MagicMock(
                id="a2",
                workspace_id="ws-1",
                script_id="other",
                state="ok",
                reason="",
                state_changed_at=None,
                last_run_at=None,
                last_execution_id=None,
            ),
        ]
        alerts.stored[0].name = "m"
        alerts.stored[1].name = "n"
        out = _payload(
            await handler.invoke(
                "entmoot-local_GetAlertState", {"script_id": "s1"}, _context()
            )
        )
        assert out["count"] == 1
        assert out["alerts"][0]["name"] == "m"
        assert out["alerts"][0]["state"] == "alarm"

        named = _payload(
            await handler.invoke(
                "entmoot-local_GetAlertState",
                {"script_id": "s1", "name": "zzz"},
                _context(),
            )
        )
        assert named["count"] == 0

    @pytest.mark.asyncio
    async def test_get_alert_state_requires_a_script(self):
        handler, _, _ = _handler()
        result = await handler.invoke("entmoot-local_GetAlertState", {}, _context())
        assert result.is_error


class TestErrorsAreToolErrorsNotCrashes:
    """A failed local call must look like a tool that ran and failed.

    Raising instead would surface to the agent as an opaque internal error rather
    than something it can act on.
    """

    @pytest.mark.asyncio
    async def test_missing_script_is_an_error_result(self):
        handler, _, _ = _handler()
        result = await handler.invoke(
            "entmoot-local_GetScript", {"script_id": "nope"}, _context()
        )
        assert result.is_error
        assert "not found" in result.error_message

    @pytest.mark.asyncio
    async def test_store_exception_becomes_an_error_result(self):
        handler, scripts, _ = _handler()
        scripts.get = AsyncMock(side_effect=RuntimeError("pool exhausted"))
        result = await handler.invoke(
            "entmoot-local_GetScript", {"script_id": "s1"}, _context()
        )
        assert result.is_error
        assert "pool exhausted" in result.error_message


class TestExecuteScriptGoesOnTheQueue:
    """scripts.invoke enqueues; it does not run the body inline.

    This is what lets a fan-out of scripts be burned off by the worker fleet
    rather than executed by whichever process happened to call invoke. The old
    shape POSTed entmoot's own execution API from roots-aspen and then polled it
    over HTTP — a round trip out of the process and back to the worker that
    started it.
    """

    @pytest.mark.asyncio
    async def test_the_enqueued_job_carries_the_callers_trace(self):
        """A run launched from a turn must be linked to that turn's trace.

        The worker links a parent only when ``payload.traceparent`` is truthy
        (``propagate.extract(...) if traceparent else None``), so an empty string
        means the run opens a disconnected ROOT span and cannot be followed back to
        the agent turn that launched it. Every other enqueue site in the service
        injects the carrier first.

        This verb is the easy one to miss: it used to hop out over HTTP, and that
        hop was where the trace context re-established itself. Pulling it in-process
        removed that, so the injection has to be explicit.
        """
        from opentelemetry import context as otel_context
        from opentelemetry import trace

        valkey = AsyncMock()
        valkey.hgetall = AsyncMock(return_value={"status": "completed"})
        handler, scripts, _ = _handler(valkey=valkey)
        await scripts.put(Script(id="s1", workspace_id="ws-1", name="n", code="x = 1"))

        # A KNOWN sampled span context, attached directly. Deliberately not an SDK
        # TracerProvider: the suite configures a global OTLP exporter elsewhere, and
        # creating real spans here made every full-suite run log
        # "Failed to export traces to localhost:4317". The sampled flag matters —
        # injection emits no traceparent for an unsampled context.
        trace_id = 0x0AF7651916CD43DD8448EB211C80319C
        span_context = trace.SpanContext(
            trace_id=trace_id,
            span_id=0x00F067AA0BA902B7,
            is_remote=False,
            trace_flags=trace.TraceFlags(trace.TraceFlags.SAMPLED),
        )
        token = otel_context.attach(
            trace.set_span_in_context(trace.NonRecordingSpan(span_context))
        )
        try:
            await handler.invoke(
                "entmoot-local_ExecuteScript", {"script_id": "s1"}, _context()
            )
        finally:
            otel_context.detach(token)

        # Same idiom as the parameter-overrides test: inspect what actually
        # reached the queue, whether via xadd or a pipeline.
        enqueued = json.dumps(
            [str(c) for c in valkey.method_calls]
            + [
                str(c)
                for c in getattr(valkey.pipeline.return_value, "method_calls", [])
            ]
        )
        assert "traceparent" in enqueued, (
            "no traceparent on the job — the worker links no parent and the run "
            "opens a disconnected root span"
        )
        # It must name the CALLER's trace, not a fresh one.
        assert format(trace_id, "032x") in enqueued

    @pytest.mark.asyncio
    async def test_invoke_waits_and_returns_the_terminal_result(self):
        """The default is to WAIT — the SDK contract depends on it.

        ``scripts.invoke`` documents that it blocks and returns the final status,
        and ScriptRunResult.ok/.failed/.output_summary only mean anything for a
        terminal run. Returning "queued" unconditionally made the agent re-invoke
        ExecuteScript 15-20x as a hand-rolled poll loop and burn its call budget.
        """
        valkey = AsyncMock()
        valkey.hgetall = AsyncMock(
            return_value={
                "status": "completed",
                "output_summary": "42 rows",
                "output_refs": '[{"id": "ds-1"}]',
            }
        )
        handler, scripts, _ = _handler(valkey=valkey)
        await scripts.put(Script(id="s1", workspace_id="ws-1", name="n", code="x = 1"))

        result = await handler.invoke(
            "entmoot-local_ExecuteScript", {"script_id": "s1"}, _context()
        )

        assert not result.is_error
        body = _payload(result)
        assert body["status"] == "completed"
        assert body["execution_id"]
        # The terminal result the SDK reads is passed through, not re-fetched.
        assert body["output_summary"] == "42 rows"
        assert body["output_refs"] == [{"id": "ds-1"}]
        # Still an ENQUEUE — the fleet runs it; waiting only affects the return.
        assert valkey.xadd.await_count == 1 or valkey.pipeline.called

    @pytest.mark.asyncio
    async def test_the_callers_token_stays_off_the_stream(self):
        valkey = AsyncMock()
        valkey.hgetall = AsyncMock(return_value={"status": "completed"})
        handler, scripts, _ = _handler(valkey=valkey)
        await scripts.put(Script(id="s1", workspace_id="ws-1", name="n", code="x = 1"))
        context = _context().model_copy(update={"auth_token": "live-secret"})

        await handler.invoke(
            "entmoot-local_ExecuteScript", {"script_id": "s1"}, context
        )

        (token_ref, token), _ = valkey.put.await_args
        assert token == "live-secret"
        (_, stream_entry), _ = valkey.xadd.await_args
        assert stream_entry["auth_token_ref"] == token_ref
        assert "live-secret" not in json.dumps(stream_entry)

    @pytest.mark.asyncio
    async def test_a_missing_script_is_not_enqueued(self):
        valkey = AsyncMock()
        handler, _, _ = _handler(valkey=valkey)

        result = await handler.invoke(
            "entmoot-local_ExecuteScript", {"script_id": "nope"}, _context()
        )

        assert result.is_error
        assert "not found" in result.error_message
        valkey.xadd.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_parameter_overrides_ride_on_the_payload(self):
        valkey = AsyncMock()
        valkey.hgetall = AsyncMock(return_value={"status": "completed"})
        handler, scripts, _ = _handler(valkey=valkey)
        await scripts.put(Script(id="s1", workspace_id="ws-1", name="n", code="x = 1"))

        await handler.invoke(
            "entmoot-local_ExecuteScript",
            {"script_id": "s1", "parameter_overrides": {"timespan": "7d"}},
            _context(),
        )

        # The override must reach the payload the worker will read, or a per-run
        # override silently falls back to the script's saved default.
        enqueued = json.dumps(
            [str(c) for c in valkey.method_calls]
            + [
                str(c)
                for c in getattr(valkey.pipeline.return_value, "method_calls", [])
            ]
        )
        assert "timespan" in enqueued

    @pytest.mark.asyncio
    async def test_no_queue_is_an_actionable_error(self):
        """Refuse rather than silently doing nothing."""
        handler, scripts, _ = _handler()  # no valkey
        await scripts.put(Script(id="s1", workspace_id="ws-1", name="n", code="x = 1"))

        result = await handler.invoke(
            "entmoot-local_ExecuteScript", {"script_id": "s1"}, _context()
        )

        assert result.is_error
        assert result.error_code == "SERVER_UNREACHABLE"


class TestEvalGroundTruthStaysServable:
    """Every locally-served verb the eval datasets expect must still be served.

    The datasets encode ground truth (``expected_tools``) and only run against a
    live cluster, so unit CI cannot catch a stale expectation — it silently
    mis-scores instead. A name that no longer exists can never match, so it drags
    the score without ever failing anything.

    This is what made the `roots-aspen_*` -> `entmoot-local_*` rename safe to do:
    it fails here, in unit CI, with the exact dataset entry to update, instead of
    surfacing days later as an unexplained eval regression.
    """

    def test_no_dataset_expects_a_tool_nothing_serves(self):
        import re
        from pathlib import Path

        # datasets live outside the package; walk up from this test to the repo
        # root. A wrong walk must fail, not skip: a skip hid this check once.
        repo = Path(__file__).resolve().parents[4]
        dataset_dir = repo / "packages" / "tests" / "eval" / "datasets"
        assert dataset_dir.is_dir(), f"{dataset_dir} is not the eval datasets dir"

        expected: set[str] = set()
        for path in dataset_dir.glob("*.yaml"):
            expected |= set(re.findall(r"entmoot-local_[A-Za-z]+", path.read_text()))

        assert expected, "expected the eval datasets to reference script verbs"
        unserved = sorted(expected - LOCAL_TOOL_NAMES)
        assert not unserved, (
            f"eval datasets expect tools nothing serves: {unserved}. Either restore "
            "the name or update the matching dataset expectations in the same change."
        )


class TestExecuteScriptWaitContract:
    """``wait_for_completion`` controls the RETURN, never the submission.

    Submission is always an enqueue onto the Valkey stream — that is what lets the
    fleet burn off a fan-out. The flag only decides whether this call hands back a
    terminal result or an execution id to poll.
    """

    @pytest.mark.asyncio
    async def test_wait_false_returns_queued_without_polling(self):
        valkey = AsyncMock()
        handler, scripts, _ = _handler(valkey=valkey)
        await scripts.put(Script(id="s1", workspace_id="ws-1", name="n", code="x = 1"))

        result = await handler.invoke(
            "entmoot-local_ExecuteScript",
            {"script_id": "s1", "wait_for_completion": False},
            _context(),
        )

        body = _payload(result)
        assert body["status"] == "queued"
        # Never polled: fire-and-forget must not block on the run.
        valkey.hgetall.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_still_running_run_returns_running_not_an_error(self):
        """A slow script is not a failed script.

        Raising on timeout would report a healthy long run as a failure; the caller
        gets the execution id and can poll.
        """
        # The wait budget belongs to the scripts SUITE, not the package root — the
        # verbs are split per suite now, so patch where the constant lives.
        from fangorn.entmoot.application.local_tools import scripts as scripts_suite

        valkey = AsyncMock()
        valkey.hgetall = AsyncMock(return_value={"status": "running"})
        handler, scripts, _ = _handler(valkey=valkey)
        await scripts.put(Script(id="s1", workspace_id="ws-1", name="n", code="x = 1"))

        # Shrink the budget so the timeout path is exercised in milliseconds.
        with (
            patch.object(scripts_suite, "_EXECUTE_WAIT_ATTEMPTS", 2),
            patch.object(scripts_suite, "_EXECUTE_WAIT_INTERVAL_S", 0.001),
        ):
            result = await handler.invoke(
                "entmoot-local_ExecuteScript", {"script_id": "s1"}, _context()
            )

        assert not result.is_error
        body = _payload(result)
        assert body["status"] == "running"
        assert body["execution_id"]

    @pytest.mark.asyncio
    async def test_a_failed_run_surfaces_its_error(self):
        valkey = AsyncMock()
        valkey.hgetall = AsyncMock(
            return_value={"status": "failed", "error": "NameError: analytics"}
        )
        handler, scripts, _ = _handler(valkey=valkey)
        await scripts.put(Script(id="s1", workspace_id="ws-1", name="n", code="x = 1"))

        body = _payload(
            await handler.invoke(
                "entmoot-local_ExecuteScript", {"script_id": "s1"}, _context()
            )
        )

        # ScriptRunResult.failed reads `status`; `.error` carries the traceback the
        # agent needs to fix the code and re-save.
        assert body["status"] == "failed"
        assert "NameError" in body["error"]


class TestSaveResolvesByName:
    """A same-named re-save updates in place instead of minting a duplicate.

    Three surfaces promised this and the code did not do it: the SDK docstring the
    model plans against ("a same-named re-save won't duplicate"), the
    `idx_scripts_workspace_name` migration comment, and `ScriptStore.get_by_name`'s
    own docstring. Without it a follow-up edit created a SECOND row and left the
    cron on the first — so the version the user sees is
    not the version that runs.
    """

    @pytest.mark.asyncio
    async def test_a_same_named_save_updates_the_existing_row(self):
        handler, scripts, _ = _handler()
        first = await handler.invoke(
            "entmoot-local_SaveScript",
            {"name": "daily brief", "code": "x = 1"},
            _context(),
        )
        first_id = _payload(first)["id"]

        second = await handler.invoke(
            "entmoot-local_SaveScript",
            {"name": "daily brief", "code": "x = 2  # edited"},
            _context(),
        )

        assert _payload(second)["id"] == first_id, "a re-save minted a new id"
        assert _payload(second)["created"] is False
        assert len(scripts.rows) == 1, f"duplicate rows: {list(scripts.rows)}"
        assert next(iter(scripts.rows.values())).code == "x = 2  # edited"

    @pytest.mark.asyncio
    async def test_a_different_name_still_mints_a_new_script(self):
        handler, scripts, _ = _handler()
        await handler.invoke(
            "entmoot-local_SaveScript", {"name": "one", "code": "x = 1"}, _context()
        )
        await handler.invoke(
            "entmoot-local_SaveScript", {"name": "two", "code": "x = 2"}, _context()
        )
        assert len(scripts.rows) == 2

    @pytest.mark.asyncio
    async def test_an_explicit_id_still_wins_over_the_name(self):
        """An id in the call is the caller being specific; do not second-guess it."""
        handler, scripts, _ = _handler()
        await handler.invoke(
            "entmoot-local_SaveScript",
            {"script_id": "script-explicit", "name": "shared", "code": "x = 1"},
            _context(),
        )
        result = await handler.invoke(
            "entmoot-local_SaveScript",
            {"script_id": "script-other", "name": "shared", "code": "x = 2"},
            _context(),
        )
        assert _payload(result)["id"] == "script-other"
        assert len(scripts.rows) == 2


class TestExecuteTimeoutOrdering:
    """The bridge must outlive the wait, or the graceful return is unreachable.

    ``EXECUTE_WAIT_SECONDS`` is how long the handler blocks for a terminal status
    before handing back ``{"status": "running", "execution_id": ...}``.
    ``EXECUTE_INVOKE_TIMEOUT`` is what the SDK asks the invoker's sync->async bridge
    to allow. If the bridge's timeout fires FIRST it raises and CANCELS the
    coroutine, which discards that execution id — and because ExecuteScript is
    exempt from the identical-call thrash guard, the agent is free to re-invoke and
    the script runs twice.

    They were equal (300.0s each), so the graceful path could never be reached. The
    constants' own docstring claimed this test pinned the ordering before the test
    existed, which is how the invariant went unguarded in the first place.
    """

    def test_the_bridge_outlives_the_wait(self):
        from fangorn.entmoot.domain.local_tool_suites import (
            EXECUTE_INVOKE_TIMEOUT,
            EXECUTE_WAIT_SECONDS,
        )

        assert EXECUTE_INVOKE_TIMEOUT > EXECUTE_WAIT_SECONDS, (
            f"the bridge timeout ({EXECUTE_INVOKE_TIMEOUT}s) must exceed the wait "
            f"budget ({EXECUTE_WAIT_SECONDS}s), or scripts.invoke raises instead of "
            "returning the execution id and the agent's retry double-runs the script"
        )

    def test_the_handlers_attempt_count_matches_the_wait_budget(self):
        """The derived attempt count must not drift from the declared budget."""
        from fangorn.entmoot.application.local_tools.scripts import (
            _EXECUTE_WAIT_ATTEMPTS,
            _EXECUTE_WAIT_INTERVAL_S,
        )
        from fangorn.entmoot.domain.local_tool_suites import EXECUTE_WAIT_SECONDS

        assert _EXECUTE_WAIT_ATTEMPTS * _EXECUTE_WAIT_INTERVAL_S == EXECUTE_WAIT_SECONDS

    def test_the_sdk_requests_the_larger_timeout(self):
        """The ordering only helps if the SDK actually passes it to the bridge.

        Without the explicit ``timeout=``, the invoker falls back to its own default
        (120s) or the caller's effect-tool timeout — both below the wait budget, so
        the inversion returns even with the constants correct.
        """
        from pathlib import Path

        import fangorn.entmoot.infrastructure.sandbox.sdk.scripts as sdk_scripts

        source = Path(sdk_scripts.__file__).read_text()
        assert "timeout=EXECUTE_INVOKE_TIMEOUT" in source, (
            "scripts.invoke does not pass EXECUTE_INVOKE_TIMEOUT to the bridge"
        )
