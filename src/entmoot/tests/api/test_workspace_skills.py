"""Workspace skill routes: who can write, workspace isolation, error bodies.

A real ``SkillService`` runs over an in-memory workspace store and a mocked
platform store, so a workspace's rows and the platform clash rule are exercised
end to end through HTTP; the Postgres store itself is tested in ``tests/db``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.base import BaseHTTPMiddleware

from fangorn.entmoot.api.dependencies import get_skill_service
from fangorn.entmoot.api.routes import workspace_skills
from fangorn.entmoot.application.skills import SkillService
from fangorn.entmoot.domain.interfaces.skill_store import (
    SkillAlreadyExistsError,
    SkillNotFoundError,
)
from fangorn.entmoot.domain.interfaces.workspace_skill_store import (
    WorkspaceSkillLimitError,
)
from fangorn.entmoot.domain.models.skill import Skill, SkillOrigin
from fangorn.entmoot.domain.models.workspace_skill import (
    WorkspaceSkill,
    WorkspaceSkillCreate,
)
from fangorn.entmoot.domain.revisions import RevisionConflictError
from fangorn.heartwood import RequestContext
from fangorn.warden.client import get_request_context

_NOW = datetime(2026, 11, 12, tzinfo=UTC)
_OWNER = ["read", "write", "execute", "manage", "resolve"]
_MEMBER = ["read", "write", "execute", "resolve"]
_VIEWER = ["read", "resolve"]
_BODY = {
    "name": "port-calls",
    "description": "Summarise port calls.",
    "instructions": "# Port calls\n\nGroup by port.",
}


class _MemoryWorkspaceSkillStore:
    """``IWorkspaceSkillStore`` in a dict, keyed by (workspace, name)."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], WorkspaceSkill] = {}
        self._revision = 0

    def _next(self) -> int:
        self._revision += 1
        return self._revision

    async def list_all(self, workspace_id: str) -> list[WorkspaceSkill]:
        return sorted(
            (s for (ws, _), s in self.rows.items() if ws == workspace_id),
            key=lambda s: s.name,
        )

    async def list_enabled(self, workspace_id: str) -> list[WorkspaceSkill]:
        return [s for s in await self.list_all(workspace_id) if s.enabled]

    async def get(self, workspace_id: str, name: str) -> WorkspaceSkill | None:
        return self.rows.get((workspace_id, name))

    async def create(
        self,
        workspace_id: str,
        skill: WorkspaceSkillCreate,
        *,
        actor: str | None,
        max_skills: int,
    ) -> WorkspaceSkill:
        if (workspace_id, skill.name) in self.rows:
            raise SkillAlreadyExistsError(skill.name)
        if len(await self.list_all(workspace_id)) >= max_skills:
            raise WorkspaceSkillLimitError(max_skills)
        stored = WorkspaceSkill(
            **skill.model_dump(),
            workspace_id=workspace_id,
            revision=self._next(),
            created_by=actor,
            updated_by=actor,
            created_at=_NOW,
            updated_at=_NOW,
        )
        self.rows[workspace_id, skill.name] = stored
        return stored

    async def update(
        self,
        workspace_id: str,
        name: str,
        fields: dict[str, object],
        *,
        expected_revision: int,
        actor: str | None,
    ) -> WorkspaceSkill:
        current = self.rows.get((workspace_id, name))
        if current is None:
            raise SkillNotFoundError(name)
        if current.revision != expected_revision:
            raise RevisionConflictError(expected_revision, current.revision)
        updated = current.model_copy(
            update={**fields, "revision": self._next(), "updated_by": actor}
        )
        self.rows[workspace_id, name] = updated
        return updated

    async def delete(self, workspace_id: str, name: str) -> bool:
        return self.rows.pop((workspace_id, name), None) is not None


def _platform(name: str, *, enabled: bool = True) -> Skill:
    return Skill(
        name=name,
        description=f"{name} description",
        instructions=f"{name} secret playbook",
        sdk_scopes=["spatial"],
        enabled=enabled,
        origin=SkillOrigin.BUILTIN,
        is_modified=False,
        revision=1,
        created_at=_NOW,
        updated_at=_NOW,
    )


