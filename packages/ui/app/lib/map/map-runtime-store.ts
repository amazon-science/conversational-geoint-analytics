/**
 * What each mounted map actually renders — facts the layout store cannot hold.
 *
 * The layout store (`viewport-slice.ts`) persists a map's layers and a
 * debounced camera. What the agent needs to know beyond that only
 * exists inside the mounted map: the pixel size, the visible bounds, the live
 * camera, and per layer the loaded feature count, color and title. The map
 * viewport writes those here; `map-state-snapshot.ts` joins both stores into
 * the payload the agent reads.
 *
 * Runtime-only: never persisted, cleared when a map unmounts.
 */

import { create } from "zustand";

/** One layer's rendered facts. */
export interface MapLayerRuntime {
  /** Features loaded for the layer; null while unknown. */
  featureCount: number | null;
  /** Features handed to the renderer (after the extent and heatmap filters); null while unknown. */
  drawnCount: number | null;
  /** The loaded data is a sample: the dataset has more features. */
  truncated: boolean;
  /** Still fetching or decoding, so the count is not final. */
  loading: boolean;
  /** Base color as `#rrggbb`. */
  color: string | null;
  title: string | null;
}

/** One mounted map's view. */
export interface MapViewRuntime {
  width: number;
  height: number;
  longitude: number;
  latitude: number;
  zoom: number;
  /** Visible extent `[minLon, minLat, maxLon, maxLat]`, when sized. */
  bounds: [number, number, number, number] | null;
}

export interface MapRuntime {
  view: MapViewRuntime | null;
  layers: Record<string, MapLayerRuntime>;
}

interface MapRuntimeState {
  maps: Record<string, MapRuntime>;
  /** Mark a map mounted (an entry with no view yet). */
  mountMap: (viewportId: string) => void;
  unmountMap: (viewportId: string) => void;
  setView: (viewportId: string, view: MapViewRuntime) => void;
  setLayer: (viewportId: string, datasetId: string, layer: MapLayerRuntime) => void;
  removeLayer: (viewportId: string, datasetId: string) => void;
}

function sameLayer(a: MapLayerRuntime | undefined, b: MapLayerRuntime): boolean {
  return (
    !!a &&
    a.featureCount === b.featureCount &&
    a.drawnCount === b.drawnCount &&
    a.truncated === b.truncated &&
    a.loading === b.loading &&
    a.color === b.color &&
    a.title === b.title
  );
}

function sameView(a: MapViewRuntime | null, b: MapViewRuntime): boolean {
  return (
    !!a &&
    a.width === b.width &&
    a.height === b.height &&
    a.longitude === b.longitude &&
    a.latitude === b.latitude &&
    a.zoom === b.zoom &&
    (a.bounds ?? []).join() === (b.bounds ?? []).join()
  );
}

export const useMapRuntimeStore = create<MapRuntimeState>((set) => ({
  maps: {},

  mountMap: (viewportId) =>
    set((s) =>
      s.maps[viewportId]
        ? s
        : { maps: { ...s.maps, [viewportId]: { view: null, layers: {} } } },
    ),

  unmountMap: (viewportId) =>
    set((s) => {
      if (!s.maps[viewportId]) return s;
      const maps = { ...s.maps };
      delete maps[viewportId];
      return { maps };
    }),

  setView: (viewportId, view) =>
    set((s) => {
      const prev = s.maps[viewportId] ?? { view: null, layers: {} };
      if (sameView(prev.view, view)) return s;
      return { maps: { ...s.maps, [viewportId]: { ...prev, view } } };
    }),

  setLayer: (viewportId, datasetId, layer) =>
    set((s) => {
      const prev = s.maps[viewportId] ?? { view: null, layers: {} };
      if (sameLayer(prev.layers[datasetId], layer)) return s;
      return {
        maps: {
          ...s.maps,
          [viewportId]: { ...prev, layers: { ...prev.layers, [datasetId]: layer } },
        },
      };
    }),

  removeLayer: (viewportId, datasetId) =>
    set((s) => {
      const prev = s.maps[viewportId];
      if (!prev || !(datasetId in prev.layers)) return s;
      const layers = { ...prev.layers };
      delete layers[datasetId];
      return { maps: { ...s.maps, [viewportId]: { ...prev, layers } } };
    }),
}));
