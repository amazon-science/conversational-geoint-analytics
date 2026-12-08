"use client";

import { useEffect, useMemo, useRef } from "react";
import {
    useInfiniteQuery,
    useQueries,
    useQuery,
    useMutation,
    useQueryClient,
    type InfiniteData,
    type QueryClient,
    type QueryKey,
} from "@tanstack/react-query";
import { useFangorn } from "@fangorn/react";
import { useEventListener } from "@/hooks/use-event-listener";
import { useCapabilityStore } from "@/lib/store/capability-slice";
import { useWorkspaceStore } from "@/lib/store";
import { httpStatus } from "@/lib/react-query";
import { ObjectStatus } from "@fangorn/core";
import type {
    DatasetDataResponse,
    DatasetSchema,
    WorkspaceObject,
} from "@fangorn/core";

/** Objects per page. Also the size of the polled head window. */
export const WORKSPACE_OBJECT_PAGE_SIZE = 50;

/** Statuses that mean the object is still being written. */
const IN_FLIGHT_STATUSES: ReadonlySet<string> = new Set([
    ObjectStatus.PENDING,
    ObjectStatus.COLLECTING,
    ObjectStatus.PROCESSING,
]);

const POLL_MS_IN_FLIGHT = 5_000;
const POLL_MS_SETTLED = 30_000;

/**
 * True for Xylem's "this object has no readable data" answer: HTTP 400.
 *
 * Read off the status, never the message — a 400 carrying a `detail` body
 * has no "400" in its message, and an unrelated error may mention 400.
 */
function isNoData(error: unknown): boolean {
    return httpStatus(error) === 400;
}

/**
 * Cheap change signature for the newest page.
 *
 * Only what the list and the data-invalidation logic react to — id, row count
 * and status. Metadata edits that change none of those do not force a refetch.
 */
function headSignature(items: readonly WorkspaceObject[]): string {
    return items
        .map((o) => `${o.id}:${o.current_count ?? 0}:${o.status}`)
        .join("|");
}

// Workspace object listing

/** Cache entry of the paged object list (an infinite query). */
export type WorkspaceObjectPages = InfiniteData<{ items?: WorkspaceObject[] }>;

/** React-query key of one workspace's paged object list. */
export function workspaceObjectsKey(workspaceId: string | null) {
    return ["workspace-objects", workspaceId] as const;
}

/** Flatten the paged list's infinite-query cache entry into its objects. */
export function flattenWorkspaceObjectPages(
    data: WorkspaceObjectPages | undefined,
): WorkspaceObject[] {
    return data?.pages.flatMap((p) => p.items ?? []) ?? [];
}

/** True when `queryKey` is the active workspace's paged object list. */
export function isActiveWorkspaceObjectsKey(queryKey: QueryKey): boolean {
    const [root, workspaceId] = workspaceObjectsKey(
        useWorkspaceStore.getState().activeWorkspaceId,
    );
    return queryKey[0] === root && queryKey[1] === workspaceId;
}

/**
 * The active workspace's loaded objects, read from the react-query cache.
 *
 * For readers outside React (plugin context, command palette) that cannot
 * call `useWorkspaceObjects`.
 */
export function cachedWorkspaceObjects(queryClient: QueryClient): WorkspaceObject[] {
    return flattenWorkspaceObjectPages(
        queryClient.getQueryData<WorkspaceObjectPages>(
            workspaceObjectsKey(useWorkspaceStore.getState().activeWorkspaceId),
        ),
    );
}

export interface WorkspaceObjectsResult {
    items: WorkspaceObject[];
    isLoading: boolean;
    error: Error | null;
    hasNextPage: boolean;
    isFetchingNextPage: boolean;
    fetchNextPage: () => void;
}

