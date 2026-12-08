"use client";

import { useCallback, useState } from "react";
import {
  ChevronLeft,
  ChevronRight,
  Loader2,
  Scan,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import { useDocumentDownloadUrl } from "@/hooks/use-document-download-url";
import { usePdfDocument } from "@/hooks/use-pdf-document";
import { usePdfPageCanvas } from "@/hooks/use-pdf-page-canvas";
import { BboxOverlay, type DocumentHighlight } from "./bbox-overlay";

const _ZOOM_MIN = 0.5;
const _ZOOM_MAX = 3;
const _ZOOM_STEP = 0.25;
// Horizontal breathing room around the page inside the scroll area.
const _GUTTER = 16;

interface DocumentViewerProps {
  documentId: string;
  mimeType: string;
  title: string;
  /** 1-based page to show (ignored for images, which are a single page). */
  page: number;
  onPageChange: (page: number) => void;
  highlights?: DocumentHighlight[];
  activeHighlightId?: string | null;
  onSelectHighlight?: (id: string) => void;
}

function Centered({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex h-24 flex-col items-center justify-center gap-2 text-[11px] text-content-tertiary">
      {children}
    </div>
  );
}

const _toolbarButton =
  "p-1 rounded text-content-tertiary hover:text-foreground hover:bg-secondary transition-colors disabled:opacity-40 disabled:hover:bg-transparent";

/**
 * Render a source document (PDF page or image) from its original bytes, with
 * cited regions outlined on top.
 *
 * The bytes come from a presigned URL, so they go browser <- S3 directly and
 * never through Xylem. Boxes are drawn from page-relative ratios, so the
 * overlay is independent of render size.
 */
export function DocumentViewer({
  documentId,
  mimeType,
  title,
  page,
  onPageChange,
  highlights = [],
  activeHighlightId,
  onSelectHighlight,
}: DocumentViewerProps) {
  const isPdf = mimeType === "application/pdf";
  const { data, isLoading, error, refetch } = useDocumentDownloadUrl(documentId);
  const url = data?.url ?? null;

  // The browser reports a blocked (CSP) or expired image URL only through the
  // element's error event; without this the image area is a blank white box.
  // Keyed by URL so a freshly presigned URL gets a clean attempt.
  const [failedImageUrl, setFailedImageUrl] = useState<string | null>(null);
  const imageFailed = failedImageUrl !== null && failedImageUrl === url;
  const retry = () => {
    setFailedImageUrl(null);
    void refetch();
  };

  // null zoom = fit to the panel width; a number is a multiple of that fit.
  const [zoom, setZoom] = useState<number | null>(null);
  const [containerWidth, setContainerWidth] = useState(0);

  // Ref callback (not an effect) that tracks the panel width, as the HTML
  // report frame does; the returned cleanup runs when the node detaches.
  const containerRef = useCallback((el: HTMLDivElement | null) => {
    if (!el) return;
    const measure = () => setContainerWidth(Math.max(0, el.clientWidth - _GUTTER * 2));
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const pdfState = usePdfDocument(isPdf ? url : null);
  const pageCount = isPdf ? pdfState.numPages : 1;
  const currentPage = Math.min(Math.max(1, page), Math.max(1, pageCount));
  const renderWidth = Math.round(containerWidth * (zoom ?? 1));
  const { canvasRef, size, error: pageError } = usePdfPageCanvas(
    pdfState.pdf,
    currentPage,
    renderWidth,
  );

  const pageHighlights = highlights.filter((h) => h.page === currentPage);
  const otherPages = [
    ...new Set(highlights.filter((h) => h.page !== currentPage).map((h) => h.page)),
  ].sort((a, b) => a - b);

  const clamp = (z: number) => Math.min(_ZOOM_MAX, Math.max(_ZOOM_MIN, z));

  let body: React.ReactNode;
  if (error || imageFailed) {
    body = (
      <Centered>
        <span>Failed to load document</span>
        <button
          onClick={retry}
          className="rounded bg-secondary px-2 py-0.5 text-[10px] text-foreground hover:bg-secondary/80"
        >
          Retry
        </button>
      </Centered>
    );
  } else if (isLoading || !url) {
    body = (
      <Centered>
        <Loader2 className="h-4 w-4 animate-spin" />
      </Centered>
    );
  } else if (isPdf && pdfState.error) {
    body = <Centered>Could not open PDF: {pdfState.error}</Centered>;
  } else {
    body = (
      <div className="flex justify-center py-3">
        <div
          className="relative bg-white shadow-sm"
          style={
            isPdf && size
              ? { width: size.width, height: size.height }
              : undefined
          }
        >
          {isPdf ? (
            <canvas ref={canvasRef} className="block" aria-label={`${title} page ${currentPage}`} />
          ) : (
            // eslint-disable-next-line @next/next/no-img-element -- presigned S3 URL, not optimizable
            <img
              src={url}
              alt={title}
              onError={() => setFailedImageUrl(url)}
              className="block max-w-none"
              style={{ width: renderWidth || undefined }}
            />
          )}
          {pageError && (
            <div className="absolute inset-x-0 top-0 bg-error/10 px-2 py-1 text-[10px] text-error-text">
              {pageError}
            </div>
          )}
          <BboxOverlay
            highlights={pageHighlights}
            activeId={activeHighlightId}
            onSelect={onSelectHighlight}
          />
        </div>
      </div>
    );
  }

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center gap-1 border-b border-subtle px-2 py-1">
        {isPdf && (
          <>
            <button
              className={_toolbarButton}
              onClick={() => onPageChange(currentPage - 1)}
              disabled={currentPage <= 1}
              aria-label="Previous page"
            >
              <ChevronLeft className="h-3.5 w-3.5" />
            </button>
            <span className="text-[10px] tabular-nums text-content-secondary">
              Page {currentPage} / {pageCount || "–"}
            </span>
            <button
              className={_toolbarButton}
              onClick={() => onPageChange(currentPage + 1)}
              disabled={currentPage >= pageCount}
              aria-label="Next page"
            >
              <ChevronRight className="h-3.5 w-3.5" />
            </button>
          </>
        )}
        <div className="ml-auto flex items-center gap-0.5">
          <button
            className={_toolbarButton}
            onClick={() => setZoom((z) => clamp((z ?? 1) - _ZOOM_STEP))}
            aria-label="Zoom out"
          >
            <ZoomOut className="h-3.5 w-3.5" />
          </button>
          <span className="w-8 text-center text-[10px] tabular-nums text-content-secondary">
            {Math.round((zoom ?? 1) * 100)}%
          </span>
          <button
            className={_toolbarButton}
            onClick={() => setZoom((z) => clamp((z ?? 1) + _ZOOM_STEP))}
            aria-label="Zoom in"
          >
            <ZoomIn className="h-3.5 w-3.5" />
          </button>
          <button
            className={_toolbarButton}
            onClick={() => setZoom(null)}
            aria-label="Fit to width"
          >
            <Scan className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      <div ref={containerRef} className="flex-1 overflow-auto bg-secondary/30">
        {body}
      </div>

      {highlights.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 border-t border-subtle px-2 py-1 text-[10px] text-content-secondary">
          <span>
            Citations on this page:{" "}
            {pageHighlights.length === 0
              ? "none"
              : pageHighlights.map((h) => `[${h.label ?? h.id}]`).join(" ")}
          </span>
          {otherPages.map((p) => (
            <button
              key={p}
              onClick={() => onPageChange(p)}
              className="rounded bg-secondary px-1.5 py-0.5 text-foreground hover:bg-secondary/80"
            >
              p. {p}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
