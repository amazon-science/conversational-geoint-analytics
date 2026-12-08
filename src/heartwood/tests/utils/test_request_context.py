"""Tests for heartwood RequestContext model."""

import pytest

from fangorn.heartwood import PlatformRole, RequestContext


@pytest.fixture
def request_context():
    """Provide a RequestContext fixture."""
    return RequestContext(
        principal_id="user-123",
        principal_type="user",
        workspace_id="ws-abc123",
        auth_token="jwt-token-value",
        execution_id="exec-456",
        scopes=["read", "write"],
    )


class TestRequestContext:
    def test_basic_creation(self, request_context):
        assert request_context.principal_id == "user-123"
        assert request_context.principal_type == "user"
        assert request_context.workspace_id == "ws-abc123"
        assert request_context.auth_token == "jwt-token-value"

    def test_execution_id(self, request_context):
        assert request_context.execution_id == "exec-456"

    def test_scopes(self, request_context):
        assert request_context.scopes == ["read", "write"]

    @pytest.mark.parametrize(
        ("scopes", "granted"),
        [(["read", "write"], True), (["*"], True), (["read", "execute"], False)],
    )
    def test_a_scope_is_granted_by_name_or_wildcard(
        self, request_context, scopes, granted
    ):
        context = request_context.model_copy(update={"scopes": scopes})

        assert context.has_scope("write") is granted

    def test_frozen_model(self, request_context):
        with pytest.raises(Exception):
            request_context.workspace_id = "ws-different"

    def test_with_execution_id(self, request_context):
        new_ctx = request_context.with_execution_id("exec-789")
        assert new_ctx.execution_id == "exec-789"
        assert request_context.execution_id == "exec-456"  # Original unchanged

    def test_to_headers_basic(self, request_context):
        headers = request_context.to_headers()
        assert headers["Authorization"] == "Bearer jwt-token-value"
        assert "ws-abc123" in headers.values()

    def test_to_headers_includes_execution_id(self, request_context):
        headers = request_context.to_headers()
        assert any("exec-456" in v for v in headers.values())

    def test_to_headers_without_execution_id(self):
        ctx = RequestContext(
            principal_id="user-123",
            workspace_id="ws-abc123",
            auth_token="jwt-token",
        )
        headers = ctx.to_headers()
        assert "Authorization" in headers

    def test_default_delegation_fields(self, request_context):
        assert request_context.delegate_id is None
        assert request_context.is_delegated is False

    def test_delegated_context(self):
        ctx = RequestContext(
            principal_id="user-123",
            workspace_id="ws-abc123",
            auth_token="jwt-token",
            delegate_id="agent-geospatial",
            is_delegated=True,
        )
        assert ctx.is_delegated is True
        assert ctx.delegate_id == "agent-geospatial"

    def test_default_principal_type(self):
        ctx = RequestContext(
            principal_id="user-123",
            workspace_id="ws-abc123",
            auth_token="jwt-token",
        )
        assert ctx.principal_type == "user"

    def test_service_principal_type(self):
        ctx = RequestContext(
            principal_id="service:entmoot",
            principal_type="service",
            workspace_id="ws-abc123",
            auth_token="jwt-token",
        )
        assert ctx.principal_type == "service"


