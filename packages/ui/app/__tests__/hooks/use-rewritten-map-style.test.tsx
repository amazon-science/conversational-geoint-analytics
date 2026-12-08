/**
 * Contract under test — useRewrittenMapStyle(styleUrl): object | string
 *
 * 1. When runtime config has no tileBaseUrl, the hook returns styleUrl
 *    unchanged and performs NO fetch.
 * 2. When tileBaseUrl is set, the hook fetches styleUrl as JSON and returns a
 *    style object in which every occurrence of the CartoCDN tile host
 *    (http(s)://tiles.basemaps.cartocdn.com) inside source `url`s, source
 *    `tiles` arrays, `sprite`, and `glyphs` is replaced by tileBaseUrl
 *    (with any trailing slash stripped).
 * 3. While the fetch is in flight (and after a fetch/parse failure), the hook
 *    returns the original styleUrl string.
 * 4. URLs pointing at other hosts are left untouched; styles missing sources/
 *    sprite/glyphs do not crash.
 *
 * The unreachable-basemap reporting is covered in the sibling
 * use-rewritten-map-style-reporting test, which needs the module's
 * once-per-page-load state to start empty.
 */

import React, { type ReactNode } from "react";
import { renderHook, waitFor, act } from "@testing-library/react";
import { useRewrittenMapStyle } from "@/hooks/use-rewritten-map-style";
import { RuntimeConfigProvider } from "@/components/providers/runtime-config-provider";
import {
  DEFAULT_RUNTIME_CONFIG,
  type PublicRuntimeConfig,
} from "@/lib/runtime-config";

const STYLE_URL = "https://example.com/style.json";

function wrapperWith(config: Partial<PublicRuntimeConfig>) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return (
      <RuntimeConfigProvider config={{ ...DEFAULT_RUNTIME_CONFIG, ...config }}>
        {children}
      </RuntimeConfigProvider>
    );
  };
}

function mockFetchJson(body: unknown) {
  const fn = jest.fn(async () => ({
    json: async () => body,
  }));
  global.fetch = fn as any;
  return fn;
}

describe("useRewrittenMapStyle", () => {
  afterEach(() => {
    jest.restoreAllMocks();
  });

  it("returns the style URL untouched and skips fetching without a tileBaseUrl", () => {
    const fetchMock = mockFetchJson({});

    const { result } = renderHook(() => useRewrittenMapStyle(STYLE_URL), {
      wrapper: wrapperWith({ tileBaseUrl: null }),
    });

    expect(result.current).toBe(STYLE_URL);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rewrites carto hosts in sources, tiles, sprite, and glyphs", async () => {
    mockFetchJson({
      version: 8,
      sources: {
        carto: {
          type: "vector",
          url: "https://tiles.basemaps.cartocdn.com/vector/v1.json",
        },
        raster: {
          type: "raster",
          tiles: [
            "http://tiles.basemaps.cartocdn.com/r/{z}/{x}/{y}.png",
            "https://other.example.com/{z}/{x}/{y}.png",
          ],
        },
      },
      sprite: "https://tiles.basemaps.cartocdn.com/sprites/positron",
      glyphs: "https://tiles.basemaps.cartocdn.com/fonts/{fontstack}/{range}.pbf",
    });

    const { result } = renderHook(() => useRewrittenMapStyle(STYLE_URL), {
      // Trailing slash must be stripped before substitution.
      wrapper: wrapperWith({ tileBaseUrl: "https://mirror.internal/tiles/" }),
    });

    // In flight: original URL string.
    expect(result.current).toBe(STYLE_URL);

    await waitFor(() => expect(typeof result.current).toBe("object"));

    const style = result.current as any;
    expect(style.sources.carto.url).toBe(
      "https://mirror.internal/tiles/vector/v1.json",
    );
    expect(style.sources.raster.tiles).toEqual([
      "https://mirror.internal/tiles/r/{z}/{x}/{y}.png",
      "https://other.example.com/{z}/{x}/{y}.png",
    ]);
    expect(style.sprite).toBe("https://mirror.internal/tiles/sprites/positron");
    expect(style.glyphs).toBe(
      "https://mirror.internal/tiles/fonts/{fontstack}/{range}.pbf",
    );
    expect(global.fetch).toHaveBeenCalledWith(STYLE_URL);
  });

  it("handles styles without sources/sprite/glyphs", async () => {
    mockFetchJson({ version: 8, layers: [] });

    const { result } = renderHook(() => useRewrittenMapStyle(STYLE_URL), {
      wrapper: wrapperWith({ tileBaseUrl: "https://mirror.internal" }),
    });

    await waitFor(() => expect(typeof result.current).toBe("object"));
    expect(result.current).toEqual({ version: 8, layers: [] });
  });

  it("falls back to the style URL when the fetch fails", async () => {
    let rejectFetch!: (e: Error) => void;
    global.fetch = jest.fn(
      () => new Promise((_, reject) => { rejectFetch = reject; }),
    ) as any;

    const { result } = renderHook(() => useRewrittenMapStyle(STYLE_URL), {
      wrapper: wrapperWith({ tileBaseUrl: "https://mirror.internal" }),
    });

    // Deterministically settle the rejection BEFORE asserting — otherwise
    // the assertion can pass trivially on the still-pending initial state.
    await act(async () => {
      rejectFetch(new Error("offline"));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(result.current).toBe(STYLE_URL);
  });

  it("ignores a stale response after the style URL changes", async () => {
    const resolvers: Array<(body: unknown) => void> = [];
    global.fetch = jest.fn(
      () =>
        new Promise((resolve) => {
          resolvers.push((body: unknown) =>
            resolve({ json: async () => body } as any),
          );
        }),
    ) as any;

    const { result, rerender } = renderHook(
      ({ url }: { url: string }) => useRewrittenMapStyle(url),
      {
        wrapper: wrapperWith({ tileBaseUrl: "https://mirror.internal" }),
        initialProps: { url: "https://example.com/light.json" },
      },
    );

    rerender({ url: "https://example.com/dark.json" });
    expect(resolvers).toHaveLength(2);

    // Second (current) request resolves first.
    await act(async () => {
      resolvers[1]({ name: "dark" });
    });
    expect((result.current as any).name).toBe("dark");

    // First (stale, cancelled) request resolving must not clobber the result.
    await act(async () => {
      resolvers[0]({ name: "light" });
      await new Promise((r) => setTimeout(r, 0));
    });
    expect((result.current as any).name).toBe("dark");
  });
});
