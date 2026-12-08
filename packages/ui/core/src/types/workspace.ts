/**
 * Workspace and authorization types.
 */

export type WorkspaceType = "personal" | "team";
/** Mirrors Warden's `WorkspaceRole` (`warden/models/workspace.py`). */
export type WorkspaceRole = "owner" | "member" | "viewer";

export interface Workspace {
    id: string;
    name: string;
    workspace_type: WorkspaceType;
    owner_id: string | null;
    created_at: string;
    archived_at: string | null;
    settings: Record<string, unknown>;
}

export interface WorkspaceSummary {
    id: string;
    name: string;
    role: WorkspaceRole;
    member_count: number;
    created_at: string;
}

export interface CreateWorkspaceRequest {
    name: string;
    workspace_type?: WorkspaceType;
}

export interface CreateWorkspaceResponse {
    workspace: Workspace;
}

// ---------------------------------------------------------------------------
// Auth
// ---------------------------------------------------------------------------

export interface UserProfile {
    user_id: string;
    name?: string;
    email?: string;
    roles?: string[];
    preferences?: Record<string, unknown>;
    metadata?: Record<string, unknown>;
}

export interface AuthState {
    isAuthenticated: boolean;
    isLoading: boolean;
    user: UserProfile | null;
    error: string | null;
}

// ---------------------------------------------------------------------------
// Users
// ---------------------------------------------------------------------------

export interface WardenUser {
    id: string;
    email: string;
    name?: string;
    image?: string;
}

// ---------------------------------------------------------------------------
// Members
// ---------------------------------------------------------------------------

export interface WorkspaceMember {
    user_id: string;
    email?: string;
    name?: string;
    role: WorkspaceRole;
    joined_at: string;
}

export interface AddMemberRequest {
    user_id: string;
    role: WorkspaceRole;
}

export interface UpdateMemberRoleRequest {
    role: WorkspaceRole;
}

// ---------------------------------------------------------------------------
// Permissions
// ---------------------------------------------------------------------------

export interface Permission {
    id: string;
    subject_id: string;
    subject_type: "user" | "service";
    action: string;
    resource_type: string;
    resource_id: string;
    granted_by: string;
    expires_at?: string;
    conditions?: Record<string, unknown>;
}

export interface CreatePermissionRequest {
    subject_id: string;
    subject_type: "user" | "service";
    action: string;
    resource_type: string;
    resource_id: string;
    expires_at?: string;
    conditions?: Record<string, unknown>;
}

export interface PermissionCheckRequest {
    subject_id?: string;
    action: string;
    resource_type: string;
    resource_id: string;
}

export interface PermissionCheckResult {
    allowed: boolean;
    reason?: string;
}

// ---------------------------------------------------------------------------
// Audit
// ---------------------------------------------------------------------------

export interface AuditEvent {
    id: string;
    principal_id: string;
    decision: "allowed" | "denied";
    action: string;
    resource: string;
    workspace_id: string;
    timestamp: string;
    details?: Record<string, unknown>;
}
