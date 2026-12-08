"""Builtin agent definitions — the single source of truth.

A builtin agent is framework configuration, not user data: it is constructed
inline rather than stored in the agent registry, so it is always available
with zero setup. `agent_id="chat"` is the interactive front door.

Both the execution path (which agent to run) and the listing path (GET
/agents, OpenAPI examples) consume this module so the two never drift.
"""

from fangorn.entmoot.application.executors.chat import render_chat_system_prompt
from fangorn.entmoot.domain.models.agent import (
    AgentDefinition,
    ExecutionMode,
    ToolGroup,
)

# Execution modes that resolve to an inline builtin agent instead of a
BUILTIN_AGENT_MODES = frozenset({
    ExecutionMode.CHAT.value,
})


def build_builtin_agent(
    agent_id: str, system_prompt: str | None = None
) -> AgentDefinition:
    """Build an inline AgentDefinition for a builtin execution mode.

    Only agent-like modes (currently just chat) are valid here. SCRIPT has its
    own job type and should not be submitted as an agent_id value.

    Args:
        agent_id: The builtin mode.
        system_prompt: The rendered base prompt in force (an admin override);
            the shipped prompt when ``None``.
    """
    mode = ExecutionMode(agent_id)

    if mode == ExecutionMode.CHAT:
        if system_prompt is None:
            system_prompt = render_chat_system_prompt()
        # Chat is code-native: it discovers and reaches every registered server
        # at runtime through the sandbox SDK (``catalog.search`` → ``tools.call``),
        # so no per-server list is maintained here. There is deliberately NO
        # allow-list — a new roots server is reachable the moment it registers
        # with Xylem (the roots-geospatial-stac gap was caused by exactly such a list going
        tool_groups: list[ToolGroup] = []
    else:
        system_prompt = (
            "You are a geospatial intelligence analyst assistant. "
            "Use the available tools to answer questions, retrieve data, "
            "and perform analysis as requested."
        )
        tool_groups = []

    return AgentDefinition(
        id=agent_id,
        name=agent_id.capitalize(),
        description=f"Builtin {agent_id} execution mode",
        system_prompt=system_prompt,
        execution_mode=mode,
        tool_groups=tool_groups,
    )
