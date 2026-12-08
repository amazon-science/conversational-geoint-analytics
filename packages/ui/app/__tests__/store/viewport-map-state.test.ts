/**
 * Tests for the per-map presentation helpers on the viewport store (#492):
 * add/remove/reorder/style/camera reducers, capability guards, the shared
 * target-map resolver, legacy seeding, and the plugin compatibility
 * projection. Also verifies workspace-switch hydration isolates map state.
 */

import {
  useViewportStore,
  findNode,
  resolveTargetMapId,
  resolveOrCreateTargetMapId,
  deriveLegacyMapPresentation,
  seedLegacyMapLayers,
} from "@/lib/store/viewport-slice";
import {
  MAP_STATE_KEY,
  readMapState,
  unionMapDatasetIds,
} from "@/lib/store/map-state";
import { useCapabilityStore } from "@/lib/store/capability-slice";
import type { LayoutNode } from "@/lib/types/viewport-types";

function mapNode(id: string, state?: Record<string, unknown>): LayoutNode {
  return { type: "viewport", id, viewport: "map", state };
}

const TWO_MAPS: LayoutNode = {
  type: "split",
  id: "root",
  direction: "horizontal",
  ratio: 0.5,
  children: [
    mapNode("map-a"),
    {
      type: "split",
      id: "right",
      direction: "vertical",
      ratio: 0.5,
      children: [
        { type: "viewport", id: "chat-1", viewport: "chat" },
        mapNode("map-b"),
      ],
    },
  ],
};

function layersOf(id: string) {
  return readMapState(findNode(useViewportStore.getState().layout, id)).layers;
}

function cameraOf(id: string) {
  return readMapState(findNode(useViewportStore.getState().layout, id)).camera;
}

beforeEach(() => {
  useViewportStore.setState({
    layout: JSON.parse(JSON.stringify(TWO_MAPS)),
    layoutHydrated: true,
    activeViewportId: null,
    maximizedViewportId: null,
    floatingViewport: null,
  });
  useCapabilityStore.setState({ capabilities: {} });
});

// ---------------------------------------------------------------------------
// Layer reducers
// ---------------------------------------------------------------------------

