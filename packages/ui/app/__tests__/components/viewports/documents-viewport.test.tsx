/**
 * DocumentsViewport contract (components/viewports/documents-viewport.tsx)
 *
 * The viewport is a thin surface over the use-documents hooks (list, upload,
 * delete) and react-dropzone, which are the boundaries this file mocks. What
 * it pins is the surface:
 *
 *  - Empty listing -> the empty-state copy and no "Remove all".
 *  - A non-empty listing renders every title (falling back to the id), its
 *    size, and a status label only for objects that are not COMPLETE.
 *  - Delete-one sends exactly that id; "Remove all" sends every id.
 *  - The dropzone is configured with the accepted document types, the size
 *    cap, and disabled while an upload is in flight; the hint and rejection
 *    copy describe those same constants.
 *  - A drop uploads the accepted files and names the rejected ones; a partly
 *    failed batch reports the failed names.
 *  - A truncated listing (hasMore) says so.
 *  - A list error renders its message instead of the empty state.
 */

import React from "react";
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import type { DropzoneOptions, FileRejection } from "react-dropzone";

import {
    DOCUMENT_MIME_TYPES,
    MAX_DOCUMENT_BYTES,
    type UploadDocumentsResult,
} from "@/hooks/use-documents";
import { formatBytes } from "@/lib/utils/format";

// --- Boundary mocks ---------------------------------------------------------

// react-dropzone: capture the config the component passes so a test can fire
// onDrop and assert accept/maxSize/disabled, and let each test control
// isDragActive.
let dropzoneConfig: DropzoneOptions | undefined;
let dragActive = false;
jest.mock("react-dropzone", () => ({
    useDropzone: (config: DropzoneOptions) => {
        dropzoneConfig = config;
        return {
            getRootProps: () => ({}),
            getInputProps: () => ({}),
            isDragActive: dragActive,
        };
    },
}));

const mockUploadMutate = jest.fn();
const mockDeleteMutate = jest.fn();

let docsResult: {
    data?: { items: Array<Record<string, unknown>>; hasMore: boolean };
    isLoading: boolean;
    error: unknown;
};
let uploadPending = false;

jest.mock("@/hooks/use-documents", () => {
    const actual = jest.requireActual("@/hooks/use-documents");
    return {
        DOCUMENT_LIST_LIMIT: actual.DOCUMENT_LIST_LIMIT,
        DOCUMENT_MIME_TYPES: actual.DOCUMENT_MIME_TYPES,
        MAX_DOCUMENT_BYTES: actual.MAX_DOCUMENT_BYTES,
        useDocuments: () => docsResult,
        useUploadDocuments: () => ({
            mutate: mockUploadMutate,
            isPending: uploadPending,
        }),
        useDeleteDocuments: () => ({ mutate: mockDeleteMutate, isPending: false }),
    };
});

jest.mock("@fangorn/react", () => ({
    useFangorn: () => ({}),
}));

import { DocumentsViewport } from "@/components/viewports/documents-viewport";

const DOCS = [
    { id: "upload-a", title: "a.pdf", size: 2048, status: "complete" },
    { id: "upload-b", title: "b.png", size: 4096, status: "complete" },
];

function list(items: Array<Record<string, unknown>>, hasMore = false) {
    return { items, hasMore };
}

function renderViewport() {
    return render(<DocumentsViewport id="n1" state={{}} />);
}

function pdf(name: string): File {
    return new File(["%PDF"], name, { type: "application/pdf" });
}

function rejection(name: string): FileRejection {
    return {
        file: new File(["hi"], name, { type: "text/plain" }),
        errors: [{ code: "file-invalid-type", message: "File type not accepted" }],
    };
}

/** Fire the dropzone's onDrop as react-dropzone would after a drop or pick. */
function drop(accepted: File[], rejected: FileRejection[] = []) {
    act(() => {
        dropzoneConfig?.onDrop?.(accepted, rejected, {} as never);
    });
}

beforeEach(() => {
    jest.clearAllMocks();
    docsResult = { data: list([]), isLoading: false, error: null };
    uploadPending = false;
    dropzoneConfig = undefined;
    dragActive = false;
});

