"""The chat lead is offered ui.snapshot() only when its client can answer it.

A client declares ``map_snapshot`` in ``client_capabilities`` when it shows the
chat's map and answers capture requests (the browser). Any other client (API,
eval without a stand-in, scheduled script) declares none: its sandbox gets no
snapshot mailbox, its prompt gets no snapshot rules, and ``ui.snapshot`` is left
out of the SDK reference and ``help()``, so the agent never plans around it.
"""

from __future__ import annotations

import io
from contextlib import redirect_stdout
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.entmoot.application.executors.chat.executor import (
    ChatExecutor,
    served_capabilities,
)
from fangorn.entmoot.domain.models.agent import AgentDefinition
from fangorn.entmoot.domain.models.agent_context import AgentContext
from fangorn.entmoot.domain.models.client_capability import ClientCapability
from fangorn.entmoot.domain.models.execution_request import AgentExecutionRequest
from fangorn.entmoot.infrastructure.sandbox.sdk.help import build_help
from fangorn.entmoot.infrastructure.sandbox.sdk.ui import UINamespace
from fangorn.entmoot.infrastructure.sandbox.sdk_registry import (
    CAPABILITY_GATED_METHODS,
    describe_scoped_catalog,
    unavailable_sdk_methods,
)
from fangorn.heartwood import RequestContext
from fangorn.heartwood.models import Message

_SNAPSHOT_LINE = "ui.snapshot("


class _StaticAgentContext:
    """An agent context provider that always resolves the same context."""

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


async def _build(
    capabilities: list[ClientCapability], *, with_inbox: bool = True
) -> tuple[object, object]:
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
        map_snapshots=MagicMock() if with_inbox else None,
    )
    agent, factory, _ = await executor._create_agent(
        request=_request(capabilities),
        model_selector="test-model",
        system_prompt="Test",
        messages=[],
        buffer=AsyncMock(),
    )
    return agent, factory


def _can_snapshot(factory) -> bool:
    return any(invoker.can_request_map_snapshot for invoker in factory._invokers)


def _help_text(omit: frozenset[str]) -> str:
    sdk_help = build_help({"ui": UINamespace(None)}, omit=omit)  # type: ignore[arg-type]
    out = io.StringIO()
    with redirect_stdout(out):
        sdk_help("ui")
        sdk_help()
    return out.getvalue()


class TestBrowserTurn:
    @pytest.mark.asyncio
    async def test_the_lead_can_snapshot_and_is_told_to(self):
        agent, factory = await _build([ClientCapability.MAP_SNAPSHOT])

        assert _can_snapshot(factory)
        assert "<map_snapshot_rules>" in agent.system_prompt
        assert _SNAPSHOT_LINE in agent.system_prompt


class TestTurnWithoutABrowser:
    @pytest.mark.asyncio
    async def test_no_mailbox_no_rules_and_no_snapshot_in_the_reference(self):
        agent, factory = await _build([])

        assert not _can_snapshot(factory)
        assert "<map_snapshot_rules>" not in agent.system_prompt
        assert _SNAPSHOT_LINE not in agent.system_prompt
        # The rest of ui.* is still offered.
        assert "ui.show(" in agent.system_prompt


class TestCatalogGating:
    def test_every_gated_method_is_hidden_without_its_capability(self):
        hidden = unavailable_sdk_methods(frozenset())
        for methods in CAPABILITY_GATED_METHODS.values():
            assert methods <= hidden

    def test_a_declared_capability_unhides_its_methods(self):
        assert "ui.snapshot" not in unavailable_sdk_methods(
            frozenset({ClientCapability.MAP_SNAPSHOT})
        )

    def test_every_capability_gates_something(self):
        assert set(CAPABILITY_GATED_METHODS) == set(ClientCapability)

    def test_callers_with_no_client_get_no_snapshot(self):
        # Spawned workers and skill references call with the default.
        assert _SNAPSHOT_LINE not in describe_scoped_catalog(frozenset({"ui"}))
        assert _SNAPSHOT_LINE in describe_scoped_catalog(
            frozenset({"ui"}), capabilities=frozenset({ClientCapability.MAP_SNAPSHOT})
        )

    def test_help_leaves_out_what_the_client_cannot_serve(self):
        assert _SNAPSHOT_LINE not in _help_text(unavailable_sdk_methods(frozenset()))
        assert _SNAPSHOT_LINE in _help_text(frozenset())


class TestDeclaredButNotServable:
    """A client declares map_snapshot, but this deployment has no mailbox."""

    @pytest.mark.asyncio
    async def test_reference_help_rules_and_call_all_agree_it_is_off(self):
        agent, factory = await _build([ClientCapability.MAP_SNAPSHOT], with_inbox=False)

        assert not _can_snapshot(factory)
        assert "<map_snapshot_rules>" not in agent.system_prompt
        assert _SNAPSHOT_LINE not in agent.system_prompt
        assert all(not inv.client_capabilities for inv in factory._invokers)

    def test_served_drops_what_cannot_be_backed(self):
        declared = [ClientCapability.MAP_SNAPSHOT]
        assert served_capabilities(declared, has_map_snapshot_inbox=False) == set()
        assert served_capabilities(declared, has_map_snapshot_inbox=True) == {
            ClientCapability.MAP_SNAPSHOT
        }
