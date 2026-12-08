"""Tests for the script CRUD endpoints (plans-as-code storage).

Workspace is derived from the request context; scripts live in their own store,
not the dataset catalogue. Uses an in-memory ScriptStore fake so the tests
exercise the routes + auth without a database.

Writing, scheduling and deleting a script is a person's change, so it needs the
``write`` scope as well as the script's ``write`` grant: Warden answers the grant
by the principal's role, and a scheduled run acting for a member holds that role
but never the scope.
"""

from __future__ import annotations

import asyncio
import zoneinfo
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.entmoot.api.routes.scripts import router
from fangorn.entmoot.application.script_scheduling import next_run_at
from fangorn.entmoot.domain.interfaces import ScriptStore
from fangorn.entmoot.domain.models.script import Script
from fangorn.heartwood import RequestContext
from fangorn.heartwood.models.delegation import SCHEDULED_EXECUTION_SCOPES
from fangorn.warden.client import get_request_context


class InMemoryScriptStore(ScriptStore):
    """Dict-backed ScriptStore for route tests."""

    _run_clock = 0  # monotonic tick so successive mark_run stamps are ordered
    _write_clock = 0  # monotonic tick so successive updated_at stamps are ordered

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str], Script] = {}

    @classmethod
    def _next_write_stamp(cls) -> datetime:
        """A strictly-increasing ``updated_at``, mirroring ``updated_at = NOW()``.

        The real scripts table stamps updated_at on every write (INSERT default /
        ON CONFLICT / update_schedule), which is what makes it the row's
        optimistic-concurrency token; the fake advances it the same way so a
        compare-and-swap behaves as it does against Postgres.
        """
        cls._write_clock += 1
        return datetime(2026, 1, 1, tzinfo=UTC) + timedelta(hours=cls._write_clock)

    async def put(self, script: Script) -> None:
        # Mirror the Postgres content-only upsert: on conflict, preserve the
        # existing schedule state (owned by update_schedule), replace content.
        existing = self._rows.get((script.workspace_id, script.id))
        if existing is not None:
            script = script.model_copy(
                update={
                    "cron_schedule": existing.cron_schedule,
                    "schedule_timezone": existing.schedule_timezone,
                    "schedule_enabled": existing.schedule_enabled,
                    "schedule_context": existing.schedule_context,
                }
            )
        # Every write stamps updated_at (INSERT default / ON CONFLICT NOW()).
        script = script.model_copy(update={"updated_at": self._next_write_stamp()})
        self._rows[(script.workspace_id, script.id)] = script

    async def get(self, workspace_id: str, script_id: str) -> Script | None:
        return self._rows.get((workspace_id, script_id))

    async def get_by_name(self, workspace_id: str, name: str) -> Script | None:
        # Mirror the Postgres order: most-recently-run match wins (NULLS LAST).
        matches = [
            s
            for (ws, _), s in self._rows.items()
            if ws == workspace_id and s.name == name
        ]
        matches.sort(
            key=lambda s: (
                s.last_run_at is None,
                -(s.last_run_at.timestamp()) if s.last_run_at else 0.0,
                s.id,
            )
        )
        return matches[0] if matches else None

    async def list(
        self,
        workspace_ids: list[str],
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Script]:
        rows = [s for (ws, _), s in self._rows.items() if ws in workspace_ids]
        # Mirror the Postgres order: most-recently-run first (NULLS LAST), name ASC.
        rows.sort(
            key=lambda s: (
                s.last_run_at is None,
                -(s.last_run_at.timestamp()) if s.last_run_at else 0.0,
                s.name or "",
            )
        )
        return rows[offset : offset + limit]

    async def list_scheduled(
        self,
        workspace_ids=None,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Script]:
        rows = [
            s
            for (ws, _), s in self._rows.items()
            if s.schedule_enabled and (workspace_ids is None or ws in workspace_ids)
        ]
        rows.sort(
            key=lambda script: (
                -(script.created_at.timestamp()) if script.created_at else 0.0,
                script.workspace_id,
                script.id,
            )
        )
        return rows[offset : offset + limit]

    async def update_schedule(
        self,
        workspace_id,
        script_id,
        *,
        cron_schedule,
        schedule_timezone,
        schedule_enabled,
        schedule_context,
        expected_updated_at,
    ) -> bool:
        s = self._rows.get((workspace_id, script_id))
        if s is None:
            return False
        # Compare-and-swap on updated_at: the write loses if the row changed
        # since the caller observed it (mirrors the real store's null-safe
        # `AND updated_at IS NOT DISTINCT FROM $N`, which `!=` matches here).
        if s.updated_at != expected_updated_at:
            return False
        s.cron_schedule = cron_schedule
        s.schedule_timezone = schedule_timezone
        s.schedule_enabled = schedule_enabled
        s.schedule_context = schedule_context
        # Reconfiguring is the resume path: clear the auto-suspend markers and the
        # failure streak, mirroring the real store.
        s.schedule_consecutive_failures = 0
        s.schedule_suspended_at = None
        s.schedule_suspend_reason = None
        # The write advances the CAS token, mirroring `updated_at = NOW()`.
        s.updated_at = self._next_write_stamp()
        return True

    async def mark_run(self, workspace_id, script_id, execution_id) -> bool:
        s = self._rows.get((workspace_id, script_id))
        if s is None:
            return False
        s.last_execution_id = execution_id
        # A successful run resets the auto-suspend failure streak (mirrors the
        # real store, which does the reset in the same statement).
        s.schedule_consecutive_failures = 0
        # Mirror Postgres `last_run_at = NOW()`. A per-call monotonic bump
        # keeps successive stamps strictly increasing so ordering is testable
        # without depending on wall-clock resolution.
        type(self)._run_clock += 1
        s.last_run_at = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(
            seconds=type(self)._run_clock
        )
        return True

    async def record_scheduled_failure(
        self, workspace_id, script_id, *, threshold, reason, permanent=False
    ) -> bool:
        s = self._rows.get((workspace_id, script_id))
        if s is None:
            return False
        # Mirror the real store: notify-once is a transition (active → suspended),
        # a permanent failure trips on the first occurrence, and an already-
        # suspended plan neither re-stamps nor re-notifies.
        already_suspended = s.schedule_suspended_at is not None
        s.schedule_consecutive_failures += 1
        trip = not already_suspended and (
            permanent or s.schedule_consecutive_failures >= threshold
        )
        if trip:
            s.schedule_enabled = False
            s.schedule_suspended_at = datetime(2026, 1, 1, tzinfo=UTC)
            s.schedule_suspend_reason = reason
        return trip

    async def delete(
        self,
        workspace_id,
        script_id,
        *,
        expected_updated_at,
    ) -> bool:
        script = self._rows.get((workspace_id, script_id))
        if script is None:
            return False
        # Compare-and-swap on updated_at: a concurrent reschedule advances the
        # token, so a stale delete matches no row (mirrors the real store's
        # null-safe `AND updated_at IS NOT DISTINCT FROM $N`).
        if script.updated_at != expected_updated_at:
            return False
        del self._rows[(workspace_id, script_id)]
        return True


