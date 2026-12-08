import type { PDFDocumentProxy } from "pdfjs-dist";

type PdfjsModule = typeof import("pdfjs-dist");

let pdfjsPromise: Promise<PdfjsModule> | null = null;

/**
 * Load pdf.js on first use and point it at the bundled worker.
 *
 * pdf.js and its worker ship with the app (the worker URL is resolved by the
 * bundler), never from a CDN, so air-gapped deployments render documents too.
 * The dynamic import keeps ~1 MB out of every page that never opens a PDF.
 */
function loadPdfjs(): Promise<PdfjsModule> {
  pdfjsPromise ??= import("pdfjs-dist").then((pdfjs) => {
    pdfjs.GlobalWorkerOptions.workerSrc = new URL(
      "pdfjs-dist/build/pdf.worker.min.mjs",
      import.meta.url,
    ).toString();
    return pdfjs;
  });
  return pdfjsPromise;
}

export interface OpenedPdf {
  pdf: PDFDocumentProxy;
  /** Abort requests and tear down the worker; the caller must call it. */
  destroy: () => Promise<void>;
}

/**
 * Open a PDF from a (presigned) URL.
 *
 * The whole file is fetched once, up front. By default pdf.js streams and
 * range-fetches pages as they are needed, but the URL is a presigned GET that
 * expires (XYLEM_DOWNLOAD_URL_TTL_SECONDS, 900s by default): a reader paging
 * forward after it lapses would get a 403 on a range request, surface as an
 * unrecoverable page error, and nothing would re-presign. Fetching the bytes
 * while the URL is fresh means paging never touches the network again. The
 * cost is that a large PDF downloads in full before the first page paints,
 * which suits analyst-sized documents; if large files matter, re-presign on a
 * render failure instead.
 */
export async function openPdf(url: string): Promise<OpenedPdf> {
  const pdfjs = await loadPdfjs();
  const task = pdfjs.getDocument({ url, disableRange: true, disableStream: true });
  const pdf = await task.promise;
  return { pdf, destroy: () => task.destroy() };
}
