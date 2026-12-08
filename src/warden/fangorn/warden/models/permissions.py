"""Resource permission models for fine-grained access control.

These models define the data structures for resource-level permissions:
"can subject X perform action Y on resource Z in workspace W?"
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

SubjectType = Literal["user", "role", "service", "agent"]
PermissionAction = Literal["read", "write", "execute", "manage", "*"]


class ResourcePermission(BaseModel):
    """A resource-level permission grant."""

    id: str = Field(description="Unique permission ID (perm-xxx)")
    workspace_id: str | None = Field(
        default=None,
        description="Workspace scope (None = platform-level)",
    )
    subject_id: str = Field(description="Who the permission is for")
    subject_type: SubjectType = Field(
        default="user",
        description="Type of subject (user, role, service, agent)",
    )
    action: PermissionAction = Field(description="Permitted action")
    resource_type: str = Field(
        description="Type of resource (e.g. 'tool', 'dataset')",
    )
    resource_id: str = Field(
        description="Specific resource ID or '*' for wildcard",
    )
    granted_by: str = Field(description="User who created this grant")
    expires_at: datetime | None = Field(
        default=None,
        description="When the grant expires (None = permanent)",
    )
    created_at: datetime = Field(description="When the grant was created")
    revoked_at: datetime | None = Field(
        default=None,
        description="When the grant was revoked (soft delete)",
    )
    revoked_by: str | None = Field(
        default=None,
        description="Who revoked the grant (audit trail)",
    )
    conditions: dict = Field(
        default_factory=dict,
        description="Additional conditions for the grant",
    )


class CreatePermissionRequest(BaseModel):
    """Request to create a resource permission."""

    subject_id: str = Field(
        min_length=1,
        max_length=255,
        description="Who the permission is for",
    )
    subject_type: SubjectType = Field(
        default="user",
        description="Type of subject",
    )
    action: PermissionAction = Field(description="Action to permit")
    resource_type: str = Field(
        min_length=1,
        max_length=100,
        description="Type of resource",
    )
    resource_id: str = Field(
        min_length=1,
        max_length=255,
        description="Specific resource ID or '*' for wildcard",
    )
    expires_at: datetime | None = Field(
        default=None,
        description="Optional expiration time",
    )
    conditions: dict = Field(
        default_factory=dict,
        description="Optional conditions",
    )


class CreatePermissionResponse(BaseModel):
    """Response after creating a permission."""

    permission: ResourcePermission = Field(
        description="The created permission",
    )


class PermissionCheckRequest(BaseModel):
    """Request to check a permission (dry-run)."""

    subject_id: str = Field(description="User or entity to check")
    action: PermissionAction = Field(description="Action to check")
    resource_type: str = Field(description="Resource type")
    resource_id: str = Field(description="Resource ID")


class PermissionCheckResponse(BaseModel):
    """Response from a permission check."""

    allowed: bool = Field(description="Whether the action is permitted")
    reason: str = Field(description="Explanation of the decision")
    matched_permission_id: str | None = Field(
        default=None,
        description="ID of the permission that matched (if allowed)",
    )


class PermissionListResponse(BaseModel):
    """Response for listing permissions."""

    permissions: list[ResourcePermission] = Field(
        description="List of permissions",
    )
    total: int = Field(description="Total number of permissions")


class BatchPermissionCheckItem(BaseModel):
    """A single item in a batch permission check."""

    subject_id: str = Field(description="User or entity to check")
    action: PermissionAction = Field(description="Action to check")
    resource_type: str = Field(description="Resource type")
    resource_id: str = Field(description="Resource ID")


class BatchPermissionCheckRequest(BaseModel):
    """Request to check multiple permissions at once."""

    checks: list[BatchPermissionCheckItem] = Field(
        min_length=1,
        max_length=100,
        description="List of permission checks (max 100)",
    )
    subject_roles: list[str] = Field(
        default_factory=list,
        description="Roles held by the subjects (for role-level grants)",
    )


class BatchPermissionCheckResult(BaseModel):
    """Result for a single permission check in a batch."""

    resource_id: str = Field(description="Resource ID that was checked")
    resource_type: str = Field(description="Resource type that was checked")
    action: str = Field(description="Action that was checked")
    allowed: bool = Field(description="Whether the action is permitted")
    matched_permission_id: str | None = Field(
        default=None,
        description="ID of the permission that matched",
    )


class BatchPermissionCheckResponse(BaseModel):
    """Response from a batch permission check."""

    results: list[BatchPermissionCheckResult] = Field(
        description="Results for each check in order",
    )
