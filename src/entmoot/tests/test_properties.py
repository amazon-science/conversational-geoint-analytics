"""Property-based tests for Entmoot domain models.

These tests verify correctness properties using Hypothesis.
Each test is annotated with the property and requirements it validates.
"""

from datetime import UTC, datetime
from typing import Any

from fastapi import Depends
from hypothesis import given, settings
from hypothesis import strategies as st

from fangorn.entmoot.domain.models.agent import AgentDefinition, ToolGroup
from fangorn.heartwood.enums import MessageRole
from fangorn.heartwood.models import Message


# Strategies for generating valid domain objects
@st.composite
def tool_group_strategy(draw: st.DrawFn) -> ToolGroup:
    """Generate valid ToolGroup instances."""
    return ToolGroup(
        name=draw(st.text(min_size=1, max_size=50).filter(lambda x: x.strip())),
        description=draw(st.none() | st.text(max_size=200)),
        tools=draw(st.lists(st.text(min_size=1, max_size=50), max_size=10)),
    )


@st.composite
def agent_definition_strategy(draw: st.DrawFn) -> AgentDefinition:
    """Generate valid AgentDefinition instances."""
    created_at = draw(
        st.datetimes(
            min_value=datetime(2020, 1, 1),
            max_value=datetime(2030, 12, 31),
            timezones=st.just(UTC),
        )
    )
    updated_at = draw(
        st.datetimes(
            min_value=created_at.replace(tzinfo=None),
            max_value=datetime(2030, 12, 31),
            timezones=st.just(UTC),
        )
    )

    return AgentDefinition(
        id=draw(st.text(min_size=1, max_size=50).filter(lambda x: x.strip())),
        name=draw(st.text(min_size=1, max_size=100).filter(lambda x: x.strip())),
        description=draw(st.text(min_size=1, max_size=500).filter(lambda x: x.strip())),
        system_prompt=draw(st.text(min_size=1, max_size=2000)),
        tool_groups=draw(st.lists(tool_group_strategy(), max_size=5)),
        model_id=draw(st.text(min_size=1, max_size=100)),
        max_iterations=draw(st.integers(min_value=1, max_value=50)),
        version=draw(st.integers(min_value=1, max_value=1000)),
        created_at=created_at,
        updated_at=updated_at,
        created_by=draw(st.none() | st.text(min_size=1, max_size=100)),
        deleted_at=draw(
            st.none()
            | st.datetimes(
                min_value=datetime(2020, 1, 1),
                max_value=datetime(2030, 12, 31),
                timezones=st.just(UTC),
            )
        ),
        metadata=draw(
            st.dictionaries(
                keys=st.text(min_size=1, max_size=20),
                values=st.text(max_size=100) | st.integers() | st.booleans(),
                max_size=5,
            )
        ),
    )


class TestAgentDefinitionProperties:
    """Property tests for AgentDefinition model."""

    @settings(max_examples=100)
    @given(agent=agent_definition_strategy())
    def test_agent_definition_round_trip(self, agent: AgentDefinition) -> None:
        """**Feature: entmoot, Property 1: Agent definition round-trip**

        *For any* valid AgentDefinition, serializing to JSON and deserializing
        back SHALL produce an equivalent AgentDefinition.

        **Validates: Requirements 1.6, 1.7**
        """
        # Serialize to JSON
        json_data = agent.model_dump_json()

        # Deserialize back
        restored = AgentDefinition.model_validate_json(json_data)

        # Verify equivalence
        assert restored == agent
        assert restored.id == agent.id
        assert restored.name == agent.name
        assert restored.tool_groups == agent.tool_groups

        assert restored.model_id == agent.model_id
        assert restored.version == agent.version


class TestToolGroupProperties:
    """Property tests for ToolGroup model."""

    @settings(max_examples=100)
    @given(tool_group=tool_group_strategy())
    def test_tool_group_round_trip(self, tool_group: ToolGroup) -> None:
        """ToolGroup JSON round-trip preserves all fields."""
        json_data = tool_group.model_dump_json()
        restored = ToolGroup.model_validate_json(json_data)
        assert restored == tool_group


