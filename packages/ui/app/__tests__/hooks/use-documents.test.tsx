/**
 * Contract for hooks/use-documents.ts (derived from exports & call sites):
 *
 * documentMimeType(file): File.type when the browser set one, else the type
 *   for a known extension, else application/octet-stream.
 *
 * useDocuments(): lists user uploads via client.xylem.searchDatasets with an
 *   empty query and a server-side { source: "user-upload", structure: "blob" }
 *   filter, ONLY when a workspace is active. Search reads only the active
 *   workspace. Returns { items, hasMore } so truncation is visible.
 *
 * useUploadDocuments(): uploads each file via client.xylem.uploadObject as a
 *   BLOB titled by its filename. One file failing must NOT fail the batch —
 *   it is reported in `failed`. Invalidates the document and workspace-object
 *   views either way.
 *
 * useDeleteDocuments(): deletes each id via client.xylem.deleteDataset and
 *   drops its capability entry; rejects naming the failure count if any
 *   delete failed. Invalidates the document and workspace-object views.
 */
import React from "react";
import { renderHook, waitFor, act } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import {
    documentMimeType,
    useDeleteDocuments,
    useDocuments,
    useUploadDocuments,
} from "@/hooks/use-documents";
import { useWorkspaceStore } from "@/lib/store";
import { useCapabilityStore } from "@/lib/store/capability-slice";

const mockSearchDatasets = jest.fn();
const mockUploadObject = jest.fn();
const mockDeleteDataset = jest.fn();

const mockClient = {
    xylem: {
        searchDatasets: (...a: unknown[]) => mockSearchDatasets(...a),
        uploadObject: (...a: unknown[]) => mockUploadObject(...a),
        deleteDataset: (...a: unknown[]) => mockDeleteDataset(...a),
    },
};

jest.mock("@fangorn/react", () => ({
    useFangorn: () => mockClient,
}));

let queryClient: QueryClient;

