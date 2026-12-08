/**
 * Contract for hooks/use-workspace-objects.ts (derived from exports & call sites):
 *
 * useWorkspaceObjects():
 *   - Fetches ONE page at a time via client.xylem.listWorkspaceObjects(limit,
 *     cursor), ONLY when a workspace is active. It must never walk every page:
 *     that cost 25 sequential requests / 3.34 MB at 2,466 objects and, because
 *     a walk outlasted the poll interval, walks overlapped into a request storm.
 *   - Returns { items, isLoading, error, hasNextPage, isFetchingNextPage,
 *     fetchNextPage } — not a raw react-query result.
 *   - Growth is user-driven (fetchNextPage). Freshness comes from a separate
 *     head query over the newest page only, so idle cost is constant in
 *     workspace size.
 *   - Mirrors objects into the capability store (upsert, never replace).
 *   - When a dataset transitions from "no rows" (current_count 0/undefined) to
 *     "has rows" (current_count > 0), the cached ["dataset-data", id] and
 *     ["dataset-map-arrow", id] queries are invalidated so map/table refresh.
 *     Datasets that already had rows do NOT get invalidated on count growth.
 *   - A window "fangorn:refresh-datasets" event invalidates the list.
 *
 * cachedWorkspaceObjects(queryClient):
 *   - Non-React readers (plugin context, command palette) get the active
 *     workspace's objects from the cache useWorkspaceObjects writes — every
 *     loaded page — and [] for a workspace whose list is not cached.
 *
 * useWorkspaceObjectsByIds(ids):
 *   - Resolves specific ids via client.xylem.getWorkspaceObject, so callers
 *     holding a few ids never pay for the workspace. Also upserts capabilities.
 *
 * useWorkspaceObject(id):
 *   - Fetches a single object via client.xylem.getWorkspaceObject(id);
 *     disabled when id is null.
 *
 * useObjectData(id):
 *   - Fetches row data via client.xylem.getDatasetData(id); disabled when
 *     id is null. An error whose HTTP status is 400 (ApiError.status, read via
 *     httpStatus — never the message) resolves to null data (no error state,
 *     no retry). Other errors surface as query errors, even ones whose
 *     message mentions "400".
 *   - A window "fangorn:invalidate-dataset-data" CustomEvent whose
 *     detail.datasetId matches this id triggers a refetch; other ids do not.
 *
 * useObjectSchema(id): same 400→null / other-error semantics for
 *   client.xylem.getDatasetSchema.
 *
 * useMapDataArrow(id, enabled): same 400→null semantics for
 *   client.xylem.getDatasetDataArrow; fetches only when id set AND enabled.
 *
 * useDeleteDataset(): mutation calling client.xylem.deleteDataset(datasetId);
 *   on success invalidates the workspace object list for the active workspace
 *   AND drops the object's capability entry — the list is an upsert now, so a
 *   refetch no longer prunes it. Neither happens when deletion fails.
 *
 * useSearchDatasets(query, enabled): fetches
 *   client.xylem.searchDatasetObjects(query) — already unwrapped to plain
 *   objects — only when enabled and the query has at least 2 characters.
 */
import React from "react";
import { renderHook, waitFor, act } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import {
    useWorkspaceObjects,
    useWorkspaceObject,
    useWorkspaceObjectsByIds,
    useObjectData,
    useObjectSchema,
    useMapDataArrow,
    useDeleteDataset,
    useDeclareTimeColumn,
    useSearchDatasets,
    WORKSPACE_OBJECT_PAGE_SIZE,
    cachedWorkspaceObjects,
} from "@/hooks/use-workspace-objects";
import { useWorkspaceStore } from "@/lib/store";
import { ApiError } from "@fangorn/core";
import {
    useCapabilityStore,
    type ObjectCapabilities,
} from "@/lib/store/capability-slice";

// --- boundary mock: the Fangorn SDK client (network) ---------------------
const mockListWorkspaceObjects = jest.fn();
const mockGetWorkspaceObject = jest.fn();
const mockGetDatasetData = jest.fn();
const mockGetDatasetSchema = jest.fn();
const mockGetDatasetDataArrow = jest.fn();
const mockDeleteDataset = jest.fn();
const mockSearchDatasetObjects = jest.fn();
const mockUpdateDimensions = jest.fn();