@pytest.fixture
def context():
    return RequestContext(
        principal_id="user-1",
        principal_type="user",
        workspace_id="ws-1",
        auth_token="tok",
        scopes=["read", "write", "execute"],
    )


@pytest.fixture
def warden():
    w = MagicMock()
    resp = MagicMock()
    resp.authorized = True
    w.check_resource_permission = AsyncMock(return_value=resp)
    return w


@pytest.fixture
def store():
    return InMemoryScriptStore()


@pytest.fixture
def client(context, warden, store):
    return _client_for_context(store, warden, context)


def _write_body(**over):
    body = {
        "id": "script-1",
        "name": "daily pull",
        "code": "data.fetch('x')",
        "description": "pull x daily",
        "params": {"limit": 5},
        "sdk_scopes": ["data", "analytics"],
    }
    body.update(over)
    return body


def _schedule_context(workspace_id: str = "ws-1", script_id: str = "script-1") -> dict:
    return {
        "principal_id": "user-1",
        "principal_type": "user",
        "workspace_id": workspace_id,
        "scopes": ["execute", "read"],
        "delegate_id": "entmoot-scheduler",
        "resource_type": "script",
        "resource_id": script_id,
    }


def _client_for_context(store, warden, context) -> TestClient:
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.state.script_store = store
    app.state.warden_client = warden
    app.dependency_overrides[get_request_context] = lambda: context

    @app.middleware("http")
    async def authenticate(request, call_next):
        request.state.auth_context = context
        return await call_next(request)

    return TestClient(app)