# Strategies for generating valid invocation objects
@st.composite
def message_strategy(draw: st.DrawFn) -> Message:
    """Generate valid Message instances."""
    role = draw(st.sampled_from(list(MessageRole)))

    # Generate content - either string or dict
    content: str | dict[str, Any] = draw(
        st.text(min_size=1, max_size=500)
        | st.dictionaries(
            keys=st.text(min_size=1, max_size=20),
            values=st.text(max_size=100) | st.integers() | st.booleans(),
            max_size=5,
        )
    )

    # For tool messages, we need name and tool_call_id
    if role == MessageRole.TOOL:
        return Message(
            role=role,
            content=content,
            name=draw(st.text(min_size=1, max_size=50).filter(lambda x: x.strip())),
            tool_call_id=draw(
                st.text(min_size=1, max_size=50).filter(lambda x: x.strip())
            ),
        )

    return Message(
        role=role,
        content=content,
        message_id=draw(st.none() | st.text(min_size=1, max_size=50)),
        name=draw(st.none() | st.text(min_size=1, max_size=50)),
        tool_call_id=draw(st.none() | st.text(min_size=1, max_size=50)),
        tool_calls=draw(
            st.none()
            | st.lists(
                st.dictionaries(
                    keys=st.text(min_size=1, max_size=20),
                    values=st.text(max_size=50) | st.integers(),
                    max_size=3,
                ),
                max_size=3,
            )
        ),
        metadata=draw(
            st.dictionaries(
                keys=st.text(min_size=1, max_size=20),
                values=st.text(max_size=100) | st.integers() | st.booleans(),
                max_size=5,
            )
        ),
    )


@st.composite
def workspace_id_strategy(draw: st.DrawFn) -> str:
    """Generate valid workspace ID strings.

    Workspace IDs are non-empty strings that identify a data isolation context.
    """
    return draw(
        st.text(
            alphabet=st.characters(
                whitelist_categories=("Lu", "Ll", "Nd"),
                whitelist_characters="-_",
            ),
            min_size=1,
            max_size=64,
        ).filter(lambda x: x.strip())
    )


class TestWorkspaceHeaderPropagation:
    """Property tests for workspace header propagation via contextvar."""

    @settings(max_examples=100)
    @given(workspace_id=workspace_id_strategy())
    def test_workspace_header_propagation(self, workspace_id: str) -> None:
        """**Feature: entmoot, Property 11: Workspace header propagation**

        *For any* downstream service call (Xylem, Roots), the X-Fangorn-Workspace
        header SHALL be present with the validated workspace_id.

        **Validates: Requirements 10.3**

        Uses contextvar pattern: RequestContext is set at request boundary,
        and context.to_headers() produces headers for downstream calls.
        """
        from fangorn.heartwood import HEADER_WORKSPACE_ID, RequestContext

        # Create RequestContext with workspace_id
        context = RequestContext(
            principal_id="test-user",
            principal_type="user",
            workspace_id=workspace_id,
            execution_id="test-exec",
            auth_token="test-token",
        )

        # Verify headers include workspace header
        headers = context.to_headers()
        assert HEADER_WORKSPACE_ID in headers
        assert headers[HEADER_WORKSPACE_ID] == workspace_id

    @settings(max_examples=100)
    @given(workspace_id=workspace_id_strategy())
    def test_workspace_header_reset_on_change(self, workspace_id: str) -> None:
        """Workspace header updates when RequestContext changes.

        When a new RequestContext is created with a different workspace_id,
        to_headers() returns the new workspace_id.
        """
        from fangorn.heartwood import HEADER_WORKSPACE_ID, RequestContext

        # Create initial context
        context1 = RequestContext(
            principal_id="test-user",
            principal_type="user",
            workspace_id="initial-workspace",
            execution_id="test-exec",
            auth_token="test-token",
        )
        headers1 = context1.to_headers()
        assert headers1[HEADER_WORKSPACE_ID] == "initial-workspace"

        # Create new context with different workspace
        context2 = RequestContext(
            principal_id="test-user",
            principal_type="user",
            workspace_id=workspace_id,
            execution_id="test-exec",
            auth_token="test-token",
        )
        headers2 = context2.to_headers()
        assert headers2[HEADER_WORKSPACE_ID] == workspace_id

    def test_no_workspace_header_when_not_set(self) -> None:
        """No workspace header when workspace_id is empty.

        When workspace_id is empty string, the header should still be present
        but empty (the contextvar pattern always includes headers from context).
        """
        from fangorn.heartwood import HEADER_WORKSPACE_ID, RequestContext

        # Create context with empty workspace_id
        context = RequestContext(
            principal_id="test-user",
            principal_type="user",
            workspace_id="",
            execution_id="test-exec",
            auth_token="test-token",
        )

        # Headers are always present from context.to_headers()
        headers = context.to_headers()
        assert HEADER_WORKSPACE_ID in headers
        assert headers[HEADER_WORKSPACE_ID] == ""