const mockClient = {
    xylem: {
        listWorkspaceObjects: (...a: unknown[]) => mockListWorkspaceObjects(...a),
        getWorkspaceObject: (...a: unknown[]) => mockGetWorkspaceObject(...a),
        getDatasetData: (...a: unknown[]) => mockGetDatasetData(...a),
        getDatasetSchema: (...a: unknown[]) => mockGetDatasetSchema(...a),
        getDatasetDataArrow: (...a: unknown[]) => mockGetDatasetDataArrow(...a),
        deleteDataset: (...a: unknown[]) => mockDeleteDataset(...a),
        searchDatasetObjects: (...a: unknown[]) => mockSearchDatasetObjects(...a),
        updateDimensions: (...a: unknown[]) => mockUpdateDimensions(...a),
    },
};

/** A single-page response — no more pages to follow. */
function onePage(items: unknown[]) {
    return { items, next_cursor: null, has_more: false };
}

jest.mock("@fangorn/react", () => ({
    useFangorn: () => mockClient,
}));

// --------------------------------------------------------------------------

function makeObject(
    id: string,
    currentCount?: number,
    extra: Record<string, unknown> = {},
) {
    return {
        id,
        name: `obj-${id}`,
        current_count: currentCount,
        structure: "structured",
        dimensions: { spatial: { crs: "EPSG:4326" } },
        ...extra,
    };
}

/** A populated capability entry, for seeding the store directly. */
function someCapabilities(): ObjectCapabilities {
    return {
        isSpatial: true,
        isTemporal: false,
        isQueryable: true,
        isManaged: false,
        isStreaming: false,
        isProcessable: true,
        structure: "structured",
        dimensions: null,
        annotations: null,
    };
}

let queryClient: QueryClient;

function createWrapper() {
    queryClient = new QueryClient({
        defaultOptions: {
            // Hooks under test define their own `retry` predicate; keep the
            // backoff at 0 so retried failures settle within waitFor's window.
            queries: { retry: false, retryDelay: 0, gcTime: Infinity },
            mutations: { retry: false },
        },
    });
    return function Wrapper({ children }: { children: React.ReactNode }) {
        return (
            <QueryClientProvider client={queryClient}>
                {children}
            </QueryClientProvider>
        );
    };
}

beforeEach(() => {
    jest.clearAllMocks();
    useWorkspaceStore.setState({ activeWorkspaceId: null, activeWorkspace: null });
    useCapabilityStore.setState({ capabilities: {} });
});

