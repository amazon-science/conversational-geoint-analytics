/**
 * Contract — the Timeline's global time column only filters map layers that
 * actually carry it.
 *
 * The Timeline sends its active column to the selection store for every map
 * layer. A layer without that column has no parsed timestamps (minMs 0), so
 * the range would land in raw epoch seconds and hide every feature. Such a
 * layer must stay unfiltered, matching the binary path's guard.
 */
import React from "react";
import { cleanup, render, act } from "@testing-library/react";
import { useSelectionStore } from "@/lib/store/selection-slice";
import { useAnnotationsStore } from "@/lib/store/annotations-slice";

jest.mock("kdbush", () => class {
  add() {}
  finish() {}
  range() { return []; }
});
jest.mock("@deck.gl/aggregation-layers", () => ({ HeatmapLayer: class {} }));
jest.mock("react-map-gl/maplibre", () => ({ Map: () => null }));
jest.mock("@deck.gl/react", () => ({
  DeckGL: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
}));

// Capture each constructed GeoJsonLayer's props; the dataset layer id starts "dataset-".
type LayerProps = { id?: string; filterEnabled?: boolean };
const mockLayerProps: LayerProps[] = [];
jest.mock("@deck.gl/layers", () => ({
  GeoJsonLayer: class {
    constructor(props: LayerProps) { mockLayerProps.push(props); }
  },
  ScatterplotLayer: class {},
}));

const TIME_FIELD = "observed_at";
const TIMED_ID = "ds-timed";
const UNTIMED_ID = "ds-untimed";

// The timed dataset carries the Timeline's column; the untimed one does not.
jest.mock("@/hooks/use-workspace-objects", () => ({
  useObjectData: (datasetId: string) => ({
    data: {
      is_spatial: true,
      data: {
        type: "FeatureCollection",
        features: [0, 1].map((i) => ({
          type: "Feature",
          id: `${datasetId}-${i}`,
          properties: datasetId === "ds-timed"
            ? { id: `${datasetId}-${i}`, observed_at: `2026-01-0${i + 1}T00:00:00Z` }
            : { id: `${datasetId}-${i}` },
          geometry: { type: "Point", coordinates: [i, i] },
        })),
      },
    },
  }),
  useMapDataArrow: () => ({ data: undefined, isError: false }),
}));

let MapViewport: React.ComponentType<{ id: string; state?: Record<string, unknown> }>;
let rafQueue: FrameRequestCallback[] = [];

beforeAll(() => {
  HTMLCanvasElement.prototype.getContext = (() => ({})) as never; // avoid jsdom WebGL fallback
  MapViewport = require("@/components/viewports/map-viewport").MapViewport;
});
beforeEach(() => {
  mockLayerProps.length = 0;
  rafQueue = [];
  global.requestAnimationFrame = ((cb: FrameRequestCallback) => rafQueue.push(cb)) as typeof requestAnimationFrame;
  useSelectionStore.setState({
    selectedFeatureIds: [],
    hoveredFeatureId: null,
    // What the Timeline sends: its active column and an ISO range.
    temporalField: TIME_FIELD,
    temporalRange: ["2026-01-01T00:00:00Z", "2026-01-01T12:00:00Z"],
  });
  useAnnotationsStore.setState({ activeDrawMode: "select", drawingInProgress: null });
});
afterEach(() => {
  cleanup();
  useSelectionStore.setState({ temporalField: null, temporalRange: null });
});

/** Render both datasets on one map and return the last props of the given layer. */
function layerFor(datasetId: string): LayerProps {
  render(
    <MapViewport
      id="map-temporal"
      state={{
        mapState: {
          layers: [
            { datasetId: TIMED_ID, style: "points" },
            { datasetId: UNTIMED_ID, style: "points" },
          ],
        },
      }}
    />,
  );
  act(() => { rafQueue.forEach((cb) => cb(0)); });
  return mockLayerProps.filter((p) => p.id === `dataset-${datasetId}`).at(-1)!;
}

describe("timeline time filter across map layers", () => {
  it("does not filter a layer whose features lack the timeline's column", () => {
    expect(layerFor(UNTIMED_ID).filterEnabled).toBe(false);
  });

  it("still filters a layer whose features carry the timeline's column", () => {
    expect(layerFor(TIMED_ID).filterEnabled).toBe(true);
  });
});
