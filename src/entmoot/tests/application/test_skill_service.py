"""SkillService rules: size and scope limits, origin rules, seeding, effective set."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from fangorn.entmoot.application.skills import (
    InvalidSkillDocumentError,
    SkillService,
    UnknownSdkScopeError,
    parse_skill_document,
)
from fangorn.entmoot.domain.content_limits import ContentTooLargeError
from fangorn.entmoot.domain.interfaces.skill_store import (
    BuiltinSkillError,
    SkillNotFoundError,
)
from fangorn.entmoot.domain.models.skill import (
    BuiltinSyncReport,
    Skill,
    SkillCreate,
    SkillDefinition,
    SkillOrigin,
    SkillPatch,
)

_DOCUMENT = """---
name: sea-distance
description: Report distances at sea.
metadata:
  sdk-scopes: spatial notes
  lead-only: "true"
---
# Sea distance

Use the haversine formula.
"""


def _stored(
    name: str = "alpha",
    *,
    origin: SkillOrigin = SkillOrigin.CUSTOM,
    enabled: bool = True,
    sdk_scopes: list[str] | None = None,
) -> Skill:
    now = datetime(2026, 10, 24, tzinfo=UTC)
    return Skill(
        name=name,
        description="d",
        instructions="i",
        sdk_scopes=sdk_scopes or [],
        enabled=enabled,
        origin=origin,
        is_modified=False,
        revision=3,
        created_at=now,
        updated_at=now,
    )


@pytest.fixture
def store() -> AsyncMock:
    return AsyncMock()


@pytest.fixture
def service(store) -> SkillService:
    return SkillService(
        store,
        workspace_store=AsyncMock(list_enabled=AsyncMock(return_value=[])),
        known_scopes={"spatial", "notes"},
        description_max_chars=50,
        instructions_max_chars=100,
        workspace_skills_max=50,
    )


class TestParseSkillDocument:
    def test_reads_the_runtime_wiring_from_metadata(self):
        parsed = parse_skill_document(_DOCUMENT)
        assert parsed == SkillDefinition(
            name="sea-distance",
            description="Report distances at sea.",
            instructions="# Sea distance\n\nUse the haversine formula.",
            sdk_scopes=["spatial", "notes"],
            lead_only=True,
        )

    @pytest.mark.parametrize(
        "document",
        [
            "# no front matter\n",
            _DOCUMENT.replace('lead-only: "true"', 'lead-only: "yes"'),
            _DOCUMENT.replace("sdk-scopes: spatial notes", "sdk-scopes: [spatial]"),
            _DOCUMENT.replace("name: sea-distance", "name: [sea"),
            _DOCUMENT.replace("sdk-scopes: spatial notes", "sdk-scopes: Spatial!"),
            _DOCUMENT.split("# Sea distance")[0],
            _DOCUMENT.replace(
                'metadata:\n  sdk-scopes: spatial notes\n  lead-only: "true"',
                "metadata: [lead-only, true]",
            ),
        ],
        ids=[
            "no-front-matter",
            "bad-flag",
            "list-scopes",
            "bad-yaml",
            "bad-scope-name",
            "empty-body",
            "metadata-not-a-mapping",
        ],
    )
    def test_a_malformed_document_is_refused(self, document):
        with pytest.raises(InvalidSkillDocumentError):
            parse_skill_document(document)


class TestWrites:
    async def test_create_is_custom_and_records_the_actor(self, service, store):
        skill = SkillCreate(name="mine", description="d", instructions="i")
        await service.create(skill, actor="admin")
        store.create.assert_awaited_once_with(skill, updated_by="admin")

    @pytest.mark.parametrize(
        ("field", "size"), [("description", 51), ("instructions", 101)]
    )
    async def test_oversized_content_is_refused(self, service, store, field, size):
        skill = SkillCreate(
            name="mine", **{"description": "d", "instructions": "i", field: "x" * size}
        )
        with pytest.raises(ContentTooLargeError):
            await service.create(skill, actor="admin")
        store.create.assert_not_awaited()

    async def test_update_sends_only_what_the_patch_sets(self, service, store):
        store.get.return_value = _stored()
        await service.update(
            "alpha",
            SkillPatch(expected_revision=3, instructions="new", enabled=False),
            actor="admin",
        )
        store.update.assert_awaited_once_with(
            "alpha",
            {"instructions": "new", "enabled": False},
            expected_revision=3,
            updated_by="admin",
        )

    async def test_an_edit_over_a_limit_is_refused(self, service, store):
        store.get.return_value = _stored()
        with pytest.raises(ContentTooLargeError):
            await service.update(
                "alpha",
                SkillPatch(expected_revision=3, description="x" * 51),
                actor="a",
            )
        store.update.assert_not_awaited()

    async def test_an_unknown_scope_is_refused_on_create(self, service, store):
        """A typo'd scope would otherwise save and silently hide the skill."""
        skill = SkillCreate(
            name="mine", description="d", instructions="i", sdk_scopes=["spatail"]
        )
        with pytest.raises(UnknownSdkScopeError, match="spatail"):
            await service.create(skill, actor="admin")
        store.create.assert_not_awaited()

    async def test_an_unknown_scope_is_refused_on_update(self, service, store):
        store.get.return_value = _stored(sdk_scopes=["spatial"])
        with pytest.raises(UnknownSdkScopeError):
            await service.update(
                "alpha",
                SkillPatch(expected_revision=3, sdk_scopes=["spatial", "nope"]),
                actor="a",
            )
        store.update.assert_not_awaited()

    async def test_missing_skill_is_not_found(self, service, store):
        store.get.return_value = None
        with pytest.raises(SkillNotFoundError):
            await service.update(
                "nope", SkillPatch(expected_revision=1, enabled=False), actor="a"
            )

    async def test_a_builtin_cannot_be_deleted(self, service, store):
        store.get.return_value = _stored(origin=SkillOrigin.BUILTIN)
        with pytest.raises(BuiltinSkillError, match="disable"):
            await service.delete("alpha")
        store.delete.assert_not_awaited()

    async def test_a_custom_skill_cannot_be_reset(self, service, store):
        store.get.return_value = _stored(origin=SkillOrigin.CUSTOM)
        with pytest.raises(BuiltinSkillError, match="built-in"):
            await service.reset("alpha", expected_revision=3, actor="admin")
        store.reset.assert_not_awaited()

    async def test_reset_passes_the_callers_revision(self, service, store):
        store.get.return_value = _stored(origin=SkillOrigin.BUILTIN)
        await service.reset("alpha", expected_revision=6, actor="admin")
        store.reset.assert_awaited_once_with(
            "alpha", expected_revision=6, updated_by="admin"
        )


