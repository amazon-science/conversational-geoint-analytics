"""Request context model for Fangorn platform.

This module defines the unified RequestContext model that carries identity,
workspace, and authorization information through the call chain.
"""

from collections.abc import Collection
from enum import StrEnum
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from fangorn.heartwood.exceptions.auth import DelegatedExecutionError
from fangorn.heartwood.utils.constants import (
    HEADER_EXECUTION_ID,
    HEADER_WORKSPACE_ID,
)

# Valid principal types for the platform
PrincipalType = Literal["user", "service", "execution"]


class PlatformRole(StrEnum):
    """A principal's platform-wide role, orthogonal to workspace membership.

    An enum rather than a boolean because platform authority is not naturally
    binary: as the platform's user base grows, "may read every workspace's
    audit trail" and "may mutate the MCP registry" are different powers held by
    different people. A ``bool`` forces every such distinction to be a new
    field, and every gate to re-derive its own meaning from a set of flags.

    Resolved by Warden from *verified* identity claims — never from workspace
    role. A workspace ``owner`` holds ``manage`` inside its own workspace and is
    still :attr:`NONE` here.

    Adding a member is a two-sided change: name it here, and give it a
    ``require_*`` gate in ``fangorn.warden.client.fastapi``. A role no gate honours is
    an admin UI whose every button 403s.
    """

    NONE = "none"
    ADMIN = "admin"


