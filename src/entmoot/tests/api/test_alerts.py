"""Tests for the alert endpoints — declared-state monitors + derived feed.

Workspace and principal are derived from the request context. Monitors live in
their own store (an in-memory fake here), and the notification feed is derived,
not stored. These tests exercise the routes + auth without a database, and pin
the two decisions that are easy to get wrong:

* **Declaring state is authorized on ``execute``, not ``write``.** A scheduled
  run — the primary alert case — holds only the scheduler's {read, execute}
  grant, so a ``write`` gate would silently 403 every scheduled alarm. This is
  asserted directly by checking the action passed to Warden.
* **The feed is per-principal**, and ``/alerts/feed`` must resolve before
  ``/alerts/{id}`` or "feed" gets captured as an id.
* **Deleting a monitor is a person's change** and needs the ``write`` scope,
  which a scheduled run's token lacks, whatever the grant check answers.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.entmoot.api.routes.alerts import router
from fangorn.entmoot.domain.interfaces import AlertStore
from fangorn.entmoot.domain.models.alert import Alert
from fangorn.heartwood import RequestContext
from fangorn.heartwood.models.delegation import SCHEDULED_EXECUTION_SCOPES
from fangorn.warden.client import get_request_context


class InMemoryAlertStore(AlertStore):
    """Dict-backed AlertStore for route tests (monitors + per-user acks)."""

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str], Alert] = {}
        # (user_id, workspace_id, alert_id) -> acknowledged_at
        self._acks: dict[tuple[str, str, str], datetime] = {}
        self._clock = 0

    async def list_for_script(self, workspace_id, script_id, name=None):
        return [
            a
            for a in self._rows.values()
            if a.workspace_id == workspace_id
            and a.script_id == script_id
            and (name is None or a.name == name)
        ]

    def _tick(self) -> datetime:
        self._clock += 1
        return datetime(2026, 1, 1, tzinfo=UTC).replace(microsecond=self._clock)

    async def declare(
        self,
        workspace_id,
        script_id,
        name,
        *,
        state,
        reason,
        details,
        source_dataset_ids,
        description,
        execution_id,
        alert_id,
    ) -> Alert:
        # Resolve by (workspace, script, name) like the real upsert.
        existing = next(
            (
                a
                for a in self._rows.values()
                if a.workspace_id == workspace_id
                and a.script_id == script_id
                and a.name == name
            ),
            None,
        )
        changed = existing is None or existing.state != state
        now = self._tick()
        alert = Alert(
            id=existing.id if existing else alert_id,
            workspace_id=workspace_id,
            name=name,
            description=description or (existing.description if existing else ""),
            script_id=script_id,
            state=state,
            reason=reason,
            details=details,
            source_dataset_ids=source_dataset_ids,
            state_changed_at=now
            if changed
            else (existing.state_changed_at if existing else now),
            last_execution_id=execution_id,
            last_run_at=now,
            created_at=existing.created_at if existing else now,
            updated_at=now,
        )
        self._rows[(workspace_id, alert.id)] = alert
        return alert

    async def get(self, workspace_id, alert_id) -> Alert | None:
        return self._rows.get((workspace_id, alert_id))

    async def list(self, workspace_ids, *, limit=100, offset=0) -> list[Alert]:
        rows = [a for (ws, _), a in self._rows.items() if ws in workspace_ids]
        rows.sort(
            key=lambda a: (
                a.state != "alarm",
                -(a.state_changed_at.timestamp()) if a.state_changed_at else 0.0,
                a.name,
            )
        )
        return rows[offset : offset + limit]

    async def delete(self, workspace_id, alert_id) -> bool:
        if (workspace_id, alert_id) not in self._rows:
            return False
        del self._rows[(workspace_id, alert_id)]
        self._acks = {
            k: v
            for k, v in self._acks.items()
            if not (k[1] == workspace_id and k[2] == alert_id)
        }
        return True

    async def delete_by_name(self, workspace_id, script_id, name) -> bool:
        match = next(
            (
                a
                for a in self._rows.values()
                if a.workspace_id == workspace_id
                and a.script_id == script_id
                and a.name == name
            ),
            None,
        )
        if match is None:
            return False
        return await self.delete(workspace_id, match.id)

    async def list_feed(self, workspace_id, user_id, *, limit=50) -> list[Alert]:
        out = []
        for (ws, _), a in self._rows.items():
            if ws != workspace_id or a.state != "alarm":
                continue
            ack = self._acks.get((user_id, workspace_id, a.id))
            if ack is None or (a.state_changed_at and ack < a.state_changed_at):
                out.append(a)
        out.sort(
            key=lambda a: (
                -(a.state_changed_at.timestamp()) if a.state_changed_at else 0.0
            )
        )
        return out[:limit]

    async def acknowledge(self, workspace_id, user_id, alert_id) -> bool:
        if (workspace_id, alert_id) not in self._rows:
            return False
        self._acks[(user_id, workspace_id, alert_id)] = self._tick()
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
    return InMemoryAlertStore()


def _client(store, warden, context: RequestContext) -> TestClient:
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.state.alert_store = store
    app.state.warden_client = warden
    app.dependency_overrides[get_request_context] = lambda: context

    @app.middleware("http")
    async def authenticate(request, call_next):
        request.state.auth_context = context
        return await call_next(request)

    return TestClient(app)


@pytest.fixture
def client(context, warden, store):
    return _client(store, warden, context)


def _declare_body(**over):
    body = {
        "script_id": "script-1",
        "name": "severe-quakes",
        "state": "alarm",
        "reason": "18 quakes at or above M6",
        "details": {"count": 18},
        "source_dataset_ids": ["ds-1"],
        "description": "M6+ in the window",
    }
    body.update(over)
    return body


class TestDeclareState:
    def test_declare_creates_and_returns_the_monitor(self, client):
        r = client.put("/api/v1/alerts/state", json=_declare_body())
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["workspace_id"] == "ws-1"
        assert data["state"] == "alarm"
        assert data["reason"] == "18 quakes at or above M6"
        assert data["details"] == {"count": 18}
        assert data["source_dataset_ids"] == ["ds-1"]

    def test_declare_authorizes_on_execute_not_write(self, client, warden):
        # The decisive check: a scheduled run holds only {read, execute} on the
        # script. Gating declare on 'write' would 403 every scheduled alarm.
        client.put("/api/v1/alerts/state", json=_declare_body())
        actions = {
            c.kwargs["action"] for c in warden.check_resource_permission.call_args_list
        }
        assert actions == {"execute"}
        resource_types = {
            c.kwargs["resource_type"]
            for c in warden.check_resource_permission.call_args_list
        }
        assert resource_types == {"script"}

    def test_declare_is_forbidden_without_the_script_grant(self, client, warden):
        warden.check_resource_permission.return_value.authorized = False
        r = client.put("/api/v1/alerts/state", json=_declare_body())
        assert r.status_code == 403

    def test_declare_rejects_oversized_details_with_413(self, client):
        # Evidence is inline specifically so no dataset is persisted; the cap
        # keeps that from relocating the pollution into Postgres.
        huge = {"rows": ["x" * 1000 for _ in range(100)]}  # > 64KB serialized
        r = client.put("/api/v1/alerts/state", json=_declare_body(details=huge))
        assert r.status_code == 413

    def test_declare_rejects_unknown_state(self, client):
        # A declaration is only ever alarm/ok. "unknown" is the internal initial
        # value for a monitor whose script hasn't run — never something a script
        # declares. Storing it would silently drop an alarming monitor off the
        # feed (which filters state='alarm'), so the REST contract must refuse it.
        r = client.put("/api/v1/alerts/state", json=_declare_body(state="unknown"))
        assert r.status_code == 422, r.text

    def test_declare_rejects_whitespace_only_name(self, client):
        # min_length=1 counts characters, so a lone space would pass it; a monitor
        # keyed by a blank name is not a real monitor.
        r = client.put("/api/v1/alerts/state", json=_declare_body(name="   "))
        assert r.status_code == 422, r.text

    def test_declare_rejects_whitespace_only_script_id(self, client):
        r = client.put("/api/v1/alerts/state", json=_declare_body(script_id=" "))
        assert r.status_code == 422, r.text

    def test_repeated_alarm_does_not_advance_state_changed_at(self, client):
        r1 = client.put("/api/v1/alerts/state", json=_declare_body())
        first_change = r1.json()["state_changed_at"]
        r2 = client.put("/api/v1/alerts/state", json=_declare_body(reason="still bad"))
        assert r2.json()["state_changed_at"] == first_change


class TestListAndGet:
    def test_list_returns_summaries_without_details(self, client):
        client.put("/api/v1/alerts/state", json=_declare_body())
        r = client.get("/api/v1/alerts")
        assert r.status_code == 200, r.text
        items = r.json()["items"]
        assert len(items) == 1
        # Summary omits the evidence payload.
        assert "details" not in items[0]
        assert items[0]["state"] == "alarm"

    def test_get_returns_the_monitor_with_evidence(self, client):
        created = client.put("/api/v1/alerts/state", json=_declare_body()).json()
        r = client.get(f"/api/v1/alerts/{created['id']}")
        assert r.status_code == 200, r.text
        assert r.json()["details"] == {"count": 18}

    def test_get_missing_is_404(self, client):
        assert client.get("/api/v1/alerts/nope").status_code == 404


class TestFeed:
    def test_feed_is_the_alarming_undismissed_set(self, client):
        client.put("/api/v1/alerts/state", json=_declare_body())
        r = client.get("/api/v1/alerts/feed")
        assert r.status_code == 200, r.text
        assert len(r.json()) == 1

    def test_feed_route_resolves_before_the_id_route(self, client):
        # If /alerts/{id} were declared first, "feed" would be treated as an id
        # and this would 404. A 200 proves the ordering is correct.
        assert client.get("/api/v1/alerts/feed").status_code == 200

    def test_acknowledge_clears_the_monitor_from_the_feed(self, client):
        created = client.put("/api/v1/alerts/state", json=_declare_body()).json()
        assert len(client.get("/api/v1/alerts/feed").json()) == 1
        ack = client.post(f"/api/v1/alerts/{created['id']}/acknowledge")
        assert ack.status_code == 204
        assert client.get("/api/v1/alerts/feed").json() == []

    def test_acknowledge_is_idempotent(self, client):
        created = client.put("/api/v1/alerts/state", json=_declare_body()).json()
        assert (
            client.post(f"/api/v1/alerts/{created['id']}/acknowledge").status_code
            == 204
        )
        assert (
            client.post(f"/api/v1/alerts/{created['id']}/acknowledge").status_code
            == 204
        )

    def test_recovery_then_rebreak_reappears_in_the_feed(self, client):
        created = client.put("/api/v1/alerts/state", json=_declare_body()).json()
        client.post(f"/api/v1/alerts/{created['id']}/acknowledge")
        assert client.get("/api/v1/alerts/feed").json() == []
        # Recover, then break again — a new state change postdates the ack.
        client.put(
            "/api/v1/alerts/state", json=_declare_body(state="ok", reason="fine")
        )
        client.put(
            "/api/v1/alerts/state",
            json=_declare_body(state="alarm", reason="bad again"),
        )
        assert len(client.get("/api/v1/alerts/feed").json()) == 1


class TestDelete:
    def test_delete_removes_the_monitor(self, client):
        created = client.put("/api/v1/alerts/state", json=_declare_body()).json()
        r = client.delete(f"/api/v1/alerts/{created['id']}")
        assert r.status_code == 204
        assert client.get(f"/api/v1/alerts/{created['id']}").status_code == 404

    def test_delete_missing_is_404(self, client):
        assert client.delete("/api/v1/alerts/nope").status_code == 404

    def test_delete_requires_the_write_grant(self, client, warden):
        # Delete is a UI-initiated management action (not inside a run), so it
        # keeps the stricter 'write' gate — unlike declare's 'execute'.
        created = client.put("/api/v1/alerts/state", json=_declare_body()).json()
        warden.check_resource_permission.return_value.authorized = False
        r = client.delete(f"/api/v1/alerts/{created['id']}")
        assert r.status_code == 403


class TestClearState:
    """The script-facing delete: POST /alerts/clear, by (script, name)."""

    def test_clear_removes_the_monitor(self, client):
        created = client.put("/api/v1/alerts/state", json=_declare_body()).json()
        r = client.post(
            "/api/v1/alerts/clear",
            json={"script_id": "script-1", "name": "severe-quakes"},
        )
        assert r.status_code == 204
        assert client.get(f"/api/v1/alerts/{created['id']}").status_code == 404

    def test_clear_is_idempotent_on_a_missing_monitor(self, client):
        # A script can unconditionally clear on a branch without first checking.
        r = client.post(
            "/api/v1/alerts/clear",
            json={"script_id": "script-1", "name": "never-declared"},
        )
        assert r.status_code == 204

    def test_clear_is_authorized_on_execute_like_declare(self, client, warden):
        # Retiring happens inside a run, so it uses the same execute grant as
        # declaring — NOT the write grant the UI delete uses.
        client.put("/api/v1/alerts/state", json=_declare_body())
        warden.check_resource_permission.reset_mock()
        client.post(
            "/api/v1/alerts/clear",
            json={"script_id": "script-1", "name": "severe-quakes"},
        )
        actions = {
            c.kwargs["action"] for c in warden.check_resource_permission.call_args_list
        }
        assert actions == {"execute"}

    def test_clear_is_forbidden_without_the_execute_grant(self, client, warden):
        client.put("/api/v1/alerts/state", json=_declare_body())
        warden.check_resource_permission.return_value.authorized = False
        r = client.post(
            "/api/v1/alerts/clear",
            json={"script_id": "script-1", "name": "severe-quakes"},
        )
        assert r.status_code == 403


class TestWhoMayChangeAMonitor:
    """A run declares and retires its monitors; a person deletes one by hand."""

    @pytest.fixture
    def run(self, store, warden, context):
        run = context.model_copy(
            update={
                "principal_type": "execution",
                "scopes": sorted(SCHEDULED_EXECUTION_SCOPES),
            }
        )
        return _client(store, warden, run)

    @pytest.fixture
    def viewer(self, store, warden, context):
        viewer = context.model_copy(
            update={"principal_id": "viewer-1", "scopes": ["read"]}
        )
        return _client(store, warden, viewer)

    def test_a_scheduled_run_declares_and_clears_state(self, run):
        assert run.put("/api/v1/alerts/state", json=_declare_body()).status_code == 200
        cleared = run.post(
            "/api/v1/alerts/clear",
            json={"script_id": "script-1", "name": "severe-quakes"},
        )
        assert cleared.status_code == 204

    def test_a_scheduled_run_cannot_delete_a_monitor(self, client, run):
        created = client.put("/api/v1/alerts/state", json=_declare_body()).json()

        response = run.delete(f"/api/v1/alerts/{created['id']}")

        assert response.status_code == 403
        assert response.json()["detail"] == "Missing required scope: write"
        assert client.get(f"/api/v1/alerts/{created['id']}").status_code == 200

    def test_a_viewer_cannot_declare_or_clear_state(self, viewer):
        declared = viewer.put("/api/v1/alerts/state", json=_declare_body())
        cleared = viewer.post(
            "/api/v1/alerts/clear",
            json={"script_id": "script-1", "name": "severe-quakes"},
        )

        assert declared.status_code == cleared.status_code == 403
        assert declared.json()["detail"] == "Missing required scope: execute"
        assert cleared.json()["detail"] == "Missing required scope: execute"

    def test_a_viewer_dismisses_an_alarm_from_their_own_feed(self, client, viewer):
        created = client.put("/api/v1/alerts/state", json=_declare_body()).json()
        assert len(viewer.get("/api/v1/alerts/feed").json()) == 1

        response = viewer.post(f"/api/v1/alerts/{created['id']}/acknowledge")

        assert response.status_code == 204
        assert viewer.get("/api/v1/alerts/feed").json() == []