/**
 * Paged workspace objects, newest first.
 *
 * Two queries with different jobs, because one query cannot do both cheaply:
 *
 * - **scrollback** (`useInfiniteQuery`) grows only when the user scrolls, and
 *   is never auto-polled. Refetching an infinite query refetches *every*
 *   loaded page, so polling it would make the cost scale with how far the
 *   user has scrolled.
 * - **head** (`useQuery`, adaptive interval) re-reads just the newest page.
 *   New objects and in-flight ones are always there — the list is ordered
 *   `created_at DESC` — so one page is enough to notice both.
 *
 * The head invalidates the scrollback only when its signature actually
 * changes, so an idle workspace costs one page per interval and no re-render,
 * whatever its size. A change is not free: invalidating an infinite query
 * refetches every loaded page, so change cost scales with how far the user has
 * scrolled — deep scrollback during a burst of writes pays that per change.
 *
 * That per-change cost is react-query's, not the server's: invalidating an
 * infinite query refetches all of its pages whatever the cursor scheme. The
 * server now pages by keyset, so a loaded page's cursor names a row rather than
 * a position and stays valid when objects are prepended above it — which makes a
 * newest-page-only refresh a viable future change here, where under the previous
 * offset cursors it would have silently skipped rows at the page boundary.
 *
 * This replaced a fetch-every-page-then-poll design: at 2,466 objects that
 * was 25 sequential requests / 3.34 MB per poll, and since a walk took longer
 * than the interval, walks overlapped into a request storm (measured: 150
 * requests and ~20 MB in 241 s, 120 of them redundant re-fetches) that
 * starved the connection and locked the UI — while the list never rendered.
 */
export function useWorkspaceObjects(): WorkspaceObjectsResult {
    const client = useFangorn();
    const queryClient = useQueryClient();
    const workspaceId = useWorkspaceStore((s) => s.activeWorkspaceId);

    const listKey = useMemo(() => workspaceObjectsKey(workspaceId), [workspaceId]);

    useEventListener(
        typeof window !== "undefined" ? window : null,
        "fangorn:refresh-datasets" as keyof WindowEventMap,
        () => {
            queryClient.invalidateQueries({ queryKey: listKey });
            queryClient.invalidateQueries({
                queryKey: ["workspace-objects-head", workspaceId],
            });
        },
    );

    const list = useInfiniteQuery({
        queryKey: listKey,
        queryFn: ({ pageParam }) =>
            client.xylem.listWorkspaceObjects(
                WORKSPACE_OBJECT_PAGE_SIZE,
                pageParam,
            ),
        initialPageParam: undefined as string | undefined,
        getNextPageParam: (lastPage) =>
            lastPage.has_more ? (lastPage.next_cursor ?? undefined) : undefined,
        enabled: !!workspaceId,
        // Growth is user-driven; the head query owns freshness.
        refetchInterval: false,
        refetchOnWindowFocus: false,
    });

    const items = useMemo(() => flattenWorkspaceObjectPages(list.data), [list.data]);

    // --- head poll: freshness + data-arrival detection -------------------
    const head = useQuery({
        queryKey: ["workspace-objects-head", workspaceId],
        queryFn: () =>
            client.xylem.listWorkspaceObjects(WORKSPACE_OBJECT_PAGE_SIZE),
        enabled: !!workspaceId,
        refetchInterval: (query) => {
            const busy = (query.state.data?.items ?? []).some((o) =>
                IN_FLIGHT_STATUSES.has(o.status),
            );
            return busy ? POLL_MS_IN_FLIGHT : POLL_MS_SETTLED;
        },
    });

    const headItems = head.data?.items;
    const lastHeadSigRef = useRef<string | null>(null);
    useEffect(() => {
        if (!headItems) return;
        const sig = headSignature(headItems);
        if (lastHeadSigRef.current === sig) return;
        const isFirst = lastHeadSigRef.current === null;
        lastHeadSigRef.current = sig;
        // The very first head read carries no news the list doesn't have.
        if (!isFirst) queryClient.invalidateQueries({ queryKey: listKey });
    }, [headItems, queryClient, listKey]);

    // Capabilities are an upsert, so feeding pages (and the head) is additive.
    useEffect(() => {
        if (items.length) useCapabilityStore.getState().syncFromObjects(items);
    }, [items]);
    useEffect(() => {
        if (headItems?.length)
            useCapabilityStore.getState().syncFromObjects(headItems);
    }, [headItems]);

    // When an object gains rows (current_count 0 -> >0), drop its cached data
    // so the map/table pick up the content without polling those endpoints.
    const prevCountsRef = useRef<Record<string, number>>({});
    useEffect(() => {
        if (!headItems) return;
        const prev = prevCountsRef.current;
        const next: Record<string, number> = { ...prev };
        for (const item of headItems) {
            const curCount = item.current_count ?? 0;
            const prevCount = prev[item.id] ?? 0;
            next[item.id] = curCount;
            if (curCount > 0 && prevCount === 0) {
                queryClient.invalidateQueries({
                    queryKey: ["dataset-data", item.id],
                });
                queryClient.invalidateQueries({
                    queryKey: ["dataset-map-arrow", item.id],
                });
            }
        }
        prevCountsRef.current = next;
    }, [headItems, queryClient]);

    return {
        items,
        isLoading: list.isLoading,
        error: (list.error as Error | null) ?? null,
        hasNextPage: list.hasNextPage,
        isFetchingNextPage: list.isFetchingNextPage,
        fetchNextPage: list.fetchNextPage,
    };
}