// ==========================================================================
describe("useWorkspaceObjects", () => {
    it("does not fetch when no workspace is active", async () => {
        const { result } = renderHook(() => useWorkspaceObjects(), {
            wrapper: createWrapper(),
        });

        // Query is disabled: never leaves pending/idle and never hits network
        expect(result.current.items).toEqual([]);
        expect(mockListWorkspaceObjects).not.toHaveBeenCalled();
    });

    it("fetches ONE bounded page, never the whole workspace", async () => {
        useWorkspaceStore.setState({ activeWorkspaceId: "ws-1" });
        // 3 pages available — the hook must stop after the first.
        mockListWorkspaceObjects.mockResolvedValue({
            items: [makeObject("d1", 3)],
            next_cursor: "c1",
            has_more: true,
        });

        const { result } = renderHook(() => useWorkspaceObjects(), {
            wrapper: createWrapper(),
        });

        await waitFor(() => expect(result.current.items).toHaveLength(1));
        expect(result.current.hasNextPage).toBe(true);

        // The list query and the head query, each exactly one page — and no
        // cursor was followed on its own initiative.
        for (const call of mockListWorkspaceObjects.mock.calls) {
            expect(call[0]).toBe(WORKSPACE_OBJECT_PAGE_SIZE);
            expect(call[1]).toBeUndefined();
        }
    });

    it("appends the next page only when asked", async () => {
        useWorkspaceStore.setState({ activeWorkspaceId: "ws-1" });
        mockListWorkspaceObjects.mockImplementation(
            async (_limit: number, cursor?: string) =>
                cursor === "c1"
                    ? onePage([makeObject("d2", 1)])
                    : {
                          items: [makeObject("d1", 3)],
                          next_cursor: "c1",
                          has_more: true,
                      },
        );

        const { result } = renderHook(() => useWorkspaceObjects(), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.items).toHaveLength(1));

        await act(async () => {
            result.current.fetchNextPage();
        });

        await waitFor(() => expect(result.current.items).toHaveLength(2));
        expect(result.current.items.map((o) => o.id)).toEqual(["d1", "d2"]);
        expect(result.current.hasNextPage).toBe(false);
    });

    it("syncs fetched objects into the capability store", async () => {
        useWorkspaceStore.setState({ activeWorkspaceId: "ws-1" });
        mockListWorkspaceObjects.mockResolvedValue(
            onePage([
                makeObject("d1", 3),
                makeObject("d2", 0, {
                    structure: null,
                    dimensions: { temporal: { timezone: "UTC" } },
                }),
            ]),
        );

        const { result } = renderHook(() => useWorkspaceObjects(), {
            wrapper: createWrapper(),
        });

        await waitFor(() => expect(result.current.items).toHaveLength(2));

        const caps = useCapabilityStore.getState().capabilities;
        expect(Object.keys(caps).sort()).toEqual(["d1", "d2"]);
        expect(caps["d1"].isSpatial).toBe(true);
        expect(caps["d1"].isQueryable).toBe(true);
        expect(caps["d2"].isSpatial).toBe(false);
        expect(caps["d2"].isTemporal).toBe(true);
    });

    it("does not evict capabilities for objects outside the fetched page", async () => {
        // The regression this guards: syncFromObjects used to rebuild the map
        // from whatever it was handed, so paginating silently dropped the
        // capabilities that drive viewport routing for every other object.
        useWorkspaceStore.setState({ activeWorkspaceId: "ws-1" });
        useCapabilityStore.setState({
            capabilities: { "off-page": someCapabilities() },
        });
        mockListWorkspaceObjects.mockResolvedValue(
            onePage([makeObject("d1", 3)]),
        );

        const { result } = renderHook(() => useWorkspaceObjects(), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.items).toHaveLength(1));

        const caps = useCapabilityStore.getState().capabilities;
        expect(Object.keys(caps).sort()).toEqual(["d1", "off-page"]);
        expect(caps["off-page"].isSpatial).toBe(true);
    });

    it("invalidates dataset data/map caches only when a dataset gains its first rows", async () => {
        useWorkspaceStore.setState({ activeWorkspaceId: "ws-1" });
        // d1 starts empty; d2 already has rows
        mockListWorkspaceObjects.mockResolvedValue(
            onePage([makeObject("d1", 0), makeObject("d2", 3)]),
        );

        const { result } = renderHook(() => useWorkspaceObjects(), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.items).toHaveLength(2));

        // Seed cached data queries so we can observe invalidation
        queryClient.setQueryData(["dataset-data", "d1"], { rows: [] });
        queryClient.setQueryData(["dataset-map-arrow", "d1"], new ArrayBuffer(0));
        queryClient.setQueryData(["dataset-data", "d2"], { rows: ["x"] });
        queryClient.setQueryData(["dataset-map-arrow", "d2"], new ArrayBuffer(8));

        // Next head read: d1 gained rows (0 -> 5), d2 grew (3 -> 7)
        mockListWorkspaceObjects.mockResolvedValue(
            onePage([makeObject("d1", 5), makeObject("d2", 7)]),
        );
        await act(async () => {
            await queryClient.refetchQueries({
                queryKey: ["workspace-objects-head", "ws-1"],
            });
        });

        await waitFor(() =>
            expect(
                queryClient.getQueryState(["dataset-data", "d1"])?.isInvalidated,
            ).toBe(true),
        );
        expect(
            queryClient.getQueryState(["dataset-map-arrow", "d1"])?.isInvalidated,
        ).toBe(true);
        // d2 already had rows — must NOT be invalidated
        expect(
            queryClient.getQueryState(["dataset-data", "d2"])?.isInvalidated,
        ).toBe(false);
        expect(
            queryClient.getQueryState(["dataset-map-arrow", "d2"])?.isInvalidated,
        ).toBe(false);
    });

    it("treats missing current_count as 0 (no spurious invalidation)", async () => {
        useWorkspaceStore.setState({ activeWorkspaceId: "ws-1" });
        mockListWorkspaceObjects.mockResolvedValue(
            onePage([makeObject("d1", undefined)]),
        );

        const { result } = renderHook(() => useWorkspaceObjects(), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.items).toHaveLength(1));

        queryClient.setQueryData(["dataset-data", "d1"], { rows: [] });

        // Refetch with count still undefined — no 0->positive transition
        await act(async () => {
            await queryClient.refetchQueries({
                queryKey: ["workspace-objects-head", "ws-1"],
            });
        });
        expect(
            queryClient.getQueryState(["dataset-data", "d1"])?.isInvalidated,
        ).toBe(false);
    });

    it("stops paging when a page claims more but carries no cursor", async () => {
        // The old fetch-everything helper threw here. A page-at-a-time reader
        // must simply stop: looping on a null cursor would re-request page one
        // forever, which is the storm this replaced.
        useWorkspaceStore.setState({ activeWorkspaceId: "ws-1" });
        mockListWorkspaceObjects.mockResolvedValue({
            items: [makeObject("d1", 1)],
            next_cursor: null,
            has_more: true,
        });

        const { result } = renderHook(() => useWorkspaceObjects(), {
            wrapper: createWrapper(),
        });

        await waitFor(() => expect(result.current.items).toHaveLength(1));
        expect(result.current.hasNextPage).toBe(false);
    });

    it("tolerates a page with no items field", async () => {
        useWorkspaceStore.setState({ activeWorkspaceId: "ws-1" });
        mockListWorkspaceObjects.mockResolvedValue({
            next_cursor: null,
            has_more: false,
        });

        const { result } = renderHook(() => useWorkspaceObjects(), {
            wrapper: createWrapper(),
        });

        await waitFor(() => expect(result.current.isLoading).toBe(false));
        expect(result.current.items).toEqual([]);
    });

    it("does not invalidate the list when the head is unchanged", async () => {
        // This is what makes a quiet workspace cheap: the head re-reads one
        // page on an interval, and only a real change costs a list refetch.
        useWorkspaceStore.setState({ activeWorkspaceId: "ws-1" });
        mockListWorkspaceObjects.mockResolvedValue(
            onePage([makeObject("d1", 3)]),
        );

        const { result } = renderHook(() => useWorkspaceObjects(), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.items).toHaveLength(1));

        const listState = () =>
            queryClient.getQueryState(["workspace-objects", "ws-1"]);
        const fetchesBefore = listState()?.dataUpdateCount ?? 0;

        // Head re-reads identical content.
        await act(async () => {
            await queryClient.refetchQueries({
                queryKey: ["workspace-objects-head", "ws-1"],
            });
        });

        expect(listState()?.isInvalidated).toBe(false);
        expect(listState()?.dataUpdateCount ?? 0).toBe(fetchesBefore);
    });

    it("polls faster while an object is still being written", async () => {
        // Adaptive interval: a dataset mid-write should surface quickly; a
        // settled workspace should not be re-read every few seconds.
        useWorkspaceStore.setState({ activeWorkspaceId: "ws-1" });
        mockListWorkspaceObjects.mockResolvedValue(
            onePage([makeObject("d1", 0, { status: "collecting" })]),
        );

        const { result } = renderHook(() => useWorkspaceObjects(), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.items).toHaveLength(1));

        const headOpts = queryClient
            .getQueryCache()
            .find({ queryKey: ["workspace-objects-head", "ws-1"] })?.options as
            | { refetchInterval?: unknown }
            | undefined;
        const interval = headOpts?.refetchInterval;
        const resolved =
            typeof interval === "function"
                ? (interval as (q: unknown) => number)(
                      queryClient
                          .getQueryCache()
                          .find({ queryKey: ["workspace-objects-head", "ws-1"] }),
                  )
                : interval;
        expect(resolved).toBe(5_000);
    });

    it("polls slowly once every object has settled", async () => {
        useWorkspaceStore.setState({ activeWorkspaceId: "ws-1" });
        mockListWorkspaceObjects.mockResolvedValue(
            onePage([makeObject("d1", 5, { status: "complete" })]),
        );

        const { result } = renderHook(() => useWorkspaceObjects(), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.items).toHaveLength(1));

        const head = queryClient
            .getQueryCache()
            .find({ queryKey: ["workspace-objects-head", "ws-1"] });
        const interval = (head?.options as { refetchInterval?: unknown })
            ?.refetchInterval;
        const resolved =
            typeof interval === "function"
                ? (interval as (q: unknown) => number)(head)
                : interval;
        expect(resolved).toBe(30_000);
    });

    it("refetches the object list when a fangorn:refresh-datasets event fires", async () => {
        useWorkspaceStore.setState({ activeWorkspaceId: "ws-1" });
        mockListWorkspaceObjects.mockResolvedValue(
            onePage([makeObject("d1", 1)]),
        );

        const { result } = renderHook(() => useWorkspaceObjects(), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.items).toHaveLength(1));

        mockListWorkspaceObjects.mockResolvedValue(
            onePage([makeObject("d1", 1), makeObject("d9", 2)]),
        );
        act(() => {
            window.dispatchEvent(new Event("fangorn:refresh-datasets"));
        });

        await waitFor(() => expect(result.current.items).toHaveLength(2));
    });
});

