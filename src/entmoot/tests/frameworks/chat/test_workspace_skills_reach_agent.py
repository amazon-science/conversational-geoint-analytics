"""A saved workspace skill reaches the chat agent's AgentSkills plugin.

The real ``AgentContextService`` and ``SkillService`` run over mocked stores, so
this is the path a chat turn takes: the executor asks for the request
workspace's effective set, and the plugin it hands Strands offers the workspace
skill beside the platform set, in that workspace only.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from strands import AgentSkills

from fangorn.entmoot.application.agent_context import AgentContextService
from fangorn.entmoot.application.executors.chat.executor import ChatExecutor
from fangorn.entmoot.application.skills import SkillService
from fangorn.entmoot.domain.models.agent import AgentDefinition
from fangorn.entmoot.domain.models.execution_request import AgentExecutionRequest
from fangorn.entmoot.domain.models.skill import Skill, SkillOrigin
from fangorn.entmoot.domain.models.workspace_skill import WorkspaceSkill
from fangorn.entmoot.infrastructure.sandbox.sdk_registry import ALL_SCOPES
from fangorn.heartwood import RequestContext
from fangorn.heartwood.models import Message

_NOW = datetime(2026, 11, 12, tzinfo=UTC)
_PLAYBOOK = "# Port calls\n\nGroup arrivals by port and day."


def _platform(name: str) -> Skill:
    return Skill(
        name=name,
        description=f"{name} description",
        instructions=f"{name} instructions",
        origin=SkillOrigin.BUILTIN,
        is_modified=False,
        revision=1,
        created_at=_NOW,
        updated_at=_NOW,
    )


def _own(workspace_id: str, name: str) -> WorkspaceSkill:
    return WorkspaceSkill(
        workspace_id=workspace_id,
        name=name,
        description="Summarise port calls from AIS.",
        instructions=_PLAYBOOK,
        revision=2,
        created_at=_NOW,
        updated_at=_NOW,
    )


@pytest.fixture
def agent_context() -> AgentContextService:
    platform = AsyncMock()
    platform.list_all.return_value = [_platform("script-authoring")]
    saved = {"ws-1": [_own("ws-1", "port-calls")]}
    workspace = AsyncMock()
    workspace.list_enabled.side_effect = lambda ws: saved.get(ws, [])
    blocks = MagicMock(effective=AsyncMock(return_value=[]))
    return AgentContextService(
        SkillService(
            platform,
            workspace_store=workspace,
            known_scopes=ALL_SCOPES,
            description_max_chars=2000,
            instructions_max_chars=100_000,
            workspace_skills_max=50,
        ),
        blocks,
    )


def _request(workspace_id: str) -> AgentExecutionRequest:
    return AgentExecutionRequest(
        context=RequestContext(
            principal_id="user-1",
            workspace_id=workspace_id,
            auth_token="test-token",
            execution_id="exec-1",
        ),
        execution_id="resp-1",
        session_id="chat-1",
        agent=AgentDefinition(
            id="chat",
            name="chat",
            description="Chat agent",
            system_prompt="Test",
            model_id="test-model",
            tool_groups=[],
        ),
        messages=[Message.user("Hi", message_id="m1")],
    )


async def _offered(agent_context, workspace_id: str) -> dict[str, str]:
    """The skills, by name, the plugin handed to Strands offers."""
    gateway = AsyncMock()
    gateway.search_tools = AsyncMock(return_value=[])
    executor = ChatExecutor(
        agent_context=agent_context,
        tool_gateway=gateway,
        workspace_id=workspace_id,
        llm_model_factory=MagicMock(
            create_model=MagicMock(return_value=MagicMock(stateful=False))
        ),
    )
    with patch("fangorn.entmoot.application.executors.chat.executor.Agent") as agent:
        agent.return_value.tool_registry.registry = {}
        agent.return_value.tool_registry.dynamic_tools = {}
        await executor._create_agent(
            request=_request(workspace_id),
            model_selector="test-model",
            system_prompt="Test",
            messages=[],
            buffer=AsyncMock(),
        )
    plugins = agent.call_args.kwargs.get("plugins") or []
    (skills,) = [p for p in plugins if isinstance(p, AgentSkills)]
    return {s.name: s.instructions for s in skills.get_available_skills()}


class TestWorkspaceSkillReachesTheAgent:
    async def test_the_workspace_skill_is_offered_beside_the_platform_set(
        self, agent_context
    ):
        offered = await _offered(agent_context, "ws-1")

        assert set(offered) == {"script-authoring", "port-calls"}
        assert offered["port-calls"] == _PLAYBOOK

    async def test_another_workspace_is_not_offered_it(self, agent_context):
        offered = await _offered(agent_context, "ws-2")

        assert set(offered) == {"script-authoring"}
