/**
 * Contract: the map basemap follows the app theme live.
 *
 * MapViewport picks the light or dark basemap style from the resolved theme.
 * Toggling the theme while a map is mounted must switch the style passed to
 * the map (which makes it reload the basemap) — it used to read <html>'s class
 * once per render, so nothing re-rendered the map when the theme changed.
 */
import React from "react";
import { render, act, cleanup } from "@testing-library/react";
import { ThemeProvider, useTheme } from "next-themes";
import { useViewportStore } from "@/lib/store/viewport-slice";

const mockMapStyles: string[] = [];

jest.mock("@deck.gl/react", () => ({
  DeckGL: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
}));
jest.mock("@deck.gl/layers", () => ({ GeoJsonLayer: class {}, ScatterplotLayer: class {} }));
jest.mock("@deck.gl/aggregation-layers", () => ({ HeatmapLayer: class {} }));
jest.mock("kdbush", () => class { add() {} finish() {} range() { return []; } });
jest.mock("react-map-gl/maplibre", () => ({
  Map: ({ mapStyle }: { mapStyle: string }) => {
    mockMapStyles.push(mapStyle);
    return null;
  },
}));
jest.mock("@/hooks/use-workspace-objects", () => ({
  useObjectData: () => ({ data: null }),
  useMapDataArrow: () => ({ data: undefined, isError: false }),
}));
// Pass the style URL straight through so the test sees which one was chosen.
jest.mock("@/hooks/use-rewritten-map-style", () => ({
  useRewrittenMapStyle: (url: string) => url,
}));

let setThemeRef: (t: string) => void = () => {};
function ThemeProbe() {
  setThemeRef = useTheme().setTheme;
  return null;
}

let MapViewport!: React.ComponentType<{ id: string }>;
beforeAll(() => {
  // Stub a WebGL2 context so the real map mounts, not the fallback.
  HTMLCanvasElement.prototype.getContext = (() => ({})) as never;
  MapViewport = require("@/components/viewports/map-viewport").MapViewport;
});

beforeEach(() => {
  mockMapStyles.length = 0;
  window.localStorage.clear();
  window.matchMedia = ((query: string) => ({
    matches: false,
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
  })) as never;
  useViewportStore.setState({
    layout: { type: "viewport", id: "map-a", viewport: "map" },
    layoutHydrated: true,
    activeViewportId: "map-a",
    maximizedViewportId: null,
    floatingViewport: null,
  });
});

afterEach(cleanup);

describe("map viewport — theme", () => {
  it("switches the basemap style when the theme is toggled", () => {
    render(
      <ThemeProvider attribute="class" defaultTheme="light" enableSystem={false}>
        <ThemeProbe />
        <MapViewport id="map-a" />
      </ThemeProvider>,
    );
    const lightStyle = mockMapStyles[mockMapStyles.length - 1];
    expect(lightStyle).toBeTruthy();

    act(() => setThemeRef("dark"));
    const darkStyle = mockMapStyles[mockMapStyles.length - 1];
    expect(darkStyle).not.toBe(lightStyle);

    act(() => setThemeRef("light"));
    expect(mockMapStyles[mockMapStyles.length - 1]).toBe(lightStyle);
  });
});
