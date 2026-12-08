"use client";

import { useQuery } from "@tanstack/react-query";
import { useFangorn } from "@fangorn/react";
import type { DownloadUrlResponse } from "@fangorn/core";

/**
 * Presigned GET URL for a BLOB document's original bytes.
 *
 * The URL expires within minutes and is a bearer credential, so it is cached
 * only briefly and keyed by document; it is never persisted or logged.
 */
export function useDocumentDownloadUrl(documentId: string | null) {
  const client = useFangorn();

  return useQuery<DownloadUrlResponse>({
    queryKey: ["document-download-url", documentId],
    queryFn: () => client.xylem.getDatasetDownloadUrl(documentId!),
    enabled: !!documentId,
    staleTime: 30_000,
    gcTime: 60_000,
  });
}
