/**
 * useRewrittenMapStyle's unreachable-basemap reporting.
 *
 * Each cause of an empty map on a no-egress deploy is warned once per page load,
 * which is module-level state — so this lives in its own file (jest gives each
 * file a fresh module registry) and the tests are ordered: the "stays quiet"
 * cases run first while nothing has been reported, the once-per-reason
 * assertions last. Per-test module isolation is not an option: it would hand the
 * hook a second copy of React whose context is not the one rendering.
 */

import React, { type ReactNode } from "react";
import { renderHook, act } from "@testing-library/react";
import { useRewrittenMapStyle } from "@/hooks/use-rewritten-map-style";
import { RuntimeConfigProvider } from "@/components/providers/runtime-config-provider";
import {
  DEFAULT_RUNTIME_CONFIG,
  type PublicRuntimeConfig,
} from "@/lib/runtime-config";

const BUNDLED_STYLE = "/map-styles/positron-fangorn.json";
const TILE_BASE = "https://tiles.internal";

function render(styleUrl: string, config: Partial<PublicRuntimeConfig>) {
  return renderHook(() => useRewrittenMapStyle(styleUrl), {
    wrapper: ({ children }: { children: ReactNode }) => (
      <RuntimeConfigProvider config={{ ...DEFAULT_RUNTIME_CONFIG, ...config }}>
        {children}
      </RuntimeConfigProvider>
    ),
  });
}

/** Fail the pending fetch so the catch branch runs deterministically. */
async function renderWithFailingFetch(styleUrl: string) {
  let rejectFetch!: (e: Error) => void;
  global.fetch = jest.fn(
    () => new Promise((_, reject) => { rejectFetch = reject; }),
  ) as any;
  render(styleUrl, { tileBaseUrl: TILE_BASE });
  await act(async () => {
    rejectFetch(new Error("offline"));
    await Promise.resolve();
    await Promise.resolve();
  });
}

describe("useRewrittenMapStyle unreachable-basemap reporting", () => {
  let warn: jest.SpyInstance;

  beforeEach(() => {
    warn = jest.spyOn(console, "warn").mockImplementation(() => {});
  });
  afterEach(() => jest.restoreAllMocks());

  it("stays quiet for an absolute style URL with no tile base", () => {
    render("https://tiles.internal/style.json", { tileBaseUrl: null });
    expect(warn).not.toHaveBeenCalled();
  });

  it("stays quiet for a mirrored relative style with no tile base", () => {
    // A locally mirrored style is not a bundled style: the CDN warning must not fire.
    render("/map-styles/site.json", { tileBaseUrl: null });
    expect(warn).not.toHaveBeenCalled();
  });

  it("stays quiet when a tile base is configured and the style reads", async () => {
    global.fetch = jest.fn(
      async () => ({ json: async () => ({ sources: {} }) }),
    ) as any;
    const { result } = render(BUNDLED_STYLE, { tileBaseUrl: TILE_BASE });
    await act(async () => {});
    expect(warn).not.toHaveBeenCalled();
    // the resolved style object, not the pending styleUrl string: the rewrite ran
    expect(typeof result.current).toBe("object");
  });

  it("reports a bundled style with no tile base, once per page load", () => {
    const { rerender } = render(BUNDLED_STYLE, { tileBaseUrl: null });
    rerender();
    render(BUNDLED_STYLE, { tileBaseUrl: null }); // a second map viewport

    expect(warn).toHaveBeenCalledTimes(1);
    const message = warn.mock.calls[0][0] as string;
    expect(message).toContain("tiles.basemaps.cartocdn.com");
    expect(message).toContain("NEXT_PUBLIC_TILE_BASE_URL");
  });

  it("reports a style it could not read for rewriting, once", async () => {
    await renderWithFailingFetch(BUNDLED_STYLE);
    expect(warn).toHaveBeenCalledTimes(1);
    const message = warn.mock.calls[0][0] as string;
    expect(message).toContain(BUNDLED_STYLE);
    expect(message).toContain(TILE_BASE);

    await renderWithFailingFetch(BUNDLED_STYLE);
    expect(warn).toHaveBeenCalledTimes(1);
  });
});
