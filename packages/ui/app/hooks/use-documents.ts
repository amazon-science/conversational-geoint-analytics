"use client";

/**
 * Document list/upload/delete hooks for the Document Upload viewport.
 *
 * Documents are ordinary workspace objects. Upload goes through Xylem's
 * presigned flow (`client.xylem.uploadObject`: presign → PUT straight to S3 →
 * complete), so the bytes never transit the UI server, the object lands in
 * Xylem-managed workspace storage, and it is catalogued like any other
 * producer's output — visible to the chat agent with no extra registration.
 *
 * Every upload is a BLOB with a Textract-readable mime type, so the
 * text-analysis roots tools can take it as their `document` argument.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useFangorn } from "@fangorn/react";
import { DataStructure } from "@fangorn/core";
import type { WorkspaceObject, WorkspaceRef } from "@fangorn/core";
import { useCapabilityStore } from "@/lib/store/capability-slice";
import { useWorkspaceStore } from "@/lib/store";

/** Provenance Xylem stamps on every presigned upload (`USER_UPLOAD_SOURCE`). */
export const DOCUMENT_SOURCE = "user-upload";

/**
 * Accepted document types and their extensions, in react-dropzone's `accept`
 * shape. Must equal the text-analysis roots server's `SUPPORTED_MIME_TYPES`
 * (`packages/roots/text/fangorn/roots/text/documents/services/documents.py`): a type missing here
 * is refused by the pane, and an extra one uploads fine but is refused when the
 * agent tries to extract it. Pinned by the static test
 * `packages/tests/integration/test_ui_document_types.py`, which also runs as the
 * `document-mime-types-sync` pre-commit hook and in `lint:python` — change both
 * together.
 */
export const DOCUMENT_MIME_TYPES: Record<string, readonly string[]> = {
    "application/pdf": [".pdf"],
    "image/jpeg": [".jpg", ".jpeg"],
    "image/png": [".png"],
    "image/tiff": [".tif", ".tiff"],
};

/**
 * Per-file cap (react-dropzone `maxSize`), enforced client-side only. A
 * presigned PUT binds bucket, key and content type but not length, so this is
 * a courtesy limit, not a control.
 */
export const MAX_DOCUMENT_BYTES = 50 * 1024 * 1024;

/** Most documents listed. Search pages cap at 100; there is no scrollback. */
export const DOCUMENT_LIST_LIMIT = 100;

/** One page of the active workspace's documents. */
export interface DocumentList {
    items: WorkspaceObject[];
    /** More documents exist beyond `DOCUMENT_LIST_LIMIT` than are listed. */
    hasMore: boolean;
}

/** Outcome of a multi-file upload: one failure must not sink the batch. */
export interface UploadDocumentsResult {
    uploaded: WorkspaceRef[];
    failed: Array<{ name: string; message: string }>;
}

/**
 * The mime type to declare at presign. Browsers sometimes leave `File.type`
 * empty (TIFFs especially), so fall back to the extension — the declared type
 * is bound into the signed PUT, and the tools validate it before extracting.
 */
export function documentMimeType(file: File): string {
    if (file.type) return file.type;
    const dot = file.name.lastIndexOf(".");
    const ext = dot >= 0 ? file.name.slice(dot).toLowerCase() : "";
    for (const [mime, exts] of Object.entries(DOCUMENT_MIME_TYPES)) {
        if (exts.includes(ext)) return mime;
    }
    return "application/octet-stream";
}

function documentsKey(workspaceId: string | null) {
    return ["documents", workspaceId] as const;
}

/** Refresh the document list and the workspace-objects views that show uploads. */
function invalidateDocumentViews(
    queryClient: ReturnType<typeof useQueryClient>,
    workspaceId: string | null,
) {
    queryClient.invalidateQueries({ queryKey: documentsKey(workspaceId) });
    queryClient.invalidateQueries({ queryKey: ["workspace-objects", workspaceId] });
    queryClient.invalidateQueries({
        queryKey: ["workspace-objects-head", workspaceId],
    });
}

/**
 * Uploaded documents in the active workspace, newest first.
 *
 * Every narrowing — source and BLOB — happens server-side, before the limit.
 * Search reads only the active workspace.
 */
export function useDocuments() {
    const client = useFangorn();
    const workspaceId = useWorkspaceStore((s) => s.activeWorkspaceId);
    return useQuery<DocumentList>({
        queryKey: documentsKey(workspaceId),
        queryFn: async () => {
            const res = await client.xylem.searchDatasets(
                "",
                DOCUMENT_LIST_LIMIT,
                undefined,
                {
                    source: DOCUMENT_SOURCE,
                    structure: DataStructure.BLOB,
                },
            );
            return {
                items: (res.items ?? []).map((item) => item.dataset),
                hasMore: res.has_more,
            };
        },
        enabled: !!workspaceId,
    });
}

/** Upload one or more documents in parallel, then refresh the list. */
export function useUploadDocuments() {
    const client = useFangorn();
    const queryClient = useQueryClient();
    const workspaceId = useWorkspaceStore((s) => s.activeWorkspaceId);
    return useMutation<UploadDocumentsResult, Error, File[]>({
        mutationFn: async (files) => {
            const settled = await Promise.allSettled(
                files.map((file) =>
                    client.xylem.uploadObject(file, {
                        title: file.name,
                        mime_type: documentMimeType(file),
                        structure: DataStructure.BLOB,
                    }),
                ),
            );
            const result: UploadDocumentsResult = { uploaded: [], failed: [] };
            settled.forEach((outcome, i) => {
                if (outcome.status === "fulfilled") {
                    result.uploaded.push(outcome.value);
                } else {
                    const message =
                        outcome.reason instanceof Error
                            ? outcome.reason.message
                            : "Upload failed";
                    console.warn("documents: upload failed", {
                        name: files[i].name,
                        reason: outcome.reason,
                    });
                    result.failed.push({ name: files[i].name, message });
                }
            });
            return result;
        },
        // Settled, not success: a partly failed batch still added objects.
        onSettled: () => invalidateDocumentViews(queryClient, workspaceId),
    });
}

/**
 * Delete documents by object id — Xylem removes the bytes and the catalogue
 * row together. Rejects, naming the count, if any delete failed.
 */
export function useDeleteDocuments() {
    const client = useFangorn();
    const queryClient = useQueryClient();
    const workspaceId = useWorkspaceStore((s) => s.activeWorkspaceId);
    return useMutation<void, Error, string[]>({
        mutationFn: async (ids) => {
            const settled = await Promise.allSettled(
                ids.map((id) => client.xylem.deleteDataset(id)),
            );
            let failures = 0;
            settled.forEach((outcome, i) => {
                if (outcome.status === "fulfilled") {
                    // Capabilities are an upsert, so a refetched list no longer
                    // prunes a deleted object — removal has to be explicit.
                    useCapabilityStore.getState().removeObject(ids[i]);
                } else {
                    failures++;
                    console.warn("documents: delete failed", {
                        id: ids[i],
                        reason: outcome.reason,
                    });
                }
            });
            if (failures > 0) {
                throw new Error(
                    `${failures} of ${ids.length} document(s) could not be deleted`,
                );
            }
        },
        onSettled: () => invalidateDocumentViews(queryClient, workspaceId),
    });
}
