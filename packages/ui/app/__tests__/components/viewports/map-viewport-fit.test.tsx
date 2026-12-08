/**
 * Regression — the EXECUTED fit-to-data path frames the map AND uses a
 * FlyToInterpolator.
 *
 * map-viewport-camera.test.tsx only exercises the deferred branch (a
 * fit_to_data whose target map has no bounds yet), so the setViewState inside
 * `fitToBounds` — the one carrying `transitionInterpolator` — never runs there.
 * A controlled deck.gl viewState needs that interpolator or the camera won't
 * transition/repaint without a pointer event (see use-map-navigation.ts). This
 * test loads a dataset with real bounds, fires fit_to_data, and asserts the
 * viewState deck.gl receives is both framed on the data and carries the
 * interpolator.
 */
import React from "react";
import { render, act } from "@testing-library/react";
import { FlyToInterpolator } from "@deck.gl/core";
import { useViewportStore } from "@/lib/store/viewport-slice";
import { useSelectionStore } from "@/lib/store/selection-slice";
import { handleUIAction } from "@/lib/store/ui-action-handler";
import type { LayoutNode } from "@/lib/types/viewport-types";

// Capture the viewState prop deck.gl is handed, without a GPU context.
jest.mock("@deck.gl/react", () => ({
  DeckGL: ({
    children,
    viewState,
  }: {
    children?: React.ReactNode;
    viewState?: unknown;
  }) => {
    (globalThis as Record<string, unknown>).__deckViewState = viewState;
    return <div>{children}</div>;
  },
}));
jest.mock("@deck.gl/layers", () => ({
  GeoJsonLayer: class {},
  ScatterplotLayer: class {},
}));
jest.mock("@deck.gl/aggregation-layers", () => ({ HeatmapLayer: class {} }));
jest.mock("react-map-gl/maplibre", () => ({ Map: () => null }));
jest.mock("kdbush", () => class {
  add() {}
  finish() {}
  range() {
    return [];
  }
});

// The dataset resolves to a small GeoJSON with a known bbox so `bounds`
// (map-viewport.tsx) computes to [[-10,-10],[10,10]] → center (0,0).
jest.mock("@/hooks/use-workspace-objects", () => ({
  useObjectData: () => ({
    data: {
      is_spatial: true,
      data: {
        type: "FeatureCollection",
        features: [
          { type: "Feature", properties: {}, geometry: { type: "Point", coordinates: [-10, -10] } },
          { type: "Feature", properties: {}, geometry: { type: "Point", coordinates: [10, 10] } },
        ],
      },
    },
  }),
  useMapDataArrow: () => ({ data: undefined, isError: false }),
}));

type MapViewportComponent = React.ComponentType<{
  id: string;
  state?: Record<string, unknown>;
}>;

let MapViewport: MapViewportComponent;

// DatasetLayerProvider defers onLayerReady/onBoundsReady to rAF. Collect the
// callbacks and flush them on demand so bounds land before we fire the fit.
let rafQueue: FrameRequestCallback[] = [];
function flushRAF() {
  const queued = rafQueue;
  rafQueue = [];
  queued.forEach((cb) => cb(0));
}

beforeAll(() => {
  // Module-load WebGL2 probe finds no context in jsdom → renders the fallback
  // instead of a map unless getContext returns something truthy.
  HTMLCanvasElement.prototype.getContext = (() => ({})) as never;
  MapViewport = require("@/components/viewports/map-viewport").MapViewport;
});

beforeEach(() => {
  rafQueue = [];
  global.requestAnimationFrame = ((cb: FrameRequestCallback) => {
    rafQueue.push(cb);
    return rafQueue.length;
  }) as typeof requestAnimationFrame;
  useSelectionStore.setState({ mapView: null });
  delete (globalThis as Record<string, unknown>).__deckViewState;
});

/** A single map that already renders one dataset (ds-1). */
const ONE_MAP_WITH_DATASET: LayoutNode = {
  type: "viewport",
  id: "map-a",
  viewport: "map",
};