# In-memory agent store for property testing
# This mimics PostgresAgentStore behavior without requiring a database
class InMemoryAgentStore:
    """In-memory implementation of IAgentStore for property testing.

    Mimics PostgresAgentStore behavior for versioning and soft deletion.
    """

    def __init__(self) -> None:
        self._agents: dict[str, AgentDefinition] = {}

    async def get(self, agent_id: str) -> AgentDefinition | None:
        """Get agent by ID (excludes soft-deleted)."""
        agent = self._agents.get(agent_id)
        if agent and agent.deleted_at is None:
            return agent
        return None

    async def get_including_deleted(self, agent_id: str) -> AgentDefinition | None:
        """Get agent by ID (includes soft-deleted)."""
        return self._agents.get(agent_id)

    async def save(self, agent: AgentDefinition) -> AgentDefinition:
        """Save a new agent definition."""
        if agent.id in self._agents:
            raise ValueError(f"Agent with ID '{agent.id}' already exists")
        self._agents[agent.id] = agent
        return agent

    async def update(
        self, agent_id: str, updates: dict[str, Any]
    ) -> AgentDefinition | None:
        """Update an agent definition (increments version)."""
        agent = await self.get(agent_id)
        if not agent:
            return None

        # Create updated agent with incremented version
        update_data = agent.model_dump()
        for key, value in updates.items():
            if value is not None:
                update_data[key] = value

        # Always increment version and update timestamp
        update_data["version"] = agent.version + 1
        update_data["updated_at"] = datetime.now(UTC)

        updated_agent = AgentDefinition(**update_data)
        self._agents[agent_id] = updated_agent
        return updated_agent

    async def delete(self, agent_id: str) -> bool:
        """Soft-delete an agent definition."""
        agent = await self.get(agent_id)
        if not agent:
            return False

        # Set deleted_at timestamp
        update_data = agent.model_dump()
        update_data["deleted_at"] = datetime.now(UTC)
        update_data["updated_at"] = datetime.now(UTC)

        self._agents[agent_id] = AgentDefinition(**update_data)
        return True

    async def list_agents(self) -> list[AgentDefinition]:
        """List all agent definitions (excludes soft-deleted)."""
        return [a for a in self._agents.values() if a.deleted_at is None]


