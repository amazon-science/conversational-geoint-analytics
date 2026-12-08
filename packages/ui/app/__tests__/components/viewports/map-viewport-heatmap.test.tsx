/**
 * Contract — the heatmap style draws each geometry by its rule: points and
 * points sampled along lines feed deck.gl's HeatmapLayer, polygons become
 * additive translucent fills. The map reports how many features it drew
 * separately from how many loaded.
 */
import React from "react";
import { cleanup, render, act } from "@testing-library/react";
import { useMapRuntimeStore } from "@/lib/map/map-runtime-store";
import { useSelectionStore } from "@/lib/store/selection-slice";

jest.mock("kdbush", () => class {
  add() {}
  finish() {}
  range() { return []; }
});
jest.mock("react-map-gl/maplibre", () => ({ Map: () => null }));
let mockDeckLayers: { id?: string }[] = [];
jest.mock("@deck.gl/react", () => ({
  DeckGL: ({ children, layers }: { children?: React.ReactNode; layers?: { id?: string }[] }) => {
    mockDeckLayers = layers ?? [];
    return <div>{children}</div>;
  },
}));

type CapturedLayer = Record<string, unknown> & { id?: string; data?: unknown };
const mockHeatmap: CapturedLayer[] = [];
const mockGeoJson: CapturedLayer[] = [];
jest.mock("@deck.gl/aggregation-layers", () => ({
  HeatmapLayer: class {
    constructor(props: CapturedLayer) { Object.assign(this, props); mockHeatmap.push(props); }
  },
}));
jest.mock("@deck.gl/layers", () => ({
  GeoJsonLayer: class {
    constructor(props: CapturedLayer) { Object.assign(this, props); mockGeoJson.push(props); }
  },
  ScatterplotLayer: class {},
  TextLayer: class {},
}));

const square = (x: number, y: number) => [[[x, y], [x + 2, y], [x + 2, y + 2], [x, y + 2], [x, y]]];
let mockFeatures: unknown[] = [];
jest.mock("@/hooks/use-workspace-objects", () => ({
  useObjectData: () => ({
    data: { is_spatial: true, data: { type: "FeatureCollection", features: mockFeatures } },
  }),
  useMapDataArrow: () => ({ data: undefined, isError: false }),
}));

const VIEWPORT_ID = "map-heatmap";
const DATASET_ID = "ds-heat";
let MapViewport: React.ComponentType<{ id: string; state?: Record<string, unknown> }>;
let rafQueue: FrameRequestCallback[] = [];

beforeAll(() => {
  HTMLCanvasElement.prototype.getContext = (() => ({})) as never;
  MapViewport = require("@/components/viewports/map-viewport").MapViewport;
});
beforeEach(() => {
  mockHeatmap.length = 0;
  mockDeckLayers = [];
  mockGeoJson.length = 0;
  rafQueue = [];
  global.requestAnimationFrame = ((cb: FrameRequestCallback) => rafQueue.push(cb)) as typeof requestAnimationFrame;
  useMapRuntimeStore.setState({ maps: {} });
  useSelectionStore.setState({ spatialExtent: null });
});
afterEach(cleanup);

function mount(style: string): void {
  render(
    <MapViewport
      id={VIEWPORT_ID}
      state={{ mapState: { layers: [{ datasetId: DATASET_ID, style }] } }}
    />,
  );
  act(() => { rafQueue.forEach((cb) => cb(0)); });
}

const heatmap = () => mockHeatmap.filter((l) => l.id === `dataset-${DATASET_ID}-heatmap`).at(-1);
const reported = () => useMapRuntimeStore.getState().maps[VIEWPORT_ID]?.layers[DATASET_ID];

describe("heatmap layer", () => {
  it("is a non-pickable summing HeatmapLayer weighted by the weight field", () => {
    mockFeatures = [
      { type: "Feature", properties: { depth: 2 }, geometry: { type: "Point", coordinates: [1, 1] } },
      { type: "Feature", properties: { depth: "x" }, geometry: { type: "Point", coordinates: [2, 2] } },
    ];
    render(
      <MapViewport
        id={VIEWPORT_ID}
        state={{ mapState: { layers: [{ datasetId: DATASET_ID, style: "heatmap:depth" }] } }}
      />,
    );
    act(() => { rafQueue.forEach((cb) => cb(0)); });

    const layer = heatmap()!;
    const points = layer.data as { position: number[]; weight: number }[];
    expect(layer).toMatchObject({ aggregation: "SUM", pickable: false });
    expect(points.map((p) => p.weight)).toEqual([2, 1]);
    const getWeight = layer.getWeight as (d: { weight: number }) => number;
    expect(getWeight(points[0])).toBe(2);
  });
});

const areas = () => mockGeoJson.filter((l) => l.id === `dataset-${DATASET_ID}-heatmap-areas`).at(-1);
const line = (coordinates: number[][]) => ({
  type: "Feature",
  properties: {},
  geometry: { type: "LineString", coordinates },
});

