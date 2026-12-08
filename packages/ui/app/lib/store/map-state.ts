/**
 * Per-map presentation state — pure helpers.
 *
 * Each map viewport owns a versioned `MapViewportStateV1` under its layout
 * node's `state.mapState`. Array order is render order; a layer is shown
 * unless its `visible` is `false`. Only dataset IDs and presentation settings
 * are stored; never rows, GeoJSON, Arrow buffers, or copied object metadata.
 *
 * The per-layer appearance fields are optional, so a layout saved
 * before them is still a valid v1 state. A field with a bad value is dropped
 * (the default applies) rather than failing the whole layer.
 */

import type {
  LayoutNode,
  MapCameraV1,
  MapLayerV1,
  MapViewportStateV1,
} from "@/lib/types/viewport-types";

/** Key under LayoutNode.state where the v1 map state lives. */
export const MAP_STATE_KEY = "mapState";

/** Matches the map's historical initial view (map-viewport INITIAL_VIEW). */
export const DEFAULT_MAP_CAMERA: MapCameraV1 = {
  longitude: 0,
  latitude: 20,
  zoom: 2,
};

export function emptyMapState(): MapViewportStateV1 {
  return {
    schemaVersion: 1,
    layers: [],
    camera: { ...DEFAULT_MAP_CAMERA },
  };
}

function isFiniteNumber(v: unknown): v is number {
  return typeof v === "number" && Number.isFinite(v);
}

function normalizeCamera(raw: unknown): MapCameraV1 | null {
  if (!raw || typeof raw !== "object") return null;
  const c = raw as Record<string, unknown>;
  if (
    !isFiniteNumber(c.longitude) ||
    !isFiniteNumber(c.latitude) ||
    !isFiniteNumber(c.zoom)
  ) {
    return null;
  }
  const camera: MapCameraV1 = {
    longitude: c.longitude,
    latitude: c.latitude,
    zoom: c.zoom,
  };
  if (isFiniteNumber(c.pitch)) camera.pitch = c.pitch;
  if (isFiniteNumber(c.bearing)) camera.bearing = c.bearing;
  return camera;
}

/** Inclusive bounds of a layer's `width` in pixels (mirrors heartwood's MAP_LAYER_WIDTH_RANGE). */
export const MAP_LAYER_WIDTH_RANGE: readonly [number, number] = [1, 20];

const HEX_COLOR = /^#[0-9a-f]{6}$/i;

/** True for a persisted layer color (`#rrggbb`). */
export function isLayerColor(v: unknown): v is string {
  return typeof v === "string" && HEX_COLOR.test(v);
}

/** True for a persisted layer opacity (0..1). */
export function isLayerOpacity(v: unknown): v is number {
  return isFiniteNumber(v) && v >= 0 && v <= 1;
}

/** True for a persisted layer width (pixels, within MAP_LAYER_WIDTH_RANGE). */
export function isLayerWidth(v: unknown): v is number {
  return (
    isFiniteNumber(v) && v >= MAP_LAYER_WIDTH_RANGE[0] && v <= MAP_LAYER_WIDTH_RANGE[1]
  );
}

/** The optional appearance fields of a layer that hold valid values. */
function validAppearance(e: Record<string, unknown>): Omit<MapLayerV1, "datasetId" | "style"> {
  const out: Omit<MapLayerV1, "datasetId" | "style"> = {};
  if (typeof e.visible === "boolean") out.visible = e.visible;
  if (isLayerColor(e.color)) out.color = e.color.toLowerCase();
  if (isLayerOpacity(e.opacity)) out.opacity = e.opacity;
  if (isLayerWidth(e.width)) out.width = e.width;
  if (typeof e.labelField === "string" && e.labelField) out.labelField = e.labelField;
  return out;
}

/** True when every optional field present on the layer has a valid value. */
function hasValidAppearance(e: Record<string, unknown>): boolean {
  return (
    (e.visible === undefined || typeof e.visible === "boolean") &&
    (e.color === undefined || isLayerColor(e.color)) &&
    (e.opacity === undefined || isLayerOpacity(e.opacity)) &&
    (e.width === undefined || isLayerWidth(e.width)) &&
    (e.labelField === undefined || (typeof e.labelField === "string" && e.labelField !== ""))
  );
}