class TestAgentVersioningProperties:
    """Property tests for agent versioning behavior.

    **Feature: entmoot, Property 3: Agent versioning on update**
    """

    @settings(max_examples=100)
    @given(agent=agent_definition_strategy())
    def test_agent_versioning_on_update(self, agent: AgentDefinition) -> None:
        """**Feature: entmoot, Property 3: Agent versioning on update**

        *For any* AgentDefinition that is updated, the resulting version
        SHALL be greater than the previous version.

        **Validates: Requirements 1.3**
        """
        import asyncio

        async def run_test() -> None:
            nonlocal agent
            store = InMemoryAgentStore()

            # Ensure agent starts with version 1 and no deleted_at
            agent_to_save = AgentDefinition(
                id=agent.id,
                name=agent.name,
                description=agent.description,
                system_prompt=agent.system_prompt,
                tool_groups=agent.tool_groups,
                model_id=agent.model_id,
                max_iterations=agent.max_iterations,
                version=1,  # Start at version 1
                created_at=agent.created_at,
                updated_at=agent.updated_at,
                created_by=agent.created_by,
                deleted_at=None,  # Not deleted
                metadata=agent.metadata,
            )

            # Save the agent
            await store.save(agent_to_save)

            # Get the original version
            original = await store.get(agent.id)
            assert original is not None
            original_version = original.version

            # Update the agent with a new name
            updated = await store.update(agent.id, {"name": "Updated Name"})

            # Verify version was incremented
            assert updated is not None
            assert updated.version > original_version
            assert updated.version == original_version + 1

        asyncio.run(run_test())

    @settings(max_examples=100)
    @given(agent=agent_definition_strategy())
    def test_multiple_updates_increment_version(self, agent: AgentDefinition) -> None:
        """Multiple updates should each increment the version.

        Each update operation should increment the version by exactly 1.
        """
        import asyncio

        async def run_test() -> None:
            store = InMemoryAgentStore()

            # Ensure agent starts with version 1 and no deleted_at
            agent_to_save = AgentDefinition(
                id=agent.id,
                name=agent.name,
                description=agent.description,
                system_prompt=agent.system_prompt,
                tool_groups=agent.tool_groups,
                model_id=agent.model_id,
                max_iterations=agent.max_iterations,
                version=1,
                created_at=agent.created_at,
                updated_at=agent.updated_at,
                created_by=agent.created_by,
                deleted_at=None,
                metadata=agent.metadata,
            )

            await store.save(agent_to_save)

            # Perform multiple updates
            for i in range(3):
                current = await store.get(agent.id)
                assert current is not None
                current_version = current.version

                updated = await store.update(agent.id, {"name": f"Name {i}"})
                assert updated is not None
                assert updated.version == current_version + 1

        asyncio.run(run_test())


class TestAgentSoftDeletionProperties:
    """Property tests for agent soft deletion behavior.

    **Feature: entmoot, Property 4: Agent soft deletion preserves data**
    """

    @settings(max_examples=100)
    @given(agent=agent_definition_strategy())
    def test_soft_deletion_preserves_data(self, agent: AgentDefinition) -> None:
        """**Feature: entmoot, Property 4: Agent soft deletion preserves data**

        *For any* AgentDefinition that is deleted, the definition SHALL
        remain retrievable with a non-null deleted_at timestamp.

        **Validates: Requirements 1.4**
        """
        import asyncio

        async def run_test() -> None:
            store = InMemoryAgentStore()

            # Ensure agent starts without deleted_at
            agent_to_save = AgentDefinition(
                id=agent.id,
                name=agent.name,
                description=agent.description,
                system_prompt=agent.system_prompt,
                tool_groups=agent.tool_groups,
                model_id=agent.model_id,
                max_iterations=agent.max_iterations,
                version=agent.version,
                created_at=agent.created_at,
                updated_at=agent.updated_at,
                created_by=agent.created_by,
                deleted_at=None,  # Not deleted initially
                metadata=agent.metadata,
            )

            # Save the agent
            await store.save(agent_to_save)

            # Verify agent is retrievable before deletion
            before_delete = await store.get(agent.id)
            assert before_delete is not None
            assert before_delete.deleted_at is None

            # Delete the agent
            deleted = await store.delete(agent.id)
            assert deleted is True

            # Verify agent is NOT retrievable via normal get (soft-deleted)
            after_delete = await store.get(agent.id)
            assert after_delete is None

            # Verify agent IS retrievable via get_including_deleted
            preserved = await store.get_including_deleted(agent.id)
            assert preserved is not None
            assert preserved.deleted_at is not None

            # Verify all original data is preserved
            assert preserved.id == agent.id
            assert preserved.name == agent.name
            assert preserved.description == agent.description
            assert preserved.system_prompt == agent.system_prompt

        asyncio.run(run_test())

    @settings(max_examples=100)
    @given(agent=agent_definition_strategy())
    def test_deleted_agent_not_in_list(self, agent: AgentDefinition) -> None:
        """Deleted agents should not appear in list_agents.

        After soft deletion, the agent should not be returned by list_agents.
        """
        import asyncio

        async def run_test() -> None:
            store = InMemoryAgentStore()

            # Ensure agent starts without deleted_at
            agent_to_save = AgentDefinition(
                id=agent.id,
                name=agent.name,
                description=agent.description,
                system_prompt=agent.system_prompt,
                tool_groups=agent.tool_groups,
                model_id=agent.model_id,
                max_iterations=agent.max_iterations,
                version=agent.version,
                created_at=agent.created_at,
                updated_at=agent.updated_at,
                created_by=agent.created_by,
                deleted_at=None,
                metadata=agent.metadata,
            )

            await store.save(agent_to_save)

            # Verify agent is in list before deletion
            agents_before = await store.list_agents()
            assert any(a.id == agent.id for a in agents_before)

            # Delete the agent
            await store.delete(agent.id)

            # Verify agent is NOT in list after deletion
            agents_after = await store.list_agents()
            assert not any(a.id == agent.id for a in agents_after)

        asyncio.run(run_test())

    def test_delete_nonexistent_agent_returns_false(self) -> None:
        """Deleting a non-existent agent should return False."""
        import asyncio

        async def run_test() -> None:
            store = InMemoryAgentStore()
            result = await store.delete("nonexistent-agent-id")
            assert result is False

        asyncio.run(run_test())