describe("heatmap over any geometry", () => {
  it("draws polygons as additive, unstroked, unpickable fills, not as points", () => {
    mockFeatures = [
      { type: "Feature", properties: { depth: 1 }, geometry: { type: "Polygon", coordinates: square(0, 0) } },
      { type: "Feature", properties: { depth: 4 }, geometry: { type: "MultiPolygon", coordinates: [square(20, 20)] } },
    ];
    mount("heatmap:depth");

    expect(heatmap()).toBeUndefined();
    const layer = areas()!;
    expect(layer).toMatchObject({ pickable: false, stroked: false, filled: true });
    expect(layer.parameters).toMatchObject({
      blend: true,
      blendColorDstFactor: "one",
      blendAlphaDstFactor: "one",
    });
    expect((layer.data as { features: unknown[] }).features).toHaveLength(2);
    const fill = layer.getFillColor as (f: { properties: { weight: number } }) => number[];
    const [low, high] = [1, 4].map((weight) => fill({ properties: { weight } })[3]);
    expect(high).toBeGreaterThan(low);
    expect(mockDeckLayers.map((l) => l.id)).toEqual([`dataset-${DATASET_ID}-heatmap-areas`]);
  });

  it("samples points along a line instead of reducing it to one", () => {
    mockFeatures = [line([[0, 0], [0, 0.1]])];
    mount("heatmap");

    const points = heatmap()!.data as { position: number[] }[];
    expect(points.length).toBeGreaterThan(10);
    expect(areas()).toBeUndefined();
  });

  it("draws overlapping tracks as stacked samples on the shared lane", () => {
    mockFeatures = [line([[0, 0], [0, 0.1]]), line([[0, 0], [0, 0.1]])];
    mount("heatmap");

    const points = heatmap()!.data as { position: number[] }[];
    const lat = points[0].position[1];
    expect(points.filter((p) => p.position[1] === lat)).toHaveLength(2);
  });

  it("feeds a MultiLineString part by part", () => {
    mockFeatures = [
      { type: "Feature", properties: {}, geometry: { type: "MultiLineString", coordinates: [[[0, 0], [0, 0.05]], [[1, 0], [1, 0.05]]] } },
    ];
    mount("heatmap");

    const lons = new Set((heatmap()!.data as { position: number[] }[]).map((p) => p.position[0]));
    expect([...lons].sort()).toEqual([0, 1]);
  });

  it("still draws points, and skips a feature with no geometry", () => {
    mockFeatures = [
      { type: "Feature", properties: {}, geometry: { type: "Point", coordinates: [1, 1] } },
      { type: "Feature", properties: {}, geometry: null },
    ];
    mount("heatmap");

    expect(heatmap()!.data).toHaveLength(1);
  });

  it("draws a mixed layer as areas under the heat points, both reported", () => {
    mockFeatures = [
      { type: "Feature", properties: {}, geometry: { type: "Point", coordinates: [1, 1] } },
      line([[0, 0], [0, 0.1]]),
      { type: "Feature", properties: {}, geometry: { type: "Polygon", coordinates: square(5, 5) } },
    ];
    mount("heatmap");

    expect(mockDeckLayers.map((l) => l.id)).toEqual([
      `dataset-${DATASET_ID}-heatmap-areas`,
      `dataset-${DATASET_ID}-heatmap`,
    ]);
    expect(reported()).toMatchObject({ featureCount: 3, drawnCount: 3 });
  });
});

describe("drawn count reported to the agent", () => {
  it("equals the loaded count for a polygon heatmap", () => {
    mockFeatures = [
      { type: "Feature", properties: {}, geometry: { type: "Polygon", coordinates: square(0, 0) } },
      { type: "Feature", properties: {}, geometry: { type: "Polygon", coordinates: square(9, 9) } },
    ];
    mount("heatmap");

    expect(reported()).toMatchObject({ featureCount: 2, drawnCount: 2 });
  });

  it("is 0 when the heatmap has nothing it can place", () => {
    mockFeatures = [
      { type: "Feature", properties: {}, geometry: null },
      { type: "Feature", properties: {}, geometry: { type: "Polygon", coordinates: [] } },
    ];
    mount("heatmap");

    expect(reported()).toMatchObject({ featureCount: 2, drawnCount: 0 });
  });

  it("is 0 when the spatial extent excludes every feature, with the loaded count intact", () => {
    mockFeatures = [
      { type: "Feature", properties: {}, geometry: { type: "Polygon", coordinates: square(0, 0) } },
      { type: "Feature", properties: {}, geometry: { type: "Point", coordinates: [1, 1] } },
    ];
    useSelectionStore.setState({ spatialExtent: { west: 50, south: 50, east: 60, north: 60 } });
    mount("points");

    expect(reported()).toMatchObject({ featureCount: 2, drawnCount: 0 });
  });

  it("counts every polygon a points-style layer hands to the renderer", () => {
    mockFeatures = [
      { type: "Feature", properties: {}, geometry: { type: "Polygon", coordinates: square(0, 0) } },
    ];
    mount("points");

    expect(reported()).toMatchObject({ featureCount: 1, drawnCount: 1 });
  });
});
