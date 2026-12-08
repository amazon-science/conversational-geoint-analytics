/**
 * Gateway client — MCP server management, tool discovery, and invocation.
 *
 * The gateway routes live under Xylem's API path (/xylem/api/v1/gateway/*),
 * so GatewayClient shares the Xylem ServiceClient and prefixes /gateway/.
 */

import type { ServiceClient } from "./http";
import type { PaginatedResponse } from "../types/pagination";
import type {
    AllServersHealthResult,
    ServerContract,
    ServerCreateRequest,
    ServerHealthResult,
    ServerOperations,
    ServerRefreshResult,
    ServerRegistration,
    ServerTool,
    ServerToolsResult,
    ToolOverrideRequest,
    ToolSearchResult,
    UnscopedToolsAudit,
    ToolInvocationResult,
    ToolInvokeOptions,
} from "../types/gateway";

export class GatewayClient {
    constructor(
        /** Xylem ServiceClient — gateway routes are at /gateway/* under the xylem base. */
        private readonly http: ServiceClient,
    ) {}

    // -----------------------------------------------------------------------
    // Server management
    // -----------------------------------------------------------------------

    /**
     * List servers — the contract facet, so no endpoint or metadata.
     *
     * Read-gated, so any workspace member can explore the registry. Operational
     * detail needs `getServerOperations`, which is platform-admin only.
     */
    async listServers(
        limit?: number,
        cursor?: string,
    ): Promise<PaginatedResponse<ServerContract>> {
        const params: Record<string, string | number | boolean> = {};
        if (limit != null) params.limit = limit;
        if (cursor) params.cursor = cursor;
        return this.http.get<PaginatedResponse<ServerContract>>(
            "/gateway/servers",
            params,
        );
    }

    async getServer(serverId: string): Promise<ServerContract> {
        return this.http.get<ServerContract>(
            `/gateway/servers/${encodeURIComponent(serverId)}`,
        );
    }

    /**
     * A server's operational detail — where it lives, how it is polled.
     *
     * Platform-admin only; Xylem answers 403 for anyone else. Kept a separate
     * call rather than folded into `getServer` so a non-admin surface never
     * asks for it and never has to handle that 403.
     */
    async getServerOperations(serverId: string): Promise<ServerOperations> {
        return this.http.get<ServerOperations>(
            `/gateway/servers/${encodeURIComponent(serverId)}/operations`,
        );
    }

    /**
     * Register (or update) an MCP server.
     *
     * Platform-admin only — a registration is visible to every workspace, so
     * Xylem gates this on `require_platform_admin` and returns 403 for anyone
     * else, workspace owners included.
     */
    async registerServer(
        request: ServerCreateRequest,
    ): Promise<ServerRegistration> {
        return this.http.post<ServerRegistration>("/gateway/servers", request);
    }

    /** Unregister an MCP server. Platform-admin only, like registerServer. */
    async unregisterServer(
        serverId: string,
    ): Promise<{ status: string; server_id: string }> {
        return this.http.delete<{ status: string; server_id: string }>(
            `/gateway/servers/${encodeURIComponent(serverId)}`,
        );
    }

    /**
     * Force re-introspection of a server's tools.
     *
     * Platform-admin only. It reads as non-destructive but wipes the server's
     * whole tool projection and rebuilds it from whatever the target answers to
     * this caller. A server that builds its tool set at runtime publishes
     * through `POST /servers/{id}/refresh/self` instead.
     */
    async refreshServer(serverId: string): Promise<ServerRefreshResult> {
        return this.http.post<ServerRefreshResult>(
            `/gateway/servers/${encodeURIComponent(serverId)}/refresh`,
        );
    }

    /** Live health probe for one server (not the stored `health_status`). */
    async getServerHealth(serverId: string): Promise<ServerHealthResult> {
        return this.http.get<ServerHealthResult>(
            `/gateway/servers/${encodeURIComponent(serverId)}/health`,
        );
    }

