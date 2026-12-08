/**
 * Coverage — map-viewport.tsx branches the camera / fit regression suites miss:
 *   1. The WebGL2-unsupported fallback (module-load probe returns no context).
 *   2. Dataset bounds computed from non-Point geometries (Polygon, LineString),
 *      which drive different arms of the bbox switch than the Point path.
 *
 * Both assert through observable output: the fallback message, and the framed
 * camera that `fit_to_data` produces from the computed bounds.
 */
import React from "react";
import { render, act, screen, cleanup, fireEvent } from "@testing-library/react";
import { useViewportStore } from "@/lib/store/viewport-slice";
import { useSelectionStore } from "@/lib/store/selection-slice";
import { useAnnotationsStore } from "@/lib/store/annotations-slice";
import { handleUIAction } from "@/lib/store/ui-action-handler";
import type { LayoutNode } from "@/lib/types/viewport-types";

// Configurable dataset payload so each test can vary the geometry type. The
// `mock` prefix lets the jest.mock factory reference it despite hoisting.
let mockDatasetData: unknown = null;

jest.mock("@deck.gl/react", () => ({
  DeckGL: ({
    children,
    viewState,
    layers,
  }: {
    children?: React.ReactNode;
    viewState?: unknown;
    layers?: unknown;
  }) => {
    (globalThis as Record<string, unknown>).__deckViewState = viewState;
    (globalThis as Record<string, unknown>).__deckLayers = layers;
    return <div>{children}</div>;
  },
}));
jest.mock("@deck.gl/layers", () => {
  // Minimal deck.gl Layer shape: props plus clone(), which the map uses to
  // keep a hidden layer in deck's list as `visible: false`.
  class MockLayer {
    props: Record<string, unknown>;
    constructor(props: Record<string, unknown> = {}) {
      this.props = props;
    }
    get id() {
      return this.props.id;
    }
    clone(next: Record<string, unknown>) {
      const Ctor = this.constructor as new (p: Record<string, unknown>) => MockLayer;
      return new Ctor({ ...this.props, ...next });
    }
  }
  return {
    GeoJsonLayer: class extends MockLayer {},
    ScatterplotLayer: class extends MockLayer {},
  };
});
jest.mock("@deck.gl/aggregation-layers", () => ({ HeatmapLayer: class {} }));
jest.mock("react-map-gl/maplibre", () => ({ Map: () => null }));
jest.mock("kdbush", () => class {
  add() {}
  finish() {}
  range() {
    return [];
  }
});
jest.mock("@/hooks/use-workspace-objects", () => ({
  useObjectData: () => ({ data: mockDatasetData }),
  useMapDataArrow: () => ({ data: undefined, isError: false }),
}));

const ONE_MAP: LayoutNode = { type: "viewport", id: "map-a", viewport: "map" };

let rafQueue: FrameRequestCallback[] = [];
function flushRAF() {
  const queued = rafQueue;
  rafQueue = [];
  queued.forEach((cb) => cb(0));
}

function fc(geometry: Record<string, unknown>) {
  return {
    is_spatial: true,
    data: {
      type: "FeatureCollection",
      features: [{ type: "Feature", properties: {}, geometry }],
    },
  };
}

function capturedViewState(): { longitude: number; latitude: number; zoom: number } {
  return (globalThis as Record<string, unknown>).__deckViewState as never;
}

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
  delete (globalThis as Record<string, unknown>).__deckViewState;
  mockDatasetData = null;
});

afterEach(cleanup);

describe("map viewport — WebGL2 support", () => {
  it("renders the fallback instead of a map when WebGL2 is unavailable", () => {
    // The support flag is a one-time module-load probe, so re-import the module
    // fresh with getContext returning no context.
    const originalGetContext = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = (() => null) as never;
    let MapViewport!: React.ComponentType<{ id: string }>;
    jest.isolateModules(() => {
      MapViewport = require("@/components/viewports/map-viewport").MapViewport;
    });
    HTMLCanvasElement.prototype.getContext = originalGetContext;

    render(<MapViewport id="map-a" />);

    expect(screen.getByText("WebGL is not enabled")).toBeTruthy();
    // The map's coordinate readout must NOT render in the fallback.
    expect(screen.queryByText(/z\d/)).toBeNull();
  });
});

