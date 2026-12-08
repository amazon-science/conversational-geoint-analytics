/**
 * Contract for hooks/use-inlined-vendor-html.ts (derived from its export
 * signature and usage):
 *
 * - useInlinedVendorHtml(html) returns string | null.
 * - Returns null when html is undefined or empty (never processes empty
 *   input).
 * - For html containing <script src="/vendor/..."></script> tags, each such
 *   tag is replaced by an inline <script>...</script> whose body is the
 *   fetched content of the vendor path; the result is exposed once all
 *   fetches settle. Until then the hook returns null (loading).
 * - HTML with no vendor script tags is passed through unchanged.
 * - Non-vendor script tags (src not under /vendor/) are left untouched.
 * - Failed fetches (network error or non-ok response) degrade to an empty
 *   inline <script></script> rather than throwing or leaving the tag.
 * - Multiple vendor scripts are all inlined with their respective contents.
 * - If the html changes (or the hook unmounts) before fetches complete, the
 *   stale result is discarded (no state update from a cancelled run).
 */
import { renderHook, waitFor, act } from "@testing-library/react";
import { useInlinedVendorHtml } from "@/hooks/use-inlined-vendor-html";

const mockFetch = jest.fn();

beforeEach(() => {
  mockFetch.mockReset();
  global.fetch = mockFetch as unknown as typeof fetch;
});

function okResponse(text: string) {
  return { ok: true, text: () => Promise.resolve(text) };
}

describe("useInlinedVendorHtml", () => {
  it("returns null for undefined html", () => {
    const { result } = renderHook(() => useInlinedVendorHtml(undefined));
    expect(result.current).toBeNull();
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it("returns null for empty html and does not fetch", () => {
    const { result } = renderHook(() => useInlinedVendorHtml(""));
    expect(result.current).toBeNull();
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it("passes through html with no vendor scripts unchanged", async () => {
    const html = "<html><body><h1>hello</h1></body></html>";
    const { result } = renderHook(() => useInlinedVendorHtml(html));

    await waitFor(() => expect(result.current).toBe(html));
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it("inlines a vendor script with its fetched content", async () => {
    mockFetch.mockResolvedValueOnce(okResponse("console.log('lib');"));
    const html =
      '<html><head><script src="/vendor/deck.min.js"></script></head></html>';

    const { result } = renderHook(() => useInlinedVendorHtml(html));

    // Loading state before fetches resolve
    expect(result.current).toBeNull();

    await waitFor(() =>
      expect(result.current).toBe(
        "<html><head><script>console.log('lib');</script></head></html>",
      ),
    );
    expect(mockFetch).toHaveBeenCalledWith("/vendor/deck.min.js");
  });

  it("inlines multiple vendor scripts, each with its own content", async () => {
    mockFetch.mockImplementation((url: string) =>
      Promise.resolve(okResponse(`// contents of ${url}`)),
    );
    const html =
      '<script src="/vendor/a.js"></script><div>x</div>' +
      '<script src="/vendor/b.js"></script>';

    const { result } = renderHook(() => useInlinedVendorHtml(html));

    await waitFor(() =>
      expect(result.current).toBe(
        "<script>// contents of /vendor/a.js</script><div>x</div>" +
          "<script>// contents of /vendor/b.js</script>",
      ),
    );
  });

  it("leaves non-vendor script tags untouched", async () => {
    const html =
      '<script src="https://cdn.example.com/lib.js"></script><p>hi</p>';
    const { result } = renderHook(() => useInlinedVendorHtml(html));

    await waitFor(() => expect(result.current).toBe(html));
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it("replaces the tag with an empty inline script when fetch rejects", async () => {
    mockFetch.mockRejectedValueOnce(new Error("network down"));
    const html = '<script src="/vendor/broken.js"></script>';

    const { result } = renderHook(() => useInlinedVendorHtml(html));

    await waitFor(() =>
      expect(result.current).toBe("<script></script>"),
    );
  });

  it("replaces the tag with an empty inline script on non-ok response", async () => {
    mockFetch.mockResolvedValueOnce({
      ok: false,
      text: () => Promise.resolve("Not Found"),
    });
    const html = '<script src="/vendor/missing.js"></script>';

    const { result } = renderHook(() => useInlinedVendorHtml(html));

    await waitFor(() => expect(result.current).toBe("<script></script>"));
  });

  it("discards stale results when html changes before fetch settles", async () => {
    let resolveFirst!: (v: unknown) => void;
    mockFetch
      .mockImplementationOnce(
        () => new Promise((resolve) => (resolveFirst = resolve)),
      )
      .mockImplementationOnce(() =>
        Promise.resolve(okResponse("second-lib")),
      );

    const { result, rerender } = renderHook(
      ({ html }: { html: string }) => useInlinedVendorHtml(html),
      {
        initialProps: {
          html: '<script src="/vendor/first.js"></script>',
        },
      },
    );

    rerender({ html: '<script src="/vendor/second.js"></script>' });

    await waitFor(() =>
      expect(result.current).toBe("<script>second-lib</script>"),
    );

    // Now let the stale first fetch settle and flush all pending microtasks
    // and state updates — the result must not regress to the stale run.
    await act(async () => {
      resolveFirst(okResponse("first-lib"));
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(result.current).toBe("<script>second-lib</script>");
  });

  it("does not apply a completed run after unmount", async () => {
    let resolveFetch!: (v: unknown) => void;
    mockFetch.mockImplementationOnce(
      () => new Promise((resolve) => (resolveFetch = resolve)),
    );
    const errorSpy = jest.spyOn(console, "error").mockImplementation(() => {});

    const { unmount } = renderHook(() =>
      useInlinedVendorHtml('<script src="/vendor/late.js"></script>'),
    );
    unmount();

    await act(async () => {
      resolveFetch(okResponse("late-lib"));
      await new Promise((r) => setTimeout(r, 0));
    });

    // No "state update on unmounted component"-style errors
    expect(errorSpy).not.toHaveBeenCalled();
    errorSpy.mockRestore();
  });
});
