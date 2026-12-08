"""Authorization request and response models.

These models define the contract for authorization decisions across the platform.
Services use AuthzRequest to ask "can subject X perform action Y on resource Z?"
and receive an AuthzResponse with the decision.
"""

from datetime import UTC, datetime

from pydantic import BaseModel, Field

from fangorn.heartwood import RequestContext
from fangorn.heartwood.exceptions.codes import ErrorCode


class AuthzRequest(BaseModel):
    """Authorization request for a single access decision.

    Attributes:
        subject: The entity requesting access (user ID, service name, agent ID)
        action: The action being requested (read, write, execute, manage,
            write_output)
        resource: The resource being accessed (tool:esri/Query, dataset:abc123)
        context: Additional context for policy evaluation (workspace, session, etc.)
    """

    subject: str = Field(description="Entity requesting access")
    action: str = Field(description="Action being requested")
    resource: str = Field(description="Resource being accessed")
    context: dict[str, str] = Field(
        default_factory=dict,
        description="Additional context for policy evaluation",
    )


class AuthzResponse(BaseModel):
    """Authorization decision response.

    Attributes:
        version: Contract version for API evolution
        authorized: Whether access is permitted
        reason: Human-readable explanation of the decision
        request_id: Unique identifier for audit trail
        evaluated_at: Timestamp of the decision
        principal: RequestContext with identity and auth_token (present when authorized)
    """

    version: str = Field(
        default="1",
        description="Contract version for API evolution",
    )
    authorized: bool = Field(description="Whether access is permitted")
    reason: str = Field(
        default="",
        description="Explanation of the decision",
    )
    error_code: ErrorCode | None = Field(
        default=None,
        description="Structured error code for denials (None when authorized)",
    )
    request_id: str = Field(
        default="",
        description="Unique identifier for audit trail",
    )
    evaluated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="Timestamp of the decision",
    )
    principal: RequestContext | None = Field(
        default=None,
        description="RequestContext with identity and auth_token (present when authorized)",
    )


class TokenInfo(BaseModel):
    """Decoded token information.

    Attributes:
        sub: Subject (user ID)
        email: User email if available
        preferred_username: Username if available
        realm_access: Realm-level roles
        resource_access: Client-level roles
        exp: Token expiration timestamp
    """

    sub: str = Field(description="Subject (user ID)")
    email: str | None = Field(default=None, description="User email")
    preferred_username: str | None = Field(default=None, description="Username")
    realm_access: dict = Field(
        default_factory=dict,
        description="Realm-level roles",
    )
    resource_access: dict = Field(
        default_factory=dict,
        description="Client-level roles",
    )
    exp: int = Field(description="Token expiration timestamp")