// ==========================================================================
describe("cachedWorkspaceObjects", () => {
    it("reads every loaded page of the active workspace's list", async () => {
        useWorkspaceStore.setState({ activeWorkspaceId: "ws-1" });
        mockListWorkspaceObjects.mockImplementation(
            async (_limit: number, cursor?: string) =>
                cursor === "c1"
                    ? { items: [makeObject("d2", 1)], next_cursor: null, has_more: false }
                    : { items: [makeObject("d1", 1)], next_cursor: "c1", has_more: true },
        );

        const { result, unmount } = renderHook(() => useWorkspaceObjects(), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.items).toHaveLength(1));
        await act(async () => {
            result.current.fetchNextPage();
        });
        await waitFor(() => expect(result.current.items).toHaveLength(2));
        unmount();

        expect(cachedWorkspaceObjects(queryClient).map((o) => o.id)).toEqual([
            "d1",
            "d2",
        ]);

        // A workspace whose list is not cached reads as empty.
        useWorkspaceStore.setState({ activeWorkspaceId: "ws-2" });
        expect(cachedWorkspaceObjects(queryClient)).toEqual([]);
    });
});

// ==========================================================================
describe("useWorkspaceObjectsByIds", () => {
    it("resolves each id individually and never lists the workspace", async () => {
        mockGetWorkspaceObject.mockImplementation(async (id: string) =>
            makeObject(id, 1),
        );

        const { result } = renderHook(
            () => useWorkspaceObjectsByIds(["d1", "d2"]),
            { wrapper: createWrapper() },
        );

        await waitFor(() => expect(result.current).toHaveLength(2));
        expect(result.current.map((o) => o.id).sort()).toEqual(["d1", "d2"]);
        expect(mockListWorkspaceObjects).not.toHaveBeenCalled();
    });

    it("deduplicates repeated ids", async () => {
        mockGetWorkspaceObject.mockImplementation(async (id: string) =>
            makeObject(id, 1),
        );

        const { result } = renderHook(
            () => useWorkspaceObjectsByIds(["d1", "d1", "d1"]),
            { wrapper: createWrapper() },
        );

        await waitFor(() => expect(result.current).toHaveLength(1));
        expect(mockGetWorkspaceObject).toHaveBeenCalledTimes(1);
    });

    it("fetches nothing for an empty id list", () => {
        const { result } = renderHook(() => useWorkspaceObjectsByIds([]), {
            wrapper: createWrapper(),
        });
        expect(result.current).toEqual([]);
        expect(mockGetWorkspaceObject).not.toHaveBeenCalled();
        expect(mockListWorkspaceObjects).not.toHaveBeenCalled();
    });

    it("upserts capabilities for ids that are not on any loaded page", async () => {
        mockGetWorkspaceObject.mockResolvedValue(makeObject("far-away", 2));

        const { result } = renderHook(
            () => useWorkspaceObjectsByIds(["far-away"]),
            { wrapper: createWrapper() },
        );

        await waitFor(() => expect(result.current).toHaveLength(1));
        expect(
            useCapabilityStore.getState().capabilities["far-away"]?.isSpatial,
        ).toBe(true);
    });
});

