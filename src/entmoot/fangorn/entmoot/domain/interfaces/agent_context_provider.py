"""Port for the platform skills and context an agent build adds for a workspace."""

from __future__ import annotations

from typing import Protocol

from fangorn.entmoot.domain.models.agent_context import AgentContext


class IAgentContextProvider(Protocol):
    """Resolves the effective agent context for one workspace."""

    async def effective(self, workspace_id: str) -> AgentContext:
        """Enabled skills, and enabled context blocks in prompt order."""
        ...


__all__ = ["IAgentContextProvider"]
