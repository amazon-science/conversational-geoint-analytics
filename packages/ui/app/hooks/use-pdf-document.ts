"use client";

import { useEffect, useState } from "react";
import type { PDFDocumentProxy } from "pdfjs-dist";
import { openPdf, type OpenedPdf } from "@/lib/pdf/load-pdfjs";

interface UsePdfDocumentReturn {
  pdf: PDFDocumentProxy | null;
  numPages: number;
  loading: boolean;
  error: string | null;
}

interface Loaded {
  url: string;
  pdf: PDFDocumentProxy | null;
  error: string | null;
}

/**
 * Open the PDF at `url` and release it when the URL changes or the caller
 * unmounts. A null `url` means "not ready yet" (e.g. still presigning).
 */
export function usePdfDocument(url: string | null): UsePdfDocumentReturn {
  const [loaded, setLoaded] = useState<Loaded | null>(null);

  useEffect(() => {
    if (!url) return;
    let cancelled = false;
    let opened: OpenedPdf | null = null;
    openPdf(url)
      .then((result) => {
        if (cancelled) {
          void result.destroy();
          return;
        }
        opened = result;
        setLoaded({ url, pdf: result.pdf, error: null });
      })
      .catch((e: unknown) => {
        if (cancelled) return;
        setLoaded({
          url,
          pdf: null,
          error: e instanceof Error ? e.message : "Failed to open PDF",
        });
      });
    return () => {
      cancelled = true;
      if (opened) void opened.destroy();
    };
  }, [url]);

  // A result for a previous URL must not be shown under the current one.
  const current = loaded && loaded.url === url ? loaded : null;
  return {
    pdf: current?.pdf ?? null,
    numPages: current?.pdf?.numPages ?? 0,
    loading: !!url && !current,
    error: current?.error ?? null,
  };
}