// ==========================================================================
describe("useWorkspaceObject", () => {
    it("fetches a single object by id", async () => {
        mockGetWorkspaceObject.mockResolvedValue(makeObject("d1", 4));
        const { result } = renderHook(() => useWorkspaceObject("d1"), {
            wrapper: createWrapper(),
        });

        await waitFor(() => expect(result.current.isSuccess).toBe(true));
        expect(mockGetWorkspaceObject).toHaveBeenCalledWith("d1");
        expect(result.current.data).toEqual(makeObject("d1", 4));
    });

    it("is disabled when id is null", () => {
        const { result } = renderHook(() => useWorkspaceObject(null), {
            wrapper: createWrapper(),
        });
        expect(result.current.fetchStatus).toBe("idle");
        expect(mockGetWorkspaceObject).not.toHaveBeenCalled();
    });
});

// ==========================================================================
describe("useObjectData", () => {
    it("returns dataset rows on success", async () => {
        const payload = { rows: [{ a: 1 }], total: 1 };
        mockGetDatasetData.mockResolvedValue(payload);

        const { result } = renderHook(() => useObjectData("d1"), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.isSuccess).toBe(true));
        expect(result.current.data).toEqual(payload);
    });

    it("resolves to null (not an error) on a 400 response", async () => {
        // A real Xylem 400 carries its `detail` body as the message.
        mockGetDatasetData.mockRejectedValue(
            new ApiError("Object has no tabular data", 400),
        );

        const { result } = renderHook(() => useObjectData("d1"), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.isSuccess).toBe(true));
        expect(result.current.data).toBeNull();
        expect(result.current.isError).toBe(false);
    });

    it("surfaces an unrelated error that merely mentions 400", async () => {
        mockGetDatasetData.mockRejectedValue(
            new ApiError("limit must be <= 400", 500),
        );

        const { result } = renderHook(() => useObjectData("d1"), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.isError).toBe(true));
        expect((result.current.error as Error).message).toBe(
            "limit must be <= 400",
        );
    });

    it("surfaces non-400 errors as query errors", async () => {
        mockGetDatasetData.mockRejectedValue(new Error("boom 500"));

        const { result } = renderHook(() => useObjectData("d1"), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.isError).toBe(true));
        expect((result.current.error as Error).message).toBe("boom 500");
    });

    it("is disabled when id is null", () => {
        const { result } = renderHook(() => useObjectData(null), {
            wrapper: createWrapper(),
        });
        expect(result.current.fetchStatus).toBe("idle");
        expect(mockGetDatasetData).not.toHaveBeenCalled();
    });

    it("refetches when an invalidate event targets this dataset id", async () => {
        mockGetDatasetData.mockResolvedValue({ rows: [], total: 0 });
        const { result } = renderHook(() => useObjectData("d1"), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.isSuccess).toBe(true));
        expect(result.current.data).toEqual({ rows: [], total: 0 });

        mockGetDatasetData.mockResolvedValue({ rows: [{ a: 1 }], total: 1 });
        act(() => {
            window.dispatchEvent(
                new CustomEvent("fangorn:invalidate-dataset-data", {
                    detail: { datasetId: "d1" },
                }),
            );
        });

        await waitFor(() =>
            expect(result.current.data).toEqual({ rows: [{ a: 1 }], total: 1 }),
        );
    });

    it("ignores invalidate events for other dataset ids", async () => {
        mockGetDatasetData.mockResolvedValue({ rows: [], total: 0 });
        const { result } = renderHook(() => useObjectData("d1"), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.isSuccess).toBe(true));

        mockGetDatasetData.mockResolvedValue({ rows: [{ a: 1 }], total: 1 });
        await act(async () => {
            window.dispatchEvent(
                new CustomEvent("fangorn:invalidate-dataset-data", {
                    detail: { datasetId: "other" },
                }),
            );
            // flush microtasks; no refetch should be scheduled
            await Promise.resolve();
        });

        expect(result.current.data).toEqual({ rows: [], total: 0 });
        expect(mockGetDatasetData).toHaveBeenCalledTimes(1);
    });
});

