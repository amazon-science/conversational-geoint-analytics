"use client";

import { useEffect, useRef, useState } from "react";
import type { PDFDocumentProxy, RenderTask } from "pdfjs-dist";

/** CSS-pixel size of a rendered page; the overlay is laid out against this. */
export interface PageSize {
  width: number;
  height: number;
}

interface UsePdfPageCanvasReturn {
  canvasRef: React.RefObject<HTMLCanvasElement | null>;
  /** Size the page was last rendered at, in CSS pixels. Null until first paint. */
  size: PageSize | null;
  error: string | null;
}

/**
 * Paint one page of `pdf` onto a canvas at `width` CSS pixels.
 *
 * The page is sized from the viewport pdf.js reports, so /Rotate is already
 * applied: a rotated page is drawn (and gets its overlay) the way the reader
 * sees it. The backing store is scaled by devicePixelRatio to stay sharp.
 */
export function usePdfPageCanvas(
  pdf: PDFDocumentProxy | null,
  pageNumber: number,
  width: number,
): UsePdfPageCanvasReturn {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [result, setResult] = useState<{
    key: string;
    size: PageSize | null;
    error: string | null;
  } | null>(null);
  const key = `${pageNumber}@${width}`;

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!pdf || !canvas || width <= 0) return;
    let cancelled = false;
    let task: RenderTask | null = null;

    pdf
      .getPage(pageNumber)
      .then((page) => {
        if (cancelled) return;
        const base = page.getViewport({ scale: 1 });
        const viewport = page.getViewport({ scale: width / base.width });
        const dpr = window.devicePixelRatio || 1;
        canvas.width = Math.floor(viewport.width * dpr);
        canvas.height = Math.floor(viewport.height * dpr);
        canvas.style.width = `${viewport.width}px`;
        canvas.style.height = `${viewport.height}px`;
        task = page.render({
          canvas,
          viewport,
          transform: dpr === 1 ? undefined : [dpr, 0, 0, dpr, 0, 0],
        });
        return task.promise.then(() => {
          if (cancelled) return;
          setResult({
            key,
            size: { width: viewport.width, height: viewport.height },
            error: null,
          });
        });
      })
      .catch((e: unknown) => {
        // A superseded render is cancelled on purpose; it is not a failure.
        if (cancelled) return;
        setResult({
          key,
          size: null,
          error: e instanceof Error ? e.message : "Failed to render page",
        });
      });

    return () => {
      cancelled = true;
      task?.cancel();
    };
  }, [pdf, pageNumber, width, key]);

  const current = result?.key === key ? result : null;
  return {
    canvasRef,
    size: current?.size ?? result?.size ?? null,
    error: current?.error ?? null,
  };
}
