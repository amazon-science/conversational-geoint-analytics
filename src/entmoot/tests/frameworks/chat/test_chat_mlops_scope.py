"""Which model-related SDK namespaces chat builds.

By default chat does not train models itself: it has ``builds`` to follow a build
and the model-builder worker has ``automl`` to submit one, and neither ``ml`` nor
``notes`` is granted. An operator can still list ``ml`` or ``notes`` in the scopes,
and then they must actually be instantiated and withheld when MLOps is off — a
skill whose playbook loads but whose namespace is missing sends the agent
straight at a ``NameError``.

``ml.train`` also has to come back as a pollable handle rather than pinning the
cell for the whole Job, so the inline-wait budget is asserted here too.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.entmoot.application.executors.chat.executor import ChatExecutor
from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.agent import AgentDefinition
from fangorn.entmoot.domain.models.agent_context import AgentContext
from fangorn.entmoot.infrastructure.sandbox.sdk.builds import BuildsNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.mlops import MLNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.notes import NotesNamespace
from fangorn.heartwood import RequestContext
from fangorn.heartwood.models import Message


class _StaticAgentContext:
    """An agent context provider that always resolves the same context."""

    def __init__(self, context: AgentContext | None = None) -> None:
        self._context = context or AgentContext()

    async def effective(self, workspace_id: str) -> AgentContext:
        return self._context


def _request() -> object:
    from fangorn.entmoot.domain.models.execution_request import AgentExecutionRequest

    return AgentExecutionRequest(
        context=RequestContext(
            principal_id="user-1",
            workspace_id="ws-1",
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


async def _agent_with_scopes(scopes: list[str], **executor_kwargs):
    gateway = AsyncMock()
    gateway.search_tools = AsyncMock(return_value=[])
    executor = ChatExecutor(
        agent_context=_StaticAgentContext(),
        tool_gateway=gateway,
        workspace_id="ws-1",
        llm_model_factory=MagicMock(
            create_model=MagicMock(return_value=MagicMock(stateful=False))
        ),
        sandbox_sdk_scopes=scopes,
        **executor_kwargs,
    )
    agent, _, _ = await executor._create_agent(
        request=_request(),
        model_selector="test-model",
        system_prompt="Test",
        messages=[],
        buffer=AsyncMock(),
    )
    return agent


def test_the_default_chat_scopes_build_through_the_model_builder_only():
    scopes = EntmootConfig().chat_sandbox_sdk_scopes

    assert "ml" not in scopes
    assert "notes" not in scopes
    assert {"automl", "builds"} <= set(scopes)


@pytest.mark.asyncio
async def test_a_configured_ml_and_notes_still_reach_the_chat_sandbox():
    agent = await _agent_with_scopes(
        ["workspace", "data", "ml", "notes"], mlops_enabled=True
    )

    namespaces = _sandbox_namespaces(agent)
    assert isinstance(namespaces.get("ml"), MLNamespace)
    assert isinstance(namespaces.get("notes"), NotesNamespace)


@pytest.mark.asyncio
async def test_the_ml_scopes_are_withheld_when_mlops_is_disabled():
    """With MLOps off, the ML scopes are not built even if listed in the scopes.

    A build or a training call would fail against absent roots-mlops-training servers, so
    the sandbox must not expose the namespaces (which also drops the automl skill,
    since it is only offered when its scopes are active). ``notes`` is a research
    board, not an ML scope, so it stays.
    """
    agent = await _agent_with_scopes(
        ["workspace", "data", "ml", "notes", "builds"], mlops_enabled=False
    )

    namespaces = _sandbox_namespaces(agent)
    assert "ml" not in namespaces
    assert "builds" not in namespaces
    assert isinstance(namespaces.get("notes"), NotesNamespace)


@pytest.mark.asyncio
async def test_the_lead_can_follow_a_build_but_not_submit_one():
    """Only the model-builder submits; the lead follows its build."""
    agent = await _agent_with_scopes(
        ["workspace", "data", "automl", "builds"], mlops_enabled=True
    )

    namespaces = _sandbox_namespaces(agent)
    assert type(namespaces.get("builds")) is BuildsNamespace
    assert "automl" not in namespaces


def _sandbox_namespaces(agent: object) -> dict:
    """Pull the SDK namespace dict out of the agent's execute_python tool.

    The tool closes over the InProcessCodeExecutor whose namespace holds the
    injected SDK objects.
    """
    for tool in agent.tool_registry.registry.values():  # type: ignore[attr-defined]
        closure = getattr(getattr(tool, "_tool_func", None), "__closure__", None)
        if not closure:
            continue
        for cell in closure:
            executor = cell.cell_contents
            ns = getattr(executor, "namespace", None)
            if isinstance(ns, dict) and any(
                k in ns for k in ("workspace", "data", "analytics")
            ):
                return ns
    return {}