// ==========================================================================
describe("useObjectSchema", () => {
    it("returns the schema on success", async () => {
        const schema = { columns: [{ name: "geom", type: "GEOMETRY" }] };
        mockGetDatasetSchema.mockResolvedValue(schema);

        const { result } = renderHook(() => useObjectSchema("d1"), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.isSuccess).toBe(true));
        expect(mockGetDatasetSchema).toHaveBeenCalledWith("d1");
        expect(result.current.data).toEqual(schema);
    });

    it("resolves to null on a 400 response", async () => {
        mockGetDatasetSchema.mockRejectedValue(
            new ApiError("Object has no schema", 400),
        );

        const { result } = renderHook(() => useObjectSchema("d1"), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.isSuccess).toBe(true));
        expect(result.current.data).toBeNull();
    });

    it("surfaces non-400 errors", async () => {
        mockGetDatasetSchema.mockRejectedValue(new Error("HTTP 503"));

        const { result } = renderHook(() => useObjectSchema("d1"), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.isError).toBe(true));
        expect((result.current.error as Error).message).toBe("HTTP 503");
    });

    it("is disabled when id is null", () => {
        const { result } = renderHook(() => useObjectSchema(null), {
            wrapper: createWrapper(),
        });
        expect(result.current.fetchStatus).toBe("idle");
        expect(mockGetDatasetSchema).not.toHaveBeenCalled();
    });
});