/** True unless the layer is explicitly hidden. */
export function isLayerVisible(layer: MapLayerV1): boolean {
  return layer.visible !== false;
}

function normalizeLayers(raw: unknown): MapLayerV1[] {
  if (!Array.isArray(raw)) return [];
  const seen = new Set<string>();
  const layers: MapLayerV1[] = [];
  for (const entry of raw) {
    if (!entry || typeof entry !== "object") continue;
    const e = entry as Record<string, unknown>;
    const datasetId = typeof e.datasetId === "string" ? e.datasetId : "";
    if (!datasetId || seen.has(datasetId)) continue;
    seen.add(datasetId);
    layers.push({
      datasetId,
      style: typeof e.style === "string" && e.style ? e.style : "points",
      ...validAppearance(e),
    });
  }
  return layers;
}

/** True when the object already is a valid v1 map state (returned as-is). */
function isValidV1(raw: unknown): raw is MapViewportStateV1 {
  if (!raw || typeof raw !== "object") return false;
  const s = raw as Record<string, unknown>;
  if (s.schemaVersion !== 1) return false;
  if (!Array.isArray(s.layers)) return false;
  if (
    !s.layers.every(
      (l: unknown) =>
        !!l &&
        typeof l === "object" &&
        typeof (l as MapLayerV1).datasetId === "string" &&
        (l as MapLayerV1).datasetId !== "" &&
        typeof (l as MapLayerV1).style === "string" &&
        hasValidAppearance(l as Record<string, unknown>),
    )
  ) {
    return false;
  }
  return normalizeCamera(s.camera) !== null;
}

/**
 * Read the normalized v1 map state from a viewport node's raw state record.
 *
 * - Valid v1 state is returned by reference (so camera-only writes do not
 *   churn layer identity for React memoization).
 * - Legacy node `state.mapView` ({ longitude, latitude, zoom }) is
 *   normalized into the v1 camera field.
 * - Anything else yields an empty default state.
 */
export function readMapStateFromRecord(
  state: Record<string, unknown> | undefined,
): MapViewportStateV1 {
  const raw = state?.[MAP_STATE_KEY];
  if (isValidV1(raw)) return raw;

  const result = emptyMapState();
  if (raw && typeof raw === "object") {
    // Partially valid v1 payload — salvage what we can.
    const r = raw as Record<string, unknown>;
    result.layers = normalizeLayers(r.layers);
    const camera = normalizeCamera(r.camera);
    if (camera) result.camera = camera;
    return result;
  }

  // Legacy camera persisted directly on the node as `mapView`.
  const legacyCamera = normalizeCamera(state?.mapView);
  if (legacyCamera) result.camera = legacyCamera;
  return result;
}

/** Read the normalized v1 map state from a layout node. */
export function readMapState(node: LayoutNode | null | undefined): MapViewportStateV1 {
  if (!node || node.type !== "viewport") return emptyMapState();
  return readMapStateFromRecord(node.state);
}

/** True when any map node in the layout carries valid v1 state. */
export function anyMapHasV1State(root: LayoutNode): boolean {
  return collectMapNodes(root).some(
    (node) => isValidV1(node.state?.[MAP_STATE_KEY]),
  );
}

/** All map viewport nodes in layout (depth-first, left-to-right) order. */
export function collectMapNodes(
  root: LayoutNode,
): Extract<LayoutNode, { type: "viewport" }>[] {
  if (root.type === "viewport") {
    return root.viewport === "map" ? [root] : [];
  }
  return [...collectMapNodes(root.children[0]), ...collectMapNodes(root.children[1])];
}

/** Union of dataset IDs bound to any map viewport (chat chips source). */
export function unionMapDatasetIds(root: LayoutNode): string[] {
  const ids: string[] = [];
  const seen = new Set<string>();
  for (const node of collectMapNodes(root)) {
    for (const layer of readMapState(node).layers) {
      if (!seen.has(layer.datasetId)) {
        seen.add(layer.datasetId);
        ids.push(layer.datasetId);
      }
    }
  }
  return ids;
}
