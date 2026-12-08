/**
 * Contract for DocumentViewer (components/viewports/document/document-viewer.tsx):
 *
 * - Fetches a presigned download URL for documentId and renders the original
 *   bytes: an <img> for images, a pdf.js canvas for PDFs. Spinner while the
 *   URL is pending; "Failed to load document" with Retry if presigning fails
 *   (Retry refetches).
 * - PDF: toolbar shows "Page N / total"; Previous/Next call onPageChange with
 *   the neighbouring page and are disabled at the first/last page. A page
 *   outside 1..total is clamped. A pdf.js open failure is reported.
 * - Zoom: the page renders at the panel's fit width (532px panel - 2 x 16px
 *   gutter = 500) times the zoom. Zoom in steps 25% (twice -> 150%, width 750),
 *   Zoom out steps 25% and stops at 50% (width 250), zoom in stops at 300%, and
 *   Fit to width returns to 100% (width 500).
 * - Image: single page, so there are no page controls. If the browser cannot
 *   load it (blocked by CSP, or an expired URL) the same "Failed to load
 *   document" state with Retry is shown instead of a blank box; Retry
 *   presigns again and tries the new URL.
 * - Only highlights on the current page are drawn. The footer lists the
 *   current page's citations and offers a jump button for every other page
 *   that has one.
 * - With no highlights there is no footer.
 */
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import "@testing-library/jest-dom";

const mockGetDatasetDownloadUrl = jest.fn();
jest.mock("@fangorn/react", () => ({
  useFangorn: () => ({
    xylem: {
      getDatasetDownloadUrl: (...args: unknown[]) =>
        mockGetDatasetDownloadUrl(...args),
    },
  }),
}));

const mockUsePdfDocument = jest.fn();
jest.mock("@/hooks/use-pdf-document", () => ({
  usePdfDocument: (...args: unknown[]) => mockUsePdfDocument(...args),
}));

const mockUsePdfPageCanvas = jest.fn();
jest.mock("@/hooks/use-pdf-page-canvas", () => ({
  usePdfPageCanvas: (...args: unknown[]) => mockUsePdfPageCanvas(...args),
}));

jest.mock("lucide-react", () => {
  const React = jest.requireActual("react");
  const icon = (name: string) => {
    const Icon = () => React.createElement("svg", { "data-testid": `lucide-${name}` });
    Icon.displayName = name;
    return Icon;
  };
  return Object.fromEntries(
    ["ChevronLeft", "ChevronRight", "Loader2", "Scan", "ZoomIn", "ZoomOut"].map(
      (n) => [n, icon(n)],
    ),
  );
});

import { DocumentViewer } from "@/components/viewports/document/document-viewer";

const URL_RESPONSE = { url: "https://s3.example/doc?sig=1", object_id: "doc-1" };

function renderViewer(props: Partial<React.ComponentProps<typeof DocumentViewer>> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const onPageChange = jest.fn();
  const utils = render(
    <QueryClientProvider client={client}>
      <DocumentViewer
        documentId="doc-1"
        mimeType="application/pdf"
        title="Q3 Report"
        page={2}
        onPageChange={onPageChange}
        {...props}
      />
    </QueryClientProvider>,
  );
  return { ...utils, onPageChange };
}