describe("map layer reducers", () => {
  it("addMapLayer appends a layer with default style to only that map", () => {
    useViewportStore.getState().addMapLayer("map-a", "ds-1");
    expect(layersOf("map-a")).toEqual([{ datasetId: "ds-1", style: "points" }]);
    expect(layersOf("map-b")).toEqual([]);
  });

  it("two maps can hold different datasets, order, and styles", () => {
    const s = useViewportStore.getState();
    s.addMapLayer("map-a", "ds-1");
    s.addMapLayer("map-a", "ds-2", "heatmap");
    s.addMapLayer("map-b", "ds-3");
    expect(layersOf("map-a")).toEqual([
      { datasetId: "ds-1", style: "points" },
      { datasetId: "ds-2", style: "heatmap" },
    ]);
    expect(layersOf("map-b")).toEqual([{ datasetId: "ds-3", style: "points" }]);
  });

  it("addMapLayer does not duplicate an existing layer", () => {
    const before = useViewportStore.getState();
    before.addMapLayer("map-a", "ds-1");
    const layoutAfterFirst = useViewportStore.getState().layout;
    useViewportStore.getState().addMapLayer("map-a", "ds-1");
    expect(useViewportStore.getState().layout).toBe(layoutAfterFirst);
    expect(layersOf("map-a")).toHaveLength(1);
  });

  it("addMapLayer rejects known non-spatial objects and allows unknown ones", () => {
    useCapabilityStore.setState({
      capabilities: {
        "ds-tab": { isSpatial: false } as never,
        "ds-geo": { isSpatial: true } as never,
      },
    });
    const s = useViewportStore.getState();
    s.addMapLayer("map-a", "ds-tab");
    s.addMapLayer("map-a", "ds-geo");
    s.addMapLayer("map-a", "ds-unknown");
    expect(layersOf("map-a").map((l) => l.datasetId)).toEqual([
      "ds-geo",
      "ds-unknown",
    ]);
  });

  it("addMapLayer is a no-op for non-map viewports and unknown ids", () => {
    const before = useViewportStore.getState().layout;
    useViewportStore.getState().addMapLayer("chat-1", "ds-1");
    useViewportStore.getState().addMapLayer("missing", "ds-1");
    expect(useViewportStore.getState().layout).toBe(before);
  });

  it("removeMapLayer removes only the given dataset from that map", () => {
    const s = useViewportStore.getState();
    s.addMapLayer("map-a", "ds-1");
    s.addMapLayer("map-a", "ds-2");
    s.addMapLayer("map-b", "ds-1");
    useViewportStore.getState().removeMapLayer("map-a", "ds-1");
    expect(layersOf("map-a").map((l) => l.datasetId)).toEqual(["ds-2"]);
    expect(layersOf("map-b").map((l) => l.datasetId)).toEqual(["ds-1"]);
  });

  it("reorderMapLayer moves layers within one map and ignores bad indices", () => {
    const s = useViewportStore.getState();
    s.addMapLayer("map-a", "a");
    s.addMapLayer("map-a", "b");
    s.addMapLayer("map-a", "c");
    useViewportStore.getState().reorderMapLayer("map-a", 0, 2);
    expect(layersOf("map-a").map((l) => l.datasetId)).toEqual(["b", "c", "a"]);

    const layout = useViewportStore.getState().layout;
    useViewportStore.getState().reorderMapLayer("map-a", 5, 0);
    useViewportStore.getState().reorderMapLayer("map-a", 1, 1);
    expect(useViewportStore.getState().layout).toBe(layout);
  });

  it("setMapLayerStyle updates one layer's style in place", () => {
    const s = useViewportStore.getState();
    s.addMapLayer("map-a", "ds-1");
    s.addMapLayer("map-a", "ds-2");
    useViewportStore.getState().setMapLayerStyle("map-a", "ds-2", "heatmap");
    expect(layersOf("map-a")).toEqual([
      { datasetId: "ds-1", style: "points" },
      { datasetId: "ds-2", style: "heatmap" },
    ]);
  });

  it("setMapLayers replaces the layer set, filtering known non-spatial ids", () => {
    useCapabilityStore.setState({
      capabilities: { "ds-tab": { isSpatial: false } as never },
    });
    useViewportStore.getState().setMapLayers("map-a", [
      { datasetId: "ds-2", style: "heatmap" },
      { datasetId: "ds-tab", style: "points" },
      { datasetId: "ds-1", style: "points" },
    ]);
    expect(layersOf("map-a")).toEqual([
      { datasetId: "ds-2", style: "heatmap" },
      { datasetId: "ds-1", style: "points" },
    ]);
  });

  it("setMapLayers collapses duplicate datasetIds to the first occurrence", () => {
    useViewportStore.getState().setMapLayers("map-a", [
      { datasetId: "ds-1", style: "heatmap" },
      { datasetId: "ds-2", style: "points" },
      { datasetId: "ds-1", style: "points" },
    ]);
    expect(layersOf("map-a")).toEqual([
      { datasetId: "ds-1", style: "heatmap" },
      { datasetId: "ds-2", style: "points" },
    ]);
  });
});

// ---------------------------------------------------------------------------
// Camera reducer
// ---------------------------------------------------------------------------

