"""Workspace and membership models for Warden admin API.

These models define the data structures for workspace management,
member operations, and API request/response contracts.
"""

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field


class WorkspaceType(StrEnum):
    """Type of workspace determining behavior and access.

    - personal: Auto-created, single owner, no members, private
    - team: Invite-only, multiple members with roles

    A workspace is readable by its members only; there is no public type.
    """

    PERSONAL = "personal"
    TEAM = "team"


WorkspaceRole = Literal["owner", "member", "viewer"]


class Workspace(BaseModel):
    """Workspace entity."""

    id: str = Field(description="Unique identifier (ws-xxx)")
    name: str = Field(description="Human-readable name")
    workspace_type: WorkspaceType = Field(
        default=WorkspaceType.TEAM,
        description="Type of workspace (personal or team)",
    )
    owner_id: str | None = Field(
        default=None,
        description="User ID of workspace owner",
    )
    created_at: datetime = Field(description="When the workspace was created")
    archived_at: datetime | None = Field(
        default=None,
        description="When the workspace was archived (soft delete)",
    )
    settings: dict = Field(
        default_factory=dict,
        description="Workspace-specific settings",
    )


class WorkspaceSummary(BaseModel):
    """Summary view of a workspace for list responses."""

    id: str = Field(description="Unique identifier (ws-xxx)")
    name: str = Field(description="Human-readable name")
    role: WorkspaceRole = Field(description="Current user's role in this workspace")
    member_count: int = Field(description="Number of members in the workspace")
    created_at: datetime = Field(description="When the workspace was created")


class WorkspaceMember(BaseModel):
    """Workspace member with role information."""

    user_id: str = Field(description="User's ID")
    email: str | None = Field(default=None, description="User's email address")
    name: str | None = Field(default=None, description="User's display name")
    role: WorkspaceRole = Field(description="User's role in the workspace")
    joined_at: datetime = Field(description="When the user joined the workspace")
    invited_by: str | None = Field(
        default=None,
        description="User ID of who invited this member",
    )


class WorkspaceMembership(BaseModel):
    """User's membership in a workspace (from user's perspective)."""

    user_id: str = Field(description="User's ID")
    workspace_id: str = Field(description="Workspace ID")
    role: WorkspaceRole = Field(description="User's role in the workspace")
    joined_at: datetime = Field(description="When the user joined the workspace")


class CreateWorkspaceRequest(BaseModel):
    """Request to create a new workspace."""

    name: str = Field(
        min_length=1,
        max_length=255,
        description="Human-readable workspace name",
    )
    workspace_type: WorkspaceType = Field(
        default=WorkspaceType.TEAM,
        description="Type of workspace (personal or team)",
    )


class CreateWorkspaceResponse(BaseModel):
    """Response after creating a workspace."""

    workspace: Workspace = Field(description="The created workspace")


class UpdateWorkspaceRequest(BaseModel):
    """Request to update a workspace."""

    name: str | None = Field(
        default=None,
        min_length=1,
        max_length=255,
        description="New workspace name",
    )
    settings: dict | None = Field(
        default=None,
        description="New workspace settings",
    )


class WorkspaceListResponse(BaseModel):
    """Response for listing workspaces."""

    workspaces: list[WorkspaceSummary] = Field(
        description="List of workspace summaries",
    )
    total: int = Field(description="Total number of workspaces")


class AddMemberRequest(BaseModel):
    """Request to add a member to a workspace."""

    user_id: str = Field(description="User ID to add")
    role: Literal["member", "viewer"] = Field(
        default="viewer",
        description="Role to assign (owner cannot be assigned on add — use role update to promote)",
    )


class UpdateMemberRoleRequest(BaseModel):
    """Request to update a member's role.

    Note: Owner role cannot be assigned via API to prevent privilege escalation.
    Owners can only be set during workspace creation or via direct database access.
    """

    role: Literal["owner", "member", "viewer"] = Field(
        description="New role (only workspace managers can promote to owner)",
    )


class MemberResponse(BaseModel):
    """Response with member details."""

    user_id: str = Field(description="User's ID")
    role: WorkspaceRole = Field(description="User's role in the workspace")
    joined_at: datetime = Field(description="When the user joined")
    invited_by: str | None = Field(
        default=None,
        description="User ID of who invited this member",
    )


class MemberListResponse(BaseModel):
    """Response for listing workspace members."""

    members: list[WorkspaceMember] = Field(description="List of workspace members")
    total: int = Field(description="Total number of members")
