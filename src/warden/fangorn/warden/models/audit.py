"""Audit event models for authorization decision logging."""

from datetime import datetime

from pydantic import BaseModel, Field


class AuditEvent(BaseModel):
    """An immutable authorization audit log entry."""

    id: str = Field(description="Unique audit event ID")
    event_time: datetime = Field(description="When the decision was made")
    principal_id: str = Field(description="Who requested access")
    principal_type: str | None = Field(
        default=None, description="Type of principal (user, service, execution)"
    )
    workspace_id: str | None = Field(default=None, description="Workspace context")
    action: str | None = Field(default=None, description="Action attempted")
    resource: str | None = Field(default=None, description="Resource accessed")
    decision: str = Field(description="Decision: allowed or denied")
    reason: str | None = Field(default=None, description="Explanation of decision")
    delegate_id: str | None = Field(
        default=None, description="Delegate ID if delegated execution"
    )
    execution_id: str | None = Field(
        default=None, description="Execution ID from token"
    )
    request_id: str | None = Field(
        default=None, description="Warden request ID for correlation"
    )
    metadata: dict = Field(default_factory=dict, description="Additional context")


class AuditQueryResponse(BaseModel):
    """Response for querying audit events."""

    events: list[AuditEvent] = Field(description="Audit events")
    total: int = Field(description="Total matching events")