describe("map viewport — bounds from non-Point geometries", () => {
  // Loaded with a WebGL2 context so the real map (not the fallback) mounts.
  let MapViewport!: React.ComponentType<{ id: string; state?: Record<string, unknown> }>;
  beforeAll(() => {
    // Plain require (shared module registry / React instance) so hooks work;
    // stub a WebGL2 context first so the real map mounts, not the fallback.
    HTMLCanvasElement.prototype.getContext = (() => ({})) as never;
    MapViewport = require("@/components/viewports/map-viewport").MapViewport;
  });

  function mountWithDataset() {
    useViewportStore.setState({
      layout: JSON.parse(JSON.stringify(ONE_MAP)),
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
    act(() => {
      handleUIAction({ action: "fit_to_data", params: {} });
    });
  }

  it("fits to a Polygon's extent", () => {
    // Square polygon → bounds [[0,0],[20,20]] → center (10,10).
    mockDatasetData = fc({
      type: "Polygon",
      coordinates: [[[0, 0], [0, 20], [20, 20], [20, 0], [0, 0]]],
    });
    mountWithDataset();

    const vs = capturedViewState();
    expect(vs.longitude).toBeCloseTo(10, 5);
    // Web Mercator centers slightly off the arithmetic midpoint in latitude
    // (fitBounds frames for the pane, non-linear in Y); longitude is exact.
    expect(vs.latitude).toBeCloseTo(10, 0);
    expect(vs.zoom).toBeGreaterThan(2);
  });

  it("fits to a LineString's extent", () => {
    // Diagonal line → bounds [[-30,-30],[30,30]] → center (0,0).
    mockDatasetData = fc({
      type: "LineString",
      coordinates: [[-30, -30], [30, 30]],
    });
    mountWithDataset();

    const vs = capturedViewState();
    expect(vs.longitude).toBeCloseTo(0, 5);
    expect(vs.latitude).toBeCloseTo(0, 5);
    expect(vs.zoom).toBeGreaterThan(2);
  });
});

describe("map viewport — layer & annotation rendering", () => {
  let MapViewport!: React.ComponentType<{ id: string; state?: Record<string, unknown> }>;
  beforeAll(() => {
    HTMLCanvasElement.prototype.getContext = (() => ({})) as never;
    MapViewport = require("@/components/viewports/map-viewport").MapViewport;
  });

  function mountMap(state: Record<string, unknown>) {
    // The store's node carries the same state the map renders from, so a
    // panel control's write lands where the test can read it back.
    useViewportStore.setState({
      layout: { ...JSON.parse(JSON.stringify(ONE_MAP)), state: JSON.parse(JSON.stringify(state)) },
      layoutHydrated: true,
      activeViewportId: "map-a",
      maximizedViewportId: null,
      floatingViewport: null,
    });
    const view = render(<MapViewport id="map-a" state={state} />);
    act(() => {
      flushRAF();
    });
    return view;
  }

  it("builds the heatmap layer path for a heatmap-styled dataset", () => {
    // A weighted point set with style "heatmap" exercises the heatmap branch
    // of the layer builder (distinct from the default GeoJSON point path).
    mockDatasetData = {
      is_spatial: true,
      data: {
        type: "FeatureCollection",
        features: [
          { type: "Feature", properties: { weight: 3 }, geometry: { type: "Point", coordinates: [1, 1] } },
          { type: "Feature", properties: { weight: 9 }, geometry: { type: "Point", coordinates: [2, 2] } },
        ],
      },
    };
    // Should mount without throwing and render the map (readout present).
    expect(() =>
      mountMap({ mapState: { layers: [{ datasetId: "ds-1", style: "heatmap" }] } }),
    ).not.toThrow();
    expect(screen.getByText(/z\d/)).toBeTruthy();
  });

  it("builds an annotation layer covering marker, line, and polygon shapes", () => {
    useAnnotationsStore.setState({
      annotations: [
        { id: "m1", type: "marker", coordinates: [0, 0], color: "#ef4444", opacity: 1, createdAt: "t", source: "user" },
        { id: "l1", type: "line", coordinates: [[0, 0], [1, 1]], color: "#f59e0b", opacity: 1, createdAt: "t", source: "user" },
        // Open ring — the builder must close it back to the first vertex.
        { id: "p1", type: "polygon", coordinates: [[0, 0], [2, 0], [2, 2]], color: "#5f8a6f", opacity: 0.3, createdAt: "t", source: "chat" },
      ],
    });

    expect(() => mountMap({ mapState: { layers: [] } })).not.toThrow();
    expect(screen.getByText(/z\d/)).toBeTruthy();
  });

  it("renders the editable spatial-extent overlay when one is set and visible", () => {
    useSelectionStore.setState({
      spatialExtent: { west: -10, south: -10, east: 10, north: 10 },
      spatialExtentVisible: true,
    });
    // Projects the extent to screen space (WebMercatorViewport) and lays out
    // the eight resize handles — the whole overlay branch.
    expect(() => mountMap({ mapState: { layers: [] } })).not.toThrow();
    expect(screen.getByText(/z\d/)).toBeTruthy();
  });

  it("renders the amber dataset-extent overlay with a hide control", () => {
    useSelectionStore.setState({
      datasetExtentOverlay: {
        datasetId: "ds-1",
        extent: { west: -5, south: -5, east: 5, north: 5 },
      },
    });
    mountMap({ mapState: { layers: [] } });
    // The overlay exposes a "Hide extent" affordance; clicking it clears it.
    const hide = screen.getByText(/Hide extent/);
    expect(hide).toBeTruthy();
    fireEvent.click(hide);
    expect(useSelectionStore.getState().datasetExtentOverlay).toBeNull();
  });

  it("opens the layers panel and lists every layer, hidden ones included", () => {
    mockDatasetData = fc({ type: "Point", coordinates: [0, 0] });
    mountMap({
      mapState: {
        layers: [
          { datasetId: "ds-1", style: "points" },
          { datasetId: "ds-2", style: "points", visible: false },
        ],
      },
    });
    // A hidden layer is still the map's layer: the toggle counts it.
    fireEvent.click(screen.getByText(/Layers \(2\)/));
    expect(screen.getByText("Layers")).toBeTruthy();
    const rows = document.querySelectorAll("[data-map-layer-row]");
    expect(Array.from(rows).map((r) => r.getAttribute("data-layer-visible"))).toEqual([
      "true",
      "false",
    ]);

    // Per-layer controls write this map's own state.
    fireEvent.click(screen.getAllByTitle("Remove layer")[0]);
    const node = useViewportStore.getState().layout as { state?: { mapState?: { layers: unknown[] } } };
    expect(node.state?.mapState?.layers).toEqual([
      { datasetId: "ds-2", style: "points", visible: false },
    ]);
  });

  it("does not draw a hidden layer", () => {
    mockDatasetData = fc({ type: "Point", coordinates: [0, 0] });
    const { container } = mountMap({
      mapState: {
        layers: [
          { datasetId: "ds-1", style: "points" },
          { datasetId: "ds-2", style: "points", visible: false },
        ],
      },
    });
    act(() => flushRAF());
    const root = container.querySelector("[data-map-ready-layer-count]");
    expect(root?.getAttribute("data-map-ready-layer-count")).toBe("1");
  });

  it("draws a layer again after it is hidden and re-shown", () => {
    // deck.gl matches layers by id: a new instance with a known id takes over
    // the old one's state, but when an id drops out of `layers` its instance is
    // finalized and can never be initialized again. Model that: an instance
    // finalized that way must never come back.
    type DeckLayer = { id: string; props: { visible?: boolean } };
    const deckLayers = () =>
      ((globalThis as Record<string, unknown>).__deckLayers ?? []) as DeckLayer[];
    const finalized = new Set<DeckLayer>();
    let previous: DeckLayer[] = [];
    const commitFrame = () => {
      const current = deckLayers();
      for (const l of current) expect(finalized.has(l)).toBe(false);
      const ids = new Set(current.map((l) => l.id));
      for (const l of previous) if (!ids.has(l.id)) finalized.add(l);
      previous = current;
    };
    const layersWith = (visible: boolean) => ({
      mapState: { layers: [{ datasetId: "ds-1", style: "points", ...(visible ? {} : { visible: false }) }] },
    });

    mockDatasetData = fc({ type: "Point", coordinates: [0, 0] });
    const view = mountMap(layersWith(true));
    commitFrame();
    expect(deckLayers().map((l) => [l.id, l.props.visible])).toEqual([["dataset-ds-1", undefined]]);

    view.rerender(<MapViewport id="map-a" state={layersWith(false)} />);
    act(() => flushRAF());
    commitFrame();
    // Still handed to deck.gl, just not drawn.
    expect(deckLayers().map((l) => [l.id, l.props.visible])).toEqual([["dataset-ds-1", false]]);

    view.rerender(<MapViewport id="map-a" state={layersWith(true)} />);
    act(() => flushRAF());
    commitFrame();
    expect(deckLayers().map((l) => [l.id, l.props.visible])).toEqual([["dataset-ds-1", undefined]]);
    const root = view.container.querySelector("[data-map-ready-layer-count]");
    expect(root?.getAttribute("data-map-ready-layer-count")).toBe("1");
  });
});