function createWrapper() {
    queryClient = new QueryClient({
        defaultOptions: {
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

function file(name: string, type = "", size = 4): File {
    const f = new File(["x".repeat(size)], name, { type });
    return f;
}

let warnSpy: jest.SpyInstance;

beforeEach(() => {
    jest.clearAllMocks();
    warnSpy = jest.spyOn(console, "warn").mockImplementation(() => {});
    useWorkspaceStore.setState({ activeWorkspaceId: "ws-1" });
    useCapabilityStore.setState({ capabilities: {} });
});

afterEach(() => {
    warnSpy.mockRestore();
});

describe("documentMimeType", () => {
    it("prefers the browser-reported type", () => {
        expect(documentMimeType(file("a.bin", "application/pdf"))).toBe(
            "application/pdf",
        );
    });

    it.each([
        ["scan.TIF", "image/tiff"],
        ["scan.tiff", "image/tiff"],
        ["photo.jpeg", "image/jpeg"],
        ["doc.pdf", "application/pdf"],
    ])("falls back to the extension for %s", (name, expected) => {
        expect(documentMimeType(file(name))).toBe(expected);
    });

    it("is octet-stream for an unknown or missing extension", () => {
        expect(documentMimeType(file("notes.docx"))).toBe(
            "application/octet-stream",
        );
        expect(documentMimeType(file("README"))).toBe("application/octet-stream");
    });
});

/** A search page as the route returns it: ranked envelopes, not bare objects. */
function searchPage(objects: Array<Record<string, unknown>>, hasMore = false) {
    return {
        items: objects.map((dataset) => ({ dataset, relevance_score: 1 })),
        next_cursor: hasMore ? "c1" : null,
        has_more: hasMore,
    };
}

describe("useDocuments", () => {
    it("scopes source and blob server-side", async () => {
        mockSearchDatasets.mockResolvedValue(
            searchPage([{ id: "upload-1", workspace_id: "ws-1", title: "a.pdf" }]),
        );
        const { result } = renderHook(() => useDocuments(), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.isSuccess).toBe(true));
        expect(mockSearchDatasets).toHaveBeenCalledWith("", 100, undefined, {
            source: "user-upload",
            structure: "blob",
        });
        expect(result.current.data).toEqual({
            items: [{ id: "upload-1", workspace_id: "ws-1", title: "a.pdf" }],
            hasMore: false,
        });
    });

    it("reports truncation instead of hiding it", async () => {
        mockSearchDatasets.mockResolvedValue(
            searchPage([{ id: "upload-1", workspace_id: "ws-1" }], true),
        );
        const { result } = renderHook(() => useDocuments(), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.isSuccess).toBe(true));
        expect(result.current.data?.hasMore).toBe(true);
    });

    it("tolerates a response with no items", async () => {
        mockSearchDatasets.mockResolvedValue({ next_cursor: null, has_more: false });
        const { result } = renderHook(() => useDocuments(), {
            wrapper: createWrapper(),
        });
        await waitFor(() => expect(result.current.isSuccess).toBe(true));
        expect(result.current.data).toEqual({ items: [], hasMore: false });
    });

    it("does not fetch without an active workspace", () => {
        useWorkspaceStore.setState({ activeWorkspaceId: null });
        renderHook(() => useDocuments(), { wrapper: createWrapper() });
        expect(mockSearchDatasets).not.toHaveBeenCalled();
    });
});

describe("useUploadDocuments", () => {
    it("uploads each file as a BLOB titled by its name", async () => {
        mockUploadObject.mockImplementation(async (_f: File, req: { title: string }) => ({
            id: `upload-${req.title}`,
        }));
        const { result } = renderHook(() => useUploadDocuments(), {
            wrapper: createWrapper(),
        });
        const a = file("a.pdf", "application/pdf");
        const b = file("b.tif");

        let res: Awaited<ReturnType<typeof result.current.mutateAsync>> | undefined;
        await act(async () => {
            res = await result.current.mutateAsync([a, b]);
        });

        expect(mockUploadObject).toHaveBeenCalledWith(a, {
            title: "a.pdf",
            mime_type: "application/pdf",
            structure: "blob",
        });
        // Empty File.type resolved from the extension.
        expect(mockUploadObject).toHaveBeenCalledWith(b, {
            title: "b.tif",
            mime_type: "image/tiff",
            structure: "blob",
        });
        expect(res).toEqual({
            uploaded: [{ id: "upload-a.pdf" }, { id: "upload-b.tif" }],
            failed: [],
        });
    });

    it("reports a failed file without failing the batch", async () => {
        mockUploadObject
            .mockResolvedValueOnce({ id: "upload-1" })
            .mockRejectedValueOnce(new Error("Upload to storage failed: 403"));
        const { result } = renderHook(() => useUploadDocuments(), {
            wrapper: createWrapper(),
        });

        let res: Awaited<ReturnType<typeof result.current.mutateAsync>> | undefined;
        await act(async () => {
            res = await result.current.mutateAsync([
                file("a.pdf", "application/pdf"),
                file("b.pdf", "application/pdf"),
            ]);
        });

        expect(res).toEqual({
            uploaded: [{ id: "upload-1" }],
            failed: [{ name: "b.pdf", message: "Upload to storage failed: 403" }],
        });
        expect(warnSpy).toHaveBeenCalled();
    });

    it("reports a generic message for a non-Error rejection", async () => {
        mockUploadObject.mockRejectedValueOnce("boom");
        const { result } = renderHook(() => useUploadDocuments(), {
            wrapper: createWrapper(),
        });

        let res: Awaited<ReturnType<typeof result.current.mutateAsync>> | undefined;
        await act(async () => {
            res = await result.current.mutateAsync([file("a.pdf", "application/pdf")]);
        });

        expect(res?.failed).toEqual([{ name: "a.pdf", message: "Upload failed" }]);
    });

    it("refreshes the document and workspace-object views", async () => {
        mockUploadObject.mockResolvedValue({ id: "upload-1" });
        const { result } = renderHook(() => useUploadDocuments(), {
            wrapper: createWrapper(),
        });
        const spy = jest.spyOn(queryClient, "invalidateQueries");

        await act(async () => {
            await result.current.mutateAsync([file("a.pdf", "application/pdf")]);
        });

        expect(spy).toHaveBeenCalledWith({ queryKey: ["documents", "ws-1"] });
        expect(spy).toHaveBeenCalledWith({
            queryKey: ["workspace-objects", "ws-1"],
        });
        expect(spy).toHaveBeenCalledWith({
            queryKey: ["workspace-objects-head", "ws-1"],
        });
    });
});

describe("useDeleteDocuments", () => {
    it("deletes every id and drops each capability entry", async () => {
        mockDeleteDataset.mockResolvedValue({ status: "deleted" });
        const removeSpy = jest.spyOn(useCapabilityStore.getState(), "removeObject");
        const { result } = renderHook(() => useDeleteDocuments(), {
            wrapper: createWrapper(),
        });

        await act(async () => {
            await result.current.mutateAsync(["upload-1", "upload-2"]);
        });

        expect(mockDeleteDataset).toHaveBeenCalledWith("upload-1");
        expect(mockDeleteDataset).toHaveBeenCalledWith("upload-2");
        expect(removeSpy).toHaveBeenCalledWith("upload-1");
        expect(removeSpy).toHaveBeenCalledWith("upload-2");
    });

    it("rejects naming the failure count, after attempting every delete", async () => {
        mockDeleteDataset
            .mockRejectedValueOnce(new Error("500"))
            .mockResolvedValueOnce({ status: "deleted" });
        const { result } = renderHook(() => useDeleteDocuments(), {
            wrapper: createWrapper(),
        });
        const spy = jest.spyOn(queryClient, "invalidateQueries");

        await act(async () => {
            await expect(
                result.current.mutateAsync(["upload-1", "upload-2"]),
            ).rejects.toThrow("1 of 2 document(s) could not be deleted");
        });

        expect(mockDeleteDataset).toHaveBeenCalledTimes(2);
        // The successful delete still changed the list.
        expect(spy).toHaveBeenCalledWith({ queryKey: ["documents", "ws-1"] });
    });
});