describe("setMapCamera", () => {
  it("persists camera per map without touching layers", () => {
    useViewportStore.getState().addMapLayer("map-a", "ds-1");
    useViewportStore
      .getState()
      .setMapCamera("map-a", { longitude: 1, latitude: 2, zoom: 3, bearing: 45 });
    expect(cameraOf("map-a")).toEqual({
      longitude: 1,
      latitude: 2,
      zoom: 3,
      bearing: 45,
    });
    expect(layersOf("map-a")).toEqual([{ datasetId: "ds-1", style: "points" }]);
    // Sibling map untouched
    expect(cameraOf("map-b")).toEqual({ longitude: 0, latitude: 20, zoom: 2 });
  });

  it("ignores non-finite cameras and identical cameras", () => {
    useViewportStore
      .getState()
      .setMapCamera("map-a", { longitude: 1, latitude: 2, zoom: 3 });
    const layout = useViewportStore.getState().layout;
    useViewportStore
      .getState()
      .setMapCamera("map-a", { longitude: NaN, latitude: 2, zoom: 3 });
    useViewportStore
      .getState()
      .setMapCamera("map-a", { longitude: 1, latitude: 2, zoom: 3 });
    expect(useViewportStore.getState().layout).toBe(layout);
  });

  it("treats absent pitch/bearing as 0, so the default camera is not a change", () => {
    const layout = useViewportStore.getState().layout;
    useViewportStore
      .getState()
      .setMapCamera("map-a", { longitude: 0, latitude: 20, zoom: 2, pitch: 0, bearing: 0 });
    expect(useViewportStore.getState().layout).toBe(layout);

    useViewportStore
      .getState()
      .setMapCamera("map-a", { longitude: 0, latitude: 20, zoom: 2, pitch: 30, bearing: 0 });
    expect(cameraOf("map-a")).toEqual({
      longitude: 0,
      latitude: 20,
      zoom: 2,
      pitch: 30,
      bearing: 0,
    });
  });
});

// ---------------------------------------------------------------------------
// Target-map resolution
// ---------------------------------------------------------------------------