# Strategies for generating tool definitions
@st.composite
def tool_definition_strategy(draw: st.DrawFn) -> Any:
    """Generate valid ToolDefinition instances."""
    from fangorn.heartwood.models import ToolDefinition

    server_id = draw(
        st.text(
            alphabet=st.characters(
                whitelist_categories=("Lu", "Ll", "Nd"),
                whitelist_characters="-_",
            ),
            min_size=1,
            max_size=30,
        ).filter(lambda x: x.strip())
    )
    tool_name = draw(
        st.text(
            alphabet=st.characters(
                whitelist_categories=("Lu", "Ll", "Nd"),
                whitelist_characters="-_",
            ),
            min_size=1,
            max_size=30,
        ).filter(lambda x: x.strip())
    )

    return ToolDefinition(
        name=tool_name,
        server_id=server_id,
        title=draw(st.none() | st.text(min_size=1, max_size=50)),
        description=draw(st.text(min_size=1, max_size=200)),
        input_schema=draw(
            st.fixed_dictionaries(
                {"type": st.just("object")},
                optional={"properties": st.just({})},
            )
        ),
        capabilities=draw(st.lists(st.text(min_size=1, max_size=20), max_size=3)),
    )


# Strategy for generating ASCII-safe workspace IDs for HTTP header tests
@st.composite
def ascii_workspace_id_strategy(draw: st.DrawFn) -> str:
    """Generate valid ASCII workspace ID strings for HTTP headers.

    HTTP headers must be ASCII-encodable, so we restrict to alphanumeric
    characters plus hyphen and underscore.
    """
    return draw(
        st.text(
            alphabet=st.characters(
                whitelist_categories=("Lu", "Ll", "Nd"),
                whitelist_characters="-_",
                max_codepoint=127,  # ASCII only
            ),
            min_size=1,
            max_size=64,
        ).filter(lambda x: x.strip() and x.isascii())
    )


