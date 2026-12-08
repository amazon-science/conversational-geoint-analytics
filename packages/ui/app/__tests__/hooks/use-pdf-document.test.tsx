/**
 * Contract for usePdfDocument(url):
 *
 * - null url: nothing is opened; not loading.
 * - url: loading until pdf.js opens it, then { pdf, numPages }.
 * - Open failure: error message surfaced, pdf null, not loading.
 * - The opened document is destroyed when the url changes or the caller
 *   unmounts; one that resolves AFTER that is destroyed immediately and never
 *   shown.
 * - A result for the previous url is never reported under a new url.
 */
import { renderHook, waitFor, act } from "@testing-library/react";

const mockOpenPdf = jest.fn();
jest.mock("@/lib/pdf/load-pdfjs", () => ({
  openPdf: (...args: unknown[]) => mockOpenPdf(...args),
}));

import { usePdfDocument } from "@/hooks/use-pdf-document";

function opened(numPages: number) {
  return { pdf: { numPages }, destroy: jest.fn().mockResolvedValue(undefined) };
}

beforeEach(() => mockOpenPdf.mockReset());

describe("usePdfDocument", () => {
  it("does nothing without a url", () => {
    const { result } = renderHook(() => usePdfDocument(null));

    expect(mockOpenPdf).not.toHaveBeenCalled();
    expect(result.current).toMatchObject({ pdf: null, numPages: 0, loading: false });
  });

  it("loads then exposes the document", async () => {
    const doc = opened(4);
    mockOpenPdf.mockResolvedValue(doc);
    const { result } = renderHook(() => usePdfDocument("https://s3/a"));

    expect(result.current.loading).toBe(true);
    await waitFor(() => expect(result.current.numPages).toBe(4));
    expect(result.current).toMatchObject({ loading: false, error: null });
  });

  it("reports an open failure", async () => {
    mockOpenPdf.mockRejectedValue(new Error("Invalid PDF"));
    const { result } = renderHook(() => usePdfDocument("https://s3/a"));

    await waitFor(() => expect(result.current.error).toBe("Invalid PDF"));
    expect(result.current).toMatchObject({ pdf: null, loading: false });
  });

  it("falls back to a generic message for a non-Error rejection", async () => {
    mockOpenPdf.mockRejectedValue("nope");
    const { result } = renderHook(() => usePdfDocument("https://s3/a"));

    await waitFor(() => expect(result.current.error).toBe("Failed to open PDF"));
  });

  it("destroys the document on unmount", async () => {
    const doc = opened(2);
    mockOpenPdf.mockResolvedValue(doc);
    const { result, unmount } = renderHook(() => usePdfDocument("https://s3/a"));
    await waitFor(() => expect(result.current.numPages).toBe(2));

    unmount();

    expect(doc.destroy).toHaveBeenCalledTimes(1);
  });

  it("destroys a document that resolves after unmount, without showing it", async () => {
    const doc = opened(2);
    let resolve!: (v: unknown) => void;
    mockOpenPdf.mockReturnValue(new Promise((r) => (resolve = r)));
    const { unmount } = renderHook(() => usePdfDocument("https://s3/a"));

    unmount();
    await act(async () => resolve(doc));

    expect(doc.destroy).toHaveBeenCalledTimes(1);
  });

  it("swaps documents when the url changes", async () => {
    const first = opened(2);
    const second = opened(9);
    mockOpenPdf.mockResolvedValueOnce(first).mockResolvedValueOnce(second);
    const { result, rerender } = renderHook(({ u }) => usePdfDocument(u), {
      initialProps: { u: "https://s3/a" },
    });
    await waitFor(() => expect(result.current.numPages).toBe(2));

    rerender({ u: "https://s3/b" });
    expect(result.current).toMatchObject({ numPages: 0, loading: true });
    await waitFor(() => expect(result.current.numPages).toBe(9));
    expect(first.destroy).toHaveBeenCalledTimes(1);
  });
});