describe("resolveTargetMapId", () => {
  it("prefers the active viewport when it is a map", () => {
    useViewportStore.setState({ activeViewportId: "map-b" });
    expect(resolveTargetMapId()).toBe("map-b");
  });

  it("falls back to the first map in layout order", () => {
    useViewportStore.setState({ activeViewportId: "chat-1" });
    expect(resolveTargetMapId()).toBe("map-a");
    useViewportStore.setState({ activeViewportId: null });
    expect(resolveTargetMapId()).toBe("map-a");
  });

  it("returns null when the layout has no map", () => {
    useViewportStore.setState({
      layout: { type: "viewport", id: "only-chat", viewport: "chat" },
    });
    expect(resolveTargetMapId()).toBeNull();
  });

  it("resolveOrCreateTargetMapId invokes createMap only when no map exists", () => {
    const createMap = jest.fn();
    expect(resolveOrCreateTargetMapId(createMap)).toBe("map-a");
    expect(createMap).not.toHaveBeenCalled();

    useViewportStore.setState({
      layout: { type: "viewport", id: "only-chat", viewport: "chat" },
    });
    const create = jest.fn(() => {
      useViewportStore.setState({
        layout: {
          type: "split",
          id: "s",
          direction: "horizontal",
          ratio: 0.5,
          children: [
            { type: "viewport", id: "only-chat", viewport: "chat" },
            mapNode("new-map"),
          ],
        },
      });
    });
    expect(resolveOrCreateTargetMapId(create)).toBe("new-map");
    expect(create).toHaveBeenCalledTimes(1);
  });

  it("returns null when createMap does not produce a map", () => {
    useViewportStore.setState({
      layout: { type: "viewport", id: "only-chat", viewport: "chat" },
    });
    expect(resolveOrCreateTargetMapId(() => {})).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// Plugin compatibility projection
// ---------------------------------------------------------------------------

describe("deriveLegacyMapPresentation", () => {
  it("projects the resolved target map's layers into the legacy shape", () => {
    const s = useViewportStore.getState();
    s.addMapLayer("map-a", "ds-1");
    s.addMapLayer("map-a", "ds-2", "heatmap");
    s.addMapLayer("map-b", "ds-9");
    expect(deriveLegacyMapPresentation()).toEqual({
      visibleDatasetIds: ["ds-1", "ds-2"],
      datasetLayerStyles: { "ds-1": "points", "ds-2": "heatmap" },
      datasetOrder: ["ds-1", "ds-2"],
    });

    // Active map switches the projection source
    useViewportStore.setState({ activeViewportId: "map-b" });
    expect(deriveLegacyMapPresentation().visibleDatasetIds).toEqual(["ds-9"]);
  });

  it("returns empty state when no map exists", () => {
    useViewportStore.setState({
      layout: { type: "viewport", id: "only-chat", viewport: "chat" },
    });
    expect(deriveLegacyMapPresentation()).toEqual({
      visibleDatasetIds: [],
      datasetLayerStyles: {},
      datasetOrder: [],
    });
  });
});

// ---------------------------------------------------------------------------
// Legacy migration seeding
// ---------------------------------------------------------------------------

describe("seedLegacyMapLayers", () => {
  it("seeds only the resolved target map once from live legacy state", () => {
    const seeded = seedLegacyMapLayers({
      visibleDatasetIds: ["ds-1", "ds-2"],
      datasetOrder: ["ds-2", "ds-1"],
      datasetLayerStyles: { "ds-1": "heatmap" },
    });
    expect(seeded).toBe(true);
    expect(layersOf("map-a")).toEqual([
      { datasetId: "ds-2", style: "points" },
      { datasetId: "ds-1", style: "heatmap" },
    ]);
    expect(layersOf("map-b")).toEqual([]);
  });

  it("does not seed when any map already has v1 state", () => {
    useViewportStore.getState().addMapLayer("map-b", "ds-existing");
    const seeded = seedLegacyMapLayers({ visibleDatasetIds: ["ds-1"] });
    expect(seeded).toBe(false);
    expect(layersOf("map-a")).toEqual([]);
  });

  it("does not seed when legacy state is empty or no map exists", () => {
    expect(seedLegacyMapLayers({ visibleDatasetIds: [] })).toBe(false);
    expect(seedLegacyMapLayers({})).toBe(false);
    useViewportStore.setState({
      layout: { type: "viewport", id: "only-chat", viewport: "chat" },
    });
    expect(seedLegacyMapLayers({ visibleDatasetIds: ["ds-1"] })).toBe(false);
  });
});

// ---------------------------------------------------------------------------
// Per-map persistence + workspace switching
// ---------------------------------------------------------------------------

describe("workspace switch and persistence", () => {
  it("map state lives in the layout tree, so hydration replaces it wholesale", () => {
    const s = useViewportStore.getState();
    s.addMapLayer("map-a", "ds-1");
    s.setMapCamera("map-a", { longitude: 5, latitude: 6, zoom: 7 });

    // Workspace switch: hydration gate resets to the default layout...
    useViewportStore.getState().beginLayoutHydration();
    expect(
      readMapState(findNode(useViewportStore.getState().layout, "map-a")),
    ).toEqual(readMapState(null));

    // ...and the next workspace's layout carries its own map state.
    const otherWorkspace: LayoutNode = mapNode("other-map", {
      [MAP_STATE_KEY]: {
        schemaVersion: 1,
        layers: [{ datasetId: "ds-x", style: "points" }],
        camera: { longitude: 9, latitude: 8, zoom: 4 },
      },
    });
    useViewportStore.getState().completeLayoutHydration(otherWorkspace);
    expect(layersOf("other-map")).toEqual([{ datasetId: "ds-x", style: "points" }]);
    expect(cameraOf("other-map")).toEqual({ longitude: 9, latitude: 8, zoom: 4 });
    // No leak from the previous workspace's map-a
    expect(unionMapDatasetIds(useViewportStore.getState().layout)).toEqual([
      "ds-x",
    ]);
  });

  it("mutations write into node.state so the layout subscription persists them", () => {
    let notified = 0;
    const unsub = useViewportStore.subscribe((state, prev) => {
      if (state.layout !== prev.layout) notified += 1;
    });
    useViewportStore.getState().addMapLayer("map-a", "ds-1");
    useViewportStore
      .getState()
      .setMapCamera("map-a", { longitude: 1, latitude: 2, zoom: 3 });
    unsub();
    expect(notified).toBe(2);

    const node = findNode(useViewportStore.getState().layout, "map-a");
    expect(node?.type).toBe("viewport");
    if (node?.type === "viewport") {
      expect(node.state?.[MAP_STATE_KEY]).toEqual({
        schemaVersion: 1,
        layers: [{ datasetId: "ds-1", style: "points" }],
        camera: { longitude: 1, latitude: 2, zoom: 3 },
      });
    }
  });
});
