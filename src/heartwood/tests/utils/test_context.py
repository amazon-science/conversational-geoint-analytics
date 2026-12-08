"""Tests for context module."""

import pytest

from fangorn.heartwood.utils import RequestContext


class TestRequestContext:
    """Tests for RequestContext model."""

    def test_create_minimal(self):
        """Test creating context with minimal fields."""
        context = RequestContext(
            principal_id="user-123",
            principal_type="user",
            workspace_id="ws-abc123",
            auth_token="jwt-token",
        )

        assert context.principal_id == "user-123"
        assert context.principal_type == "user"
        assert context.workspace_id == "ws-abc123"
        assert context.auth_token == "jwt-token"
        assert context.execution_id is None
        assert context.scopes == []

    def test_create_full(self):
        """Test creating context with all fields."""
        context = RequestContext(
            principal_id="user-123",
            principal_type="user",
            workspace_id="ws-abc123",
            execution_id="exec-456",
            scopes=["read", "write"],
            auth_token="jwt-token",
        )

        assert context.principal_id == "user-123"
        assert context.auth_token == "jwt-token"
        assert context.execution_id == "exec-456"
        assert context.scopes == ["read", "write"]

    def test_principal_types(self):
        """Test all valid principal types."""
        user_context = RequestContext(
            principal_id="user-123",
            principal_type="user",
            workspace_id="ws-abc",
            auth_token="token-1",
        )
        assert user_context.principal_type == "user"

        service_context = RequestContext(
            principal_id="service:entmoot",
            principal_type="service",
            workspace_id="ws-abc",
            auth_token="token-2",
        )
        assert service_context.principal_type == "service"

        execution_context = RequestContext(
            principal_id="exec-123",
            principal_type="execution",
            workspace_id="ws-abc",
            auth_token="token-3",
        )
        assert execution_context.principal_type == "execution"

    def test_context_is_frozen(self):
        """Test that context is immutable."""
        context = RequestContext(
            principal_id="user-123",
            principal_type="user",
            workspace_id="ws-abc",
            auth_token="token",
        )

        with pytest.raises(Exception):  # Pydantic ValidationError
            context.workspace_id = "ws-different"

    def test_scopes_isolation(self):
        """Test that scopes list is isolated between instances."""
        context1 = RequestContext(
            principal_id="user-1",
            principal_type="user",
            workspace_id="ws-1",
            auth_token="token-1",
            scopes=["read"],
        )
        context2 = RequestContext(
            principal_id="user-2",
            principal_type="user",
            workspace_id="ws-2",
            auth_token="token-2",
            scopes=["write"],
        )

        assert context1.scopes == ["read"]
        assert context2.scopes == ["write"]

    def test_missing_required_fields(self):
        """Test that missing required fields raise validation error."""
        # Missing principal_id
        with pytest.raises(Exception):  # Pydantic ValidationError
            RequestContext(
                principal_type="user",
                workspace_id="ws-abc",
                auth_token="token",
            )

        # Missing workspace_id
        with pytest.raises(Exception):  # Pydantic ValidationError
            RequestContext(
                principal_id="user-123",
                principal_type="user",
                auth_token="token",
            )

        # Missing auth_token
        with pytest.raises(Exception):  # Pydantic ValidationError
            RequestContext(
                principal_id="user-123",
                principal_type="user",
                workspace_id="ws-abc",
            )

    def test_principal_type_defaults_to_user(self):
        """Test that principal_type defaults to 'user'."""
        context = RequestContext(
            principal_id="user-123",
            workspace_id="ws-abc",
            auth_token="token",
        )
        assert context.principal_type == "user"
        assert context.execution_id is None
        assert context.scopes == []

    def test_with_execution_id_returns_copy(self):
        """Test that with_execution_id returns a new context with updated id."""
        original = RequestContext(
            principal_id="user-123",
            principal_type="user",
            workspace_id="ws-abc",
            execution_id="exec-original",
            auth_token="token",
        )

        updated = original.with_execution_id("exec-new")

        # Original unchanged
        assert original.execution_id == "exec-original"
        # New context has updated execution_id
        assert updated.execution_id == "exec-new"
        # All other fields preserved
        assert updated.principal_id == original.principal_id
        assert updated.workspace_id == original.workspace_id
        assert updated.auth_token == original.auth_token

    def test_with_execution_id_from_none(self):
        """Test with_execution_id when original has no execution_id."""
        original = RequestContext(
            principal_id="user-123",
            workspace_id="ws-abc",
            auth_token="token",
        )
        assert original.execution_id is None

        updated = original.with_execution_id("exec-minted")
        assert updated.execution_id == "exec-minted"

    def test_legacy_readable_workspace_ids_field_is_ignored(self):
        """A payload from an older peer still naming readable workspaces.

        Data crosses workspaces only by copy, so the field is gone;
        a stale payload must neither fail validation nor carry the list on.
        """
        context = RequestContext.model_validate({
            "principal_id": "user-123",
            "workspace_id": "ws-abc",
            "auth_token": "token",
            "readable_workspace_ids": ["ws-other"],
        })

        assert not hasattr(context, "readable_workspace_ids")
        assert "readable_workspace_ids" not in context.model_dump()

    def test_to_headers_minimal(self):
        """Test to_headers with minimal context."""
        context = RequestContext(
            principal_id="user-123",
            workspace_id="ws-abc",
            auth_token="jwt-token-123",
        )

        headers = context.to_headers()

        assert headers["Authorization"] == "Bearer jwt-token-123"
        assert headers["X-Fangorn-Workspace"] == "ws-abc"
        assert "X-Fangorn-Execution" not in headers
        assert "X-Fangorn-Readable-Workspaces" not in headers

    def test_to_headers_full(self):
        """Test to_headers with all context fields."""
        context = RequestContext(
            principal_id="user-123",
            workspace_id="ws-abc",
            execution_id="exec-456",
            auth_token="jwt-token-123",
        )

        headers = context.to_headers()

        assert headers["Authorization"] == "Bearer jwt-token-123"
        assert headers["X-Fangorn-Workspace"] == "ws-abc"
        assert headers["X-Fangorn-Execution"] == "exec-456"
        assert set(headers) == {
            "Authorization",
            "X-Fangorn-Workspace",
            "X-Fangorn-Execution",
        }
