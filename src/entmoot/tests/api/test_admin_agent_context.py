"""Skill, context block and base prompt admin routes: auth gate and error mapping.

The services are mocked; their rules are tested in ``tests/application``. Pinned
here: only platform admins reach any of these routes, and each domain error
reaches the caller as the documented status.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.base import BaseHTTPMiddleware

from fangorn.entmoot.api.dependencies import (
    get_context_block_service,
    get_skill_service,
    get_system_prompt_service,
)
from fangorn.entmoot.api.routes import (
    admin_context_blocks,
    admin_skills,
    admin_system_prompt,
)
from fangorn.entmoot.application.skills import UnknownSdkScopeError
from fangorn.entmoot.application.system_prompt import InvalidPromptTemplateError
from fangorn.entmoot.domain.content_limits import ContentTooLargeError
from fangorn.entmoot.domain.interfaces.context_block_store import (
    ContextBlockNotFoundError,
)
from fangorn.entmoot.domain.interfaces.skill_store import (
    BuiltinSkillError,
    SkillAlreadyExistsError,
    SkillNotFoundError,
)
from fangorn.entmoot.domain.models.context_block import ContextBlock
from fangorn.entmoot.domain.models.skill import Skill, SkillOrigin
from fangorn.entmoot.domain.models.system_prompt import SystemPrompt
from fangorn.entmoot.domain.revisions import RevisionConflictError
from fangorn.heartwood import PlatformRole, RequestContext
from fangorn.warden.client import get_request_context

_NOW = datetime(2026, 10, 24, tzinfo=UTC)
_SKILL = Skill(
    name="sea-distance",
    description="d",
    instructions="i",
    origin=SkillOrigin.CUSTOM,
    is_modified=False,
    revision=1,
    created_at=_NOW,
    updated_at=_NOW,
)
_BLOCK = ContextBlock(
    id="7f1c0a52-3c3e-4d55-9b44-1b5f4b0c2d10",
    title="Units",
    body="Use nautical miles.",
    revision=1,
    created_at=_NOW,
    updated_at=_NOW,
)
_PROMPT = SystemPrompt(
    agent_id="chat", template="t", shipped_template="t", is_modified=False, revision=0
)

_ADMIN_ROUTES = [
    ("GET", "/api/v1/admin/skills", None),
    (
        "POST",
        "/api/v1/admin/skills",
        {"name": "x", "description": "d", "instructions": "i"},
    ),
    ("PATCH", "/api/v1/admin/skills/x", {"expected_revision": 1, "enabled": False}),
    ("POST", "/api/v1/admin/skills/x/reset", {"expected_revision": 1}),
    ("DELETE", "/api/v1/admin/skills/x", None),
    ("GET", "/api/v1/admin/context-blocks", None),
    ("POST", "/api/v1/admin/context-blocks", {"title": "t", "body": "b"}),
    ("PATCH", f"/api/v1/admin/context-blocks/{_BLOCK.id}", {"expected_revision": 1}),
    ("DELETE", f"/api/v1/admin/context-blocks/{_BLOCK.id}", None),
    ("GET", "/api/v1/admin/system-prompt", None),
    ("PUT", "/api/v1/admin/system-prompt", {"expected_revision": 0, "template": "t"}),
    ("POST", "/api/v1/admin/system-prompt/reset", {"expected_revision": 1}),
]


class _InjectAuthContext(BaseHTTPMiddleware):
    def __init__(self, app, context: RequestContext):
        super().__init__(app)
        self._context = context

    async def dispatch(self, request, call_next):
        request.state.auth_context = self._context
        return await call_next(request)


def _context(*, admin: bool) -> RequestContext:
    return RequestContext(
        principal_id="user-1",
        workspace_id="ws-1",
        auth_token="token",
        scopes=["read", "write"],
        platform_role=PlatformRole.ADMIN if admin else PlatformRole.NONE,
    )


def _service(returns: object, *methods: str) -> MagicMock:
    service = MagicMock()
    for method in methods:
        setattr(service, method, AsyncMock(return_value=returns))
    return service


@pytest.fixture
def skills() -> MagicMock:
    service = _service(_SKILL, "create", "update", "reset", "delete")
    service.list_all = AsyncMock(return_value=[_SKILL])
    return service


@pytest.fixture
def blocks() -> MagicMock:
    service = _service(_BLOCK, "create", "update", "delete")
    service.list_all = AsyncMock(return_value=[_BLOCK])
    return service


@pytest.fixture
def prompt() -> MagicMock:
    return _service(_PROMPT, "get", "update", "reset")


def _client(context, skills, blocks, prompt) -> TestClient:
    app = FastAPI()
    for module in (admin_skills, admin_context_blocks, admin_system_prompt):
        app.include_router(module.router, prefix="/api/v1")
    app.dependency_overrides[get_skill_service] = lambda: skills
    app.dependency_overrides[get_context_block_service] = lambda: blocks
    app.dependency_overrides[get_system_prompt_service] = lambda: prompt
    app.dependency_overrides[get_request_context] = lambda: context
    app.add_middleware(_InjectAuthContext, context=context)
    return TestClient(app)


@pytest.fixture
def admin(skills, blocks, prompt) -> TestClient:
    return _client(_context(admin=True), skills, blocks, prompt)


@pytest.fixture
def member(skills, blocks, prompt) -> TestClient:
    return _client(_context(admin=False), skills, blocks, prompt)


@pytest.mark.parametrize(("method", "path", "body"), _ADMIN_ROUTES)
def test_every_route_is_platform_admin_only(member, method, path, body):
    assert member.request(method, path, json=body).status_code == 403


class TestSkillRoutes:
    def test_create_records_the_admin_as_actor(self, admin, skills):
        response = admin.post(
            "/api/v1/admin/skills",
            json={"name": "sea-distance", "description": "d", "instructions": "i"},
        )
        assert response.status_code == 201
        assert skills.create.await_args.kwargs == {"actor": "user-1"}

    def test_builtins_cannot_be_seeded_over_http(self, admin):
        """Entmoot seeds the built-ins it ships at startup; no route replaces them."""
        response = admin.put("/api/v1/admin/skills/builtins", json={"documents": []})
        assert response.status_code == 405

    def test_a_non_slug_name_is_rejected_before_the_service(self, admin, skills):
        response = admin.post(
            "/api/v1/admin/skills",
            json={"name": "Bad Name", "description": "d", "instructions": "i"},
        )
        assert response.status_code == 422
        skills.create.assert_not_awaited()

    @pytest.mark.parametrize(
        ("error", "status"),
        [
            (SkillNotFoundError("x"), 404),
            (SkillAlreadyExistsError("x"), 409),
            (BuiltinSkillError("disable it instead"), 409),
            (ContentTooLargeError("too big"), 422),
            (UnknownSdkScopeError("spatail"), 422),
        ],
    )
    def test_domain_errors_map_to_http(self, admin, skills, error, status):
        skills.delete.side_effect = error
        assert admin.delete("/api/v1/admin/skills/x").status_code == status

    def test_a_stale_revision_reports_the_current_one(self, admin, skills):
        skills.update.side_effect = RevisionConflictError(expected=1, actual=4)
        response = admin.patch(
            "/api/v1/admin/skills/x", json={"expected_revision": 1, "enabled": False}
        )
        assert response.status_code == 409
        assert response.json()["detail"]["current_revision"] == 4

    def test_reset_passes_the_callers_revision(self, admin, skills):
        response = admin.post(
            "/api/v1/admin/skills/x/reset", json={"expected_revision": 5}
        )
        assert response.status_code == 200
        assert skills.reset.await_args.kwargs["expected_revision"] == 5


class TestContextBlockRoutes:
    def test_over_budget_is_unprocessable(self, admin, blocks):
        blocks.create.side_effect = ContentTooLargeError("over budget")
        response = admin.post(
            "/api/v1/admin/context-blocks", json={"title": "t", "body": "b"}
        )
        assert response.status_code == 422

    def test_missing_block_is_not_found(self, admin, blocks):
        blocks.delete.side_effect = ContextBlockNotFoundError(_BLOCK.id)
        response = admin.delete(f"/api/v1/admin/context-blocks/{_BLOCK.id}")
        assert response.status_code == 404

    def test_a_malformed_id_is_rejected_at_the_boundary(self, admin, blocks):
        assert admin.delete("/api/v1/admin/context-blocks/nope").status_code == 422
        blocks.delete.assert_not_awaited()

    def test_an_out_of_range_position_is_unprocessable(self, admin, blocks):
        response = admin.post(
            "/api/v1/admin/context-blocks",
            json={"title": "t", "body": "b", "position": 9_999_999_999},
        )
        assert response.status_code == 422
        blocks.create.assert_not_awaited()


class TestSystemPromptRoutes:
    def test_get_returns_the_effective_template(self, admin):
        response = admin.get("/api/v1/admin/system-prompt")
        assert response.status_code == 200
        assert response.json()["revision"] == 0

    def test_a_template_that_cannot_render_is_unprocessable(self, admin, prompt):
        prompt.update.side_effect = InvalidPromptTemplateError(
            "'curent_date' is undefined"
        )
        response = admin.put(
            "/api/v1/admin/system-prompt",
            json={"expected_revision": 0, "template": "{{ curent_date }}"},
        )
        assert response.status_code == 422
        assert "curent_date" in response.json()["detail"]

    def test_a_stale_save_conflicts(self, admin, prompt):
        prompt.update.side_effect = RevisionConflictError(expected=0, actual=1)
        response = admin.put(
            "/api/v1/admin/system-prompt",
            json={"expected_revision": 0, "template": "t"},
        )
        assert response.status_code == 409

    def test_reset_needs_an_override_revision(self, admin, prompt):
        response = admin.post(
            "/api/v1/admin/system-prompt/reset", json={"expected_revision": 0}
        )
        assert response.status_code == 422
        prompt.reset.assert_not_awaited()


class TestAdminWritesAreAttributed:
    """Each write changes every workspace's chats, and a delete or reset leaves
    no row behind, so the route logs who did what, once."""

    @pytest.mark.parametrize(
        ("method", "path", "body", "write", "subject"),
        [
            (
                "POST",
                "/api/v1/admin/skills",
                {"name": "sea-distance", "description": "d", "instructions": "i"},
                "skill.create",
                {"name": "sea-distance", "revision": 1},
            ),
            (
                "PATCH",
                "/api/v1/admin/skills/x",
                {"expected_revision": 1, "enabled": False},
                "skill.update",
                {"name": "x", "revision": 1},
            ),
            (
                "POST",
                "/api/v1/admin/skills/x/reset",
                {"expected_revision": 1},
                "skill.reset",
                {"name": "x", "revision": 1},
            ),
            ("DELETE", "/api/v1/admin/skills/x", None, "skill.delete", {"name": "x"}),
            (
                "POST",
                "/api/v1/admin/context-blocks",
                {"title": "t", "body": "b"},
                "context_block.create",
                {"block_id": _BLOCK.id, "revision": 1},
            ),
            (
                "PATCH",
                f"/api/v1/admin/context-blocks/{_BLOCK.id}",
                {"expected_revision": 1},
                "context_block.update",
                {"block_id": _BLOCK.id, "revision": 1},
            ),
            (
                "DELETE",
                f"/api/v1/admin/context-blocks/{_BLOCK.id}",
                None,
                "context_block.delete",
                {"block_id": _BLOCK.id},
            ),
            (
                "PUT",
                "/api/v1/admin/system-prompt",
                {"expected_revision": 0, "template": "t"},
                "system_prompt.update",
                {"revision": 0},
            ),
            (
                "POST",
                "/api/v1/admin/system-prompt/reset",
                {"expected_revision": 3},
                "system_prompt.reset",
                {"reset_revision": 3},
            ),
        ],
    )
    def test_a_write_is_logged_once_with_its_actor(
        self, admin, method, path, body, write, subject
    ):
        with patch("fangorn.entmoot.api.admin_errors.logger") as logger:
            response = admin.request(method, path, json=body)
        assert response.status_code < 300, response.text
        logger.info.assert_called_once_with(
            "Admin write", write=write, principal_id="user-1", **subject
        )

    def test_a_conflict_is_logged_with_its_actor(self, admin, prompt):
        prompt.reset.side_effect = RevisionConflictError(expected=3, actual=5)
        with patch("fangorn.entmoot.api.admin_errors.logger") as logger:
            response = admin.post(
                "/api/v1/admin/system-prompt/reset", json={"expected_revision": 3}
            )
        assert response.status_code == 409
        logger.warning.assert_called_once_with(
            "Admin write conflicted",
            write="system_prompt.reset",
            principal_id="user-1",
            expected_revision=3,
            actual_revision=5,
        )
        logger.info.assert_not_called()