class TestPlatformRole:
    """The platform axis on RequestContext.

    Platform role is deliberately orthogonal to workspace role: a workspace
    ``owner`` holds ``manage`` inside its own workspace and is not a platform
    administrator. These tests pin that separation and the delegation carve-out.
    """

    def test_defaults_to_no_platform_role(self, request_context):
        """Fail closed: authority has to be granted, never assumed."""
        assert request_context.platform_role is PlatformRole.NONE
        assert request_context.is_platform_admin is False

    def test_admin_role_derives_the_boolean(self):
        ctx = RequestContext(
            principal_id="user-123",
            workspace_id="ws-abc123",
            auth_token="jwt-token",
            platform_role=PlatformRole.ADMIN,
        )
        assert ctx.is_platform_admin is True

    def test_workspace_manage_scope_confers_no_platform_role(self):
        """The exact conflation the platform axis exists to undo."""
        ctx = RequestContext(
            principal_id="user-123",
            workspace_id="ws-abc123",
            auth_token="jwt-token",
            scopes=["read", "write", "execute", "manage"],
        )
        assert ctx.is_platform_admin is False

    def test_role_survives_a_serialization_round_trip(self):
        """Warden returns this model to Xylem as JSON; the gate reads it there."""
        ctx = RequestContext(
            principal_id="user-123",
            workspace_id="ws-abc123",
            auth_token="jwt-token",
            platform_role=PlatformRole.ADMIN,
        )
        revived = RequestContext.model_validate(ctx.model_dump())
        assert revived.platform_role is PlatformRole.ADMIN
        assert revived.is_platform_admin is True

    def test_model_copy_preserves_the_role(self):
        """``with_execution_id`` and the middleware both go through model_copy."""
        ctx = RequestContext(
            principal_id="user-123",
            workspace_id="ws-abc123",
            auth_token="jwt-token",
            platform_role=PlatformRole.ADMIN,
        )
        assert ctx.model_copy(update={"execution_id": "e1"}).is_platform_admin is True

    def test_a_delegated_context_drops_the_platform_role(self):
        """A scheduled script must not inherit its grantor's platform reach.

        Normalized, not rejected. Delegating an existing context is a legitimate
        transition — the worker does it with ``model_copy`` on the user's context
        — so raising here did not prevent the unsafe object being built (
        ``model_copy`` runs no validators) and instead blew up later when that
        context was serialized and re-validated across the job boundary.
        """
        ctx = RequestContext(
            principal_id="user-123",
            workspace_id="ws-abc123",
            auth_token="jwt-token",
            delegate_id="agent-geospatial",
            is_delegated=True,
            platform_role=PlatformRole.ADMIN,
        )
        assert ctx.platform_role is PlatformRole.NONE
        assert ctx.is_platform_admin is False

    def test_delegating_by_model_copy_cannot_report_admin(self):
        """The worker's actual transition, which bypasses validation.

        ``application/worker.py`` delegates a live context with
        ``model_copy(update={"is_delegated": True, ...})``. pydantic runs no
        validators for that, so the stored role survives — the property has to
        refuse on its own, or an admin's delegated script would pass
        ``require_platform_admin``.
        """
        admin = RequestContext(
            principal_id="user-123",
            workspace_id="ws-abc123",
            auth_token="jwt-token",
            platform_role=PlatformRole.ADMIN,
        )
        assert admin.is_platform_admin is True

        delegated = admin.model_copy(
            update={
                "is_delegated": True,
                "delegate_id": "entmoot-worker",
            }
        )
        assert delegated.is_platform_admin is False

    def test_a_delegated_context_survives_a_serialization_round_trip(self):
        """The regression that took down every delegated agent execution.

        The worker serializes the delegated context across the job boundary and
        it is re-validated on the far side. A validator that *rejected* the
        delegated-plus-role combination turned that hop into a hard failure for
        an admin's own agent runs.
        """
        delegated = RequestContext(
            principal_id="user-123",
            workspace_id="ws-abc123",
            auth_token="jwt-token",
            platform_role=PlatformRole.ADMIN,
        ).model_copy(
            update={
                "is_delegated": True,
                "delegate_id": "entmoot-worker",
            }
        )

        revived = RequestContext.model_validate(delegated.model_dump())

        assert revived.platform_role is PlatformRole.NONE
        assert revived.is_platform_admin is False

    def test_a_delegated_context_with_no_platform_role_is_fine(self):
        ctx = RequestContext(
            principal_id="user-123",
            workspace_id="ws-abc123",
            auth_token="jwt-token",
            delegate_id="agent-geospatial",
            is_delegated=True,
        )
        assert ctx.is_delegated is True
        assert ctx.is_platform_admin is False