// ==========================================================================
describe("useMapDataArrow", () => {
    it("fetches arrow bytes when id set and enabled", async () => {
        const buf = new ArrayBuffer(16);
        mockGetDatasetDataArrow.mockResolvedValue(buf);

        const { result } = renderHook(() => useMapDataArrow("d1"), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.isSuccess).toBe(true));
        expect(mockGetDatasetDataArrow).toHaveBeenCalledWith("d1");
        expect(result.current.data).toBe(buf);
    });

    it("does not fetch when enabled=false even with an id", () => {
        const { result } = renderHook(() => useMapDataArrow("d1", false), {
            wrapper: createWrapper(),
        });
        expect(result.current.fetchStatus).toBe("idle");
        expect(mockGetDatasetDataArrow).not.toHaveBeenCalled();
    });

    it("does not fetch when id is null", () => {
        const { result } = renderHook(() => useMapDataArrow(null), {
            wrapper: createWrapper(),
        });
        expect(result.current.fetchStatus).toBe("idle");
        expect(mockGetDatasetDataArrow).not.toHaveBeenCalled();
    });

    it("resolves to null on a 400 response", async () => {
        mockGetDatasetDataArrow.mockRejectedValue(
            new ApiError("Arrow fetch failed: 400", 400),
        );

        const { result } = renderHook(() => useMapDataArrow("d1"), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.isSuccess).toBe(true));
        expect(result.current.data).toBeNull();
    });

    it("surfaces non-400 errors", async () => {
        mockGetDatasetDataArrow.mockRejectedValue(new Error("network down"));

        const { result } = renderHook(() => useMapDataArrow("d1"), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.isError).toBe(true));
        expect((result.current.error as Error).message).toBe("network down");
    });
});

// ==========================================================================
describe("useDeleteDataset", () => {
    it("deletes the dataset and invalidates the workspace object list", async () => {
        useWorkspaceStore.setState({ activeWorkspaceId: "ws-1" });
        mockDeleteDataset.mockResolvedValue({ ok: true });

        const { result } = renderHook(() => useDeleteDataset(), {
            wrapper: createWrapper(),
        });

        // Seed the object-list cache so invalidation is observable
        queryClient.setQueryData(["workspace-objects", "ws-1"], {
            items: [makeObject("d1", 1)],
        });

        await act(async () => {
            await result.current.mutateAsync("d1");
        });

        expect(mockDeleteDataset).toHaveBeenCalledWith("d1");
        expect(
            queryClient.getQueryState(["workspace-objects", "ws-1"])
                ?.isInvalidated,
        ).toBe(true);
    });

    it("drops the deleted object's capability entry, keeping the others", async () => {
        useWorkspaceStore.setState({ activeWorkspaceId: "ws-1" });
        mockDeleteDataset.mockResolvedValue({ ok: true });
        useCapabilityStore.setState({
            capabilities: { d1: someCapabilities(), d2: someCapabilities() },
        });

        const { result } = renderHook(() => useDeleteDataset(), {
            wrapper: createWrapper(),
        });

        await act(async () => {
            await result.current.mutateAsync("d1");
        });

        // An upserting list never prunes, so without an explicit removal the
        // entry would linger for the rest of the session.
        const caps = useCapabilityStore.getState().capabilities;
        expect(caps["d1"]).toBeUndefined();
        expect(caps["d2"]).toBeDefined();
    });

    it("does not invalidate the list or drop capabilities when deletion fails", async () => {
        useWorkspaceStore.setState({ activeWorkspaceId: "ws-1" });
        mockDeleteDataset.mockRejectedValue(new Error("forbidden"));
        useCapabilityStore.setState({ capabilities: { d1: someCapabilities() } });

        const { result } = renderHook(() => useDeleteDataset(), {
            wrapper: createWrapper(),
        });
        queryClient.setQueryData(["workspace-objects", "ws-1"], { items: [] });

        await act(async () => {
            await expect(result.current.mutateAsync("d1")).rejects.toThrow(
                "forbidden",
            );
        });

        expect(
            queryClient.getQueryState(["workspace-objects", "ws-1"])
                ?.isInvalidated,
        ).toBe(false);
        expect(useCapabilityStore.getState().capabilities["d1"]).toBeDefined();
    });
});

