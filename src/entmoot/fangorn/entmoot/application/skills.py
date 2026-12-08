"""Platform skill management.

Owns the rules the store does not: size limits, that every SDK scope names a
real sandbox namespace, that built-ins can be edited and reset but not deleted
(and custom skills deleted but not reset), parsing the shipped SKILL.md
documents, and which skills are effective for a workspace.

It also manages the skills a workspace's owners save for that workspace: the
same size and scope rules, a per-workspace cap, and that a workspace skill never
takes a platform skill's name. A platform skill added later under a workspace
skill's name wins; the workspace skill is then listed as shadowed.

The built-ins ship in this package as ``skills/<name>/SKILL.md`` and are seeded
when Entmoot starts, so a rollout carries its skill text with its code.

A SKILL.md document is an Agent Skills file: YAML front-matter (``name``,
``description``, optional ``metadata``) over a markdown body, which becomes the
instructions. Runtime wiring rides in ``metadata`` as strings: ``sdk-scopes``
(space-separated, required so a malformed ``metadata`` block cannot pass as
empty) and ``lead-only`` (``"true"``/``"false"``, default false).
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection
from pathlib import Path

import yaml
from pydantic import ValidationError
from strands import Skill as AgentSkill

from fangorn.entmoot.domain.content_limits import check_size
from fangorn.entmoot.domain.interfaces.skill_store import (
    BuiltinSkillError,
    ISkillStore,
    SkillAlreadyExistsError,
    SkillNotFoundError,
)
from fangorn.entmoot.domain.interfaces.workspace_skill_store import IWorkspaceSkillStore
from fangorn.entmoot.domain.models.skill import (
    BuiltinSyncReport,
    Skill,
    SkillContent,
    SkillCreate,
    SkillDefinition,
    SkillOrigin,
    SkillPatch,
)
from fangorn.entmoot.domain.models.workspace_skill import (
    WorkspaceSkill,
    WorkspaceSkillCreate,
    WorkspaceSkillPatch,
    WorkspaceSkillView,
)
from fangorn.heartwood.logging import logger

BUILTIN_SKILLS_DIR = Path(__file__).resolve().parents[1] / "skills"


class InvalidSkillDocumentError(ValueError):
    """A shipped SKILL.md document is malformed."""


class UnknownSdkScopeError(ValueError):
    """A skill names an SDK scope that is not a sandbox namespace."""


def shipped_skill_documents() -> list[str]:
    """The built-in SKILL.md documents this Entmoot ships, by directory name."""
    return [path.read_text() for path in sorted(BUILTIN_SKILLS_DIR.glob("*/SKILL.md"))]


def parse_skill_document(document: str) -> SkillDefinition:
    """Parse one SKILL.md document into a definition.

    Raises:
        InvalidSkillDocumentError: If the document or its metadata is malformed.
    """
    try:
        parsed = AgentSkill.from_content(document, strict=True)
    except (ValueError, yaml.YAMLError) as e:
        raise InvalidSkillDocumentError(str(e)) from e
    if "sdk-scopes" not in parsed.metadata:
        raise InvalidSkillDocumentError(
            f"{parsed.name}: metadata must be a mapping that sets sdk-scopes"
        )
    scopes = parsed.metadata["sdk-scopes"]
    if not isinstance(scopes, str):
        raise InvalidSkillDocumentError(
            f"{parsed.name}: sdk-scopes must be a space-separated string"
        )
    lead_only = str(parsed.metadata.get("lead-only", "false")).lower()
    if lead_only not in {"true", "false"}:
        raise InvalidSkillDocumentError(
            f"{parsed.name}: lead-only must be true or false"
        )
    try:
        return SkillDefinition(
            name=parsed.name,
            description=parsed.description.strip(),
            instructions=parsed.instructions.strip(),
            sdk_scopes=scopes.split(),
            lead_only=lead_only == "true",
        )
    except ValidationError as e:
        raise InvalidSkillDocumentError(f"{parsed.name}: {e}") from e


class SkillService:
    """Manages platform skills over an ``ISkillStore``, and workspace skills
    over an ``IWorkspaceSkillStore``."""

    def __init__(
        self,
        store: ISkillStore,
        *,
        workspace_store: IWorkspaceSkillStore,
        known_scopes: Collection[str],
        description_max_chars: int,
        instructions_max_chars: int,
        workspace_skills_max: int,
    ) -> None:
        """Initialize the service.

        Args:
            store: Platform skill persistence.
            workspace_store: Workspace skill persistence.
            known_scopes: The sandbox SDK namespaces a skill may name.
            description_max_chars: Cap on a skill's description.
            instructions_max_chars: Cap on a skill's instructions.
            workspace_skills_max: Cap on the skills one workspace can save.
        """
        self._store = store
        self._workspace_store = workspace_store
        self._workspace_skills_max = workspace_skills_max
        self._known_scopes = frozenset(known_scopes)
        self._description_max_chars = description_max_chars
        self._instructions_max_chars = instructions_max_chars

    async def list_all(self) -> list[Skill]:
        """Every skill, enabled or not."""
        return await self._store.list_all()

    async def get(self, name: str) -> Skill:
        """One skill.

        Raises:
            SkillNotFoundError: If no such skill exists.
        """
        skill = await self._store.get(name)
        if skill is None:
            raise SkillNotFoundError(name)
        return skill

    async def effective(self, workspace_id: str) -> list[Skill]:
        """The skills the agent is offered in ``workspace_id``.

        The enabled platform skills, then the workspace's enabled skills whose
        names no platform skill holds (enabled or not: a platform name is never
        a workspace's to fill).
        """
        platform, workspace = await asyncio.gather(
            self._store.list_all(), self._workspace_store.list_enabled(workspace_id)
        )
        taken = {skill.name for skill in platform}
        return [skill for skill in platform if skill.enabled] + [
            skill.as_runtime_skill() for skill in workspace if skill.name not in taken
        ]

    async def list_for_workspace(self, workspace_id: str) -> list[WorkspaceSkillView]:
        """The enabled platform skills, then every workspace skill, by name."""
        platform, workspace = await asyncio.gather(
            self._store.list_all(), self._workspace_store.list_all(workspace_id)
        )
        taken = {skill.name for skill in platform}
        return [
            WorkspaceSkillView.of_platform(skill) for skill in platform if skill.enabled
        ] + [
            WorkspaceSkillView.of_workspace(skill, shadowed=skill.name in taken)
            for skill in workspace
        ]

    async def get_for_workspace(
        self, workspace_id: str, name: str
    ) -> WorkspaceSkillView:
        """A workspace skill, else an enabled platform skill.

        Raises:
            SkillNotFoundError: If neither exists.
        """
        own, platform = await asyncio.gather(
            self._workspace_store.get(workspace_id, name), self._store.get(name)
        )
        if own is not None:
            return WorkspaceSkillView.of_workspace(own, shadowed=platform is not None)
        if platform is not None and platform.enabled:
            return WorkspaceSkillView.of_platform(platform)
        raise SkillNotFoundError(name)

    async def create_workspace_skill(
        self, workspace_id: str, skill: WorkspaceSkillCreate, *, actor: str | None
    ) -> WorkspaceSkillView:
        """Save a skill for one workspace.

        Raises:
            SkillAlreadyExistsError: If a platform skill (enabled or not) or a
                skill of this workspace has the name.
            WorkspaceSkillLimitError: If the workspace is at its cap.
            ContentTooLargeError: If the content exceeds a size limit.
            UnknownSdkScopeError: If a scope is not a sandbox namespace.
        """
        self._check(skill)
        if await self._store.get(skill.name) is not None:
            raise SkillAlreadyExistsError(f"{skill.name} is a platform skill")
        created = await self._workspace_store.create(
            workspace_id, skill, actor=actor, max_skills=self._workspace_skills_max
        )
        return WorkspaceSkillView.of_workspace(created, shadowed=False)

    async def update_workspace_skill(
        self,
        workspace_id: str,
        name: str,
        patch: WorkspaceSkillPatch,
        *,
        actor: str | None,
    ) -> WorkspaceSkillView:
        """Apply a partial edit to one of the workspace's skills.

        Raises:
            SkillNotFoundError: If the workspace has no such skill (a platform
                skill is not the workspace's to edit).
            RevisionConflictError: If ``patch.expected_revision`` is stale.
            ContentTooLargeError: If the content exceeds a size limit.
            UnknownSdkScopeError: If a scope is not a sandbox namespace.
        """
        current = await self._own(workspace_id, name)
        fields: dict[str, object] = patch.content_changes()
        self._check(
            SkillContent.model_validate(
                current.model_dump(include=set(SkillContent.model_fields))
            ).model_copy(update=fields)
        )
        if patch.enabled is not None:
            fields["enabled"] = patch.enabled
        updated, platform = await asyncio.gather(
            self._workspace_store.update(
                workspace_id,
                name,
                fields,
                expected_revision=patch.expected_revision,
                actor=actor,
            ),
            self._store.get(name),
        )
        return WorkspaceSkillView.of_workspace(updated, shadowed=platform is not None)

    async def delete_workspace_skill(self, workspace_id: str, name: str) -> None:
        """Delete one of the workspace's skills.

        Raises:
            SkillNotFoundError: If the workspace has no such skill.
        """
        if not await self._workspace_store.delete(workspace_id, name):
            raise SkillNotFoundError(name)

    async def _own(self, workspace_id: str, name: str) -> WorkspaceSkill:
        skill = await self._workspace_store.get(workspace_id, name)
        if skill is None:
            raise SkillNotFoundError(name)
        return skill

    async def create(self, skill: SkillCreate, *, actor: str | None) -> Skill:
        """Create a custom skill.

        Raises:
            SkillAlreadyExistsError: If the name is taken, built-in names included.
            ContentTooLargeError: If the content exceeds a size limit.
            UnknownSdkScopeError: If a scope is not a sandbox namespace.
        """
        self._check(skill)
        return await self._store.create(skill, updated_by=actor)

    async def update(self, name: str, patch: SkillPatch, *, actor: str | None) -> Skill:
        """Apply a partial edit.

        Raises:
            SkillNotFoundError: If no such skill exists.
            RevisionConflictError: If ``patch.expected_revision`` is stale.
            ContentTooLargeError: If the content exceeds a size limit.
            UnknownSdkScopeError: If a scope is not a sandbox namespace.
        """
        current = await self.get(name)
        fields: dict[str, object] = patch.content_changes()
        self._check(current.content().model_copy(update=fields))
        if patch.enabled is not None:
            fields["enabled"] = patch.enabled
        return await self._store.update(
            name, fields, expected_revision=patch.expected_revision, updated_by=actor
        )

    async def reset(
        self, name: str, *, expected_revision: int, actor: str | None
    ) -> Skill:
        """Restore a built-in to its seeded content.

        Raises:
            SkillNotFoundError: If no such skill exists.
            BuiltinSkillError: If the skill is custom.
            RevisionConflictError: If ``expected_revision`` is stale.
        """
        if (await self.get(name)).origin is SkillOrigin.CUSTOM:
            raise BuiltinSkillError(f"Only a built-in skill can be reset: {name}")
        return await self._store.reset(
            name, expected_revision=expected_revision, updated_by=actor
        )

    async def delete(self, name: str) -> None:
        """Delete a custom skill.

        Raises:
            SkillNotFoundError: If no such skill exists.
            BuiltinSkillError: If the skill is a built-in (disable it instead).
        """
        if (await self.get(name)).origin is SkillOrigin.BUILTIN:
            raise BuiltinSkillError(
                f"Built-in skill {name} cannot be deleted; disable it instead"
            )
        if not await self._store.delete(name):
            raise SkillNotFoundError(name)

    async def seed_builtins(self, documents: list[str]) -> BuiltinSyncReport:
        """Converge the stored built-ins on the shipped SKILL.md documents.

        Raises:
            InvalidSkillDocumentError: If the set is empty, a document is
                malformed, or two share a name.
            ContentTooLargeError: If a shipped skill exceeds a size limit.
            UnknownSdkScopeError: If a shipped skill names an unknown scope.
        """
        if not documents:
            raise InvalidSkillDocumentError(
                f"No built-in skills found in {BUILTIN_SKILLS_DIR}"
            )
        definitions = [parse_skill_document(document) for document in documents]
        names = [definition.name for definition in definitions]
        if len(set(names)) != len(names):
            raise InvalidSkillDocumentError(
                f"Duplicate built-in skill names: {sorted(names)}"
            )
        for definition in definitions:
            self._check(definition)
        report = await self._store.seed_builtins(definitions)
        logger.info("Built-in skills seeded", **report.model_dump())
        return report

    def _check(self, content: SkillContent) -> None:
        check_size(
            "Skill description", content.description, self._description_max_chars
        )
        check_size(
            "Skill instructions", content.instructions, self._instructions_max_chars
        )
        unknown = sorted(set(content.sdk_scopes) - self._known_scopes)
        if unknown:
            raise UnknownSdkScopeError(
                f"Unknown SDK scopes {unknown}; known: {sorted(self._known_scopes)}"
            )


__all__ = [
    "BUILTIN_SKILLS_DIR",
    "InvalidSkillDocumentError",
    "SkillService",
    "UnknownSdkScopeError",
    "parse_skill_document",
    "shipped_skill_documents",
]