class TestWriteScript:
    def test_write_creates_and_returns_script(self, client):
        r = client.post("/api/v1/scripts", json=_write_body())
        assert r.status_code == 201, r.text
        data = r.json()
        assert data["id"] == "script-1"
        assert data["workspace_id"] == "ws-1"
        assert data["code"] == "data.fetch('x')"
        assert data["params"] == {"limit": 5}
        assert data["schedule_enabled"] is False

    def test_write_is_upsert(self, client):
        client.post("/api/v1/scripts", json=_write_body())
        r = client.post("/api/v1/scripts", json=_write_body(name="renamed"))
        assert r.status_code == 201
        assert r.json()["name"] == "renamed"

    def test_rewrite_preserves_schedule(self, client):
        # POST is content-only; a re-POST (editing code) must NOT reset a live
        # schedule or drop its delegation context.
        client.post("/api/v1/scripts", json=_write_body())
        client.patch(
            "/api/v1/scripts/script-1/schedule",
            json={"cron_schedule": "0 9 * * *"},
        )
        r = client.post("/api/v1/scripts", json=_write_body(code="data.fetch('y')"))
        assert r.status_code == 201
        data = r.json()
        assert data["code"] == "data.fetch('y')"
        assert data["schedule_enabled"] is True
        assert data["cron_schedule"] == "0 9 * * *"
        # The server-built delegation context survives the content edit — losing
        # it would silently stop the schedule.
        assert data["schedule_context"]["resource_id"] == "script-1"
        assert data["schedule_context"]["delegate_id"] == "entmoot-scheduler"

    def test_the_server_decides_the_sdk_scopes(self, client):
        """A REST body cannot leave a script with no namespaces.

        ``sdk_scopes`` is what the sandbox builds the script's namespaces from, so
        a row stored with ``[]`` produces ``NameError: name 'data' is not defined``
        at run time — after the script was saved and scheduled. This route used to
        take the list from the caller and default it to empty, which is exactly how
        that happened once via a hand-rolled body.
        """
        from fangorn.entmoot.application.local_tools import DEFAULT_SDK_SCOPES

        r = client.post("/api/v1/scripts", json=_write_body())

        assert r.status_code == 201, r.text
        assert r.json()["sdk_scopes"] == list(DEFAULT_SDK_SCOPES)

    def test_a_caller_cannot_override_the_scopes_or_claim_an_sdk_version(self, client):
        """Both are server facts, so a body asserting otherwise is ignored.

        Scopes decide what the code can reach; ``sdk_version`` is the platform's
        answer to "which SDK surface was this authored against?", which gates
        whether a script predates a breaking change. A caller that could set either
        could grant itself reach or hide behind a false version.
        """
        from fangorn.entmoot.application.local_tools import DEFAULT_SDK_SCOPES
        from fangorn.entmoot.infrastructure.sandbox.sdk_version import (
            SANDBOX_SDK_VERSION,
        )

        body = _write_body()
        body["sdk_scopes"] = ["ml"]  # not in the default set; must not stick
        body["provenance"] = {"sdk_version": "0.0-forged", "note": "kept"}

        r = client.post("/api/v1/scripts", json=body)

        assert r.status_code == 201, r.text
        data = r.json()
        assert data["sdk_scopes"] == list(DEFAULT_SDK_SCOPES)
        assert "ml" not in data["sdk_scopes"]
        assert data["provenance"]["sdk_version"] == SANDBOX_SDK_VERSION
        # Caller provenance is still carried — only the version claim is stamped.
        assert data["provenance"]["note"] == "kept"

    def test_rewriting_heals_a_stale_scope_set(self, client, store):
        """A script saved before a namespace rename picks the new set up on save.

        The ``reports`` -> ``artifacts`` rename left stored scripts holding a scope
        the registry no longer builds. Deriving on every write means the next save
        repairs the row instead of carrying a dead namespace forever.
        """
        from fangorn.entmoot.application.local_tools import DEFAULT_SDK_SCOPES

        asyncio.run(
            store.put(
                Script(
                    id="script-1",
                    workspace_id="ws-1",
                    name="legacy",
                    code="reports.create([])",
                    sdk_scopes=["reports"],
                )
            )
        )

        r = client.post("/api/v1/scripts", json=_write_body(name="legacy"))

        assert r.status_code == 201, r.text
        assert r.json()["sdk_scopes"] == list(DEFAULT_SDK_SCOPES)
        assert "reports" not in r.json()["sdk_scopes"]

    def test_write_denied_without_grant(self, client, warden):
        warden.check_resource_permission.return_value.authorized = False
        r = client.post("/api/v1/scripts", json=_write_body())
        assert r.status_code == 403

    def test_write_authorizes_a_script_resource(self, client, warden):
        client.post("/api/v1/scripts", json=_write_body())

        kwargs = warden.check_resource_permission.call_args.kwargs
        assert kwargs["resource_type"] == "script"
        assert kwargs["resource_id"] == "script-1"


