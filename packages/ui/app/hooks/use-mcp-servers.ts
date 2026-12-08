"use client";

import {
    useInfiniteQuery,
    useMutation,
    useQuery,
    useQueryClient,
} from "@tanstack/react-query";
import type { QueryClient } from "@tanstack/react-query";
import { useFangorn } from "@fangorn/react";
import type {
    ServerRefreshResult,
    ServerToolsResult,
    ToolOverrideRequest,
} from "@fangorn/core";

/**
 * MCP registry hooks — one data layer for every surface that shows servers.
 *
 * There used to be two: a `["mcp-servers"]` query behind the data-sources
 * viewport that swallowed errors and resolved to `[]`, and a separate
 * `["admin", "mcp-servers"]` query behind the admin screen. Two cache keys over
 * one endpoint meant the viewport could sit stale behind an admin's back, and
 * the swallowing meant a 403 or a Xylem outage rendered identically to an empty
 * registry. One key, errors surfaced.
 */
export const SERVERS_KEY = ["mcp-servers"];
export const SERVER_TOOLS_KEY = ["mcp-server-tools"];
export const SERVER_OPERATIONS_KEY = ["mcp-server-operations"];
export const TOOLS_AUDIT_KEY = ["mcp-tools-audit"];

/**
 * GET /gateway/servers clamps `limit` to 100.
 *
 * Ask for the maximum and let the caller page through `fetchNextPage` when the
 * registry outgrows one page.
 */
const PAGE_LIMIT = 100;

/**
 * The registry inventory. Read-gated, so every workspace member sees it.
 *
 * Paged: an infinite query keyed on the one shared key. Invalidation still
 * works through that key; note an invalidated infinite query refetches every
 * loaded page, which is acceptable because registries are small.
 */
export function useMcpServers() {
    const client = useFangorn();
    return useInfiniteQuery({
        queryKey: SERVERS_KEY,
        queryFn: ({ pageParam }) =>
            client.gateway.listServers(PAGE_LIMIT, pageParam),
        initialPageParam: undefined as string | undefined,
        getNextPageParam: (last) =>
            last.has_more ? (last.next_cursor ?? undefined) : undefined,
        staleTime: 30_000,
    });
}

/**
 * One server's tools — the contract facet.
 *
 * Effective definitions, so this is what an agent would be shown. For a
 * platform admin each entry also carries the override and the introspected
 * original; for everyone else those are null and withheld tools are absent but
 * counted in `hidden_count`.
 */
export function useServerTools(serverId: string | null) {
    const client = useFangorn();
    return useQuery({
        queryKey: [...SERVER_TOOLS_KEY, serverId],
        queryFn: () => client.gateway.listServerTools(serverId as string),
        enabled: Boolean(serverId),
        staleTime: 30_000,
    });
}

/**
 * One server's operational detail. Platform-admin only.
 *
 * `enabled` is the caller's job: a non-admin must not fire this, because Xylem
 * answers 403 and a failed query would surface as an error on a surface that
 * simply should not have asked.
 */
export function useServerOperations(serverId: string | null, enabled: boolean) {
    const client = useFangorn();
    return useQuery({
        queryKey: [...SERVER_OPERATIONS_KEY, serverId],
        queryFn: () => client.gateway.getServerOperations(serverId as string),
        enabled: enabled && Boolean(serverId),
        staleTime: 30_000,
    });
}

/**
 * Force re-introspection of one server's tools.
 *
 * Platform-admin only, and destructive: `POST /servers/{id}/refresh` wipes the
 * server's whole tool projection and rebuilds it from whatever the target
 * answers this caller. A server that builds its tool set at runtime publishes
 * through the `write`-scoped `/refresh/self` route, which this hook does not
 * call.
 */
export interface RefreshOutcome {
    result: ServerRefreshResult;
    /** null when the tools facet was never loaded, so there is nothing to diff against. */
    added: string[] | null;
    removed: string[] | null;
}