class _InjectAuthContext(BaseHTTPMiddleware):
    def __init__(self, app, context: RequestContext):
        super().__init__(app)
        self._context = context

    async def dispatch(self, request, call_next):
        request.state.auth_context = self._context
        return await call_next(request)


@pytest.fixture
def platform() -> AsyncMock:
    skills = {
        s.name: s
        for s in [_platform("spatial-analytics"), _platform("old", enabled=False)]
    }
    store = AsyncMock()
    store.list_all = AsyncMock(
        side_effect=lambda: sorted(skills.values(), key=lambda s: s.name)
    )
    store.get = AsyncMock(side_effect=skills.get)
    store.skills = skills
    return store


@pytest.fixture
def workspace_store() -> _MemoryWorkspaceSkillStore:
    return _MemoryWorkspaceSkillStore()


@pytest.fixture
def service(platform, workspace_store) -> SkillService:
    return SkillService(
        platform,
        workspace_store=workspace_store,
        known_scopes={"spatial", "scripts"},
        description_max_chars=100,
        instructions_max_chars=200,
        workspace_skills_max=2,
    )


@pytest.fixture
def client_for(service):
    def make(scopes: list[str], workspace_id: str = "ws-a") -> TestClient:
        context = RequestContext(
            principal_id=f"user-{workspace_id}",
            workspace_id=workspace_id,
            auth_token="token",
            scopes=scopes,
        )
        app = FastAPI()
        app.include_router(workspace_skills.router, prefix="/api/v1")
        app.dependency_overrides[get_skill_service] = lambda: service
        app.dependency_overrides[get_request_context] = lambda: context
        app.add_middleware(_InjectAuthContext, context=context)
        return TestClient(app)

    return make


@pytest.fixture
def owner(client_for) -> TestClient:
    return client_for(_OWNER)


def _create(client: TestClient, **overrides: object):
    return client.post("/api/v1/skills", json={**_BODY, **overrides})


class TestWhoCanWrite:
    @pytest.mark.parametrize("scopes", [_MEMBER, _VIEWER])
    @pytest.mark.parametrize(
        ("method", "path", "body"),
        [
            ("POST", "/api/v1/skills", _BODY),
            ("PATCH", "/api/v1/skills/port-calls", {"expected_revision": 1}),
            ("DELETE", "/api/v1/skills/port-calls", None),
        ],
    )
    def test_a_non_owner_cannot_mutate(
        self, owner, client_for, workspace_store, scopes, method, path, body
    ):
        _create(owner)

        response = client_for(scopes).request(method, path, json=body)

        assert response.status_code == 403
        assert workspace_store.rows[("ws-a", "port-calls")].revision == 1

    @pytest.mark.parametrize(
        ("scopes", "can_manage"), [(_OWNER, True), (_MEMBER, False), (_VIEWER, False)]
    )
    def test_every_member_can_read_and_learns_whether_they_manage(
        self, owner, client_for, scopes, can_manage
    ):
        _create(owner)
        reader = client_for(scopes)

        listing = reader.get("/api/v1/skills")
        one = reader.get("/api/v1/skills/port-calls")

        assert listing.status_code == one.status_code == 200
        assert listing.json()["can_manage"] is can_manage
        assert one.json()["instructions"] == _BODY["instructions"]

    def test_the_writer_is_recorded(self, owner):
        created = _create(owner).json()
        updated = owner.patch(
            "/api/v1/skills/port-calls",
            json={"expected_revision": created["revision"], "enabled": False},
        ).json()

        assert created["created_by"] == created["updated_by"] == "user-ws-a"
        assert updated["enabled"] is False
        assert updated["revision"] > created["revision"]

    def test_writes_go_to_the_admin_write_log(self, owner):
        with patch.object(workspace_skills, "log_admin_write") as log:
            _create(owner)
            owner.delete("/api/v1/skills/port-calls")

        assert [c.args for c in log.call_args_list] == [
            ("workspace_skill.create", "user-ws-a"),
            ("workspace_skill.delete", "user-ws-a"),
        ]
        assert {c.kwargs["workspace_id"] for c in log.call_args_list} == {"ws-a"}


