/**
 * Contract under test (hooks/use-inlined-vendor-html.ts):
 *
 * useInlinedVendorHtml(html) -> string | null
 *
 * - Returns null when html is undefined or empty ("").
 * - For html without any <script src="/vendor/..."> tags, resolves to the
 *   html unchanged (after the effect runs).
 * - For html containing vendor script tags, fetches each /vendor/ src and
 *   replaces the tag with an inline <script>...fetched body...</script>.
 * - Non-vendor script tags (external URLs, other paths) are left untouched
 *   and NOT fetched.
 * - On fetch failure (rejection) or a non-ok response, the tag is replaced
 *   with an empty inline <script></script> rather than throwing.
 * - When the html input changes, in-flight work for the previous html is
 *   cancelled: a slow stale fetch must not overwrite the newer result.
 */

import { renderHook, waitFor, act } from "@testing-library/react";
import { useInlinedVendorHtml } from "@/hooks/use-inlined-vendor-html";

describe("useInlinedVendorHtml", () => {
  const fetchMock = jest.fn();

  beforeEach(() => {
    fetchMock.mockReset();
    global.fetch = fetchMock as unknown as typeof fetch;
  });

  function okResponse(body: string) {
    return { ok: true, text: async () => body };
  }

  it("returns null for undefined html", () => {
    const { result } = renderHook(() => useInlinedVendorHtml(undefined));
    expect(result.current).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("returns null for empty html", () => {
    const { result } = renderHook(() => useInlinedVendorHtml(""));
    expect(result.current).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("passes through html with no vendor scripts, without fetching", async () => {
    const html = "<html><body><h1>hello</h1></body></html>";
    const { result } = renderHook(() => useInlinedVendorHtml(html));

    await waitFor(() => expect(result.current).toBe(html));
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("inlines a vendor script by fetching its src", async () => {
    fetchMock.mockResolvedValueOnce(okResponse("console.log('leaflet')"));
    const html =
      '<head><script src="/vendor/leaflet.js"></script></head><body></body>';

    const { result } = renderHook(() => useInlinedVendorHtml(html));

    await waitFor(() =>
      expect(result.current).toBe(
        "<head><script>console.log('leaflet')</script></head><body></body>",
      ),
    );
    expect(fetchMock).toHaveBeenCalledWith("/vendor/leaflet.js");
  });

  it("inlines multiple vendor scripts, each with its own body", async () => {
    fetchMock.mockImplementation(async (url: string) =>
      okResponse(`/* body of ${url} */`),
    );
    const html =
      '<script src="/vendor/a.js"></script>' +
      "<p>mid</p>" +
      '<script src="/vendor/b.js" defer></script>';

    const { result } = renderHook(() => useInlinedVendorHtml(html));

    await waitFor(() =>
      expect(result.current).toBe(
        "<script>/* body of /vendor/a.js */</script>" +
          "<p>mid</p>" +
          "<script>/* body of /vendor/b.js */</script>",
      ),
    );
  });

  it("leaves non-vendor script tags untouched and does not fetch them", async () => {
    const html =
      '<script src="https://cdn.example.com/lib.js"></script>' +
      '<script src="/static/app.js"></script>';

    const { result } = renderHook(() => useInlinedVendorHtml(html));

    await waitFor(() => expect(result.current).toBe(html));
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("replaces the tag with an empty script when fetch rejects", async () => {
    fetchMock.mockRejectedValueOnce(new Error("network down"));
    const html = '<script src="/vendor/x.js"></script><div>ok</div>';

    const { result } = renderHook(() => useInlinedVendorHtml(html));

    await waitFor(() =>
      expect(result.current).toBe("<script></script><div>ok</div>"),
    );
  });

  it("replaces the tag with an empty script on a non-ok response", async () => {
    fetchMock.mockResolvedValueOnce({
      ok: false,
      text: async () => "404 page",
    });
    const html = '<script src="/vendor/missing.js"></script>';

    const { result } = renderHook(() => useInlinedVendorHtml(html));

    await waitFor(() => expect(result.current).toBe("<script></script>"));
  });

  it("ignores stale slow fetches after the html input changes", async () => {
    let resolveSlow: (v: { ok: boolean; text: () => Promise<string> }) => void;
    const slow = new Promise<{ ok: boolean; text: () => Promise<string> }>(
      (res) => {
        resolveSlow = res;
      },
    );
    fetchMock.mockImplementation((url: string) => {
      if (url === "/vendor/slow.js") return slow;
      return Promise.resolve(okResponse("fast-body"));
    });

    const first = '<script src="/vendor/slow.js"></script>';
    const second = '<script src="/vendor/fast.js"></script>';

    const { result, rerender } = renderHook(
      ({ html }: { html: string }) => useInlinedVendorHtml(html),
      { initialProps: { html: first } },
    );

    // Swap the input before the slow fetch resolves.
    rerender({ html: second });
    await waitFor(() =>
      expect(result.current).toBe("<script>fast-body</script>"),
    );

    // Now let the stale fetch complete — the result must not regress.
    await act(async () => {
      resolveSlow!(okResponse("stale-body"));
      // Flush the full microtask/macrotask chain of the stale inlineScripts
      // run (Promise.all -> res.text() -> replace -> setInlined).
      await new Promise((r) => setTimeout(r, 10));
    });
    expect(result.current).toBe("<script>fast-body</script>");
  });
});
