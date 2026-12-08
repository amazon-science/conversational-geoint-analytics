/**
 * Contract — dataset GeoJsonLayer feature styling.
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
type LayerProps = {
  id?: string;
  getFillColor?: (f: unknown) => number[];
  getLineColor?: (f: unknown) => number[];
  getLineWidth?: (f: unknown) => number;
  updateTriggers?: Record<string, unknown[]>;
  opacity?: number;
  getPointRadius?: number;
  lineWidthUnits?: string;
  pointRadiusUnits?: string;
  data?: unknown;
};
const mockLayerProps: LayerProps[] = [];
const mockTextLayerProps: LayerProps[] = [];
jest.mock("@deck.gl/layers", () => ({
  GeoJsonLayer: class {
    constructor(props: LayerProps) { mockLayerProps.push(props); }
  },
  ScatterplotLayer: class {},
  TextLayer: class {
    constructor(props: LayerProps) { mockTextLayerProps.push(props); }
  },
}));

// One dataset with a Polygon and a Point so a single render covers both fill branches.
const DATASET_ID = "ds-styling";
const POLYGON_ID = "country-1";
const POINT_ID = "city-1";
jest.mock("@/hooks/use-workspace-objects", () => ({
  useObjectData: () => ({
    data: {
      is_spatial: true,
      data: {
        type: "FeatureCollection",
        features: [
          { type: "Feature", id: "country-1", properties: { id: "country-1" },
            geometry: { type: "Polygon", coordinates: [[[-10, -10], [10, -10], [10, 10], [-10, 10], [-10, -10]]] } },
          { type: "Feature", id: "city-1", properties: { id: "city-1" },
            geometry: { type: "Point", coordinates: [0, 0] } },
        ],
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
  mockTextLayerProps.length = 0;
  rafQueue = [];
  global.requestAnimationFrame = ((cb: FrameRequestCallback) => rafQueue.push(cb)) as typeof requestAnimationFrame;
  useSelectionStore.setState({ selectedFeatureIds: [], hoveredFeatureId: null });
  useAnnotationsStore.setState({ activeDrawMode: "select", drawingInProgress: null });
});
afterEach(cleanup);

const polygon = { id: POLYGON_ID, properties: { id: POLYGON_ID }, geometry: { type: "Polygon" } };
const point = { id: POINT_ID, properties: { id: POINT_ID }, geometry: { type: "Point" } };
const nsKey = (id: string) => `${DATASET_ID}::${id}`;

/** Set selection/hover, render, and return the dataset layer's style accessors. */
function layerWith(
  state: { selected?: string; hovered?: string; style?: string; layer?: Record<string, unknown> } = {},
): LayerProps {
  useSelectionStore.setState({
    selectedFeatureIds: state.selected ? [nsKey(state.selected)] : [],
    hoveredFeatureId: state.hovered ? nsKey(state.hovered) : null,
  });
  const style = state.style ?? "points";
  render(
    <MapViewport
      id="map-styling"
      state={{ mapState: { layers: [{ datasetId: DATASET_ID, style, ...state.layer }] } }}
    />,
  );
  act(() => { rafQueue.forEach((cb) => cb(0)); });
  return mockLayerProps.filter((p) => p.id?.startsWith(`dataset-${DATASET_ID}`)).at(-1)!;
}

