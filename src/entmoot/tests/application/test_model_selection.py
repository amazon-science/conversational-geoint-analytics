"""Tests for the shared model-selector resolution helper."""

from unittest.mock import MagicMock

import pytest

from fangorn.entmoot.application.executors.model_selection import resolve_model_selector
from fangorn.entmoot.domain.models.agent import AgentDefinition, ExecutionMode
from fangorn.entmoot.domain.models.execution_request import AgentExecutionRequest
from fangorn.entmoot.domain.models.llm import (
    IModelRoutingSession,
    LLMProvider,
    ModelRef,
)
from fangorn.entmoot.infrastructure.llm import LLMNotConfiguredError
from fangorn.heartwood import RequestContext


def _ref(model_id: str) -> ModelRef:
    return ModelRef(
        provider=LLMProvider.BEDROCK_RUNTIME, model_id=model_id, region="us-east-1"
    )


def _request(candidates=None, routing_session=None):
    return AgentExecutionRequest(
        context=RequestContext(
            execution_id="e1",
            workspace_id="ws-1",
            principal_id="user-1",
            auth_token="t",
        ),
        execution_id="e1",
        agent=AgentDefinition(
            id="a",
            name="A",
            description="d",
            system_prompt="s",
            model_id="",
            execution_mode=ExecutionMode.CHAT,
        ),
        messages=[],
        model_candidates=candidates or [],
        routing_session=routing_session,
    )


def test_existing_routing_session_is_returned_unchanged():
    session = MagicMock(spec=IModelRoutingSession)
    factory = MagicMock()
    request = _request(routing_session=session)

    assert resolve_model_selector(request, factory) is session
    factory.create_routing_session.assert_not_called()


def test_candidates_build_a_session_once_and_cache_it():
    session = MagicMock()
    factory = MagicMock()
    factory.create_routing_session.return_value = session
    candidates = [_ref("primary"), _ref("fallback")]
    request = _request(candidates=candidates)

    result = resolve_model_selector(request, factory)

    assert result is session
    factory.create_routing_session.assert_called_once_with(candidates)
    # cached back so lead + spawned workers share one binding
    assert request.routing_session is session


def test_candidates_without_a_factory_fail_closed():
    request = _request(candidates=[_ref("primary")])

    with pytest.raises(LLMNotConfiguredError):
        resolve_model_selector(request, None)


def test_nothing_to_resolve_fails_closed():
    # No routing session and no candidates — the upstream gates guarantee this
    # never happens in prod, so the helper's raise is the last line of defence.
    request = _request()

    with pytest.raises(LLMNotConfiguredError):
        resolve_model_selector(request, MagicMock())