/**
 * Resolve specific objects by id.
 *
 * For callers that hold a handful of ids (map layers, chat chips) and must not
 * pay for the workspace to get them. Each id is its own cache entry, so these
 * are shared with `useWorkspaceObject` and deduped across components.
 */
export function useWorkspaceObjectsByIds(ids: readonly string[]): WorkspaceObject[] {
    const client = useFangorn();
    const stableIds = useMemo(() => Array.from(new Set(ids)).sort(), [ids]);

    const objects = useQueries({
        queries: stableIds.map((id) => ({
            queryKey: ["workspace-object", id],
            queryFn: () => client.xylem.getWorkspaceObject(id),
            staleTime: 60_000,
        })),
        // `combine` is memoized on the query results, so the returned array is
        // referentially stable while nothing resolves — safe as an effect dep.
        combine: (results) =>
            results
                .map((r) => r.data)
                .filter((o): o is WorkspaceObject => !!o),
    });

    // Keep capability-dependent UI (viewport routing, chips) correct for
    // objects that are not on a loaded page.
    useEffect(() => {
        if (objects.length) useCapabilityStore.getState().syncFromObjects(objects);
    }, [objects]);

    return objects;
}

// Single workspace object

export function useWorkspaceObject(id: string | null) {
    const client = useFangorn();
    return useQuery({
        queryKey: ["workspace-object", id],
        queryFn: () => client.xylem.getWorkspaceObject(id!),
        enabled: !!id,
    });
}

// Data access — operates on object IDs

export function useObjectData(id: string | null) {
    const client = useFangorn();
    const queryClient = useQueryClient();

    useEventListener(
        typeof window !== "undefined" ? window : null,
        "fangorn:invalidate-dataset-data" as keyof WindowEventMap,
        (e: Event) => {
            const detail = (e as CustomEvent).detail;
            if (detail?.datasetId === id) {
                queryClient.invalidateQueries({ queryKey: ["dataset-data", id] });
                queryClient.invalidateQueries({ queryKey: ["dataset-map-arrow", id] });
            }
        },
    );

    return useQuery({
        queryKey: ["dataset-data", id],
        queryFn: async (): Promise<DatasetDataResponse | null> => {
            try {
                return await client.xylem.getDatasetData(id!);
            } catch (e) {
                if (isNoData(e)) return null;
                throw e;
            }
        },
        enabled: !!id,
        staleTime: 60000,
        retry: (count, error) => {
            if (isNoData(error)) return false;
            return count < 1;
        },
    });
}