class TestListing:
    def test_enabled_platform_skills_come_first_without_their_instructions(self, owner):
        _create(owner)

        items = owner.get("/api/v1/skills").json()["items"]

        assert [(i["name"], i["source"]) for i in items] == [
            ("spatial-analytics", "platform"),
            ("port-calls", "workspace"),
        ]
        assert items[0]["instructions"] is None
        assert items[1]["instructions"] == _BODY["instructions"]

    def test_a_disabled_platform_skill_is_not_readable(self, owner):
        assert owner.get("/api/v1/skills/old").status_code == 404

    def test_a_platform_skill_is_readable_without_its_instructions(self, owner):
        body = owner.get("/api/v1/skills/spatial-analytics").json()

        assert (body["source"], body["instructions"]) == ("platform", None)

    def test_a_skill_the_platform_takes_later_is_shadowed(self, owner, platform):
        _create(owner)
        platform.skills["port-calls"] = _platform("port-calls")

        items = owner.get("/api/v1/skills").json()["items"]

        own = next(i for i in items if i["source"] == "workspace")
        assert own["shadowed"] is True
        assert owner.get("/api/v1/skills/port-calls").json()["shadowed"] is True


class TestWorkspaceIsolation:
    def test_one_workspaces_skill_is_invisible_in_another(self, owner, client_for):
        _create(owner)
        other = client_for(_OWNER, workspace_id="ws-b")

        names = [i["name"] for i in other.get("/api/v1/skills").json()["items"]]

        assert names == ["spatial-analytics"]
        assert other.get("/api/v1/skills/port-calls").status_code == 404

    def test_another_workspace_cannot_edit_or_delete_it(self, owner, client_for):
        _create(owner)
        other = client_for(_OWNER, workspace_id="ws-b")

        patched = other.patch(
            "/api/v1/skills/port-calls", json={"expected_revision": 1}
        )
        deleted = other.delete("/api/v1/skills/port-calls")

        assert patched.status_code == deleted.status_code == 404
        assert owner.get("/api/v1/skills/port-calls").status_code == 200

    def test_another_workspace_can_save_the_same_name(self, owner, client_for):
        _create(owner)

        assert _create(client_for(_OWNER, workspace_id="ws-b")).status_code == 201


class TestErrors:
    @pytest.mark.parametrize("name", ["spatial-analytics", "old"])
    def test_a_platform_name_is_taken(self, owner, name):
        response = _create(owner, name=name)

        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "SKILL_NAME_TAKEN"

    def test_a_workspace_name_is_taken(self, owner):
        _create(owner)

        response = _create(owner)

        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "SKILL_NAME_TAKEN"

    def test_the_cap_is_refused_with_its_code(self, owner):
        _create(owner, name="one")
        _create(owner, name="two")

        response = _create(owner, name="three")

        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "WORKSPACE_SKILL_LIMIT"

    @pytest.mark.parametrize(
        "overrides",
        [
            {"instructions": "x" * 201},
            {"description": "x" * 101},
            {"sdk_scopes": ["spatail"]},
            {"name": "Bad Name"},
        ],
    )
    def test_invalid_content_is_unprocessable(self, owner, workspace_store, overrides):
        assert _create(owner, **overrides).status_code == 422
        assert workspace_store.rows == {}

    def test_an_edit_over_a_limit_is_unprocessable(self, owner):
        revision = _create(owner).json()["revision"]

        response = owner.patch(
            "/api/v1/skills/port-calls",
            json={"expected_revision": revision, "instructions": "x" * 201},
        )

        assert response.status_code == 422

    def test_a_stale_revision_reports_the_current_one(self, owner):
        revision = _create(owner).json()["revision"]
        owner.patch(
            "/api/v1/skills/port-calls",
            json={"expected_revision": revision, "enabled": False},
        )

        response = owner.patch(
            "/api/v1/skills/port-calls",
            json={"expected_revision": revision, "enabled": True},
        )

        assert response.status_code == 409
        assert response.json()["detail"]["current_revision"] > revision

    @pytest.mark.parametrize("method", ["PATCH", "DELETE"])
    def test_a_platform_skill_is_not_the_workspaces_to_change(self, owner, method):
        body = {"expected_revision": 1} if method == "PATCH" else None

        response = owner.request(method, "/api/v1/skills/spatial-analytics", json=body)

        assert response.status_code == 404

    def test_an_unknown_skill_is_not_found(self, owner):
        assert owner.get("/api/v1/skills/nope").status_code == 404