class RequestContext(BaseModel):
    """Unified context for identity and authorization.

    This model carries identity, workspace, and authorization information
    through HTTP requests and service calls. It is the single source of
    truth for authentication context across Entmoot, Xylem, and Roots.

    The execution_id is minted by Warden on the first /authorize call and
    represents the authorized combination of (principal + JWT + workspace +
    scopes). It flows through all downstream operations
    as the audit trail anchor. Warden always re-validates these values on
    each request.

    OTEL handles distributed tracing via the traceparent header automatically,
    so trace_id and request_id are not included here.

    Warden returns this model directly from /authorize with auth_token included.
    """

    model_config = ConfigDict(frozen=True)

    # Identity (Warden returns these)
    principal_id: str = Field(
        description="Principal identifier (e.g., user-123, service:entmoot)",
    )
    principal_type: PrincipalType = Field(
        default="user",
        description="Principal type: user, service, or execution",
    )
    workspace_id: str = Field(
        description="Primary workspace ID for data isolation (write access)",
    )
    execution_id: str | None = Field(
        default=None,
        description="Warden-minted execution ID for audit trail",
    )
    scopes: list[str] = Field(
        default_factory=list,
        description="Granted scopes for authorization",
    )
    platform_role: PlatformRole = Field(
        default=PlatformRole.NONE,
        description=(
            "The principal's platform-wide role. Resolved by Warden, which owns "
            "the role-name mapping, so downstream services need no copy of "
            "platform_admin_roles. Distinct from scopes, which are "
            "workspace-role derived: a workspace owner holds 'manage' within "
            "its own workspace and is still 'none' here."
        ),
    )

    # Propagation (Warden includes this in response)
    auth_token: str = Field(
        description="Original JWT for propagation to downstream services",
    )

    # Delegation fields (for async agent execution)
    delegate_id: str | None = Field(
        default=None,
        description="Agent/service acting on behalf of principal (delegation)",
    )
    is_delegated: bool = Field(
        default=False,
        description="Whether this is a delegated execution",
    )

    @model_validator(mode="before")
    @classmethod
    def _reject_the_retired_admin_flag(cls, data):
        """Refuse the old ``is_platform_admin=`` constructor argument.

        It is a read-only property now, so pydantic would drop it silently under
        the default ``extra="ignore"`` and hand back a context with NO platform
        role — a caller trying to grant admin would instead quietly deny it.
        Extras stay permitted in general so a newer Warden can add a field
        without breaking an older Xylem mid-rollout; only this one renamed field
        is an error, because for it "ignored" and "wrong" are the same thing.
        """
        if isinstance(data, dict) and "is_platform_admin" in data:
            raise ValueError(
                "is_platform_admin is derived from platform_role and cannot be "
                "set. Pass platform_role=PlatformRole.ADMIN instead."
            )
        return data

    @model_validator(mode="before")
    @classmethod
    def _delegation_drops_the_platform_role(cls, data):
        """Normalize a delegated context to hold no platform role.

        A scheduled script running under an admin's delegation must not inherit
        that admin's platform-global reach — otherwise unattended code could
        mutate the server registry.

        Normalized rather than rejected, which is the important part. Delegating
        an existing context is a legitimate transition that the worker performs
        by ``model_copy(update={"is_delegated": True, ...})`` on the *user's*
        context — and ``model_copy`` runs no validators, so a rejecting validator
        did not prevent that object being built. It only raised later, when the
        already-delegated context was serialized and re-validated across the job
        boundary, taking down every delegated agent execution. Dropping the role
        makes the transition mean what it should: delegation strips platform
        authority.

        The property below is the belt to this braces — it refuses to report
        admin for a delegated context however that context was built.
        """
        if isinstance(data, dict) and data.get("is_delegated"):
            data = {**data, "platform_role": PlatformRole.NONE}
        return data

    @property
    def is_platform_admin(self) -> bool:
        """Whether this principal holds the platform administrator role.

        Derived rather than stored so the role and the boolean cannot disagree.

        Returns False for a delegated execution unconditionally, even if the
        stored role says otherwise. ``model_copy`` bypasses validation, so a
        caller can flip ``is_delegated`` on a context that still carries a role;
        deriving the answer here means no such object can satisfy
        ``require_platform_admin`` regardless of how it was assembled.
        """
        return self.platform_role is PlatformRole.ADMIN and not self.is_delegated

    def has_scope(self, scope: str) -> bool:
        """Whether this context's token carries ``scope``; see :func:`grants_scope`."""
        return grants_scope(self.scopes, scope)

    def require_idp_token(self, operation: str = "external service call") -> str:
        """Return the auth token, raising if this is a delegated execution.

        Delegated executions (e.g., scheduled scripts) carry a Warden
        execution token, not an IdP token. External services that
        require IdP authentication will reject it. Call this method
        instead of accessing auth_token directly when the token will
        be sent to a service outside the Fangorn platform.

        Args:
            operation: Description of what needs the IdP token, for
                the error message.

        Returns:
            The auth token (when not delegated).

        Raises:
            DelegatedExecutionError: If this is a delegated execution
                and no IdP token is available.
        """
        if self.is_delegated:
            raise DelegatedExecutionError(
                f"Cannot perform '{operation}' in a scheduled/delegated execution. "
                f"This operation requires an IdP token, but delegated executions "
                f"use Warden execution tokens which are not accepted by external "
                f"services (delegate={self.delegate_id})."
            )
        return self.auth_token

    def with_execution_id(self, execution_id: str) -> Self:
        """Return a copy with a different execution_id.

        Args:
            execution_id: New execution ID to use

        Returns:
            New RequestContext with updated execution_id
        """
        return self.model_copy(update={"execution_id": execution_id})

    def to_headers(self) -> dict[str, str]:
        """Build HTTP headers for propagating this context downstream.

        Use this when making HTTP calls to other Fangorn services to ensure
        zero-trust context propagation. Warden will re-validate these values
        on each downstream request.

        Returns:
            Headers dict with Authorization and X-Fangorn-* headers

        Example:
            ```python
            headers = context.to_headers()
            response = await client.post(url, headers=headers, json=payload)
            ```
        """
        headers: dict[str, str] = {
            "Authorization": f"Bearer {self.auth_token}",
            HEADER_WORKSPACE_ID: self.workspace_id,
        }

        if self.execution_id:
            headers[HEADER_EXECUTION_ID] = self.execution_id

        return headers


def grants_scope(scopes: Collection[str], scope: str) -> bool:
    """Whether a token's ``scopes`` carry ``scope``: the scope itself, or ``*``.

    The one scope rule every service applies, whether it holds a
    ``RequestContext`` or a token's raw claims.

    Args:
        scopes: The scopes a token was minted with.
        scope: The scope a route or tool requires.

    Returns:
        True when ``scopes`` names ``scope`` exactly or holds the wildcard.
    """
    return "*" in scopes or scope in scopes