class TestSeeding:
    async def test_seeds_the_parsed_documents(self, service, store):
        store.seed_builtins.return_value = BuiltinSyncReport(inserted=["sea-distance"])
        report = await service.seed_builtins([_DOCUMENT])
        assert report.inserted == ["sea-distance"]
        (definitions,) = store.seed_builtins.await_args.args
        assert [d.name for d in definitions] == ["sea-distance"]

    async def test_duplicate_names_are_refused(self, service, store):
        with pytest.raises(InvalidSkillDocumentError, match="Duplicate"):
            await service.seed_builtins([_DOCUMENT, _DOCUMENT])
        store.seed_builtins.assert_not_awaited()

    async def test_an_empty_set_is_refused(self, service, store):
        """A package missing its SKILL.md files must fail startup, not run bare."""
        with pytest.raises(InvalidSkillDocumentError, match="No built-in skills"):
            await service.seed_builtins([])
        store.seed_builtins.assert_not_awaited()

    async def test_a_seed_naming_an_unknown_scope_is_refused_whole(
        self, service, store
    ):
        with pytest.raises(UnknownSdkScopeError):
            await service.seed_builtins([
                _DOCUMENT.replace("sdk-scopes: spatial notes", "sdk-scopes: spatail")
            ])
        store.seed_builtins.assert_not_awaited()

    async def test_an_oversized_seed_is_refused_whole(self, service, store):
        with pytest.raises(ContentTooLargeError):
            await service.seed_builtins([
                _DOCUMENT.replace("Use the haversine", "x" * 200)
            ])
        store.seed_builtins.assert_not_awaited()


async def test_effective_is_the_enabled_set(service, store):
    store.list_all.return_value = [_stored("a"), _stored("b", enabled=False)]
    assert [s.name for s in await service.effective("ws-1")] == ["a"]
