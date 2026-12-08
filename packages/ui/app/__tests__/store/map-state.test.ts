/**
 * Tests for lib/store/map-state.ts (#492) — pure per-map presentation
 * state helpers: normalization, legacy `mapView` migration, layout scans.
 */

import {
  MAP_STATE_KEY,
  DEFAULT_MAP_CAMERA,
  emptyMapState,
  readMapState,
  readMapStateFromRecord,
  collectMapNodes,
  unionMapDatasetIds,
  anyMapHasV1State,
} from "@/lib/store/map-state";
import type { LayoutNode, MapViewportStateV1 } from "@/lib/types/viewport-types";

function mapNode(
  id: string,
  state?: Record<string, unknown>,
): LayoutNode {
  return { type: "viewport", id, viewport: "map", state };
}

function v1(partial?: Partial<MapViewportStateV1>): MapViewportStateV1 {
  return {
    schemaVersion: 1,
    layers: [{ datasetId: "ds-1", style: "points" }],
    camera: { longitude: 10, latitude: 20, zoom: 5 },
    ...partial,
  };
}

describe("readMapState", () => {
  it("returns valid v1 state by reference", () => {
    const state = v1();
    const node = mapNode("m1", { [MAP_STATE_KEY]: state });
    expect(readMapState(node)).toBe(state);
  });

  it("returns empty defaults for a node without state", () => {
    expect(readMapState(mapNode("m1"))).toEqual(emptyMapState());
    expect(emptyMapState().camera).toEqual(DEFAULT_MAP_CAMERA);
  });

  it("returns empty defaults for null/split nodes", () => {
    expect(readMapState(null)).toEqual(emptyMapState());
    const split: LayoutNode = {
      type: "split",
      id: "s",
      direction: "horizontal",
      ratio: 0.5,
      children: [mapNode("a"), mapNode("b")],
    };
    expect(readMapState(split)).toEqual(emptyMapState());
  });

  it("normalizes legacy node mapView into the v1 camera field", () => {
    const node = mapNode("m1", {
      mapView: { longitude: -122.4, latitude: 37.8, zoom: 11 },
    });
    const result = readMapState(node);
    expect(result.schemaVersion).toBe(1);
    expect(result.layers).toEqual([]);
    expect(result.camera).toEqual({ longitude: -122.4, latitude: 37.8, zoom: 11 });
  });

  it("ignores a malformed legacy mapView", () => {
    const node = mapNode("m1", { mapView: { longitude: "x", latitude: 1 } });
    expect(readMapState(node).camera).toEqual(DEFAULT_MAP_CAMERA);
  });

  it("salvages layers and camera from a partially valid v1 payload", () => {
    const node = mapNode("m1", {
      [MAP_STATE_KEY]: {
        schemaVersion: 999, // unknown version — salvage fields defensively
        layers: [
          { datasetId: "ds-1", style: "heatmap" },
          { datasetId: "", style: "points" }, // dropped: empty id
          { datasetId: "ds-1", style: "points" }, // dropped: duplicate
          "junk", // dropped: not an object
          { datasetId: "ds-2" }, // style defaults to points
        ],
        camera: { longitude: 1, latitude: 2, zoom: 3, pitch: 30 },
      },
    });
    const result = readMapState(node);
    expect(result.layers).toEqual([
      { datasetId: "ds-1", style: "heatmap" },
      { datasetId: "ds-2", style: "points" },
    ]);
    expect(result.camera).toEqual({ longitude: 1, latitude: 2, zoom: 3, pitch: 30 });
  });

  it("rejects v1 payloads with non-finite camera values", () => {
    const node = mapNode("m1", {
      [MAP_STATE_KEY]: v1({ camera: { longitude: NaN, latitude: 0, zoom: 2 } }),
    });
    expect(readMapState(node).camera).toEqual(DEFAULT_MAP_CAMERA);
  });

  it("readMapStateFromRecord matches readMapState for viewport nodes", () => {
    const state = { [MAP_STATE_KEY]: v1() };
    expect(readMapStateFromRecord(state)).toBe(state[MAP_STATE_KEY]);
    expect(readMapStateFromRecord(undefined)).toEqual(emptyMapState());
  });
});

describe("layout scans", () => {
  const layout: LayoutNode = {
    type: "split",
    id: "root",
    direction: "horizontal",
    ratio: 0.5,
    children: [
      mapNode("m1", {
        [MAP_STATE_KEY]: v1({
          layers: [
            { datasetId: "ds-1", style: "points" },
            { datasetId: "ds-2", style: "heatmap" },
          ],
        }),
      }),
      {
        type: "split",
        id: "right",
        direction: "vertical",
        ratio: 0.5,
        children: [
          { type: "viewport", id: "chat", viewport: "chat" },
          mapNode("m2", {
            [MAP_STATE_KEY]: v1({
              layers: [
                { datasetId: "ds-2", style: "points" },
                { datasetId: "ds-3", style: "points" },
              ],
            }),
          }),
        ],
      },
    ],
  };

  it("collectMapNodes returns maps in layout order", () => {
    expect(collectMapNodes(layout).map((n) => n.id)).toEqual(["m1", "m2"]);
  });

  it("unionMapDatasetIds unions dataset IDs without duplicates", () => {
    expect(unionMapDatasetIds(layout)).toEqual(["ds-1", "ds-2", "ds-3"]);
  });

  it("unionMapDatasetIds is empty without maps or layers", () => {
    expect(
      unionMapDatasetIds({ type: "viewport", id: "c", viewport: "chat" }),
    ).toEqual([]);
    expect(unionMapDatasetIds(mapNode("m1"))).toEqual([]);
  });

  it("anyMapHasV1State detects valid v1 state only", () => {
    expect(anyMapHasV1State(layout)).toBe(true);
    expect(anyMapHasV1State(mapNode("bare"))).toBe(false);
    expect(
      anyMapHasV1State(
        mapNode("legacy", { mapView: { longitude: 0, latitude: 0, zoom: 1 } }),
      ),
    ).toBe(false);
  });
});
