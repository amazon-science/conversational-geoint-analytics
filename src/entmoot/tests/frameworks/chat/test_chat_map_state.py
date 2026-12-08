"""The chat lead is offered ui.state() only when its client reports map state.

The browser declares ``map_state`` (it sends ``ui_state`` with the turn and
reports after UI actions). Any other client declares nothing, so the agent gets
no ``<map_state_rules>`` and no ``ui.state`` in its SDK reference: it is never
told to wait on map state that will not arrive.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.entmoot.application.executors.chat.executor import (
    ChatExecutor,
    served_capabilities,
    turn_text_with_map_state,
)
from fangorn.entmoot.domain.models.agent import AgentDefinition
from fangorn.entmoot.domain.models.agent_context import AgentContext
from fangorn.entmoot.domain.models.client_capability import ClientCapability
from fangorn.entmoot.domain.models.execution_request import AgentExecutionRequest
from fangorn.entmoot.domain.models.map_state import UIStateSnapshot
from fangorn.heartwood import RequestContext
from fangorn.heartwood.models import Message

_STATE_LINE = "ui.state("


class _StaticAgentContext:
    async def effective(self, workspace_id: str) -> AgentContext:
        return AgentContext()


def _request(capabilities: list[ClientCapability]) -> AgentExecutionRequest:
    return AgentExecutionRequest(
        context=RequestContext(
            principal_id="user-1", workspace_id="ws-1", auth_token="test-token"
        ),
        execution_id="exec-1",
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
        client_capabilities=capabilities,
    )


async def _system_prompt(
    capabilities: list[ClientCapability], *, serves_map_state: bool = True
) -> str:
    gateway = AsyncMock()
    gateway.search_tools = AsyncMock(return_value=[])
    executor = ChatExecutor(
        agent_context=_StaticAgentContext(),
        tool_gateway=gateway,
        workspace_id="ws-1",
        llm_model_factory=MagicMock(
            create_model=MagicMock(return_value=MagicMock(stateful=False))
        ),
        sandbox_sdk_scopes=["workspace", "ui"],
        local_tools=MagicMock(serves_map_state=serves_map_state),
    )
    agent, _factory, _ = await executor._create_agent(
        request=_request(capabilities),
        model_selector="test-model",
        system_prompt="Test",
        messages=[],
        buffer=AsyncMock(),
    )
    return agent.system_prompt


class TestBrowserReportsMapState:
    @pytest.mark.asyncio
    async def test_the_lead_is_told_to_read_the_map_and_offered_ui_state(self):
        prompt = await _system_prompt([ClientCapability.MAP_STATE])

        assert "<map_state_rules>" in prompt
        assert _STATE_LINE in prompt


class TestNoMapState:
    @pytest.mark.asyncio
    async def test_no_rules_and_no_ui_state_without_the_capability(self):
        prompt = await _system_prompt([])

        assert "<map_state_rules>" not in prompt
        assert _STATE_LINE not in prompt
        # The rest of ui.* is still offered.
        assert "ui.show(" in prompt

    @pytest.mark.asyncio
    async def test_declared_but_no_state_store_is_off(self):
        prompt = await _system_prompt(
            [ClientCapability.MAP_STATE], serves_map_state=False
        )

        assert "<map_state_rules>" not in prompt
        assert _STATE_LINE not in prompt

    def test_served_drops_map_state_without_a_store(self):
        declared = [ClientCapability.MAP_STATE]
        assert not served_capabilities(
            declared, has_map_snapshot_inbox=True, has_map_state_store=False
        )
        assert served_capabilities(
            declared, has_map_snapshot_inbox=False, has_map_state_store=True
        ) == {ClientCapability.MAP_STATE}


class TestTurnText:
    """The <map_state> block rides the live turn text only when a map shows layers."""

    _LAYER = {"dataset_id": "ds-1", "title": "Harbor pings", "style": "heatmap"}

    @pytest.mark.parametrize(
        ("ui_state", "has_block"),
        [
            ({"maps": [{"viewport_id": "vp-1", "layers": [_LAYER]}]}, True),
            ({"maps": [{"viewport_id": "vp-1", "layers": []}]}, False),
            (None, False),
        ],
    )
    def test_block_only_when_a_map_shows_a_layer(self, ui_state, has_block):
        snapshot = (
            UIStateSnapshot.model_validate(ui_state) if ui_state is not None else None
        )
        text = turn_text_with_map_state("what is here?", snapshot)

        assert text.startswith("what is here?")
        assert ('<map_state as_of="turn start">' in text) is has_block
        if has_block:
            assert "Harbor pings" in text

    def test_the_users_words_are_not_changed(self):
        # The executor persists the request message, not this return value.
        message = Message.user("what is here?", message_id="m1")
        snapshot = UIStateSnapshot.model_validate({
            "maps": [{"viewport_id": "vp-1", "layers": [self._LAYER]}]
        })

        turn_text_with_map_state(message.content, snapshot)

        assert message.content == "what is here?"
