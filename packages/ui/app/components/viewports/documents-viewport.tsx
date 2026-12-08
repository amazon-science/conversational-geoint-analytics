"use client";

/**
 * Documents viewport — drag-and-drop upload of one or more documents, plus a
 * list of the documents already uploaded to the active workspace.
 *
 * Uploads go through Xylem's presigned flow (see `hooks/use-documents`): each
 * file becomes a BLOB workspace object in Xylem-managed storage, catalogued
 * like any other object, so the chat agent can find it and hand it to the
 * text-analysis tools. Deleting removes the bytes and the catalogue row.
 */

import { useCallback, useState } from "react";
import { useDropzone, type FileRejection } from "react-dropzone";
import { FileText, Loader2, Trash2, UploadCloud, X } from "lucide-react";
import { ObjectStatus } from "@fangorn/core";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { formatBytes } from "@/lib/utils/format";
import {
    DOCUMENT_LIST_LIMIT,
    DOCUMENT_MIME_TYPES,
    MAX_DOCUMENT_BYTES,
    useDeleteDocuments,
    useDocuments,
    useUploadDocuments,
} from "@/hooks/use-documents";
import type { ViewportProps } from "@/components/viewport/viewport-registry";

/**
 * What the dropzone accepts, derived from the same constants it is configured
 * with — so the copy cannot promise a type or limit the dropzone no longer
 * enforces.
 */
const ACCEPTED_EXTENSIONS = Object.values(DOCUMENT_MIME_TYPES).flat().join(", ");
const MAX_SIZE_LABEL = formatBytes(MAX_DOCUMENT_BYTES);

function describeRejections(rejections: FileRejection[]): string {
    const names = rejections.map((r) => r.file.name).join(", ");
    return `Not uploaded (only ${ACCEPTED_EXTENSIONS} up to ${MAX_SIZE_LABEL}): ${names}`;
}

export function DocumentsViewport(_props: ViewportProps) {
    const { data, isLoading, error: listError } = useDocuments();
    const docs = data?.items ?? [];
    const uploadDocuments = useUploadDocuments();
    const deleteDocuments = useDeleteDocuments();

    const [error, setError] = useState<string | null>(null);

    const onDrop = useCallback(
        (accepted: File[], rejected: FileRejection[]) => {
            setError(rejected.length > 0 ? describeRejections(rejected) : null);
            if (accepted.length === 0) return;
            uploadDocuments.mutate(accepted, {
                onSuccess: (res) => {
                    if (res.failed.length === 0) return;
                    const names = res.failed.map((f) => f.name).join(", ");
                    setError(
                        `${res.failed.length} of ${accepted.length} upload(s) failed: ${names}. See console for details.`,
                    );
                },
                onError: (e) => setError(e.message || "Upload failed"),
            });
        },
        [uploadDocuments],
    );

    const { getRootProps, getInputProps, isDragActive } = useDropzone({
        onDrop,
        accept: DOCUMENT_MIME_TYPES,
        maxSize: MAX_DOCUMENT_BYTES,
        disabled: uploadDocuments.isPending,
    });

    const deleteIds = useCallback(
        (ids: string[]) => {
            setError(null);
            deleteDocuments.mutate(ids, {
                onError: (e) => setError(e.message || "Delete failed"),
            });
        },
        [deleteDocuments],
    );

    const isUploading = uploadDocuments.isPending;
    const shownError =
        error ?? (listError instanceof Error ? listError.message : null);

    return (
        <div className="flex flex-col h-full w-full gap-3 p-3 overflow-auto">
            <div
                {...getRootProps()}
                className={cn(
                    "border-2 border-dashed rounded-md p-8 text-center cursor-pointer transition-colors",
                    isDragActive
                        ? "border-primary bg-primary/5"
                        : "border-muted-foreground/25 hover:bg-muted/20",
                    isUploading && "opacity-50 cursor-not-allowed",
                )}
            >
                <input {...getInputProps()} data-testid="documents-file-input" />
                {isUploading ? (
                    <Loader2 className="icon-lg mx-auto icon-muted icon-spin mb-2" />
                ) : (
                    <UploadCloud className="icon-lg mx-auto icon-muted mb-2" />
                )}
                <p className="text-sm text-muted-foreground">
                    {isDragActive
                        ? "Drop documents here"
                        : "Drag documents here, or click to select"}
                </p>
                <p className="text-[10px] text-muted-foreground mt-1">
                    {ACCEPTED_EXTENSIONS} — one or more files, up to {MAX_SIZE_LABEL} each.
                </p>
            </div>

            {shownError && (
                <div className="border border-destructive/20 bg-destructive/5 rounded-md p-3 text-xs text-destructive-text flex items-start justify-between gap-2">
                    <span>{shownError}</span>
                    <Button
                        variant="ghost"
                        size="icon"
                        className="icon-md rounded-full shrink-0"
                        onClick={() => setError(null)}
                    >
                        <X className="icon-xs" />
                        <span className="sr-only">Dismiss</span>
                    </Button>
                </div>
            )}

            <div className="flex items-center gap-2 px-1">
                <span className="text-[11px] font-medium text-muted-foreground">
                    Documents Available
                </span>
                {isLoading && <Loader2 className="icon-xs icon-muted icon-spin" />}
                {data?.hasMore && (
                    <span className="text-[10px] text-muted-foreground ml-auto">
                        Showing the newest {DOCUMENT_LIST_LIMIT}
                    </span>
                )}
            </div>

            {!isLoading && !shownError && docs.length === 0 && (
                <div className="text-[11px] text-muted-foreground px-1">
                    No documents yet. Upload one above to get started.
                </div>
            )}

            {docs.length > 0 && (
                <div className="flex flex-col gap-1">
                    {docs.map((doc) => {
                        const name = doc.title || doc.id;
                        return (
                            <div
                                key={doc.id}
                                data-testid="document-row"
                                data-document-title={name}
                                data-status={doc.status}
                                className="group flex items-center gap-2 rounded-md border border-viewport-border bg-viewport-surface px-2 py-1.5"
                            >
                                <FileText className="icon-sm icon-muted shrink-0" />
                                <span className="text-xs truncate flex-1" title={name}>
                                    {name}
                                </span>
                                {doc.status !== ObjectStatus.COMPLETE && (
                                    // An upload whose tab closed mid-PUT stays
                                    // PENDING; say so rather than imply it is usable.
                                    <span className="text-[10px] text-muted-foreground shrink-0 capitalize">
                                        {doc.status}
                                    </span>
                                )}
                                {doc.size != null && (
                                    <span className="text-[10px] text-muted-foreground shrink-0">
                                        {formatBytes(doc.size)}
                                    </span>
                                )}
                                <Button
                                    variant="ghost"
                                    size="icon"
                                    className="icon-md rounded-full shrink-0 opacity-60 group-hover:opacity-100"
                                    onClick={() => deleteIds([doc.id])}
                                    disabled={deleteDocuments.isPending}
                                    title={`Delete ${name}`}
                                >
                                    <Trash2 className="icon-xs" />
                                    <span className="sr-only">Delete {name}</span>
                                </Button>
                            </div>
                        );
                    })}

                    <div className="flex justify-end items-center pt-1">
                        <Button
                            variant="ghost"
                            size="sm"
                            className="text-xs text-muted-foreground hover:text-destructive-text"
                            onClick={() => deleteIds(docs.map((d) => d.id))}
                            disabled={deleteDocuments.isPending}
                        >
                            <Trash2 className="icon-xs mr-1" />
                            Remove all
                        </Button>
                    </div>
                </div>
            )}
        </div>
    );
}
