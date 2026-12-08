"""SkillService over workspace skills: the effective merge, shadowing, limits.

The stores are mocked; the Postgres store is tested in ``tests/db`` and the
routes in ``tests/api/test_workspace_skills.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from fangorn.entmoot.application.executors.chat.skills_util import (
    build_chat_skills_plugin,
    skill_scoped_namespaces,
)
from fangorn.entmoot.application.skills import SkillService, UnknownSdkScopeError
from fangorn.entmoot.domain.content_limits import ContentTooLargeError
from fangorn.entmoot.domain.interfaces.skill_store import (
    SkillAlreadyExistsError,
    SkillNotFoundError,
)
from fangorn.entmoot.domain.models.skill import Skill, SkillOrigin
from fangorn.entmoot.domain.models.workspace_skill import (
    SkillSource,
    WorkspaceSkill,
    WorkspaceSkillCreate,
    WorkspaceSkillPatch,
)

_NOW = datetime(2026, 11, 12, tzinfo=UTC)


def _platform(name: str, *, enabled: bool = True, scopes=("spatial",)) -> Skill:
    return Skill(
        name=name,
        description="d",
        instructions="i",
        sdk_scopes=list(scopes),
        enabled=enabled,
        origin=SkillOrigin.BUILTIN,
        is_modified=False,
        revision=1,
        created_at=_NOW,
        updated_at=_NOW,
    )


def _own(name: str, *, enabled: bool = True, scopes=()) -> WorkspaceSkill:
    return WorkspaceSkill(
        workspace_id="ws-1",
        name=name,
        description=f"{name} trigger",
        instructions=f"{name} playbook",
        sdk_scopes=list(scopes),
        enabled=enabled,
        revision=7,
        created_by="owner",
        updated_by="owner",
        created_at=_NOW,
        updated_at=_NOW,
    )


@pytest.fixture
def platform() -> AsyncMock:
    store = AsyncMock()
    store.list_all.return_value = []
    store.get.return_value = None
    return store


@pytest.fixture
def workspace() -> AsyncMock:
    store = AsyncMock()
    store.list_all.return_value = []
    store.list_enabled.return_value = []
    store.get.return_value = None
    return store


@pytest.fixture
def service(platform, workspace) -> SkillService:
    return SkillService(
        platform,
        workspace_store=workspace,
        known_scopes={"spatial", "scripts"},
        description_max_chars=50,
        instructions_max_chars=100,
        workspace_skills_max=3,
    )


class TestEffective:
    async def test_is_the_enabled_platform_set_then_the_workspaces(
        self, service, platform, workspace
    ):
        platform.list_all.return_value = [
            _platform("spatial-analytics"),
            _platform("off", enabled=False),
        ]
        workspace.list_enabled.return_value = [_own("port-calls")]

        effective = await service.effective("ws-1")

        assert [s.name for s in effective] == ["spatial-analytics", "port-calls"]
        workspace.list_enabled.assert_awaited_once_with("ws-1")

    async def test_the_workspace_skill_carries_its_content(self, service, workspace):
        workspace.list_enabled.return_value = [_own("port-calls", scopes=["scripts"])]

        (skill,) = await service.effective("ws-1")

        assert (skill.description, skill.instructions, skill.sdk_scopes) == (
            "port-calls trigger",
            "port-calls playbook",
            ["scripts"],
        )

    @pytest.mark.parametrize("enabled", [True, False])
    async def test_a_platform_name_shadows_the_workspace_skill(
        self, service, platform, workspace, enabled
    ):
        platform.list_all.return_value = [_platform("port-calls", enabled=enabled)]
        workspace.list_enabled.return_value = [_own("port-calls")]

        effective = await service.effective("ws-1")

        assert [s.origin for s in effective] == (
            [SkillOrigin.BUILTIN] if enabled else []
        )

    async def test_a_workspace_skill_never_withholds_a_namespace(
        self, service, workspace
    ):
        """The always-on catalogue only loses a scope to an unedited built-in,
        so a workspace skill naming ``spatial`` leaves ``spatial.*`` in the
        prompt for every chat there."""
        workspace.list_enabled.return_value = [_own("mine", scopes=["spatial"])]

        effective = await service.effective("ws-1")

        assert skill_scoped_namespaces(effective, {"spatial"}) == frozenset()
        plugin = build_chat_skills_plugin(effective, {"spatial"})
        assert plugin is not None


class TestListing:
    async def test_marks_shadowed_skills_and_hides_platform_instructions(
        self, service, platform, workspace
    ):
        platform.list_all.return_value = [
            _platform("port-calls"),
            _platform("off", enabled=False),
        ]
        workspace.list_all.return_value = [
            _own("port-calls"),
            _own("zzz", enabled=False),
        ]

        views = await service.list_for_workspace("ws-1")

        assert [(v.name, v.source, v.shadowed, v.instructions) for v in views] == [
            ("port-calls", SkillSource.PLATFORM, False, None),
            ("port-calls", SkillSource.WORKSPACE, True, "port-calls playbook"),
            ("zzz", SkillSource.WORKSPACE, False, "zzz playbook"),
        ]

    async def test_get_prefers_the_workspace_skill(self, service, platform, workspace):
        platform.get.return_value = _platform("port-calls")
        workspace.get.return_value = _own("port-calls")

        view = await service.get_for_workspace("ws-1", "port-calls")

        assert (view.source, view.shadowed) == (SkillSource.WORKSPACE, True)

    async def test_get_of_a_disabled_platform_skill_is_not_found(
        self, service, platform
    ):
        platform.get.return_value = _platform("off", enabled=False)

        with pytest.raises(SkillNotFoundError):
            await service.get_for_workspace("ws-1", "off")


class TestCreate:
    async def test_saves_under_the_cap_as_the_actor(self, service, workspace):
        skill = WorkspaceSkillCreate(name="mine", description="d", instructions="i")
        workspace.create.return_value = _own("mine")

        view = await service.create_workspace_skill("ws-1", skill, actor="owner")

        assert view.source is SkillSource.WORKSPACE
        workspace.create.assert_awaited_once_with(
            "ws-1", skill, actor="owner", max_skills=3
        )

    async def test_a_platform_name_is_refused_before_the_store(
        self, service, platform, workspace
    ):
        platform.get.return_value = _platform("spatial-analytics", enabled=False)

        with pytest.raises(SkillAlreadyExistsError):
            await service.create_workspace_skill(
                "ws-1",
                WorkspaceSkillCreate(
                    name="spatial-analytics", description="d", instructions="i"
                ),
                actor="owner",
            )
        workspace.create.assert_not_awaited()

    @pytest.mark.parametrize(
        ("fields", "error"),
        [
            ({"description": "x" * 51}, ContentTooLargeError),
            ({"instructions": "x" * 101}, ContentTooLargeError),
            ({"sdk_scopes": ["spatail"]}, UnknownSdkScopeError),
        ],
    )
    async def test_the_admin_limits_apply(self, service, workspace, fields, error):
        skill = WorkspaceSkillCreate(**{
            "name": "mine",
            "description": "d",
            "instructions": "i",
            **fields,
        })

        with pytest.raises(error):
            await service.create_workspace_skill("ws-1", skill, actor="owner")
        workspace.create.assert_not_awaited()


class TestUpdateAndDelete:
    async def test_an_edit_is_checked_against_the_merged_content(
        self, service, workspace
    ):
        workspace.get.return_value = _own("mine")

        with pytest.raises(UnknownSdkScopeError):
            await service.update_workspace_skill(
                "ws-1",
                "mine",
                WorkspaceSkillPatch(expected_revision=7, sdk_scopes=["nope"]),
                actor="owner",
            )
        workspace.update.assert_not_awaited()

    async def test_an_edit_passes_only_what_changed(self, service, workspace):
        workspace.get.return_value = _own("mine")
        workspace.update.return_value = _own("mine", enabled=False)

        await service.update_workspace_skill(
            "ws-1",
            "mine",
            WorkspaceSkillPatch(expected_revision=7, enabled=False),
            actor="owner",
        )

        workspace.update.assert_awaited_once_with(
            "ws-1", "mine", {"enabled": False}, expected_revision=7, actor="owner"
        )

    async def test_editing_a_skill_the_workspace_lacks_is_not_found(self, service):
        with pytest.raises(SkillNotFoundError):
            await service.update_workspace_skill(
                "ws-1",
                "spatial-analytics",
                WorkspaceSkillPatch(expected_revision=1),
                actor="owner",
            )

    async def test_deleting_a_skill_the_workspace_lacks_is_not_found(
        self, service, workspace
    ):
        workspace.delete.return_value = False

        with pytest.raises(SkillNotFoundError):
            await service.delete_workspace_skill("ws-1", "nope")