beforeAll(() => {
  class ResizeObserverStub {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  (globalThis as unknown as { ResizeObserver: unknown }).ResizeObserver = ResizeObserverStub;
  Object.defineProperty(HTMLElement.prototype, "clientWidth", {
    configurable: true,
    get: () => 532,
  });
});

beforeEach(() => {
  mockGetDatasetDownloadUrl.mockReset().mockResolvedValue(URL_RESPONSE);
  mockUsePdfDocument.mockReset().mockReturnValue({
    pdf: {},
    numPages: 5,
    loading: false,
    error: null,
  });
  mockUsePdfPageCanvas.mockReset().mockReturnValue({
    canvasRef: { current: null },
    size: { width: 500, height: 700 },
    error: null,
  });
});

const box = (left: number) => ({ left, top: 0.1, width: 0.2, height: 0.05 });

describe("DocumentViewer", () => {
  it("shows a spinner until the presigned URL arrives", async () => {
    let resolve!: (v: unknown) => void;
    mockGetDatasetDownloadUrl.mockReturnValue(new Promise((r) => (resolve = r)));
    renderViewer();

    expect(screen.getByTestId("lucide-Loader2")).toBeInTheDocument();
    resolve(URL_RESPONSE);
    await waitFor(() =>
      expect(screen.queryByTestId("lucide-Loader2")).not.toBeInTheDocument(),
    );
    expect(mockGetDatasetDownloadUrl).toHaveBeenCalledWith("doc-1");
  });

  it("offers Retry when presigning fails", async () => {
    mockGetDatasetDownloadUrl.mockRejectedValueOnce(new Error("boom"));
    renderViewer();

    fireEvent.click(await screen.findByText("Retry"));

    await waitFor(() => expect(mockGetDatasetDownloadUrl).toHaveBeenCalledTimes(2));
    expect(await screen.findByLabelText("Q3 Report page 2")).toBeInTheDocument();
  });

  it("opens the PDF from the presigned URL at the fit-to-width size", async () => {
    renderViewer();

    await screen.findByLabelText("Q3 Report page 2");
    expect(mockUsePdfDocument).toHaveBeenLastCalledWith(URL_RESPONSE.url);
    // 532px panel minus 2 x 16px gutter.
    expect(mockUsePdfPageCanvas).toHaveBeenLastCalledWith(expect.anything(), 2, 500);
  });

  it("pages with the toolbar and disables the ends", async () => {
    const { onPageChange, rerender } = renderViewer({ page: 2 });
    await screen.findByLabelText("Q3 Report page 2");

    expect(screen.getByText("Page 2 / 5")).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("Next page"));
    fireEvent.click(screen.getByLabelText("Previous page"));
    expect(onPageChange).toHaveBeenNthCalledWith(1, 3);
    expect(onPageChange).toHaveBeenNthCalledWith(2, 1);

    rerender(
      <QueryClientProvider client={new QueryClient()}>
        <DocumentViewer
          documentId="doc-1"
          mimeType="application/pdf"
          title="Q3 Report"
          page={1}
          onPageChange={onPageChange}
        />
      </QueryClientProvider>,
    );
    expect(await screen.findByLabelText("Previous page")).toBeDisabled();
  });

  describe("zoom", () => {
    const widthRendered = () => mockUsePdfPageCanvas.mock.calls.at(-1)![2];

    it("starts fitted at 100%", async () => {
      renderViewer();

      await screen.findByLabelText("Q3 Report page 2");
      expect(screen.getByText("100%")).toBeInTheDocument();
      expect(widthRendered()).toBe(500);
    });

    it("zooms in 25% per click: twice gives 150% at width 750", async () => {
      renderViewer();
      await screen.findByLabelText("Q3 Report page 2");

      fireEvent.click(screen.getByLabelText("Zoom in"));
      fireEvent.click(screen.getByLabelText("Zoom in"));

      expect(screen.getByText("150%")).toBeInTheDocument();
      expect(widthRendered()).toBe(750);
    });

    it("stops zooming out at 50% (width 250)", async () => {
      renderViewer();
      await screen.findByLabelText("Q3 Report page 2");

      for (let i = 0; i < 6; i++) fireEvent.click(screen.getByLabelText("Zoom out"));

      expect(screen.getByText("50%")).toBeInTheDocument();
      expect(widthRendered()).toBe(250);
    });

    it("stops zooming in at 300%", async () => {
      renderViewer();
      await screen.findByLabelText("Q3 Report page 2");

      for (let i = 0; i < 12; i++) fireEvent.click(screen.getByLabelText("Zoom in"));

      expect(screen.getByText("300%")).toBeInTheDocument();
      expect(widthRendered()).toBe(1500);
    });

    it("returns to 100% with Fit to width", async () => {
      renderViewer();
      await screen.findByLabelText("Q3 Report page 2");
      fireEvent.click(screen.getByLabelText("Zoom in"));
      fireEvent.click(screen.getByLabelText("Zoom in"));
      expect(screen.getByText("150%")).toBeInTheDocument();

      fireEvent.click(screen.getByLabelText("Fit to width"));

      expect(screen.getByText("100%")).toBeInTheDocument();
      expect(widthRendered()).toBe(500);
    });

    it("zooms an image the same way", async () => {
      renderViewer({ mimeType: "image/png", page: 1 });
      const img = await screen.findByAltText("Q3 Report");
      expect(img).toHaveStyle({ width: "500px" });

      fireEvent.click(screen.getByLabelText("Zoom in"));
      fireEvent.click(screen.getByLabelText("Zoom in"));

      expect(screen.getByAltText("Q3 Report")).toHaveStyle({ width: "750px" });
    });
  });

  it("clamps a page past the end to the last page", async () => {
    renderViewer({ page: 99 });

    await screen.findByLabelText("Q3 Report page 5");
    expect(screen.getByText("Page 5 / 5")).toBeInTheDocument();
  });

  it("reports a PDF that cannot be opened", async () => {
    mockUsePdfDocument.mockReturnValue({
      pdf: null,
      numPages: 0,
      loading: false,
      error: "Invalid PDF structure",
    });
    renderViewer();

    expect(await screen.findByText(/Invalid PDF structure/)).toBeInTheDocument();
  });

  it("renders an image from the presigned URL with no page controls", async () => {
    renderViewer({
      mimeType: "image/png",
      page: 1,
      highlights: [{ id: "c1", page: 1, bbox: box(0.1), label: 1 }],
    });

    const img = await screen.findByAltText("Q3 Report");
    expect(img).toHaveAttribute("src", URL_RESPONSE.url);
    expect(screen.queryByLabelText("Next page")).not.toBeInTheDocument();
    expect(screen.getByTestId("bbox-c1")).toBeInTheDocument();
    expect(mockUsePdfDocument).toHaveBeenLastCalledWith(null);
  });

  it("shows the failed state when the image cannot load, and Retry presigns again", async () => {
    mockGetDatasetDownloadUrl
      .mockResolvedValueOnce(URL_RESPONSE)
      .mockResolvedValueOnce({ ...URL_RESPONSE, url: "https://s3.example/doc?sig=2" });
    renderViewer({ mimeType: "image/png", page: 1 });

    fireEvent.error(await screen.findByAltText("Q3 Report"));

    expect(await screen.findByText("Failed to load document")).toBeInTheDocument();
    expect(screen.queryByAltText("Q3 Report")).not.toBeInTheDocument();

    fireEvent.click(screen.getByText("Retry"));

    await waitFor(() => expect(mockGetDatasetDownloadUrl).toHaveBeenCalledTimes(2));
    expect(await screen.findByAltText("Q3 Report")).toHaveAttribute(
      "src",
      "https://s3.example/doc?sig=2",
    );
  });

  it("does not treat a PDF canvas as an image failure", async () => {
    renderViewer();

    await screen.findByLabelText("Q3 Report page 2");
    expect(screen.queryByText("Failed to load document")).not.toBeInTheDocument();
  });

  it("draws only the current page's highlights and links to the others", async () => {
    const { onPageChange } = renderViewer({
      page: 2,
      highlights: [
        { id: "a", page: 2, bbox: box(0.1), label: 1 },
        { id: "b", page: 4, bbox: box(0.3), label: 2 },
        { id: "c", page: 4, bbox: box(0.5), label: 3 },
      ],
    });
    await screen.findByLabelText("Q3 Report page 2");

    expect(screen.getByTestId("bbox-a")).toBeInTheDocument();
    expect(screen.queryByTestId("bbox-b")).not.toBeInTheDocument();
    expect(screen.getByText(/Citations on this page: \[1\]/)).toBeInTheDocument();
    // Two citations on page 4, one jump button.
    fireEvent.click(screen.getByText("p. 4"));
    expect(onPageChange).toHaveBeenCalledWith(4);
  });

  it("has no footer without highlights", async () => {
    renderViewer();
    await screen.findByLabelText("Q3 Report page 2");

    expect(screen.queryByText(/Citations on this page/)).not.toBeInTheDocument();
  });
});
