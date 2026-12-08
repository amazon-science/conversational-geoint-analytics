"""Tests for DelegatedRequestContext."""

from fangorn.heartwood.models.delegation import DelegatedRequestContext
from fangorn.heartwood.utils.context import RequestContext


class TestDelegatedRequestContext:
    def test_construction(self):
        ctx = DelegatedRequestContext(
            principal_id="user-123",
            principal_type="user",
            workspace_id="ws-abc",
            scopes=["read", "execute"],
            delegate_id="entmoot-scheduler",
            resource_type="script",
            resource_id="script-123",
        )
        assert ctx.principal_id == "user-123"
        assert ctx.delegate_id == "entmoot-scheduler"

    def test_from_request_context(self):
        request_ctx = RequestContext(
            principal_id="user-456",
            principal_type="user",
            workspace_id="ws-def",
            scopes=["service", "read", "write"],
            auth_token="eyJ...",
        )
        delegated = DelegatedRequestContext.from_request_context(
            request_ctx,
            "entmoot-scheduler",
            "script",
            "script-456",
        )
        assert delegated.principal_id == "user-456"
        assert delegated.workspace_id == "ws-def"
        assert delegated.scopes == ["service", "read", "write"]
        assert delegated.delegate_id == "entmoot-scheduler"
        assert delegated.resource_type == "script"
        assert delegated.resource_id == "script-456"

    def test_no_auth_token(self):
        ctx = DelegatedRequestContext(
            principal_id="user-1",
            workspace_id="ws-1",
            scopes=[],
            delegate_id="svc",
            resource_type="script",
            resource_id="script-1",
        )
        assert not hasattr(ctx, "auth_token")
        data = ctx.model_dump()
        assert "auth_token" not in data

    def test_serialization_round_trip(self):
        original = DelegatedRequestContext(
            principal_id="user-789",
            principal_type="user",
            workspace_id="ws-ghi",
            scopes=["execute"],
            delegate_id="test-delegate",
            resource_type="script",
            resource_id="script-round",
        )
        json_str = original.model_dump_json()
        restored = DelegatedRequestContext.model_validate_json(json_str)
        assert restored == original

    def test_default_principal_type(self):
        ctx = DelegatedRequestContext(
            principal_id="user-1",
            workspace_id="ws-1",
            scopes=[],
            delegate_id="d-1",
            resource_type="script",
            resource_id="s-1",
        )
        assert ctx.principal_type == "user"