class TestWorkspaceHeaderExtractionProperties:
    """Property tests for workspace derivation from principal.

    **Feature: entmoot, Property 10: Workspace derivation from principal**
    """

    # No deadline: each example builds a FastAPI app + TestClient, so per-example
    # wall clock is dominated by setup and is not the property under test.
    @settings(max_examples=100, deadline=None)
    @given(workspace_id=ascii_workspace_id_strategy())
    def test_workspace_derived_from_principal(self, workspace_id: str) -> None:
        """**Feature: entmoot, Property 10: Workspace derivation from principal**

        *For any* invocation request with valid Authorization,
        the RequestContext SHALL contain the workspace_id from the principal.

        **Validates: Requirements 10.1**
        """
        from unittest.mock import AsyncMock, MagicMock

        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from fangorn.heartwood import RequestContext
        from fangorn.warden.client import AuthMiddleware, get_request_context

        # Create a test app with a route that uses the middleware
        app = FastAPI()

        @app.get("/test")
        async def test_route(context: RequestContext = Depends(get_request_context)):
            return {
                "workspace_id": context.workspace_id,
                "principal_id": context.principal_id,
            }

        # Create mock warden client that returns workspace from token
        mock_warden = MagicMock()
        mock_warden.get_workspace_for_token = AsyncMock(
            return_value=RequestContext(
                principal_id="user-123",
                principal_type="user",
                workspace_id=workspace_id,
                auth_token="test-token",
            )
        )

        # Set up app state and add middleware
        app.state.warden_client = mock_warden
        app.add_middleware(AuthMiddleware)

        # Make request without workspace header - derived from token
        with TestClient(app) as client:
            response = client.get(
                "/test",
                headers={"Authorization": "Bearer test-token"},
            )

        # Property: Response should be successful
        assert response.status_code == 200, (
            f"Expected 200, got {response.status_code}: {response.text}"
        )

        # Property: workspace_id in response should match principal's workspace
        data = response.json()
        assert data["workspace_id"] == workspace_id, (
            f"Expected workspace_id '{workspace_id}', got '{data['workspace_id']}'"
        )

    @settings(max_examples=100)
    @given(workspace_id=ascii_workspace_id_strategy())
    def test_workspace_header_validated_against_principal(
        self, workspace_id: str
    ) -> None:
        """Workspace header is validated against principal's workspace.

        If X-Fangorn-Workspace header is provided, it must match the
        workspace from the principal context.
        """
        from unittest.mock import AsyncMock, MagicMock

        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from fangorn.heartwood import HEADER_WORKSPACE_ID, RequestContext
        from fangorn.warden.client import AuthMiddleware, get_request_context

        app = FastAPI()

        @app.get("/test")
        async def test_route(context: RequestContext = Depends(get_request_context)):
            return {"workspace_id": context.workspace_id}

        mock_warden = MagicMock()
        mock_warden.get_workspace_for_token = AsyncMock(
            return_value=RequestContext(
                principal_id="user-123",
                principal_type="user",
                workspace_id=workspace_id,
                auth_token="test-token",
            )
        )

        app.state.warden_client = mock_warden
        app.add_middleware(AuthMiddleware)

        # Request with matching workspace header should succeed
        with TestClient(app) as client:
            response = client.get(
                "/test",
                headers={
                    HEADER_WORKSPACE_ID: workspace_id,
                    "Authorization": "Bearer test-token",
                },
            )

        # Property: Response should be successful when header matches
        assert response.status_code == 200

        # Property: workspace_id should match
        data = response.json()
        assert data["workspace_id"] == workspace_id

    def test_workspace_header_mismatch_returns_403(self) -> None:
        """Mismatched X-Fangorn-Workspace header should return 403.

        When the workspace header doesn't match the principal's workspace,
        Warden denies access and the middleware returns a 403 Forbidden error.

        Note: Warden is the single source of truth for workspace validation.
        The middleware passes the workspace header to Warden, which validates
        whether the user has access to that workspace.
        """
        from unittest.mock import AsyncMock, MagicMock

        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from fangorn.heartwood import HEADER_WORKSPACE_ID, RequestContext
        from fangorn.heartwood.exceptions.auth import WorkspaceAccessDeniedError
        from fangorn.warden.client import AuthMiddleware, get_request_context

        app = FastAPI()

        @app.get("/test")
        async def test_route(context: RequestContext = Depends(get_request_context)):
            return {"workspace_id": context.workspace_id}

        mock_warden = MagicMock()
        # Warden denies access when user requests a workspace they don't have access to
        mock_warden.get_workspace_for_token = AsyncMock(
            side_effect=WorkspaceAccessDeniedError(
                workspace_id="different-workspace",
                reason="User does not have access to workspace 'different-workspace'",
            )
        )

        app.state.warden_client = mock_warden
        app.add_middleware(AuthMiddleware)

        with TestClient(app) as client:
            response = client.get(
                "/test",
                headers={
                    HEADER_WORKSPACE_ID: "different-workspace",
                    "Authorization": "Bearer test-token",
                },
            )

        # Property: Warden denies workspace access, middleware returns 403
        assert response.status_code == 403

    def test_missing_auth_returns_401(self) -> None:
        """Missing Authorization header should return 401.

        When the Authorization header is not provided, the middleware
        should return a 401 Unauthorized error.
        """
        from unittest.mock import MagicMock

        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from fangorn.heartwood import RequestContext
        from fangorn.warden.client import AuthMiddleware, get_request_context

        app = FastAPI()

        @app.get("/test")
        async def test_route(context: RequestContext = Depends(get_request_context)):
            return {"workspace_id": context.workspace_id}

        app.state.warden_client = MagicMock()
        app.add_middleware(AuthMiddleware)

        with TestClient(app) as client:
            response = client.get("/test")

        # Property: Missing authorization returns 401
        assert response.status_code == 401
        assert "Authorization" in response.json()["detail"]


