/**
 * Guards the maplibre-gl v6 worker wiring in map-viewport that only the
 * live-cluster basemap E2E otherwise covers: the module-load setWorkerUrl call
 * and the mapLib injection into react-map-gl. Remove either and the basemap
 * silently goes blank in production — these fail unit CI instead.
 */
import React from "react";
import { render, cleanup } from "@testing-library/react";
import { useSelectionStore } from "@/lib/store/selection-slice";
import { useAnnotationsStore } from "@/lib/store/annotations-slice";
import { MAPLIBRE_WORKER_URL } from "@/lib/maplibre-worker-config";

// map-viewport is GPU/ESM-heavy; mock the same deps the sibling map suites do.
jest.mock("@deck.gl/react", () => ({
  DeckGL: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
}));
jest.mock("@deck.gl/layers", () => ({
  GeoJsonLayer: class {},
  ScatterplotLayer: class {},
}));
jest.mock("@deck.gl/aggregation-layers", () => ({ HeatmapLayer: class {} }));
jest.mock("kdbush", () => class {
  add() {}
  finish() {}
  range() {
    return [];
  }
});
jest.mock("@/hooks/use-workspace-objects", () => ({
  useObjectData: () => ({ data: null }),
  useMapDataArrow: () => ({ data: undefined, isError: false }),
}));

// Capture the props react-map-gl's <Map> receives so mapLib can be asserted.
let mockMapProps: Record<string, unknown> | null = null;
jest.mock("react-map-gl/maplibre", () => ({
  Map: (props: Record<string, unknown>) => {
    mockMapProps = props;
    return null;
  },
}));

let rafQueue: FrameRequestCallback[] = [];
beforeEach(() => {
  rafQueue = [];
  global.requestAnimationFrame = ((cb: FrameRequestCallback) => {
    rafQueue.push(cb);
    return rafQueue.length;
  }) as typeof requestAnimationFrame;
  useSelectionStore.setState({
    mapView: null,
    spatialExtent: null,
    spatialExtentVisible: true,
    datasetExtentOverlay: null,
  });
  useAnnotationsStore.setState({ annotations: [] });
  mockMapProps = null;
});

afterEach(cleanup);

describe("map viewport — maplibre worker wiring", () => {
  it("configures the worker url on load and injects the lib into the map", () => {
    // Import under a truthy getContext so the one-time WebGL2 probe passes and
    // the real map (not the fallback) mounts. require (not isolateModules) so
    // the component shares this suite's React instance.
    const originalGetContext = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = (() => ({})) as never;
    const maplibregl = require("maplibre-gl") as { setWorkerUrl: jest.Mock };
    const { MapViewport } = require("@/components/viewports/map-viewport") as {
      MapViewport: React.ComponentType<{ id: string }>;
    };
    HTMLCanvasElement.prototype.getContext = originalGetContext;

    // setWorkerUrl runs at module load, before any map mounts.
    expect(maplibregl.setWorkerUrl).toHaveBeenCalledWith(MAPLIBRE_WORKER_URL);

    render(<MapViewport id="map" />);

    // react-map-gl must receive the same lib instance we configured, so the
    // worker config reaches the map's worker rather than a second copy.
    expect(mockMapProps).not.toBeNull();
    const mapLib = (mockMapProps as { mapLib?: { setWorkerUrl?: unknown } }).mapLib;
    expect(mapLib?.setWorkerUrl).toBe(maplibregl.setWorkerUrl);
  });
});
