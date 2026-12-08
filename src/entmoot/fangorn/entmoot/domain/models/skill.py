"""Agent skill models.

A skill is an on-demand playbook the chat agent loads by name: only its
``name`` and ``description`` sit in the system prompt, and ``instructions`` load
when the agent activates it. The runtime decides which to offer from
``sdk_scopes`` and ``lead_only``.

A built-in skill ships as a SKILL.md document in the Entmoot package and is
seeded when Entmoot starts; its row keeps that seeded definition, so ``reset`` restores it and "has an admin
changed this built-in" is one ``SkillContent`` equality.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, Field

SKILL_NAME_PATTERN = r"^[a-z0-9]+(-[a-z0-9]+)*$"
SDK_SCOPE_PATTERN = r"^[a-z][a-z0-9_]*$"

SkillName = Annotated[str, Field(pattern=SKILL_NAME_PATTERN, max_length=64)]
SdkScope = Annotated[str, Field(pattern=SDK_SCOPE_PATTERN, max_length=64)]


class SkillOrigin(StrEnum):
    """Where a skill came from."""

    BUILTIN = "builtin"
    """Shipped with Entmoot as a SKILL.md document and seeded at startup."""

    CUSTOM = "custom"
    """Authored by a platform admin."""


class SkillContent(BaseModel):
    """The editable definition of a skill."""

    description: str = Field(
        min_length=1,
        description="Activation trigger shown in every system prompt.",
    )
    instructions: str = Field(
        min_length=1,
        description="Markdown playbook loaded when the agent activates the skill.",
    )
    sdk_scopes: list[SdkScope] = Field(
        default_factory=list,
        description=(
            "Sandbox SDK namespaces the playbook teaches. The skill is offered "
            "only when every one is available in the session."
        ),
    )
    lead_only: bool = Field(
        default=False, description="Withhold the skill from spawned workers."
    )


class SkillDefinition(SkillContent):
    """A named skill definition, as seeded or submitted by an admin."""

    name: SkillName

    def content(self) -> SkillContent:
        """Return just the editable definition, without the name."""
        return SkillContent.model_validate(
            self.model_dump(include=set(SkillContent.model_fields))
        )


class SkillCreate(SkillDefinition):
    """Request body for creating a custom skill."""

    enabled: bool = True


class Skill(SkillCreate):
    """A stored skill."""

    origin: SkillOrigin
    is_modified: bool = Field(
        description="A built-in whose content differs from its seeded version."
    )
    revision: int = Field(ge=1)
    updated_by: str | None = None
    created_at: datetime
    updated_at: datetime


class SkillPatch(BaseModel):
    """Request body for a partial skill update under optimistic concurrency."""

    expected_revision: int = Field(
        ge=1, description="The revision the edit was based on; a mismatch is a 409."
    )
    description: str | None = Field(default=None, min_length=1)
    instructions: str | None = Field(default=None, min_length=1)
    sdk_scopes: list[SdkScope] | None = None
    lead_only: bool | None = None
    enabled: bool | None = None

    def content_changes(self) -> dict[str, object]:
        """The content fields this patch sets (``enabled`` is not content)."""
        return self.model_dump(
            include=set(SkillContent.model_fields), exclude_none=True
        )


class SkillReset(BaseModel):
    """Request body for restoring a built-in to its seeded version."""

    expected_revision: int = Field(
        ge=1, description="The revision the reset was based on; a mismatch is a 409."
    )


class BuiltinSyncReport(BaseModel):
    """What a built-in seed changed, by skill name."""

    inserted: list[str] = Field(default_factory=list)
    refreshed: list[str] = Field(default_factory=list)
    rebased: list[str] = Field(
        default_factory=list,
        description="Admin-edited, so the edit is kept; reset now restores the "
        "new seeded version.",
    )
    pruned: list[str] = Field(default_factory=list)
    orphaned: list[str] = Field(
        default_factory=list,
        description="No longer seeded but admin-edited, so kept as custom.",
    )
    shadowed: list[str] = Field(
        default_factory=list,
        description="Seeded names a custom skill already holds; custom wins.",
    )


__all__ = [
    "SDK_SCOPE_PATTERN",
    "SKILL_NAME_PATTERN",
    "BuiltinSyncReport",
    "Skill",
    "SkillContent",
    "SkillCreate",
    "SkillDefinition",
    "SkillOrigin",
    "SkillPatch",
    "SkillReset",
]