    /** Live health probe for every registered server. */
    async getAllServerHealth(): Promise<AllServersHealthResult> {
        return this.http.get<AllServersHealthResult>("/gateway/health");
    }

    // -----------------------------------------------------------------------
    // Per-server tools and curation
    // -----------------------------------------------------------------------

    /**
     * The tools one server exposes, as the caller may see them.
     *
     * Read-gated. `definition` on each entry is the effective tool; `override`
     * and `introspected` arrive only for a platform admin. Withheld tools are
     * absent for everyone else but counted in `hidden_count`.
     */
    async listServerTools(serverId: string): Promise<ServerToolsResult> {
        return this.http.get<ServerToolsResult>(
            `/gateway/servers/${encodeURIComponent(serverId)}/tools`,
        );
    }

    /** One tool's effective definition, with its schemas. */
    async getServerTool(serverId: string, toolName: string): Promise<ServerTool> {
        return this.http.get<ServerTool>(
            `/gateway/servers/${encodeURIComponent(serverId)}/tools/` +
                `${encodeURIComponent(toolName)}`,
        );
    }

    /**
     * Curate a tool — reword it, narrow its schema, or withhold it.
     *
     * Platform-admin only, whatever the tool's workspace stamp: a tool's
     * definition is what every agent that can reach it is told the tool does.
     * The curation survives the next refresh.
     */
    async putToolOverride(
        serverId: string,
        toolName: string,
        override: ToolOverrideRequest,
    ): Promise<ServerTool> {
        return this.http.put<ServerTool>(
            `/gateway/servers/${encodeURIComponent(serverId)}/tools/` +
                `${encodeURIComponent(toolName)}/override`,
            override,
        );
    }

    /** Revert a tool to exactly what its server advertises. Idempotent. */
    async deleteToolOverride(
        serverId: string,
        toolName: string,
    ): Promise<ServerTool> {
        return this.http.delete<ServerTool>(
            `/gateway/servers/${encodeURIComponent(serverId)}/tools/` +
                `${encodeURIComponent(toolName)}/override`,
        );
    }

    // -----------------------------------------------------------------------
    // Tool discovery
    // -----------------------------------------------------------------------

    /**
     * Enumerate the caller's authorized tool set — no query, no paging.
     *
     * Scoped to the caller's workspace, so workspace-scoped tools belonging to
     * other workspaces are not counted. Fine for "is this server serving
     * anything"; not an authoritative platform-wide inventory.
     */
    async listTools(opts?: {
        serverId?: string;
        toolGroup?: string;
    }): Promise<{ results: ToolSearchResult[]; count: number }> {
        const params: Record<string, string> = {};
        if (opts?.serverId) params.server_id = opts.serverId;
        if (opts?.toolGroup) params.tool_group = opts.toolGroup;
        return this.http.get<{ results: ToolSearchResult[]; count: number }>(
            "/gateway/tools",
            params,
        );
    }

    /**
     * Tools with no workspace scope — the scoping audit.
     *
     * Xylem gates this on the platform-admin role (the report spans every
     * workspace); surface its 403 rather than guessing at the caller's
     * authority client-side.
     */
    async getUnscopedToolsAudit(): Promise<UnscopedToolsAudit> {
        return this.http.get<UnscopedToolsAudit>("/gateway/tools/audit/unscoped");
    }

    // -----------------------------------------------------------------------
    // Tool invocation
    // -----------------------------------------------------------------------

    async invokeTool(
        serverId: string,
        toolName: string,
        args: Record<string, unknown>,
        opts?: ToolInvokeOptions,
    ): Promise<ToolInvocationResult> {
        const body: Record<string, unknown> = { arguments: args };
        if (opts?.persist != null) body.persist = opts.persist;
        // tool_call_meta is intentionally omitted — the server synthesizes it
        // from the request context (see invoke.py fallback).
        return this.http.post<ToolInvocationResult>(
            `/gateway/tools/${encodeURIComponent(serverId)}/${encodeURIComponent(toolName)}/invoke`,
            body,
        );
    }
}
