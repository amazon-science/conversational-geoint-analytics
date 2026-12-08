/**
 * The map-state payload sent to the agent: open maps, layers in draw
 * order with style/color/count/title, camera, size and visible bounds.
 */

import {
  buildMapStateSnapshot,
  isSnapshotLoading,
  type SnapshotLayoutInput,
} from "@/lib/map/map-state-snapshot";
import { useMapRuntimeStore, type MapRuntime } from "@/lib/map/map-runtime-store";
import { rgbaToHex } from "@/lib/map/category-colors";
import { MAP_STATE_KEY } from "@/lib/store/map-state";
import { FLOATING_VIEWPORT_ID } from "@/lib/store/viewport-slice";
import type { LayoutNode } from "@/lib/types/viewport-types";

function mapNode(
  id: string,
  layers: { datasetId: string; style: string }[],
): LayoutNode {
  return {
    type: "viewport",
    id,
    viewport: "map",
    state: {
      [MAP_STATE_KEY]: {
        schemaVersion: 1,
        layers,
        camera: { longitude: -77, latitude: 38.9, zoom: 9 },
      },
    },
  };
}

function layoutInput(layout: LayoutNode, overrides: Partial<SnapshotLayoutInput> = {}) {
  return {
    layout,
    activeViewportId: null,
    maximizedViewportId: null,
    floatingViewport: null,
    ...overrides,
  };
}

const TWO_MAPS: LayoutNode = {
  type: "split",
  id: "root",
  direction: "horizontal",
  ratio: 0.5,
  children: [
    mapNode("map-a", [
      { datasetId: "ds_routes", style: "points" },
      { datasetId: "ds_hot", style: "heatmap:speed" },
    ]),
    mapNode("map-b", [{ datasetId: "ds_zones", style: "boundaries:color=kind" }]),
  ],
};

const RUNTIME: Record<string, MapRuntime> = {
  "map-a": {
    view: {
      width: 800,
      height: 600,
      longitude: -77.03,
      latitude: 38.91,
      zoom: 11.5,
      bounds: [-77.1, 38.85, -76.95, 38.97],
    },
    layers: {
      ds_routes: {
        featureCount: 10,
        drawnCount: 10,
        truncated: false,
        loading: false,
        color: "#5f8a6f",
        title: "Routes",
      },
      ds_hot: {
        featureCount: 5000,
        drawnCount: 0,
        truncated: true,
        loading: false,
        color: "#4e6f8b",
        title: "Hotspots",
      },
    },
  },
};

describe("buildMapStateSnapshot", () => {
  it("describes each open map's layers in draw order with what was drawn", () => {
    const snapshot = buildMapStateSnapshot(layoutInput(TWO_MAPS), RUNTIME);

    expect(snapshot.maps).toHaveLength(2);
    expect(snapshot.maps![0]).toEqual({
      viewport_id: "map-a",
      active: true,
      visible: true,
      width: 800,
      height: 600,
      center: [-77.03, 38.91],
      zoom: 11.5,
      bounds: [-77.1, 38.85, -76.95, 38.97],
      layers: [
        {
          dataset_id: "ds_routes",
          title: "Routes",
          style: "points",
          weight_field: null,
          color_field: null,
          color: "#5f8a6f",
          feature_count: 10,
          drawn_count: 10,
          truncated: false,
          loading: false,
        },
        {
          dataset_id: "ds_hot",
          title: "Hotspots",
          style: "heatmap",
          weight_field: "speed",
          color_field: null,
          // A heatmap is drawn as a density ramp, not in the layer color.
          color: null,
          feature_count: 5000,
          drawn_count: 0,
          truncated: true,
          loading: false,
        },
      ],
    });
  });

  it("falls back to the persisted camera for a map that is not mounted", () => {
    const snapshot = buildMapStateSnapshot(layoutInput(TWO_MAPS), RUNTIME);
    const mapB = snapshot.maps![1];

    expect(mapB).toMatchObject({
      viewport_id: "map-b",
      active: false,
      width: null,
      bounds: null,
      center: [-77, 38.9],
      zoom: 9,
    });
    expect(mapB.layers![0]).toMatchObject({
      dataset_id: "ds_zones",
      style: "boundaries",
      color_field: "kind",
      feature_count: null,
      loading: false,
    });
  });

  it("marks a layer the mounted map has not drawn yet as loading", () => {
    const layout = mapNode("map-a", [{ datasetId: "ds_new", style: "points" }]);
    const snapshot = buildMapStateSnapshot(layoutInput(layout), {
      "map-a": { view: null, layers: {} },
    });

    expect(snapshot.maps![0].layers![0].loading).toBe(true);
    expect(isSnapshotLoading(snapshot)).toBe(true);
  });

  it("targets the active map and flags maps hidden behind a maximized one", () => {
    const snapshot = buildMapStateSnapshot(
      layoutInput(TWO_MAPS, {
        activeViewportId: "map-b",
        maximizedViewportId: "map-b",
      }),
      {},
    );

    expect(snapshot.maps!.map((m) => [m.viewport_id, m.active, m.visible])).toEqual([
      ["map-a", false, false],
      ["map-b", true, true],
    ]);
  });

  it("includes a popped-out map", () => {
    const snapshot = buildMapStateSnapshot(
      layoutInput(
        { type: "viewport", id: "chat", viewport: "chat" },
        {
          floatingViewport: {
            type: "map",
            state: (mapNode("x", [{ datasetId: "ds", style: "points" }]) as {
              state: Record<string, unknown>;
            }).state,
          },
        },
      ),
      {},
    );

    expect(snapshot.maps!.map((m) => m.viewport_id)).toEqual([FLOATING_VIEWPORT_ID]);
    expect(snapshot.maps![0].layers![0].dataset_id).toBe("ds");
  });

  it("reports no maps when none is open", () => {
    const snapshot = buildMapStateSnapshot(
      layoutInput({ type: "viewport", id: "chat", viewport: "chat" }),
      {},
    );

    expect(snapshot).toEqual({ maps: [] });
  });
});

describe("map runtime store", () => {
  beforeEach(() => useMapRuntimeStore.setState({ maps: {} }));

  it("keeps a layer's facts until it is removed, and drops them with the map", () => {
    const store = useMapRuntimeStore.getState();
    store.mountMap("m");
    store.setLayer("m", "ds", {
      featureCount: 3,
      drawnCount: 3,
      truncated: false,
      loading: false,
      color: "#000000",
      title: null,
    });
    expect(useMapRuntimeStore.getState().maps.m.layers.ds.featureCount).toBe(3);

    store.removeLayer("m", "ds");
    expect(useMapRuntimeStore.getState().maps.m.layers).toEqual({});

    store.unmountMap("m");
    expect(useMapRuntimeStore.getState().maps).toEqual({});
  });

  it("does not notify subscribers when nothing changed", () => {
    const store = useMapRuntimeStore.getState();
    const view = {
      width: 1, height: 1, longitude: 0, latitude: 0, zoom: 1, bounds: null,
    };
    store.setView("m", view);
    const listener = jest.fn();
    const off = useMapRuntimeStore.subscribe(listener);

    store.setView("m", { ...view });
    off();

    expect(listener).not.toHaveBeenCalled();
  });

  it("formats a deck.gl rgba color as hex", () => {
    expect(rgbaToHex([95, 138, 111, 180])).toBe("#5f8a6f");
  });
});
