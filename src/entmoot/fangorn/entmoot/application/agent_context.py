"""The platform skills and context an agent build adds for a workspace."""

from __future__ import annotations

import asyncio

from fangorn.entmoot.application.context_blocks import ContextBlockService
from fangorn.entmoot.application.skills import SkillService
from fangorn.entmoot.domain.models.agent_context import AgentContext


class AgentContextService:
    """Resolves the effective skills and context blocks for one workspace."""

    def __init__(
        self, skills: SkillService, context_blocks: ContextBlockService
    ) -> None:
        self._skills = skills
        self._context_blocks = context_blocks

    async def effective(self, workspace_id: str) -> AgentContext:
        """Enabled skills, and enabled context blocks in prompt order."""
        skills, context_blocks = await asyncio.gather(
            self._skills.effective(workspace_id),
            self._context_blocks.effective(workspace_id),
        )
        return AgentContext(
            skills=tuple(skills),
            context_blocks=tuple(context_blocks),
        )


__all__ = ["AgentContextService"]