class TestGetScript:
    def test_get_returns_saved_script(self, client):
        client.post("/api/v1/scripts", json=_write_body())
        r = client.get("/api/v1/scripts/script-1")
        assert r.status_code == 200
        assert r.json()["code"] == "data.fetch('x')"

    def test_get_missing_is_404(self, client):
        assert client.get("/api/v1/scripts/nope").status_code == 404

    def test_get_denied_without_read_grant(self, client, warden):
        # get_script authorizes a read grant (this is the audit-emitting read the
        # scheduler attribution counts). A saved script the caller can't read → 403.
        client.post("/api/v1/scripts", json=_write_body())
        warden.check_resource_permission.return_value.authorized = False
        assert client.get("/api/v1/scripts/script-1").status_code == 403

    def test_get_does_not_return_another_workspaces_script(
        self, warden, store, context
    ):
        asyncio.run(
            store.put(
                Script(
                    id="script-shared",
                    workspace_id="ws-other",
                    name="shared",
                    code="data.fetch('x')",
                )
            )
        )
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.script_store = store
        app.state.warden_client = warden
        app.dependency_overrides[get_request_context] = lambda: context
        r = TestClient(app).get("/api/v1/scripts/script-shared")
        assert r.status_code == 404


class TestListScripts:
    def test_list_returns_workspace_scripts(self, client):
        client.post("/api/v1/scripts", json=_write_body(id="script-1"))
        client.post("/api/v1/scripts", json=_write_body(id="script-2"))
        r = client.get("/api/v1/scripts")
        assert r.status_code == 200
        assert {s["id"] for s in r.json()["items"]} == {"script-1", "script-2"}

    def test_list_by_name_returns_the_single_match(self, client):
        # The save-by-name resolver: ?name= returns 0-or-1 item, the id to reuse.
        client.post("/api/v1/scripts", json=_write_body(id="script-1", name="quakes"))
        client.post("/api/v1/scripts", json=_write_body(id="script-2", name="fires"))
        r = client.get("/api/v1/scripts", params={"name": "quakes"})
        assert r.status_code == 200
        items = r.json()["items"]
        assert len(items) == 1
        assert items[0]["id"] == "script-1"
        assert r.json()["has_more"] is False

    def test_list_by_name_returns_empty_for_no_match(self, client):
        client.post("/api/v1/scripts", json=_write_body(id="script-1", name="quakes"))
        r = client.get("/api/v1/scripts", params={"name": "nonexistent"})
        assert r.status_code == 200
        assert r.json()["items"] == []

    def test_list_excludes_another_workspaces_scripts(self, store, warden, context):
        asyncio.run(
            store.put(
                Script(
                    id="shared",
                    workspace_id="ws-other",
                    name="shared",
                    code="x = 1",
                )
            )
        )
        response = _client_for_context(store, warden, context).get("/api/v1/scripts")

        assert response.status_code == 200
        assert response.json()["items"] == []

    def test_list_is_lean_and_does_not_expose_source_or_grant_context(self, client):
        client.post("/api/v1/scripts", json=_write_body(id="script-1"))
        r = client.get("/api/v1/scripts")
        assert r.status_code == 200
        item = r.json()["items"][0]
        assert "code" not in item
        assert "params" not in item
        assert "sdk_scopes" not in item
        assert "provenance" not in item
        assert "schedule_context" not in item

    def test_list_is_cursor_paginated(self, client):
        for index in range(3):
            client.post(
                "/api/v1/scripts",
                json=_write_body(id=f"script-{index}", name=f"script {index}"),
            )

        first = client.get("/api/v1/scripts", params={"limit": 2}).json()
        assert len(first["items"]) == 2
        assert first["has_more"] is True
        assert first["next_cursor"]

        second = client.get(
            "/api/v1/scripts",
            params={"limit": 2, "cursor": first["next_cursor"]},
        ).json()
        assert len(second["items"]) == 1
        assert second["has_more"] is False
        assert {item["id"] for item in first["items"] + second["items"]} == {
            "script-0",
            "script-1",
            "script-2",
        }

    def test_list_orders_most_recently_run_first_then_by_name(self, store, client):
        # Order is backend-owned (the UI is a pure renderer): most-recently-run
        # first, NULLS (never-run) last, ties by name. Seed via the store so we
        # can set last_run_at directly.
        asyncio.run(
            store.put(Script(id="s-old", workspace_id="ws-1", name="A", code="x"))
        )
        asyncio.run(
            store.put(Script(id="s-new", workspace_id="ws-1", name="B", code="x"))
        )
        asyncio.run(
            store.put(Script(id="s-z", workspace_id="ws-1", name="Z", code="x"))
        )
        asyncio.run(
            store.put(Script(id="s-a", workspace_id="ws-1", name="Aa", code="x"))
        )
        # Stamp runs: s-new newer than s-old; s-z and s-a never run.
        asyncio.run(store.mark_run("ws-1", "s-old", "e1"))
        asyncio.run(store.mark_run("ws-1", "s-new", "e2"))
        # mark_run stamps NOW(); to make s-new strictly newer, re-stamp it last.
        asyncio.run(store.mark_run("ws-1", "s-new", "e3"))
        ids = [s["id"] for s in client.get("/api/v1/scripts").json()["items"]]
        # run scripts before never-run; never-run pair ordered by name (Aa < Z).
        assert ids.index("s-new") < ids.index("s-old")
        assert ids.index("s-old") < ids.index("s-a")
        assert ids.index("s-a") < ids.index("s-z")


