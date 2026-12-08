/**
 * Contract for lib/pdf/load-pdfjs.ts (openPdf):
 *
 * - The whole file is fetched once: getDocument is called with the URL and
 *   BOTH disableRange and disableStream. The URL is a presigned GET that
 *   expires; a range request made after it lapses would 403 mid-read and
 *   nothing re-presigns, so paging must never touch the network again.
 * - pdf.js is loaded once and pointed at the bundled worker (not a CDN), however
 *   many documents are opened.
 * - The returned `destroy` tears down the loading task; a failure to open
 *   rejects with pdf.js's error.
 */

const mockGetDocument = jest.fn();
const mockGlobalWorkerOptions: { workerSrc?: string } = {};
jest.mock("pdfjs-dist", () => ({
  getDocument: (...args: unknown[]) => mockGetDocument(...args),
  GlobalWorkerOptions: mockGlobalWorkerOptions,
}));

import { openPdf } from "@/lib/pdf/load-pdfjs";

function task(pdf: unknown, destroy = jest.fn().mockResolvedValue(undefined)) {
  return { promise: Promise.resolve(pdf), destroy };
}

beforeEach(() => mockGetDocument.mockReset());

describe("openPdf", () => {
  it("fetches the whole file up front: no range requests, no streaming", async () => {
    mockGetDocument.mockReturnValue(task({ numPages: 3 }));

    const opened = await openPdf("https://s3.example/doc.pdf?sig=1");

    expect(mockGetDocument).toHaveBeenCalledWith({
      url: "https://s3.example/doc.pdf?sig=1",
      disableRange: true,
      disableStream: true,
    });
    expect(opened.pdf).toEqual({ numPages: 3 });
  });

  it("points pdf.js at the bundled worker, once", async () => {
    mockGetDocument.mockReturnValue(task({}));

    await openPdf("https://s3.example/a.pdf");
    const first = mockGlobalWorkerOptions.workerSrc;
    await openPdf("https://s3.example/b.pdf");

    expect(first).toEqual(expect.stringContaining("pdf.worker.min.mjs"));
    expect(first).not.toMatch(/^https?:\/\/(cdn|unpkg|cdnjs)/);
    expect(mockGlobalWorkerOptions.workerSrc).toBe(first);
  });

  it("destroys the loading task when asked", async () => {
    const destroy = jest.fn().mockResolvedValue(undefined);
    mockGetDocument.mockReturnValue(task({}, destroy));

    const opened = await openPdf("https://s3.example/doc.pdf");
    await opened.destroy();

    expect(destroy).toHaveBeenCalledTimes(1);
  });

  it("rejects with pdf.js's error when the file cannot be opened", async () => {
    mockGetDocument.mockReturnValue({
      promise: Promise.reject(new Error("Invalid PDF structure")),
      destroy: jest.fn(),
    });

    await expect(openPdf("https://s3.example/bad.pdf")).rejects.toThrow(
      "Invalid PDF structure",
    );
  });
});
