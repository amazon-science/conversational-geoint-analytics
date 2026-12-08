/**
 * Map layer controls: the store reducers behind the Layers panel and
 * the agent's layer actions, and the MapLayerV1 extension's persistence —
 * layouts saved before it must still load unchanged.
 */

import {
  useViewportStore,
  findNode,
  applyMapLayerPatch,
} from "@/lib/store/viewport-slice";
import { MAP_STATE_KEY, readMapState, readMapStateFromRecord } from "@/lib/store/map-state";
import { useCapabilityStore } from "@/lib/store/capability-slice";
import type { LayoutNode, MapLayerV1 } from "@/lib/types/viewport-types";

const CAMERA = { longitude: 0, latitude: 0, zoom: 2 };

function seed(layers: MapLayerV1[]) {
  const layout: LayoutNode = {
    type: "viewport",
    id: "map-a",
    viewport: "map",
    state: { [MAP_STATE_KEY]: { schemaVersion: 1, layers, camera: CAMERA } },
  };
  useViewportStore.setState({
    layout,
    layoutHydrated: true,
    activeViewportId: "map-a",
    maximizedViewportId: null,
    floatingViewport: null,
  });
}

function layers(): MapLayerV1[] {
  return readMapState(findNode(useViewportStore.getState().layout, "map-a")).layers;
}

const THREE: MapLayerV1[] = [
  { datasetId: "a", style: "points" },
  { datasetId: "b", style: "heatmap" },
  { datasetId: "c", style: "points:color=mmsi" },
];

beforeEach(() => {
  useCapabilityStore.setState({ capabilities: {} });
  seed(JSON.parse(JSON.stringify(THREE)));
});

describe("applyMapLayerPatch", () => {
  const base: MapLayerV1 = { datasetId: "a", style: "points" };

  it("sets values and stores defaults as absent keys", () => {
    const set = applyMapLayerPatch(base, { color: "#e41a1c", opacity: 0.5, width: 4, labelField: "mmsi" });
    expect(set).toEqual({ ...base, color: "#e41a1c", opacity: 0.5, width: 4, labelField: "mmsi" });
    const reset = applyMapLayerPatch(set, { color: null, opacity: null, width: null, labelField: "" });
    expect(reset).toEqual(base);
  });

  it("stores visible:true as no key, visible:false explicitly", () => {
    const hidden = applyMapLayerPatch(base, { visible: false });
    expect(hidden).toEqual({ ...base, visible: false });
    expect(applyMapLayerPatch(hidden, { visible: true })).toEqual(base);
  });

  it("returns the same object when nothing changes", () => {
    expect(applyMapLayerPatch(base, {})).toBe(base);
    expect(applyMapLayerPatch(base, { visible: true, color: null })).toBe(base);
    expect(applyMapLayerPatch(base, { style: "points" })).toBe(base);
  });

  it("never blanks the style", () => {
    expect(applyMapLayerPatch(base, { style: "" })).toBe(base);
  });
});

