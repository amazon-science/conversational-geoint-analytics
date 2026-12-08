"""The platform-managed skills and context an agent build adds for a workspace."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from fangorn.entmoot.domain.models.context_block import ContextBlockContent
from fangorn.entmoot.domain.models.skill import Skill


class AgentContext(BaseModel):
    """Effective skills, and context blocks already in prompt order."""

    model_config = ConfigDict(frozen=True)

    skills: tuple[Skill, ...] = ()
    context_blocks: tuple[ContextBlockContent, ...] = ()


__all__ = ["AgentContext"]