# =============================================================================
# Execution Metrics Property Tests
# =============================================================================


@st.composite
def execution_record_strategy(draw: st.DrawFn) -> Any:
    """Generate valid ExecutionRecord instances for testing."""
    from fangorn.entmoot.domain.models.agent import ExecutionRecord, ExecutionStatus

    started_at = draw(
        st.datetimes(
            min_value=datetime(2020, 1, 1),
            max_value=datetime(2030, 12, 31),
            timezones=st.just(UTC),
        )
    )

    # completed_at must be after started_at
    completed_at = draw(
        st.none()
        | st.datetimes(
            min_value=started_at.replace(tzinfo=None),
            max_value=datetime(2030, 12, 31),
            timezones=st.just(UTC),
        )
    )

    # Generate tool calls
    num_tool_calls = draw(st.integers(min_value=0, max_value=10))
    tool_calls = [
        {
            "id": f"call-{i}",
            "tool_name": f"tool_{i}",
            "arguments": {"arg": f"value_{i}"},
            "result": {"success": True},
            "duration_ms": draw(st.integers(min_value=0, max_value=10000)),
        }
        for i in range(num_tool_calls)
    ]

    # Generate token usage
    input_tokens = draw(st.integers(min_value=0, max_value=100000))
    output_tokens = draw(st.integers(min_value=0, max_value=100000))
    token_usage = {"input_tokens": input_tokens, "output_tokens": output_tokens}

    # Generate duration
    duration_ms = draw(st.integers(min_value=0, max_value=600000))

    return ExecutionRecord(
        id=draw(st.text(min_size=1, max_size=50).filter(lambda x: x.strip())),
        agent_id=draw(st.text(min_size=1, max_size=50).filter(lambda x: x.strip())),
        user_id=draw(st.text(min_size=1, max_size=50).filter(lambda x: x.strip())),
        workspace_id=draw(st.text(min_size=1, max_size=50).filter(lambda x: x.strip())),
        started_at=started_at,
        completed_at=completed_at,
        status=draw(st.sampled_from(list(ExecutionStatus))),
        input_messages=[{"role": "user", "content": "test"}],
        output_message=draw(
            st.none() | st.just({"role": "assistant", "content": "response"})
        ),
        tool_calls=tool_calls,
        token_usage=token_usage,
        duration_ms=duration_ms,
        tool_call_count=num_tool_calls,
        error=draw(st.none() | st.text(min_size=1, max_size=200)),
    )