describe("layer control reducers", () => {
  it("updateMapLayer patches one layer and leaves the others", () => {
    useViewportStore.getState().updateMapLayer("map-a", "b", { opacity: 0.3, style: "points" });
    expect(layers()).toEqual([THREE[0], { datasetId: "b", style: "points", opacity: 0.3 }, THREE[2]]);
  });

  it("updateMapLayer on an absent layer is a no-op", () => {
    const before = useViewportStore.getState().layout;
    useViewportStore.getState().updateMapLayer("map-a", "zzz", { color: "#000000" });
    expect(useViewportStore.getState().layout).toBe(before);
  });

  it("setMapLayerVisible hides and re-shows without reordering", () => {
    useViewportStore.getState().setMapLayerVisible("map-a", "a", false);
    expect(layers().map((l) => [l.datasetId, l.visible])).toEqual([
      ["a", false],
      ["b", undefined],
      ["c", undefined],
    ]);
    useViewportStore.getState().setMapLayerVisible("map-a", "a", true);
    expect(layers()).toEqual(THREE);
  });

  it("addMapLayer re-shows a hidden layer and keeps its settings", () => {
    useViewportStore.getState().updateMapLayer("map-a", "c", { visible: false, color: "#e41a1c" });
    useViewportStore.getState().addMapLayer("map-a", "c");
    expect(layers()[2]).toEqual({ datasetId: "c", style: "points:color=mmsi", color: "#e41a1c" });
  });

  it("soloMapLayer hides every other layer and shows the chosen one", () => {
    useViewportStore.getState().setMapLayerVisible("map-a", "c", false);
    useViewportStore.getState().soloMapLayer("map-a", "c");
    expect(layers().map((l) => l.visible !== false)).toEqual([false, false, true]);
    expect(layers()).toHaveLength(3);
  });

  it("soloMapLayer for a layer not on the map changes nothing", () => {
    const before = useViewportStore.getState().layout;
    useViewportStore.getState().soloMapLayer("map-a", "zzz");
    expect(useViewportStore.getState().layout).toBe(before);
  });

  it("clearMapLayers removes every layer", () => {
    useViewportStore.getState().clearMapLayers("map-a");
    expect(layers()).toEqual([]);
  });

  it("clearMapLayers with a keep leaves only that layer, shown", () => {
    useViewportStore.getState().setMapLayerVisible("map-a", "b", false);
    useViewportStore.getState().clearMapLayers("map-a", "b");
    expect(layers()).toEqual([{ datasetId: "b", style: "heatmap" }]);
  });

  it("reorderMapLayer moves a layer down as well as up", () => {
    useViewportStore.getState().reorderMapLayer("map-a", 0, 1);
    expect(layers().map((l) => l.datasetId)).toEqual(["b", "a", "c"]);
    useViewportStore.getState().reorderMapLayer("map-a", 1, 0);
    expect(layers().map((l) => l.datasetId)).toEqual(["a", "b", "c"]);
  });
});

describe("MapLayerV1 persistence", () => {
  it("a layout saved before the appearance fields loads unchanged, by reference", () => {
    const saved = { schemaVersion: 1, layers: THREE, camera: CAMERA };
    const state = readMapStateFromRecord({ [MAP_STATE_KEY]: saved });
    expect(state).toBe(saved);
    expect(state.layers.every((l) => l.visible === undefined)).toBe(true);
  });

  it("a layout with valid appearance fields round-trips through JSON", () => {
    const withAppearance: MapLayerV1[] = [
      { datasetId: "a", style: "points", visible: false, opacity: 0.25, color: "#999999" },
      { datasetId: "b", style: "points:color=mmsi", width: 4, labelField: "mmsi", color: "#e41a1c" },
    ];
    const json = JSON.stringify({ [MAP_STATE_KEY]: { schemaVersion: 1, layers: withAppearance, camera: CAMERA } });
    expect(readMapStateFromRecord(JSON.parse(json)).layers).toEqual(withAppearance);
  });

  it("drops only the invalid field of a layer, keeping the layer and the rest", () => {
    const raw = {
      [MAP_STATE_KEY]: {
        schemaVersion: 1,
        camera: CAMERA,
        layers: [
          { datasetId: "a", style: "points", color: "red", opacity: 0.5 },
          { datasetId: "b", style: "points", width: 99, visible: "no", labelField: "" },
          { datasetId: "c", style: "points", opacity: 2, labelField: "mmsi" },
        ],
      },
    };
    expect(readMapStateFromRecord(raw).layers).toEqual([
      { datasetId: "a", style: "points", opacity: 0.5 },
      { datasetId: "b", style: "points" },
      { datasetId: "c", style: "points", labelField: "mmsi" },
    ]);
  });

  it("normalizes a stored color to lowercase on salvage", () => {
    const raw = {
      [MAP_STATE_KEY]: {
        schemaVersion: 1,
        camera: CAMERA,
        layers: [
          { datasetId: "a", style: "points", color: "#E41A1C" },
          { datasetId: "b", style: "points", width: 0 },
        ],
      },
    };
    expect(readMapStateFromRecord(raw).layers[0]).toEqual({
      datasetId: "a",
      style: "points",
      color: "#e41a1c",
    });
  });
});