class TestScheduleScript:
    def test_schedule_sets_cron_and_enabled(self, client):
        client.post("/api/v1/scripts", json=_write_body())
        r = client.patch(
            "/api/v1/scripts/script-1/schedule",
            json={
                "cron_schedule": "0 9 * * *",
                "schedule_timezone": "UTC",
                "schedule_enabled": True,
                "schedule_context": _schedule_context(),
            },
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["cron_schedule"] == "0 9 * * *"
        assert data["schedule_enabled"] is True

    def test_schedule_missing_is_404(self, client):
        r = client.patch(
            "/api/v1/scripts/nope/schedule",
            json={"schedule_enabled": False},
        )
        assert r.status_code == 404

    @pytest.mark.parametrize("cron", ["0 9 * * *", None])
    def test_a_lost_swap_is_409(self, client, store, cron):
        """A reschedule that loses the CAS is a conflict, not a silent no-op.

        Both the set and the unset go through the same compare-and-swap, and a
        lost swap looks identical to "no such row" at the store boundary. 409
        tells the caller to reload and retry; a 200 would report a schedule
        change that never landed.
        """
        client.post("/api/v1/scripts", json=_write_body())

        async def _stale(*args, **kwargs):
            return False

        store.update_schedule = _stale

        r = client.patch(
            "/api/v1/scripts/script-1/schedule",
            json={"cron_schedule": cron},
        )

        assert r.status_code == 409, r.text

    @pytest.mark.parametrize(
        "body",
        [
            # Structurally invalid cron.
            {"cron_schedule": "not a cron"},
            # Valid cron, unknown IANA zone — the scheduler evaluates the cron in
            # this zone, so an unresolvable one silently shifts every fire time.
            {"cron_schedule": "0 9 * * *", "schedule_timezone": "Mars/Olympus"},
            # 6-field (seconds) cron: croniter accepts it, but the scheduler ticks
            # once a minute and could never honour it.
            {"cron_schedule": "*/10 * * * * *"},
            # Semantically out of range.
            {"cron_schedule": "99 * * * *"},
        ],
    )
    def test_invalid_schedule_state_is_rejected(self, client, body):
        """The cases that remain the CALLER's to get right.

        The previous version also parametrized invalid schedule_enabled /
        schedule_context combinations. Those are gone because the caller no longer
        supplies either: a cron means "schedule it", null means "turn it off", and
        the delegation context is built server-side — so there is no longer a way
        to ask for an incoherent state.
        """
        client.post("/api/v1/scripts", json=_write_body())
        response = client.patch("/api/v1/scripts/script-1/schedule", json=body)
        assert response.status_code == 422


class TestNextRunAt:
    """next_run_at is server-computed from the cron so the UI never parses it."""

    def test_unscheduled_script_has_no_next_run(self, client):
        client.post("/api/v1/scripts", json=_write_body())
        r = client.get("/api/v1/scripts/script-1")
        assert r.json()["next_run_at"] is None

    def test_scheduled_script_reports_future_next_run(self, client):
        from datetime import datetime, timezone

        client.post("/api/v1/scripts", json=_write_body())
        client.patch(
            "/api/v1/scripts/script-1/schedule",
            json={
                "cron_schedule": "0 9 * * *",  # daily at 09:00 UTC
                "schedule_timezone": "UTC",
                "schedule_enabled": True,
                "schedule_context": _schedule_context(),
            },
        )
        nxt = client.get("/api/v1/scripts/script-1").json()["next_run_at"]
        assert nxt is not None
        parsed = datetime.fromisoformat(nxt)
        # It's in the future and lands on the 09:00 UTC minute the cron names.
        assert parsed > datetime.now(timezone.utc)
        assert (parsed.hour, parsed.minute) == (9, 0)

    @pytest.mark.parametrize(
        "cron",
        [
            "not a cron",  # not cron at all
            "0 6 * * 1-5 2026",  # 6 fields (quartz-style, unsupported)
            "99 6 * * *",  # minute out of range
            "-5 6 * * *",  # negative field
            "0 0 30 2 *",  # Feb 30 never occurs
            "",  # empty
        ],
    )
    def test_next_run_never_raises_on_a_hostile_cron(self, cron):
        """``next_run_at`` must degrade to None, never propagate.

        It runs inside the response projection for EVERY script read, so one bad
        row would otherwise 500 the whole list — taking the viewport down because
        a single stored cron is malformed. Legacy/hand-edited rows are exactly
        where that shows up, so this is parametrized over the shapes croniter
        rejects differently (bad syntax, out-of-range, and a date that cannot
        occur) rather than trusting one example.
        """
        script = Script(
            id="script-hostile",
            workspace_id="ws-1",
            name="hostile",
            code="x = 1",
            cron_schedule=cron,
            schedule_enabled=True,
            schedule_context=_schedule_context(),
        )
        assert next_run_at(script) is None

    @pytest.mark.parametrize("tz", ["Mars/Olympus", "", "Not/AZone"])
    def test_unknown_timezone_falls_back_to_utc_rather_than_failing(self, tz):
        """An unresolvable tz must still yield a time, computed in UTC.

        The alternative — returning None — would make a scheduled script look
        UNSCHEDULED in the viewport, which is a silent lie about a job that will
        in fact keep firing (the scheduler applies the same UTC fallback).
        """
        script = Script(
            id="script-tz",
            workspace_id="ws-1",
            name="tz",
            code="x = 1",
            cron_schedule="0 6 * * *",
            schedule_timezone=tz,
            schedule_enabled=True,
            schedule_context=_schedule_context(),
        )
        result = next_run_at(script)
        assert result is not None
        assert (result.hour, result.minute) == (6, 0)

    @pytest.mark.parametrize(
        ("tz", "expected_utc_minute"),
        [
            ("UTC", 0),
            ("Asia/Kolkata", 30),  # UTC+5:30 — half-hour offset
            ("Pacific/Chatham", 15),  # UTC+12:45/13:45 — quarter-hour offset
        ],
    )
    def test_cron_is_evaluated_in_the_scripts_timezone(self, tz, expected_utc_minute):
        """09:00 local must convert to the right UTC minute, offset included.

        Half- and quarter-hour zones are the interesting cases: an implementation
        that only handles whole-hour offsets still passes for UTC and America/*,
        then reports a time 30 or 45 minutes wrong for a user in Kolkata — and it
        must agree with the scheduler, which does the same conversion.

        The expectation is the UTC *minute* plus a round-trip back into the
        script's zone, not a hardcoded UTC hour. ``next_run_at`` resolves against
        the current time, so for a DST-observing zone the UTC hour depends on
        which side of a transition the next occurrence lands on: pinning it made
        this fail for the whole Chatham DST window instead of on a regression.
        The minute is stable — DST shifts the offset by a whole hour — so a
        fractional offset dropped to whole hours is still caught.
        """
        script = Script(
            id="script-tzconv",
            workspace_id="ws-1",
            name="tzconv",
            code="x = 1",
            cron_schedule="0 9 * * *",
            schedule_timezone=tz,
            schedule_enabled=True,
            schedule_context=_schedule_context(),
        )
        result = next_run_at(script)
        assert result is not None
        assert result.minute == expected_utc_minute
        # The cron named 09:00 *local*, so the UTC instant must read back as
        # 09:00 in the script's own zone at whatever offset applies that date.
        local = result.astimezone(zoneinfo.ZoneInfo(tz))
        assert (local.hour, local.minute) == (9, 0)

    def test_weekday_restriction_is_not_flattened_to_daily(self):
        """A weekday cron must never fire on a weekend.

        Dropping the day-of-week field is the classic silent schedule bug: the
        job keeps running, just also on Saturday and Sunday, forever, and nothing
        in the UI looks wrong.
        """
        script = Script(
            id="script-weekday",
            workspace_id="ws-1",
            name="weekday",
            code="x = 1",
            cron_schedule="0 6 * * 1-5",
            schedule_timezone="UTC",
            schedule_enabled=True,
            schedule_context=_schedule_context(),
        )
        result = next_run_at(script)
        assert result is not None
        # Monday=0 ... Friday=4 in ``weekday()``; 5/6 are the weekend.
        assert result.weekday() <= 4, f"weekday cron resolved to a weekend: {result}"

    def test_invalid_legacy_cron_yields_none_not_error(self, client, store):
        asyncio.run(
            store.put(
                Script(
                    id="script-1",
                    workspace_id="ws-1",
                    name="legacy",
                    code="x = 1",
                    cron_schedule="not a cron",
                    schedule_enabled=True,
                    schedule_context=_schedule_context(),
                )
            )
        )
        r = client.get("/api/v1/scripts/script-1")
        assert r.status_code == 200
        assert r.json()["next_run_at"] is None


class TestSingleAstPass:
    """`steps` and `graph` come from ONE AST walk per response.

    The response derives `steps` from the graph's node labels rather than
    calling `summarize_steps` again, so a list of N scripts parses N bodies,
    not 2N. These guard the equivalence that makes that safe.
    """

    _CODE = (
        'fires = data.sources.usa_wildfires(where="1=1")\n'
        'summary = analytics.sql([fires], "q")\n'
        "reports.create([summary])"
    )

    def test_steps_equal_the_graph_node_labels(self, client):
        client.post("/api/v1/scripts", json=_write_body(code=self._CODE))
        body = client.get("/api/v1/scripts/script-1").json()
        assert body["steps"], "expected derived steps for real SDK calls"
        assert body["steps"] == [n["label"] for n in body["graph"]["nodes"]]

    def test_the_list_does_not_parse_any_script_body(self, client):
        # Nothing on the list view renders steps/graph, and the AST pass is
        # synchronous CPU per row on a list the UI polls every 15s (~6ms for a
        # 2.5KB body, so ~600ms at 100 scripts). The list must derive neither.
        import ast

        from fangorn.entmoot.domain import script_graph

        client.post("/api/v1/scripts", json=_write_body(code=self._CODE))
        client.post("/api/v1/scripts", json=_write_body(id="script-2", code=self._CODE))

        calls = 0
        real_parse = ast.parse

        def counting_parse(*a, **kw):
            nonlocal calls
            calls += 1
            return real_parse(*a, **kw)

        script_graph.ast.parse = counting_parse
        try:
            r = client.get("/api/v1/scripts")
        finally:
            script_graph.ast.parse = real_parse

        body = r.json()["items"]
        assert len(body) == 2
        assert calls == 0, f"list parsed {calls} bodies; it should parse none"
        assert all("steps" not in row for row in body)
        assert all("graph" not in row for row in body)

    def test_the_detail_view_parses_the_body_exactly_once(self, client):
        # The detail view DOES render both projections, and derives them from a
        # single walk — equal output can't distinguish one pass from two, so
        # assert the parse count.
        import ast

        from fangorn.entmoot.domain import script_graph

        client.post("/api/v1/scripts", json=_write_body(code=self._CODE))

        calls = 0
        real_parse = ast.parse

        def counting_parse(*a, **kw):
            nonlocal calls
            calls += 1
            return real_parse(*a, **kw)

        script_graph.ast.parse = counting_parse
        try:
            body = client.get("/api/v1/scripts/script-1").json()
        finally:
            script_graph.ast.parse = real_parse

        assert calls == 1, f"detail view parsed the body {calls} times, expected 1"
        assert body["steps"] and body["graph"]["nodes"]

    def test_unparseable_code_yields_empty_steps_and_graph(self, client):
        client.post("/api/v1/scripts", json=_write_body(code="def broken(:"))
        body = client.get("/api/v1/scripts/script-1").json()
        assert body["steps"] == []
        assert body["graph"]["nodes"] == []


class TestDeleteScript:
    def test_delete_removes_script(self, client):
        client.post("/api/v1/scripts", json=_write_body())
        assert client.delete("/api/v1/scripts/script-1").status_code == 204
        assert client.get("/api/v1/scripts/script-1").status_code == 404

    def test_delete_missing_is_404(self, client):
        assert client.delete("/api/v1/scripts/nope").status_code == 404

    def test_delete_swaps_against_the_observed_updated_at_without_revoking(
        self, client, store, warden
    ):
        """Delete CASes on the row's observed updated_at — no Warden revoke.

        A scheduled run holds no persisted credential (authority is derived at
        run time), so there is nothing to revoke. The server reads the row's
        updated_at and passes it as the delete's compare-and-swap token, so a
        concurrent reschedule (which advances updated_at) cannot slip between the
        read and the delete.
        """
        asyncio.run(
            store.put(
                Script(
                    id="script-1",
                    workspace_id="ws-1",
                    name="scheduled",
                    code="x = 1",
                    cron_schedule="0 9 * * *",
                    schedule_enabled=True,
                    schedule_context=_schedule_context(),
                )
            )
        )
        # The row's observed updated_at is the CAS token the delete must swap on.
        observed = asyncio.run(store.get("ws-1", "script-1")).updated_at
        assert observed is not None
        captured: dict = {}
        real_delete = store.delete

        async def _spy_delete(workspace_id, script_id, *, expected_updated_at):
            captured["expected_updated_at"] = expected_updated_at
            return await real_delete(
                workspace_id, script_id, expected_updated_at=expected_updated_at
            )

        store.delete = _spy_delete

        assert client.delete("/api/v1/scripts/script-1").status_code == 204

        # The observed updated_at was used as the CAS token — nothing was revoked.
        assert captured["expected_updated_at"] == observed
        assert client.get("/api/v1/scripts/script-1").status_code == 404

    def test_delete_of_a_derived_authority_schedule_cas_is_the_updated_at(
        self, client, warden
    ):
        """A schedule written under derived authority carries no grant.

        The delete swaps against the row's updated_at (not a grant) and still
        needs no Warden revoke.
        """
        client.post("/api/v1/scripts", json=_write_body())
        client.patch(
            "/api/v1/scripts/script-1/schedule",
            json={"cron_schedule": "0 9 * * *"},
        )

        assert client.delete("/api/v1/scripts/script-1").status_code == 204

        assert client.get("/api/v1/scripts/script-1").status_code == 404

    def test_a_lost_swap_is_409_not_404(self, client, store):
        """A delete that loses the race is distinguishable from a missing script.

        Both come back from the store as "no row matched", and collapsing them
        would tell a caller whose concurrent reschedule beat it that its script
        is gone — so it stops retrying and the script stays.
        """
        client.post("/api/v1/scripts", json=_write_body())

        # The row changed since the caller observed it: the CAS token no longer
        # matches, exactly as a concurrent reschedule would leave it.
        async def _stale(workspace_id, script_id, *, expected_updated_at):
            return False

        store.delete = _stale

        assert client.delete("/api/v1/scripts/script-1").status_code == 409
        # And the script is still there to retry against.
        assert client.get("/api/v1/scripts/script-1").status_code == 200

    def test_a_missing_script_is_still_404(self, client):
        assert client.delete("/api/v1/scripts/nope").status_code == 404


class TestScheduledScriptDiscovery:
    def test_requires_a_service_scope(self, client):
        assert client.get("/api/v1/scripts/scheduled").status_code == 403

    def test_service_scope_can_discover_cross_workspace_schedules(
        self, store, warden, context
    ):
        asyncio.run(
            store.put(
                Script(
                    id="scheduled",
                    workspace_id="ws-other",
                    name="scheduled",
                    code="x = 1",
                    cron_schedule="0 9 * * *",
                    schedule_enabled=True,
                    schedule_context=_schedule_context("ws-other", "scheduled"),
                )
            )
        )
        service_context = context.model_copy(
            update={
                "principal_type": "service",
                "workspace_id": "system",
                "scopes": ["scheduler:read"],
            }
        )

        response = _client_for_context(store, warden, service_context).get(
            "/api/v1/scripts/scheduled"
        )

        assert response.status_code == 200
        assert response.json() == {
            "items": [
                {
                    "id": "scheduled",
                    "workspace_id": "ws-other",
                    "cron_schedule": "0 9 * * *",
                    "schedule_timezone": "UTC",
                    "schedule_context": _schedule_context("ws-other", "scheduled"),
                }
            ],
            "next_cursor": None,
            "has_more": False,
        }


class TestAScheduledRunCannotChangeAScript:
    """The route refuses a run's token ``write``, whatever the grant check says."""

    @pytest.mark.parametrize(
        ("method", "path", "body"),
        [
            ("POST", "/api/v1/scripts", _write_body(code="x = 2")),
            ("PATCH", "/api/v1/scripts/script-1/schedule", {"cron_schedule": None}),
            ("DELETE", "/api/v1/scripts/script-1", None),
        ],
        ids=["write", "schedule", "delete"],
    )
    def test_the_run_is_refused(
        self, client, store, warden, context, method, path, body
    ):
        client.post("/api/v1/scripts", json=_write_body())
        client.patch(
            "/api/v1/scripts/script-1/schedule", json={"cron_schedule": "0 9 * * *"}
        )
        before = asyncio.run(store.get("ws-1", "script-1"))
        run = context.model_copy(
            update={
                "principal_type": "execution",
                "scopes": sorted(SCHEDULED_EXECUTION_SCOPES),
            }
        )

        response = _client_for_context(store, warden, run).request(
            method, path, json=body
        )

        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "Missing required scope: write"
        assert asyncio.run(store.get("ws-1", "script-1")) == before