describe("DocumentsViewport", () => {
    it("shows the empty state and no Remove all when there are no documents", () => {
        renderViewport();
        expect(screen.getByText(/No documents yet/i)).toBeInTheDocument();
        expect(
            screen.queryByRole("button", { name: /Remove all/i }),
        ).not.toBeInTheDocument();
    });

    it("lists every document with its size", () => {
        docsResult = { data: list(DOCS), isLoading: false, error: null };
        renderViewport();
        expect(screen.getByText("a.pdf")).toBeInTheDocument();
        expect(screen.getByText("b.png")).toBeInTheDocument();
        expect(screen.getByText("2.0 KB")).toBeInTheDocument();
        expect(
            screen.getByRole("button", { name: /Remove all/i }),
        ).toBeInTheDocument();
    });

    it("labels an upload that never completed, and falls back to the id", () => {
        docsResult = {
            data: list([{ id: "upload-x", title: null, size: null, status: "pending" }]),
            isLoading: false,
            error: null,
        };
        renderViewport();
        expect(screen.getByText("upload-x")).toBeInTheDocument();
        expect(screen.getByText("pending")).toBeInTheDocument();
    });

    it("does not label a completed document's status", () => {
        docsResult = { data: list(DOCS), isLoading: false, error: null };
        renderViewport();
        expect(screen.queryByText("complete")).not.toBeInTheDocument();
    });

    it("deletes a single document by its own id", async () => {
        docsResult = { data: list(DOCS), isLoading: false, error: null };
        renderViewport();
        await userEvent.click(screen.getByRole("button", { name: /Delete a\.pdf/i }));
        expect(mockDeleteMutate).toHaveBeenCalledWith(["upload-a"], expect.anything());
    });

    it("Remove all deletes every listed id", async () => {
        docsResult = { data: list(DOCS), isLoading: false, error: null };
        renderViewport();
        await userEvent.click(screen.getByRole("button", { name: /Remove all/i }));
        expect(mockDeleteMutate).toHaveBeenCalledWith(
            ["upload-a", "upload-b"],
            expect.anything(),
        );
    });

    it("surfaces a delete error", async () => {
        docsResult = { data: list(DOCS), isLoading: false, error: null };
        mockDeleteMutate.mockImplementation((_ids, opts) =>
            opts.onError(new Error("1 of 1 document(s) could not be deleted")),
        );
        renderViewport();
        await userEvent.click(screen.getByRole("button", { name: /Delete a\.pdf/i }));
        expect(
            screen.getByText("1 of 1 document(s) could not be deleted"),
        ).toBeInTheDocument();
    });

    it("configures the dropzone with the accepted types and size cap", () => {
        renderViewport();
        expect(dropzoneConfig?.accept).toBe(DOCUMENT_MIME_TYPES);
        expect(dropzoneConfig?.maxSize).toBe(MAX_DOCUMENT_BYTES);
        expect(dropzoneConfig?.disabled).toBe(false);
    });

    it("describes exactly the types and size cap the dropzone enforces", () => {
        // The copy is derived from the constants, not written out, so changing
        // either one cannot leave the hint promising a stale limit.
        renderViewport();
        const hint = screen.getByText(/one or more files/).textContent ?? "";
        for (const ext of Object.values(DOCUMENT_MIME_TYPES).flat()) {
            expect(hint).toContain(ext);
        }
        expect(hint).toContain(`up to ${formatBytes(MAX_DOCUMENT_BYTES)} each`);
    });

    it("disables the dropzone while an upload is in flight", () => {
        uploadPending = true;
        renderViewport();
        expect(dropzoneConfig?.disabled).toBe(true);
    });

    it("uploads dropped files", () => {
        renderViewport();
        const a = pdf("a.pdf");
        drop([a]);
        expect(mockUploadMutate).toHaveBeenCalledWith([a], expect.anything());
    });

    it("shows the drop prompt while dragging over the zone", () => {
        dragActive = true;
        renderViewport();
        expect(screen.getByText("Drop documents here")).toBeInTheDocument();
    });

    it("uploads the accepted files and names the rejected ones", () => {
        renderViewport();
        const a = pdf("a.pdf");
        drop([a], [rejection("notes.txt")]);
        expect(mockUploadMutate).toHaveBeenCalledWith([a], expect.anything());
        expect(screen.getByText(/Not uploaded .*notes\.txt/)).toBeInTheDocument();
    });

    it("never calls upload when every file is rejected", () => {
        renderViewport();
        drop([], [rejection("notes.txt")]);
        expect(mockUploadMutate).not.toHaveBeenCalled();
        expect(screen.getByText(/Not uploaded .*notes\.txt/)).toBeInTheDocument();
    });

    it("reports the names of files whose upload failed", () => {
        mockUploadMutate.mockImplementation((_files, opts) => {
            const res: UploadDocumentsResult = {
                uploaded: [],
                failed: [{ name: "a.pdf", message: "Upload to storage failed: 403" }],
            };
            opts.onSuccess(res);
        });
        renderViewport();
        drop([pdf("a.pdf")]);
        expect(screen.getByText(/1 of 1 upload\(s\) failed: a\.pdf/)).toBeInTheDocument();
    });

    it("reports nothing when every upload succeeded", () => {
        mockUploadMutate.mockImplementation((_files, opts) =>
            opts.onSuccess({ uploaded: [{ id: "upload-a" }], failed: [] }),
        );
        renderViewport();
        drop([pdf("a.pdf")]);
        expect(screen.queryByText(/failed/)).not.toBeInTheDocument();
    });

    it("dismisses an error", async () => {
        mockUploadMutate.mockImplementation((_files, opts) =>
            opts.onError(new Error("Failed to generate upload URL")),
        );
        renderViewport();
        drop([pdf("a.pdf")]);
        expect(screen.getByText("Failed to generate upload URL")).toBeInTheDocument();
        await userEvent.click(screen.getByRole("button", { name: /Dismiss/i }));
        expect(
            screen.queryByText("Failed to generate upload URL"),
        ).not.toBeInTheDocument();
    });

    it("falls back to generic messages for message-less errors", async () => {
        docsResult = { data: list(DOCS), isLoading: false, error: null };
        mockUploadMutate.mockImplementation((_files, opts) => opts.onError(new Error("")));
        mockDeleteMutate.mockImplementation((_ids, opts) => opts.onError(new Error("")));
        renderViewport();
        drop([pdf("a.pdf")]);
        expect(screen.getByText("Upload failed")).toBeInTheDocument();
        await userEvent.click(screen.getByRole("button", { name: /Delete a\.pdf/i }));
        expect(screen.getByText("Delete failed")).toBeInTheDocument();
    });

    it("formats byte, kilobyte and megabyte sizes", () => {
        docsResult = {
            data: list([
                { id: "u1", title: "tiny.png", size: 512, status: "complete" },
                { id: "u2", title: "big.pdf", size: 3 * 1024 * 1024, status: "complete" },
            ]),
            isLoading: false,
            error: null,
        };
        renderViewport();
        expect(screen.getByText("512 B")).toBeInTheDocument();
        expect(screen.getByText("3.0 MB")).toBeInTheDocument();
    });

    it("renders no rows and no empty state while the first load is in flight", () => {
        docsResult = { data: undefined, isLoading: true, error: null };
        renderViewport();
        expect(screen.queryByText(/No documents yet/i)).not.toBeInTheDocument();
        expect(
            screen.queryByRole("button", { name: /Remove all/i }),
        ).not.toBeInTheDocument();
    });

    it("says when the list is truncated", () => {
        docsResult = { data: list(DOCS, true), isLoading: false, error: null };
        renderViewport();
        expect(screen.getByText("Showing the newest 100")).toBeInTheDocument();
    });

    it("says nothing about truncation when every document is listed", () => {
        docsResult = { data: list(DOCS), isLoading: false, error: null };
        renderViewport();
        expect(screen.queryByText(/Showing the newest/)).not.toBeInTheDocument();
    });

    it("renders a list error instead of the empty state", () => {
        docsResult = { data: list([]), isLoading: false, error: new Error("search failed") };
        renderViewport();
        expect(screen.getByText("search failed")).toBeInTheDocument();
        expect(screen.queryByText(/No documents yet/i)).not.toBeInTheDocument();
    });
});