export function useRefreshServer() {
    const client = useFangorn();
    const queryClient = useQueryClient();

    return useMutation({
        // The previous tool names are captured from the cache BEFORE the
        // destructive call, so the outcome can say what the re-introspection
        // changed. Names are not overridable, so comparing the cached effective
        // definitions against the re-introspected response by name is sound.
        mutationFn: async (serverId: string): Promise<RefreshOutcome> => {
            const prev = queryClient.getQueryData<ServerToolsResult>([
                ...SERVER_TOOLS_KEY,
                serverId,
            ]);
            const result = await client.gateway.refreshServer(serverId);
            if (!prev) return { result, added: null, removed: null };
            const before = new Set(prev.tools.map((t) => t.definition.name));
            const after = new Set((result.tools ?? []).map((t) => t.name));
            return {
                result,
                added: Array.from(after).filter((n) => !before.has(n)),
                removed: Array.from(before).filter((n) => !after.has(n)),
            };
        },
        onSuccess: (_data, serverId) => invalidateServer(queryClient, serverId),
    });
}

/** Unregister a server. Platform-admin only — Xylem returns 403 otherwise. */
export function useUnregisterServer() {
    const client = useFangorn();
    const queryClient = useQueryClient();

    return useMutation({
        mutationFn: (serverId: string) => client.gateway.unregisterServer(serverId),
        onSuccess: () => invalidateRegistry(queryClient),
    });
}

/**
 * Curate one tool — reword it, narrow its schema, or withhold it.
 *
 * Platform-admin only, whatever the tool's workspace stamp: a tool's definition
 * is what every agent that can reach it is told the tool does, so curating one
 * is a platform act. A 403 therefore does mean "you are not a platform admin" —
 * still surface the server's message rather than composing our own, so the
 * reason stays the server's to state.
 */
export function usePutToolOverride() {
    const client = useFangorn();
    const queryClient = useQueryClient();

    return useMutation({
        mutationFn: ({
            serverId,
            toolName,
            override,
        }: {
            serverId: string;
            toolName: string;
            override: ToolOverrideRequest;
        }) => client.gateway.putToolOverride(serverId, toolName, override),
        onSuccess: (_data, { serverId }) => invalidateServer(queryClient, serverId),
    });
}

/** Revert one tool to exactly what its server advertises. */
export function useDeleteToolOverride() {
    const client = useFangorn();
    const queryClient = useQueryClient();

    return useMutation({
        mutationFn: ({
            serverId,
            toolName,
        }: {
            serverId: string;
            toolName: string;
        }) => client.gateway.deleteToolOverride(serverId, toolName),
        onSuccess: (_data, { serverId }) => invalidateServer(queryClient, serverId),
    });
}

/**
 * The unscoped-tools audit — GET /gateway/tools/audit/unscoped.
 *
 * Xylem gates the route on platform admin (`require_platform_admin()`), so
 * `enabled` is the caller's gate exactly as for `useServerOperations`: a
 * disabled caller must never fire the request, and an offered facet that 403s
 * surfaces the server's message.
 */
export function useUnscopedToolsAudit(enabled: boolean) {
    const client = useFangorn();
    return useQuery({
        queryKey: TOOLS_AUDIT_KEY,
        queryFn: () => client.gateway.getUnscopedToolsAudit(),
        enabled,
        staleTime: 30_000,
    });
}

/**
 * Invalidate everything that could have changed for one server.
 *
 * The inventory too, not just the tools: curation moves `tool_count` and
 * `hidden_count`, so leaving the list alone would show a count that disagrees
 * with the tools underneath it. The audit as well — a refresh changes the tool
 * set, which moves the audit's counts.
 */
function invalidateServer(queryClient: QueryClient, serverId: string): void {
    queryClient.invalidateQueries({ queryKey: [...SERVER_TOOLS_KEY, serverId] });
    queryClient.invalidateQueries({
        queryKey: [...SERVER_OPERATIONS_KEY, serverId],
    });
    queryClient.invalidateQueries({ queryKey: SERVERS_KEY });
    queryClient.invalidateQueries({ queryKey: TOOLS_AUDIT_KEY });
}

function invalidateRegistry(queryClient: QueryClient): void {
    queryClient.invalidateQueries({ queryKey: SERVERS_KEY });
    queryClient.invalidateQueries({ queryKey: SERVER_TOOLS_KEY });
    queryClient.invalidateQueries({ queryKey: SERVER_OPERATIONS_KEY });
    queryClient.invalidateQueries({ queryKey: TOOLS_AUDIT_KEY });
}