export function useObjectSchema(id: string | null) {
    const client = useFangorn();
    return useQuery({
        queryKey: ["dataset-schema", id],
        queryFn: async (): Promise<DatasetSchema | null> => {
            try {
                return await client.xylem.getDatasetSchema(id!);
            } catch (e) {
                if (isNoData(e)) return null;
                throw e;
            }
        },
        enabled: !!id,
        staleTime: 60000,
        retry: (count, error) => {
            if (isNoData(error)) return false;
            return count < 1;
        },
    });
}

/**
 * Fetch object data as Arrow IPC for high-performance map rendering.
 * Returns raw ArrayBuffer — decode with arrowToBinaryPoints().
 * Separate query key from useObjectData so table and map caches are independent.
 */
export function useMapDataArrow(id: string | null, enabled = true) {
    const client = useFangorn();
    return useQuery({
        queryKey: ["dataset-map-arrow", id],
        queryFn: async () => {
            try {
                return await client.xylem.getDatasetDataArrow(id!);
            } catch (e) {
                if (isNoData(e)) return null;
                throw e;
            }
        },
        enabled: !!id && enabled,
        staleTime: 60000,
        retry: (count, error) => {
            if (isNoData(error)) return false;
            return count < 1;
        },
    });
}

// Dataset mutations

export function useDeleteDataset() {
    const client = useFangorn();
    const queryClient = useQueryClient();
    const workspaceId = useWorkspaceStore((s) => s.activeWorkspaceId);

    return useMutation({
        mutationFn: (datasetId: string) => client.xylem.deleteDataset(datasetId),
        onSuccess: (_data, datasetId) => {
            // Capabilities are an upsert, so a refetched list no longer prunes
            // the deleted object — removal has to be explicit.
            useCapabilityStore.getState().removeObject(datasetId);
            queryClient.invalidateQueries({ queryKey: ["workspace-objects", workspaceId] });
        },
    });
}


/**
 * Declare which column holds a dataset's time (its temporal
 * `timestamp_column`), saving it in the catalogue.
 *
 * The updated object replaces the cached one and its capabilities, so the
 * Timeline and the map's time filter use the new column straight away.
 */
export function useDeclareTimeColumn(datasetId: string | null) {
    const client = useFangorn();
    const queryClient = useQueryClient();
    const workspaceId = useWorkspaceStore((s) => s.activeWorkspaceId);

    return useMutation({
        mutationFn: (column: string) =>
            client.xylem.updateDimensions(datasetId!, {
                temporal: { timestamp_column: column },
            }),
        onSuccess: (updated) => {
            useCapabilityStore.getState().syncFromObjects([updated]);
            queryClient.setQueryData(["workspace-object", updated.id], updated);
            queryClient.invalidateQueries({ queryKey: ["workspace-objects", workspaceId] });
        },
    });
}


// Server-side dataset search

/** Minimum characters before a search round-trip is worth making. */
export const SEARCH_MIN_CHARS = 2;

/**
 * Server-side dataset search, relevance-ranked, unwrapped to plain objects.
 *
 * Scoped to the workspace so switching workspaces cannot serve another
 * workspace's cached hits.
 */
export function useSearchDatasets(query: string, enabled = true) {
    const client = useFangorn();
    const workspaceId = useWorkspaceStore((s) => s.activeWorkspaceId);
    const active = enabled && query.trim().length >= SEARCH_MIN_CHARS;

    const result = useQuery({
        queryKey: ["dataset-search", workspaceId, query.trim()],
        queryFn: () => client.xylem.searchDatasetObjects(query.trim(), 50),
        enabled: !!workspaceId && active,
        staleTime: 10_000,
    });

    // Search hits are frequently objects that are not on a loaded page.
    useEffect(() => {
        if (result.data?.length)
            useCapabilityStore.getState().syncFromObjects(result.data);
    }, [result.data]);

    return { ...result, isSearching: active };
}
