"""Invocation service — agent lookup and validation helpers.

Used by the execution routes to validate agent IDs and load definitions.
Actual execution is dispatched via the Valkey job stream to workers.
"""

from fangorn.entmoot.api.dependencies import AppDependencies
from fangorn.entmoot.domain.models.agent import AgentDefinition

# Built-in agent ids that validate without a registry lookup. Chat is
# dispatched via BUILTIN_AGENT_MODES in the execute route, not here.
BUILTIN_AGENTS = frozenset({"default"})


class InvocationService:
    """Service for agent invocation helpers.

    Provides agent lookup and validation for the API layer. Actual
    execution is handled by workers.
    """

    def __init__(self, deps: AppDependencies):
        self._deps = deps

    async def load_agent(
        self, agent_id: str, workspace_id: str | None = None
    ) -> AgentDefinition | None:
        """Load agent definition from registry."""
        if self._deps.agent_store:
            return await self._deps.agent_store.get(agent_id, workspace_id=workspace_id)
        return None

    def is_valid_agent(self, agent_id: str, agent_def: AgentDefinition | None) -> bool:
        """Check if agent is valid (exists in registry or is built-in)."""
        return agent_def is not None or agent_id in BUILTIN_AGENTS