describe("dataset layer styling", () => {
  // Points and boundaries share the layer id, so deck.gl diffs a style change as
  // an UPDATE and only recomputes an accessor whose updateTriggers value changed
  // — a fresh closure alone is ignored. Asserting the accessor's return value
  // can't catch that, because every layerWith() call is a first mount where no
  // diffing happens. So assert the trigger itself differs between styles: that
  // is the property deck.gl actually reads. Without isBoundaryLayer in
  // getFillColor's triggers, picking "Boundaries" left the opaque fill on screen
  // until an unrelated hover invalidated the trigger.
  describe("fill accessor invalidation across a style switch", () => {
    it("changes getFillColor's updateTriggers when the style changes", () => {
      const points = layerWith({ style: "points" }).updateTriggers!.getFillColor;
      const boundaries = layerWith({ style: "boundaries" }).updateTriggers!.getFillColor;
      expect(boundaries).not.toEqual(points);
    });

    it("does not share the layer id with the heatmap escape hatch", () => {
      // Heatmap avoids this bug by accident (distinct id); boundaries cannot.
      expect(layerWith({ style: "boundaries" }).id).toBe(
        layerWith({ style: "points" }).id,
      );
    });
  });

  describe("boundaries style — outline-only areas", () => {
    const boundary = (extra: { selected?: string; hovered?: string } = {}) =>
      layerWith({ ...extra, style: "boundaries" });

    it("keeps polygon fill fully transparent in every state (the shading fix)", () => {
      expect(boundary().getFillColor!(polygon)[3]).toBe(0);
      expect(boundary({ hovered: POLYGON_ID }).getFillColor!(polygon)[3]).toBe(0);
      expect(boundary({ selected: POLYGON_ID }).getFillColor!(polygon)[3]).toBe(0);
    });

    it("expresses polygon selection/hover on the outline, not the fill", () => {
      const base = boundary();
      expect(base.getLineWidth!(polygon)).toBe(2);
      expect(base.getLineColor!(polygon)[3]).toBeLessThan(255); // base color, not a highlight

      const hovered = boundary({ hovered: POLYGON_ID });
      expect(hovered.getLineColor!(polygon)).toEqual([255, 255, 255, 255]);
      expect(hovered.getLineWidth!(polygon)).toBe(3);

      const selected = boundary({ selected: POLYGON_ID });
      expect(selected.getLineColor!(polygon)).toEqual([255, 200, 0, 255]);
      expect(selected.getLineWidth!(polygon)).toBe(3);
    });

    it("lets selection win over hover on the same polygon", () => {
      const layer = boundary({ selected: POLYGON_ID, hovered: POLYGON_ID });
      expect(layer.getLineColor!(polygon)).toEqual([255, 200, 0, 255]);
    });
  });

  describe("non-boundary polygon layers keep their fill (no regression)", () => {
    it("gives an analytical (points-style) polygon a visible base fill", () => {
      expect(layerWith().getFillColor!(polygon)[3]).toBeGreaterThan(0);
    });

    it("still highlights an analytical polygon's fill on hover/selection", () => {
      expect(layerWith({ hovered: POLYGON_ID }).getFillColor!(polygon)).toEqual([255, 255, 255, 160]);
      expect(layerWith({ selected: POLYGON_ID }).getFillColor!(polygon)).toEqual([255, 200, 0, 220]);
    });
  });

  it("keeps a visible, highlightable fill for points", () => {
    expect(layerWith().getFillColor!(point)[3]).toBeGreaterThan(0);
    expect(layerWith({ hovered: POINT_ID }).getFillColor!(point)).toEqual([255, 255, 255, 160]);
    expect(layerWith({ selected: POINT_ID }).getFillColor!(point)).toEqual([255, 200, 0, 220]);
  });

  it("never highlights a feature whose id doesn't match the active key", () => {
    const otherHovered = layerWith({ hovered: "someone-else" });
    expect(otherHovered.getFillColor!(point)).not.toEqual([255, 255, 255, 160]);
    expect(otherHovered.getLineWidth!(point)).toBe(2);

    const idless = { properties: { name: "no id" }, geometry: { type: "Point" } };
    expect(layerWith({ hovered: POINT_ID }).getLineWidth!(idless)).toBe(2);
  });
});

describe("per-layer appearance", () => {
  it("draws the layer's own color, opacity and pixel width", () => {
    const layer = layerWith({ layer: { color: "#e41a1c", opacity: 0.4, width: 6 } });
    expect(layer.getFillColor!(point).slice(0, 3)).toEqual([0xe4, 0x1a, 0x1c]);
    expect(layer.getLineColor!(polygon).slice(0, 3)).toEqual([0xe4, 0x1a, 0x1c]);
    expect(layer.opacity).toBe(0.4);
    expect(layer.lineWidthUnits).toBe("pixels");
    expect(layer.getLineWidth!(point)).toBe(6);
    expect(layer.getLineWidth!(polygon)).toBe(6);
    expect(layer.pointRadiusUnits).toBe("pixels");
    expect(layer.getPointRadius).toBe(6);
    expect(layer.updateTriggers!.getLineWidth).toContain(6);
  });

  it("changes the color accessors' updateTriggers when the layer is recolored", () => {
    // Recoloring keeps the layer id, so without the color in the triggers
    // deck.gl keeps drawing the old color.
    const auto = layerWith().updateTriggers!;
    const red = layerWith({ layer: { color: "#e41a1c" } }).updateTriggers!;
    const purple = layerWith({ layer: { color: "#7b3294" } }).updateTriggers!;
    expect(red.getFillColor).not.toEqual(auto.getFillColor);
    expect(red.getFillColor).not.toEqual(purple.getFillColor);
    expect(red.getLineColor).not.toEqual(purple.getLineColor);
  });

  it("keeps the historical sizes when no width is set", () => {
    const layer = layerWith();
    expect(layer.opacity).toBe(1);
    expect(layer.lineWidthUnits).toBeUndefined();
    expect(layer.getPointRadius).toBe(6);
  });

  it("selection still wins over the layer's own color", () => {
    const layer = layerWith({ selected: POINT_ID, layer: { color: "#e41a1c" } });
    expect(layer.getFillColor!(point)).toEqual([255, 200, 0, 220]);
  });

  it("adds a text layer from the label column", () => {
    layerWith({ layer: { labelField: "id" } });
    const labels = mockTextLayerProps.at(-1)!;
    expect(labels.id).toBe(`dataset-${DATASET_ID}-labels`);
    expect((labels.data as { text: string }[]).map((d) => d.text)).toEqual([POLYGON_ID, POINT_ID]);
  });

  it("draws no text layer without a label column", () => {
    layerWith();
    expect(mockTextLayerProps).toHaveLength(0);
  });
});
