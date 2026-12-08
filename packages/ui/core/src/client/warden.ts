/**
 * Warden service client — workspaces, members.
 */

import type { ServiceClient } from "./http";
import { NotFoundError } from "./http";
import type {
    Workspace,
    WorkspaceSummary,
    WorkspaceType,
    CreateWorkspaceRequest,
    CreateWorkspaceResponse,
    WardenUser,
    WorkspaceMember,
    AddMemberRequest,
    UpdateMemberRoleRequest,
} from "../types/workspace";
import type { PaginatedResponse } from "../types/pagination";

export class WardenClient {
    constructor(private readonly http: ServiceClient) {}

    // -----------------------------------------------------------------------
    // Workspaces
    // -----------------------------------------------------------------------

    async listWorkspaces(
        workspaceType?: WorkspaceType,
        limit?: number,
        cursor?: string,
    ): Promise<PaginatedResponse<WorkspaceSummary>> {
        const params: Record<string, string | number | boolean> = {};
        if (workspaceType) params.workspace_type = workspaceType;
        if (limit) params.limit = limit;
        if (cursor) params.cursor = cursor;
        return this.http.get<PaginatedResponse<WorkspaceSummary>>(
            "/workspaces",
            params,
        );
    }

    async createWorkspace(
        request: CreateWorkspaceRequest,
    ): Promise<CreateWorkspaceResponse> {
        return this.http.post<CreateWorkspaceResponse>(
            "/workspaces",
            request,
        );
    }

    async getWorkspace(workspaceId: string): Promise<Workspace> {
        try {
            return await this.http.get<Workspace>(
                `/workspaces/${encodeURIComponent(workspaceId)}`,
            );
        } catch (e: unknown) {
            if (
                e &&
                typeof e === "object" &&
                "status" in e &&
                (e as { status: number }).status === 404
            ) {
                throw new NotFoundError(
                    `Workspace not found: ${workspaceId}`,
                );
            }
            throw e;
        }
    }

    async updateWorkspace(
        workspaceId: string,
        data: { name?: string; settings?: Record<string, unknown> },
    ): Promise<Workspace> {
        return this.http.patch<Workspace>(
            `/workspaces/${encodeURIComponent(workspaceId)}`,
            data,
        );
    }

    async deleteWorkspace(workspaceId: string): Promise<void> {
        await this.http.delete<void>(
            `/workspaces/${encodeURIComponent(workspaceId)}`,
        );
    }

    // -----------------------------------------------------------------------
    // Users
    // -----------------------------------------------------------------------

    /**
     * Search the user directory by email or name, to add a member. Warden
     * refuses a query shorter than 3 characters (once trimmed) and answers
     * only who each user is (`WardenUser`), never their role or ban state.
     */
    async searchUsers(
        query: string,
    ): Promise<{ users: WardenUser[]; count: number }> {
        return this.http.get<{ users: WardenUser[]; count: number }>(
            "/users/search",
            { q: query },
        );
    }

    // -----------------------------------------------------------------------
    // Members
    // -----------------------------------------------------------------------

    async listMembers(
        workspaceId: string,
        opts?: { cursor?: string; limit?: number },
    ): Promise<PaginatedResponse<WorkspaceMember>> {
        const params: Record<string, string | number | boolean> = {};
        if (opts?.cursor) params.cursor = opts.cursor;
        if (opts?.limit != null) params.limit = opts.limit;
        return this.http.get<PaginatedResponse<WorkspaceMember>>(
            `/workspaces/${encodeURIComponent(workspaceId)}/members`,
            params,
        );
    }

    async addMember(
        workspaceId: string,
        request: AddMemberRequest,
    ): Promise<WorkspaceMember> {
        return this.http.post<WorkspaceMember>(
            `/workspaces/${encodeURIComponent(workspaceId)}/members`,
            request,
        );
    }

    async updateMemberRole(
        workspaceId: string,
        userId: string,
        request: UpdateMemberRoleRequest,
    ): Promise<WorkspaceMember> {
        return this.http.patch<WorkspaceMember>(
            `/workspaces/${encodeURIComponent(workspaceId)}/members/${encodeURIComponent(userId)}`,
            request,
        );
    }

    async removeMember(
        workspaceId: string,
        userId: string,
    ): Promise<void> {
        await this.http.delete(
            `/workspaces/${encodeURIComponent(workspaceId)}/members/${encodeURIComponent(userId)}`,
        );
    }
}