function capturedViewState(): {
  longitude: number;
  latitude: number;
  zoom: number;
  transitionInterpolator?: unknown;
} {
  return (globalThis as Record<string, unknown>).__deckViewState as never;
}

describe("map viewport — executed fit_to_data", () => {
  it("frames the map on the data and attaches a FlyToInterpolator", () => {
    useViewportStore.setState({
      layout: JSON.parse(JSON.stringify(ONE_MAP_WITH_DATASET)),
      layoutHydrated: true,
      activeViewportId: "map-a",
      maximizedViewportId: null,
      floatingViewport: null,
    });

    render(
      <MapViewport
        id="map-a"
        state={{ mapState: { layers: [{ datasetId: "ds-1", style: "points" }] } }}
      />,
    );

    // Let the dataset's bounds propagate to the map (onBoundsReady via rAF).
    act(() => {
      flushRAF();
    });

    // Fire the chat fit_to_data command; bounds are ready so the fit runs now.
    act(() => {
      handleUIAction({ action: "fit_to_data", params: {} });
    });

    const vs = capturedViewState();
    // Centered on the [[-10,-10],[10,10]] bounds midpoint...
    expect(vs.longitude).toBeCloseTo(0, 5);
    expect(vs.latitude).toBeCloseTo(0, 5);
    // ...zoomed in from the world-view default (z2)...
    expect(vs.zoom).toBeGreaterThan(2);
    // ...and carrying the interpolator so it transitions without a click.
    expect(vs.transitionInterpolator).toBeInstanceOf(FlyToInterpolator);
  });

  it("frames an explicit fit_to_bounds extent, not the whole layer", () => {
    useViewportStore.setState({
      layout: JSON.parse(JSON.stringify(ONE_MAP_WITH_DATASET)),
      layoutHydrated: true,
      activeViewportId: "map-a",
      maximizedViewportId: null,
      floatingViewport: null,
    });

    render(
      <MapViewport
        id="map-a"
        state={{ mapState: { layers: [{ datasetId: "ds-1", style: "points" }] } }}
      />,
    );
    act(() => {
      flushRAF();
    });

    // The layer bounds are [[-10,-10],[10,10]] (center 0,0). Ask to frame a
    // sub-region in the NE quadrant
    act(() => {
      handleUIAction({
        action: "fit_to_bounds",
        params: { bbox: [2, 4, 6, 8] },
      });
    });

    const vs = capturedViewState();
    expect(vs.longitude).toBeCloseTo(4, 5);
    // Web Mercator is non-linear in latitude, so fitBounds centers slightly
    // off the arithmetic midpoint (6.0) — within a few thousandths, not the
    // exact mean the old linear approximation used.
    expect(vs.latitude).toBeCloseTo(6, 1);
    // Framed tighter than the world default.
    expect(vs.zoom).toBeGreaterThan(2);
    expect(vs.transitionInterpolator).toBeInstanceOf(FlyToInterpolator);
  });

  it("ignores a malformed fit_to_bounds bbox without moving the camera", () => {
    useViewportStore.setState({
      layout: JSON.parse(JSON.stringify(ONE_MAP_WITH_DATASET)),
      layoutHydrated: true,
      activeViewportId: "map-a",
      maximizedViewportId: null,
      floatingViewport: null,
    });

    render(
      <MapViewport
        id="map-a"
        state={{ mapState: { layers: [{ datasetId: "ds-1", style: "points" }] } }}
      />,
    );
    act(() => {
      flushRAF();
    });
    delete (globalThis as Record<string, unknown>).__deckViewState;

    act(() => {
      handleUIAction({
        action: "fit_to_bounds",
        params: { bbox: [1, 2, 3] },
      });
    });

    // No fit command was published, so deck.gl received no new viewState.
    expect((globalThis as Record<string, unknown>).__deckViewState).toBeUndefined();
    expect(useSelectionStore.getState().mapView).toBeNull();
  });
});