// ==========================================================================
describe("useDeclareTimeColumn", () => {
    it("saves the column and puts the updated object and capabilities in place", async () => {
        useWorkspaceStore.setState({ activeWorkspaceId: "ws-1" });
        const updated = makeObject("d1", 1, {
            dimensions: { temporal: { timestamp_column: "ts" } },
        });
        mockUpdateDimensions.mockResolvedValue(updated);

        const { result } = renderHook(() => useDeclareTimeColumn("d1"), {
            wrapper: createWrapper(),
        });
        queryClient.setQueryData(["workspace-objects", "ws-1"], { items: [] });

        await act(async () => {
            await result.current.mutateAsync("ts");
        });

        expect(mockUpdateDimensions).toHaveBeenCalledWith("d1", {
            temporal: { timestamp_column: "ts" },
        });
        expect(queryClient.getQueryData(["workspace-object", "d1"])).toEqual(updated);
        expect(
            useCapabilityStore.getState().capabilities["d1"]?.dimensions?.temporal
                ?.timestamp_column,
        ).toBe("ts");
        expect(
            queryClient.getQueryState(["workspace-objects", "ws-1"])?.isInvalidated,
        ).toBe(true);
    });
});

describe("useSearchDatasets", () => {
    beforeEach(() => {
        useWorkspaceStore.setState({ activeWorkspaceId: "ws-1" });
    });

    it("searches when the query has at least 2 characters", async () => {
        mockSearchDatasetObjects.mockResolvedValue([makeObject("d1", 1)]);

        const { result } = renderHook(() => useSearchDatasets("po"), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.isSuccess).toBe(true));
        expect(mockSearchDatasetObjects).toHaveBeenCalledWith("po", 50);
        expect(result.current.data).toEqual([makeObject("d1", 1)]);
    });

    it("trims the term before deciding and before sending", async () => {
        mockSearchDatasetObjects.mockResolvedValue([]);

        const { result } = renderHook(() => useSearchDatasets("  po  "), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.isSuccess).toBe(true));
        expect(mockSearchDatasetObjects).toHaveBeenCalledWith("po", 50);
    });

    it("does not search for queries shorter than 2 characters", () => {
        const { result } = renderHook(() => useSearchDatasets("p"), {
            wrapper: createWrapper(),
        });
        expect(result.current.fetchStatus).toBe("idle");
        expect(result.current.isSearching).toBe(false);
        expect(mockSearchDatasetObjects).not.toHaveBeenCalled();
    });

    it("treats a whitespace-only term as no search", () => {
        const { result } = renderHook(() => useSearchDatasets("    "), {
            wrapper: createWrapper(),
        });
        expect(result.current.fetchStatus).toBe("idle");
        expect(mockSearchDatasetObjects).not.toHaveBeenCalled();
    });

    it("does not search when explicitly disabled", () => {
        const { result } = renderHook(() => useSearchDatasets("port", false), {
            wrapper: createWrapper(),
        });
        expect(result.current.fetchStatus).toBe("idle");
        expect(mockSearchDatasetObjects).not.toHaveBeenCalled();
    });

    it("upserts capabilities for hits that are not on a loaded page", async () => {
        mockSearchDatasetObjects.mockResolvedValue([makeObject("hit", 5)]);

        const { result } = renderHook(() => useSearchDatasets("port"), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.isSuccess).toBe(true));
        expect(
            useCapabilityStore.getState().capabilities["hit"]?.isSpatial,
        ).toBe(true);
    });
});