class TestExecutionMetricsProperties:
    """Property tests for execution metrics completeness.

    **Feature: entmoot, Property 14: Execution metrics completeness**
    """

    @settings(max_examples=100)
    @given(record=execution_record_strategy())
    def test_execution_metrics_completeness(self, record: Any) -> None:
        """**Feature: entmoot, Property 14: Execution metrics completeness**

        *For any* agent execution, the execution record SHALL contain:
        duration, tool call count, and token usage.

        **Validates: Requirements 5.1, 5.5**
        """
        # Property: ExecutionRecord has duration_ms field
        assert hasattr(record, "duration_ms"), "ExecutionRecord must have duration_ms"

        # Property: ExecutionRecord has tool_call_count field
        assert hasattr(record, "tool_call_count"), (
            "ExecutionRecord must have tool_call_count"
        )

        # Property: ExecutionRecord has token_usage field
        assert hasattr(record, "token_usage"), "ExecutionRecord must have token_usage"

        # Property: duration_ms is non-negative when present
        if record.duration_ms is not None:
            assert record.duration_ms >= 0, "duration_ms must be non-negative"

        # Property: tool_call_count is non-negative
        assert record.tool_call_count >= 0, "tool_call_count must be non-negative"

        # Property: tool_call_count matches actual tool_calls length
        assert record.tool_call_count == len(record.tool_calls), (
            "tool_call_count must match len(tool_calls)"
        )

        # Property: token_usage is a dict
        assert isinstance(record.token_usage, dict), "token_usage must be a dict"

    @settings(max_examples=100)
    @given(record=execution_record_strategy())
    def test_execution_record_round_trip(self, record: Any) -> None:
        """ExecutionRecord should serialize and deserialize correctly.

        This ensures metrics are preserved through JSON serialization.
        """
        from fangorn.entmoot.domain.models.agent import ExecutionRecord

        # Serialize to JSON
        json_data = record.model_dump_json()

        # Deserialize back
        restored = ExecutionRecord.model_validate_json(json_data)

        # Property: Metrics are preserved through round-trip
        assert restored.duration_ms == record.duration_ms
        assert restored.tool_call_count == record.tool_call_count
        assert restored.token_usage == record.token_usage

    @settings(max_examples=100)
    @given(
        duration_ms=st.integers(min_value=0, max_value=600000),
        num_tool_calls=st.integers(min_value=0, max_value=20),
        input_tokens=st.integers(min_value=0, max_value=100000),
        output_tokens=st.integers(min_value=0, max_value=100000),
    )
    def test_metrics_values_are_valid(
        self,
        duration_ms: int,
        num_tool_calls: int,
        input_tokens: int,
        output_tokens: int,
    ) -> None:
        """Execution metrics values should be valid and consistent.

        **Validates: Requirements 5.5**
        """
        from fangorn.entmoot.domain.models.agent import ExecutionRecord, ExecutionStatus

        # Create tool calls
        tool_calls = [
            {
                "id": f"call-{i}",
                "tool_name": f"tool_{i}",
                "arguments": {},
                "result": {},
                "duration_ms": 100,
            }
            for i in range(num_tool_calls)
        ]

        # Create execution record with specific metrics
        record = ExecutionRecord(
            id="test-execution",
            agent_id="test-agent",
            user_id="test-user",
            workspace_id="test-workspace",
            started_at=datetime.now(UTC),
            status=ExecutionStatus.COMPLETED,
            input_messages=[{"role": "user", "content": "test"}],
            tool_calls=tool_calls,
            token_usage={"input_tokens": input_tokens, "output_tokens": output_tokens},
            duration_ms=duration_ms,
            tool_call_count=num_tool_calls,
        )

        # Property: duration_ms is set correctly
        assert record.duration_ms == duration_ms

        # Property: tool_call_count is set correctly
        assert record.tool_call_count == num_tool_calls

        # Property: token_usage contains expected keys
        assert "input_tokens" in record.token_usage
        assert "output_tokens" in record.token_usage
        assert record.token_usage["input_tokens"] == input_tokens
        assert record.token_usage["output_tokens"] == output_tokens

    def test_completed_execution_has_all_metrics(self) -> None:
        """A completed execution should have all metrics populated.

        When an execution completes successfully, all metrics fields
        should be populated with valid values.
        """
        from fangorn.entmoot.domain.models.agent import ExecutionRecord, ExecutionStatus

        # Create a completed execution record
        record = ExecutionRecord(
            id="completed-execution",
            agent_id="test-agent",
            user_id="test-user",
            workspace_id="test-workspace",
            started_at=datetime.now(UTC),
            completed_at=datetime.now(UTC),
            status=ExecutionStatus.COMPLETED,
            input_messages=[{"role": "user", "content": "test"}],
            output_message={"role": "assistant", "content": "response"},
            tool_calls=[
                {
                    "id": "call-1",
                    "tool_name": "test_tool",
                    "arguments": {},
                    "result": {"success": True},
                    "duration_ms": 150,
                }
            ],
            token_usage={"input_tokens": 100, "output_tokens": 50},
            duration_ms=500,
            tool_call_count=1,
        )

        # Property: All metrics are present and valid
        assert record.duration_ms is not None
        assert record.duration_ms >= 0
        assert record.tool_call_count >= 0
        assert record.tool_call_count == len(record.tool_calls)
        assert isinstance(record.token_usage, dict)
        assert "input_tokens" in record.token_usage
        assert "output_tokens" in record.token_usage
