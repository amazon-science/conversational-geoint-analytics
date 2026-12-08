/**
 * Contract — on the binary (large point layer) path the drawn count is every
 * decoded row, not the rows the camera currently shows: culling is a render
 * optimisation, and the visible bounds are reported separately.
 */
import React from "react";
import { cleanup, render, act } from "@testing-library/react";
import { useMapRuntimeStore } from "@/lib/map/map-runtime-store";

const ROWS = 5_000;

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
jest.mock("@deck.gl/layers", () => ({
  GeoJsonLayer: class {},
  ScatterplotLayer: class {},
  TextLayer: class {},
}));
jest.mock("@/lib/map/lod-layer-factory", () => ({
  ...jest.requireActual("@/lib/map/lod-layer-factory"),
  createLODLayer: () => ({}),
}));
// Every row is decoded, but the camera culls them all.
jest.mock("@/lib/map/arrow-to-binary", () => ({
  arrowToBinaryPoints: () => ({
    positions: new Float32Array(ROWS * 2),
    colors: new Uint8Array(ROWS * 4),
    filterValues: new Float32Array(ROWS),
    featureIds: [],
    length: ROWS,
    temporalMinMs: 0,
    temporalMaxMs: 0,
  }),
}));
jest.mock("@/lib/map/spatial-index", () => ({
  buildSpatialIndex: () => ({}),
  queryViewport: () => [],
  sliceBinaryData: (data: object) => ({ ...data, length: 0 }),
}));
jest.mock("@/hooks/use-workspace-objects", () => ({
  useObjectData: () => ({
    data: {
      is_spatial: true,
      data: {
        type: "FeatureCollection",
        features: Array.from({ length: ROWS }, (_, i) => ({
          type: "Feature",
          properties: {},
          geometry: { type: "Point", coordinates: [i / 1000, 0] },
        })),
      },
    },
  }),
  useMapDataArrow: () => ({ data: new ArrayBuffer(8), isError: false, isPending: false }),
}));

let rafQueue: FrameRequestCallback[] = [];
beforeEach(() => {
  rafQueue = [];
  global.requestAnimationFrame = ((cb: FrameRequestCallback) => rafQueue.push(cb)) as typeof requestAnimationFrame;
  useMapRuntimeStore.setState({ maps: {} });
});
afterEach(cleanup);

it("reports every decoded row as drawn even when the camera culls them", () => {
  HTMLCanvasElement.prototype.getContext = (() => ({})) as never;
  const { MapViewport } = require("@/components/viewports/map-viewport");
  render(
    <MapViewport
      id="map-binary"
      state={{ mapState: { layers: [{ datasetId: "ds-big", style: "points" }] } }}
    />,
  );
  act(() => { rafQueue.forEach((cb) => cb(0)); });

  const layer = useMapRuntimeStore.getState().maps["map-binary"]?.layers["ds-big"];
  expect(layer).toMatchObject({ featureCount: ROWS, drawnCount: ROWS });
});
