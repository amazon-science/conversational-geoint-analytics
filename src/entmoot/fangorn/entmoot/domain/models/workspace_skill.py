"""Workspace skill models.

A workspace skill is a chat skill a workspace owner saves for one workspace. It
has the same content as a platform skill and is offered beside the platform set
in every chat session in that workspace. A platform skill of the same name wins:
the workspace skill is then ``shadowed`` and not offered.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from fangorn.entmoot.domain.models.skill import (
    SdkScope,
    Skill,
    SkillCreate,
    SkillOrigin,
    SkillPatch,
)

# What a workspace sees of a platform skill: all but its instructions.
_PLATFORM_VIEW_FIELDS = frozenset(
    {*SkillCreate.model_fields, "revision", "updated_by", "created_at", "updated_at"}
    - {"instructions"}
)


class SkillSource(StrEnum):
    """Which catalogue a skill in a workspace listing comes from."""

    PLATFORM = "platform"
    """Managed by platform admins and offered in every workspace."""

    WORKSPACE = "workspace"
    """Saved by an owner of this workspace."""


class WorkspaceSkillCreate(SkillCreate):
    """Request body for saving a workspace skill."""


class WorkspaceSkillPatch(SkillPatch):
    """Request body for a partial workspace skill edit under optimistic
    concurrency."""


class WorkspaceSkill(WorkspaceSkillCreate):
    """A stored workspace skill."""

    workspace_id: str
    revision: int = Field(ge=1)
    created_by: str | None = None
    updated_by: str | None = None
    created_at: datetime
    updated_at: datetime

    def as_runtime_skill(self) -> Skill:
        """This skill as the runtime offers it, beside the platform set.

        It is ``custom`` and unmodified, so like an admin's custom skill it
        never withholds a namespace from the always-on prompt catalogue.
        """
        return Skill.model_validate({
            **self.model_dump(include={*SkillCreate.model_fields, "revision"}),
            "origin": SkillOrigin.CUSTOM,
            "is_modified": False,
            "updated_by": self.updated_by,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        })


class WorkspaceSkillView(BaseModel):
    """One skill in a workspace's listing, platform or workspace."""

    name: str
    description: str
    instructions: str | None = Field(
        description="The playbook; omitted (null) for platform skills."
    )
    sdk_scopes: list[SdkScope]
    lead_only: bool
    enabled: bool
    source: SkillSource
    shadowed: bool = Field(
        default=False,
        description="A workspace skill whose name a platform skill now holds; "
        "the platform skill is offered instead.",
    )
    revision: int
    created_by: str | None = None
    updated_by: str | None = None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of_platform(cls, skill: Skill) -> WorkspaceSkillView:
        """A platform skill as a workspace sees it: without its instructions."""
        return cls(
            **skill.model_dump(include=_PLATFORM_VIEW_FIELDS),
            instructions=None,
            source=SkillSource.PLATFORM,
        )

    @classmethod
    def of_workspace(
        cls, skill: WorkspaceSkill, *, shadowed: bool
    ) -> WorkspaceSkillView:
        """A workspace skill, with its full instructions."""
        return cls(
            **skill.model_dump(exclude={"workspace_id"}),
            source=SkillSource.WORKSPACE,
            shadowed=shadowed,
        )


class WorkspaceSkillList(BaseModel):
    """The skills a workspace's chat agent may be offered."""

    items: list[WorkspaceSkillView] = Field(
        description="Enabled platform skills, then the workspace's skills, each "
        "ordered by name."
    )
    can_manage: bool = Field(
        description="Whether the caller may create, edit and delete workspace skills."
    )


__all__ = [
    "SkillSource",
    "WorkspaceSkill",
    "WorkspaceSkillCreate",
    "WorkspaceSkillList",
    "WorkspaceSkillPatch",
    "WorkspaceSkillView",
]
