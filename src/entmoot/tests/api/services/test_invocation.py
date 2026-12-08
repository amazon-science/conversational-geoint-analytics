"""Tests for entmoot InvocationService.

Tests the service layer logic for agent invocations including
agent lookup and validation.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.entmoot.api.services.invocation import (
    BUILTIN_AGENTS,
    InvocationService,
)
from fangorn.entmoot.domain.models.agent import AgentDefinition, ExecutionMode

# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def mock_deps():
    """Provide mock AppDependencies."""
    deps = MagicMock()
    deps.agent_store = AsyncMock()
    deps.config = MagicMock()
    deps.valkey_client = AsyncMock()
    return deps


@pytest.fixture
def service(mock_deps):
    """Provide an InvocationService with mock deps."""
    return InvocationService(deps=mock_deps)


@pytest.fixture
def simple_agent():
    """Provide a CHAT execution mode agent (default for routing tests)."""
    return AgentDefinition(
        id="test-agent",
        name="Test Agent",
        description="A test agent",
        system_prompt="You are a test agent.",
        model_id="test-model",
        execution_mode=ExecutionMode.CHAT,
    )


@pytest.fixture
def cedar_agent():
    """Provide a CEDAR execution mode agent."""
    return AgentDefinition(
        id="cedar-agent",
        name="CEDAR Agent",
        description="A CEDAR agent",
        system_prompt="You are a CEDAR agent.",
        model_id="test-model",
        execution_mode=ExecutionMode.CHAT,
    )


@pytest.fixture
def request_context():
    """Provide a real RequestContext for Pydantic validation."""
    from fangorn.heartwood import RequestContext

    return RequestContext(
        principal_id="user-123",
        workspace_id="ws-abc123",
        execution_id="exec-456",
        auth_token="test-token",
    )


# ============================================================================
# BUILTIN_AGENTS Tests
# ============================================================================


class TestBuiltinAgents:
    def test_default_is_builtin(self):
        assert "default" in BUILTIN_AGENTS

    def test_retired_geospatial_is_not_builtin(self):
        # The geospatial seed agent was retired with its template — its id must
        # no longer validate, or a request for it would pass is_valid_agent and
        # then fail downstream with a confusing error instead of a clean 404.
        assert "geospatial" not in BUILTIN_AGENTS

    def test_custom_is_not_builtin(self):
        assert "custom-agent" not in BUILTIN_AGENTS

    def test_builtin_agents_is_frozenset(self):
        assert isinstance(BUILTIN_AGENTS, frozenset)


# ============================================================================
# is_valid_agent Tests
# ============================================================================


class TestIsValidAgent:
    def test_valid_with_definition(self, service, simple_agent):
        assert service.is_valid_agent("test-agent", simple_agent) is True

    def test_valid_builtin_without_definition(self, service):
        assert service.is_valid_agent("default", None) is True

    def test_invalid_unknown_agent(self, service):
        assert service.is_valid_agent("unknown-agent", None) is False


# ============================================================================
# load_agent Tests
# ============================================================================


class TestLoadAgent:
    @pytest.mark.asyncio
    async def test_load_agent_from_store(self, service, mock_deps, simple_agent):
        mock_deps.agent_store.get.return_value = simple_agent
        result = await service.load_agent("test-agent")
        assert result == simple_agent
        mock_deps.agent_store.get.assert_awaited_once_with(
            "test-agent", workspace_id=None
        )

    @pytest.mark.asyncio
    async def test_load_agent_not_found(self, service, mock_deps):
        mock_deps.agent_store.get.return_value = None
        result = await service.load_agent("nonexistent")
        assert result is None

    @pytest.mark.asyncio
    async def test_load_agent_no_store(self, service, mock_deps):
        mock_deps.agent_store = None
        result = await service.load_agent("any-agent")
        assert result is None
