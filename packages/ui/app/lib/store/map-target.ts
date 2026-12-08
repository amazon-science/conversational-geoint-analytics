/**
 * Target-map mutation facade.
 *
 * Explorer "show on map", plugin operators, and agent UI actions do not
 * carry a map viewport ID. They all resolve ONE deterministic target map
 * (active map → first map in layout order) via `resolveTargetMapId` and
 * address the mutation to it: layer changes write that map's per-viewport
 * state, camera moves emit a one-shot command naming it. Resolution happens
 * HERE, once, so no mounted map re-derives whether a command is for it.
 * Map-local controls (the layers panel inside a map viewport) never use this
 * module — they pass their own viewport ID to the store helpers directly.
 */

import {
  useViewportStore,
  resolveTargetMapId,
  findNode,
  type MapLayerPatch,
} from "@/lib/store/viewport-slice";
import { readMapState } from "@/lib/store/map-state";
import { useSelectionStore } from "@/lib/store/selection-slice";

/** Add a dataset layer to the resolved target map. No-op when no map exists. */
export function showDatasetOnTargetMap(datasetId: string, style?: string): void {
  const targetId = resolveTargetMapId();
  if (!targetId) return;
  useViewportStore.getState().addMapLayer(targetId, datasetId, style);
}

/** Remove a dataset layer from the resolved target map. */
export function hideDatasetFromTargetMap(datasetId: string): void {
  const targetId = resolveTargetMapId();
  if (!targetId) return;
  useViewportStore.getState().removeMapLayer(targetId, datasetId);
}

/** Replace the resolved target map's layer set, preserving existing styles. */
export function setTargetMapDatasets(datasetIds: string[]): void {
  const state = useViewportStore.getState();
  const targetId = resolveTargetMapId(state);
  if (!targetId) return;
  const prev = readMapState(findNode(state.layout, targetId)).layers;
  const styleOf = (id: string) =>
    prev.find((l) => l.datasetId === id)?.style ?? "points";
  state.setMapLayers(
    targetId,
    datasetIds.map((datasetId) => ({ datasetId, style: styleOf(datasetId) })),
  );
}

/**
 * Set a dataset's render style on the resolved target map. Adds the layer
 * when not yet present (legacy `setDatasetLayerStyle` allowed styling
 * before visibility).
 */
export function setLayerStyleOnTargetMap(datasetId: string, style: string): void {
  const state = useViewportStore.getState();
  const targetId = resolveTargetMapId(state);
  if (!targetId) return;
  const layers = readMapState(findNode(state.layout, targetId)).layers;
  if (layers.some((l) => l.datasetId === datasetId)) {
    state.setMapLayerStyle(targetId, datasetId, style);
  } else {
    state.addMapLayer(targetId, datasetId, style);
  }
}

/**
 * Patch a dataset layer's style and appearance on the resolved target map,
 * adding the layer first (as points) when it is not there yet — the same
 * "style before show" allowance as `setLayerStyleOnTargetMap`.
 */
export function updateLayerOnTargetMap(datasetId: string, patch: MapLayerPatch): void {
  const state = useViewportStore.getState();
  const targetId = resolveTargetMapId(state);
  if (!targetId) return;
  const layers = readMapState(findNode(state.layout, targetId)).layers;
  if (!layers.some((l) => l.datasetId === datasetId)) {
    state.addMapLayer(targetId, datasetId, patch.style);
  }
  useViewportStore.getState().updateMapLayer(targetId, datasetId, patch);
}

/** Hide or re-show a dataset layer on the resolved target map. */
export function setTargetMapLayerVisible(datasetId: string, visible: boolean): void {
  const targetId = resolveTargetMapId();
  if (!targetId) return;
  useViewportStore.getState().setMapLayerVisible(targetId, datasetId, visible);
}

/**
 * Show only this dataset's layer on the resolved target map; hide the rest.
 * Adds the layer first when it is not there yet, so the action always ends
 * with the named dataset visible.
 */
export function soloTargetMapLayer(datasetId: string): void {
  const state = useViewportStore.getState();
  const targetId = resolveTargetMapId(state);
  if (!targetId) return;
  state.addMapLayer(targetId, datasetId);
  useViewportStore.getState().soloMapLayer(targetId, datasetId);
}

/** Remove every layer from the resolved target map, except `keepDatasetId`. */
export function clearTargetMapLayers(keepDatasetId?: string): void {
  const targetId = resolveTargetMapId();
  if (!targetId) return;
  useViewportStore.getState().clearMapLayers(targetId, keepDatasetId);
}

/** Reorder layers on the resolved target map (legacy index-based API). */
export function reorderTargetMapLayer(fromIndex: number, toIndex: number): void {
  const targetId = resolveTargetMapId();
  if (!targetId) return;
  useViewportStore.getState().reorderMapLayer(targetId, fromIndex, toIndex);
}

/** Default camera-move duration for an agent-driven fly-to, in ms. */
const FLY_DURATION_MS = 1500;

/**
 * Move the resolved target map's camera. No-op when no map exists.
 *
 * The camera lands as a one-shot command naming that map, so exactly one map
 * moves however many are open — and no map has to re-resolve the target itself.
 */
export function flyTargetMapTo(camera: {
  longitude: number;
  latitude: number;
  zoom: number;
  transitionDuration?: number;
  bounds?: [[number, number], [number, number]];
}): void {
  const targetId = resolveTargetMapId();
  if (!targetId) return;
  useSelectionStore.getState().setMapView({
    viewportId: targetId,
    longitude: camera.longitude,
    latitude: camera.latitude,
    zoom: camera.zoom,
    transitionDuration: camera.transitionDuration ?? FLY_DURATION_MS,
    bounds: camera.bounds,
  });
}

/**
 * Frame the resolved target map on the data it is showing.
 *
 * Only the map knows its layers' bounds, so this sends the zoom-0 sentinel it
 * reads as "fit" (hooks/use-map-navigation.ts) and it defers until bounds load.
 */
export function fitTargetMapToData(): void {
  flyTargetMapTo({ longitude: 0, latitude: 0, zoom: 0 });
}

/**
 * Frame the resolved target map on an explicit geographic extent.
 *
 * `bbox` is `[minLon, minLat, maxLon, maxLat]` (the platform convention).
 * Delegates to `flyTargetMapTo` so target resolution, the zoom-0 fit sentinel,
 * and the camera transition default all stay in one place.
 */
export function fitTargetMapBounds(
  bbox: [number, number, number, number],
): void {
  const [minLon, minLat, maxLon, maxLat] = bbox;
  flyTargetMapTo({
    longitude: 0,
    latitude: 0,
    zoom: 0,
    bounds: [
      [minLon, minLat],
      [maxLon, maxLat],
    ],
  });
}

/** Dataset IDs currently visible on the resolved target map. */
export function targetMapDatasetIds(): string[] {
  const state = useViewportStore.getState();
  const targetId = resolveTargetMapId(state);
  if (!targetId) return [];
  return readMapState(findNode(state.layout, targetId)).layers.map(
    (l) => l.datasetId,
  );
}
