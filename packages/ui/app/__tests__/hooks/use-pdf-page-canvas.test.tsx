/**
 * Contract for usePdfPageCanvas(pdf, pageNumber, width):
 *
 * - Renders the page onto the canvas at `width` CSS pixels, deriving the scale
 *   from the page's own (rotation-aware) viewport, and reports the rendered
 *   size. The canvas backing store is multiplied by devicePixelRatio and the
 *   render is given the matching transform.
 * - No pdf, no canvas or a zero width: nothing is rendered.
 * - A superseded render (page or width changed) is cancelled and its result
 *   discarded.
 * - A render failure is surfaced as an error unless it was superseded.
 */
import React from "react";
import { render, screen, waitFor, act } from "@testing-library/react";
import "@testing-library/jest-dom";
import { usePdfPageCanvas } from "@/hooks/use-pdf-page-canvas";
import type { PDFDocumentProxy } from "pdfjs-dist";

function fakePdf(opts: { fail?: boolean } = {}) {
  const cancel = jest.fn();
  const renders: { resolve: () => void }[] = [];
  const getViewport = jest.fn(({ scale }: { scale: number }) => ({
    width: 600 * scale,
    height: 800 * scale,
  }));
  const render = jest.fn(() => {
    let resolve!: () => void;
    let reject!: (e: Error) => void;
    const promise = new Promise<void>((res, rej) => {
      resolve = res;
      reject = rej;
    });
    renders.push({ resolve });
    if (opts.fail) queueMicrotask(() => reject(new Error("render blew up")));
    return { promise, cancel };
  });
  const getPage = jest.fn().mockResolvedValue({ getViewport, render });
  return {
    pdf: { getPage } as unknown as PDFDocumentProxy,
    getPage,
    getViewport,
    render,
    cancel,
    renders,
  };
}

// The hook's outputs are surfaced through the DOM so the test reads what a
// real component would render.
function Harness(props: { pdf: PDFDocumentProxy | null; page: number; width: number }) {
  const { canvasRef, size, error } = usePdfPageCanvas(props.pdf, props.page, props.width);
  return (
    <>
      <canvas ref={canvasRef} />
      <output data-testid="size">{size ? `${size.width}x${size.height}` : ""}</output>
      <output data-testid="error">{error ?? ""}</output>
    </>
  );
}

afterEach(() => {
  Object.defineProperty(window, "devicePixelRatio", { value: 1, configurable: true });
});

describe("usePdfPageCanvas", () => {
  it("renders at the requested width and reports the size", async () => {
    const f = fakePdf();
    render(<Harness pdf={f.pdf} page={2} width={300} />);

    await waitFor(() => expect(f.render).toHaveBeenCalled());
    expect(f.getPage).toHaveBeenCalledWith(2);
    // Scale 0.5 of a 600-wide page.
    expect(f.getViewport).toHaveBeenLastCalledWith({ scale: 0.5 });
    await act(async () => f.renders[0].resolve());
    expect(screen.getByTestId("size")).toHaveTextContent("300x400");
  });

  it("scales the backing store by devicePixelRatio", async () => {
    Object.defineProperty(window, "devicePixelRatio", { value: 2, configurable: true });
    const f = fakePdf();
    const { container } = render(<Harness pdf={f.pdf} page={1} width={600} />);

    await waitFor(() => expect(f.render).toHaveBeenCalled());
    const canvas = container.querySelector("canvas")!;
    expect(canvas.width).toBe(1200);
    expect(canvas.style.width).toBe("600px");
    expect(f.render.mock.calls[0][0]).toMatchObject({ transform: [2, 0, 0, 2, 0, 0] });
  });

  it.each([
    ["no pdf", null, 300],
    ["zero width", "pdf", 0],
  ])("renders nothing with %s", async (_n, which, width) => {
    const f = fakePdf();
    render(<Harness pdf={which ? f.pdf : null} page={1} width={width as number} />);

    await new Promise((r) => setTimeout(r, 0));
    expect(f.render).not.toHaveBeenCalled();
  });

  it("cancels the in-flight render when the width changes", async () => {
    const f = fakePdf();
    const { rerender } = render(<Harness pdf={f.pdf} page={1} width={300} />);
    await waitFor(() => expect(f.render).toHaveBeenCalledTimes(1));

    rerender(<Harness pdf={f.pdf} page={1} width={400} />);

    expect(f.cancel).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(f.render).toHaveBeenCalledTimes(2));
  });

  it("surfaces a render failure", async () => {
    const f = fakePdf({ fail: true });
    render(<Harness pdf={f.pdf} page={1} width={300} />);

    await waitFor(() =>
      expect(screen.getByTestId("error")).toHaveTextContent("render blew up"),
    );
  });
});
