import { create } from "zustand";
import type {
  LayoutNode,
  ViewportType,
  SplitDirection,
  MapCameraV1,
  MapLayerV1,
} from "@/lib/types/viewport-types";
import { PRESET_LAYOUTS } from "@/lib/types/viewport-types";
import {
  MAP_STATE_KEY,
  anyMapHasV1State,
  collectMapNodes,
  readMapState,
} from "@/lib/store/map-state";
import { useCapabilityStore } from "@/lib/store/capability-slice";
import { useSelectionStore } from "@/lib/store/selection-slice";

let nextId = 0;
function uid(): string {
  return `vp-${Date.now().toString(36)}-${(nextId++).toString(36)}`;
}

// A layout persists server-side and in localStorage, so a pane saved under a
// viewport type this release renamed would hydrate into "not available" with no
// way for the user to recover it. Map those forward on the way in. Safe to drop
// an entry once no stored layout can still hold it.
const RETIRED_VIEWPORT_TYPES: Record<string, ViewportType> = {
  seads: "capabilities",
};

function migrateRetiredViewports(node: LayoutNode): LayoutNode {
  if (node.type === "viewport") {
    const replacement = RETIRED_VIEWPORT_TYPES[node.viewport];
    return replacement ? { ...node, viewport: replacement } : node;
  }
  return {
    ...node,
    children: [
      migrateRetiredViewports(node.children[0]),
      migrateRetiredViewports(node.children[1]),
    ],
  };
}

export function findNode(
  root: LayoutNode,
  id: string,
): LayoutNode | null {
  if (root.id === id) return root;
  if (root.type === "split") {
    return findNode(root.children[0], id) || findNode(root.children[1], id);
  }
  return null;
}

export function findViewportByType(
  root: LayoutNode,
  viewportType: ViewportType,
): LayoutNode | null {
  if (root.type === "viewport" && root.viewport === viewportType) return root;
  if (root.type === "split") {
    return findViewportByType(root.children[0], viewportType) || findViewportByType(root.children[1], viewportType);
  }
  return null;
}

function replaceNode(
  root: LayoutNode,
  id: string,
  replacement: LayoutNode,
): LayoutNode {
  if (root.id === id) return replacement;
  if (root.type === "split") {
    return {
      ...root,
      children: [
        replaceNode(root.children[0], id, replacement),
        replaceNode(root.children[1], id, replacement),
      ],
    };
  }
  return root;
}

function areSiblings(
  root: LayoutNode,
  id1: string,
  id2: string,
): boolean {
  if (root.type === "split") {
    if (
      (root.children[0].id === id1 && root.children[1].id === id2) ||
      (root.children[0].id === id2 && root.children[1].id === id1)
    ) {
      return true;
    }
    return (
      areSiblings(root.children[0], id1, id2) ||
      areSiblings(root.children[1], id1, id2)
    );
  }
  return false;
}

function removeNode(
  root: LayoutNode,
  id: string,
): LayoutNode | null {
  if (root.id === id) return null;
  if (root.type === "split") {
    if (root.children[0].id === id) return root.children[1];
    if (root.children[1].id === id) return root.children[0];
    const left = removeNode(root.children[0], id);
    const right = removeNode(root.children[1], id);
    if (left === null) return root.children[1];
    if (right === null) return root.children[0];
    return { ...root, children: [left, right] };
  }
  return root;
}

export interface FloatingViewportState {
  type: ViewportType;
  state?: Record<string, unknown>;
}

/**
 * The viewport id a popped-out pane renders under.
 *
 * A floating pane is NOT a node in the layout tree, so this id resolves nowhere
 * via `findNode`. `setViewportState` special-cases it (see below) — without
 * that, every state write from a popped-out pane is a silent no-op and its
 * chatId/objectId is frozen at pop-out time.
 */
export const FLOATING_VIEWPORT_ID = "floating";

/**
 * Apply an updater to one map node's persisted MapViewportStateV1.
 * Returns the new layout, or null when nothing changed.
 */
function updateMapNodeState(
  layout: LayoutNode,
  viewportId: string,
  updater: (prev: ReturnType<typeof readMapState>) => {
    layers?: MapLayerV1[];
    camera?: MapCameraV1;
  } | null,
): LayoutNode | null {
  const node = findNode(layout, viewportId);
  if (!node || node.type !== "viewport" || node.viewport !== "map") return null;
  const prev = readMapState(node);
  const patch = updater(prev);
  if (!patch) return null;
  const next = {
    schemaVersion: 1 as const,
    layers: patch.layers ?? prev.layers,
    camera: patch.camera ?? prev.camera,
  };
  return replaceNode(layout, viewportId, {
    ...node,
    state: { ...node.state, [MAP_STATE_KEY]: next },
  });
}

/** Capability guard shared with the legacy selection-slice behavior:
 * reject only when the object is known to be non-spatial. */
function isKnownNonSpatial(datasetId: string): boolean {
  const cap = useCapabilityStore.getState().capabilities[datasetId];
  return !!cap && !cap.isSpatial;
}

function isValidCamera(camera: MapCameraV1): boolean {
  return (
    Number.isFinite(camera.longitude) &&
    Number.isFinite(camera.latitude) &&
    Number.isFinite(camera.zoom)
  );
}

interface ViewportState {
  layout: LayoutNode;
  // False from workspace entry until the persisted layout resolves. While
  // false, the layout is a provisional default: it must not be rendered as
  // the workspace's layout and must never be saved — a save in this window
  // would poison the workspace's persisted state with the default (or the
  // previous workspace's) tree.
  layoutHydrated: boolean;
  activeViewportId: string | null;
  maximizedViewportId: string | null;
  floatingViewport: FloatingViewportState | null;

  setLayout: (layout: LayoutNode) => void;
  beginLayoutHydration: () => void;
  completeLayoutHydration: (layout: LayoutNode) => void;
  setActiveViewport: (id: string | null) => void;
  splitViewport: (id: string, direction: SplitDirection) => void;
  splitViewportAs: (id: string, direction: SplitDirection, viewportType: ViewportType, viewportState?: Record<string, unknown>) => void;
  closeViewport: (id: string) => void;
  mergeViewport: (sourceId: string, targetId: string) => void;
  resizeSplit: (id: string, ratio: number) => void;
  setViewportType: (id: string, type: ViewportType) => void;
  setViewportState: (id: string, partial: Record<string, unknown>) => void;
  setViewportStateByType: (viewportType: ViewportType, state: Record<string, unknown>) => void;
  loadPreset: (name: string) => void;
  maximizeViewport: (id: string) => void;
  unmaximizeViewport: () => void;
  popOutViewport: (type: ViewportType, state?: Record<string, unknown>) => void;
  closeFloatingViewport: () => void;

  // Per-map presentation state
  addMapLayer: (viewportId: string, datasetId: string, style?: string) => void;
  removeMapLayer: (viewportId: string, datasetId: string) => void;
  reorderMapLayer: (viewportId: string, fromIndex: number, toIndex: number) => void;
  setMapLayerStyle: (viewportId: string, datasetId: string, style: string) => void;
  setMapLayers: (viewportId: string, layers: MapLayerV1[]) => void;
  /** Patch one layer's presentation; a `null` value resets that field to its default. */
  updateMapLayer: (viewportId: string, datasetId: string, patch: MapLayerPatch) => void;
  setMapLayerVisible: (viewportId: string, datasetId: string, visible: boolean) => void;
  /** Show only this layer; hide every other one (none are removed). */
  soloMapLayer: (viewportId: string, datasetId: string) => void;
  /** Remove every layer, or every layer except `keepDatasetId` (which is shown). */
  clearMapLayers: (viewportId: string, keepDatasetId?: string) => void;
  setMapCamera: (viewportId: string, camera: MapCameraV1) => void;
}

/** A change to one layer's presentation: a value sets it, `null` resets it. */
export interface MapLayerPatch {
  style?: string;
  visible?: boolean | null;
  color?: string | null;
  opacity?: number | null;
  width?: number | null;
  labelField?: string | null;
}

const PATCHABLE_LAYER_KEYS = [
  "style",
  "visible",
  "color",
  "opacity",
  "width",
  "labelField",
] as const;

/**
 * Apply a patch to a layer. Defaults are stored as absent keys (`visible`
 * true is stored as no key), so an untouched layer keeps the shape it had before the appearance fields existed.
 * Returns the same object when nothing changes.
 */
export function applyMapLayerPatch(layer: MapLayerV1, patch: MapLayerPatch): MapLayerV1 {
  const next: Record<string, unknown> = { ...layer };
  for (const key of PATCHABLE_LAYER_KEYS) {
    if (!(key in patch)) continue;
    const value = patch[key];
    const isDefault =
      value === null ||
      value === undefined ||
      (key === "visible" && value === true) ||
      (key === "labelField" && value === "") ||
      (key === "color" && value === "");
    if (key === "style") {
      if (typeof value === "string" && value) next.style = value;
    } else if (isDefault) {
      delete next[key];
    } else {
      next[key] = value;
    }
  }
  const changed =
    Object.keys(next).length !== Object.keys(layer).length ||
    Object.entries(next).some(([k, v]) => (layer as unknown as Record<string, unknown>)[k] !== v);
  return changed ? (next as unknown as MapLayerV1) : layer;
}

const DEFAULT_LAYOUT: LayoutNode = {
  type: "viewport",
  id: "default",
  viewport: "chat",
};

export const useViewportStore = create<ViewportState>((set, get) => ({
  layout: DEFAULT_LAYOUT,
  layoutHydrated: false,
  activeViewportId: null,
  maximizedViewportId: null,
  floatingViewport: null,

  setLayout: (layout) => set({ layout }),

  beginLayoutHydration: () =>
    set({
      layout: DEFAULT_LAYOUT,
      layoutHydrated: false,
      activeViewportId: null,
      maximizedViewportId: null,
      floatingViewport: null,
    }),

  completeLayoutHydration: (layout) => {
    const migrated = migrateRetiredViewports(layout);
    // Focus is not persisted but the Explorer's open dataset is. Restore it
    // with the layout, as initial state, so the Timeline keeps its dataset
    // after a reload and no Explorer reads it as a focus change.
    const explorer = findViewportByType(migrated, "explorer");
    const restored = explorer?.type === "viewport" ? explorer.state?.objectId : undefined;
    if (typeof restored === "string" && !useSelectionStore.getState().focus) {
      useSelectionStore.getState().setFocus({ kind: "dataset", datasetId: restored });
    }
    set({ layout: migrated, layoutHydrated: true });
  },

  setActiveViewport: (id) => set({ activeViewportId: id }),

  splitViewport: (id, direction) =>
    set((state) => {
      const node = findNode(state.layout, id);
      if (!node || node.type !== "viewport") return state;

      const newSplit: LayoutNode = {
        type: "split",
        id: uid(),
        direction,
        ratio: 0.5,
        children: [
          node,
          {
            type: "viewport",
            id: uid(),
            viewport: node.viewport,
          },
        ],
      };

      return { layout: replaceNode(state.layout, id, newSplit) };
    }),

  splitViewportAs: (id, direction, viewportType, viewportState) =>
    set((state) => {
      const node = findNode(state.layout, id);
      if (!node || node.type !== "viewport") return state;

      const newSplit: LayoutNode = {
        type: "split",
        id: uid(),
        direction,
        ratio: 0.5,
        children: [
          node,
          {
            type: "viewport",
            id: uid(),
            viewport: viewportType,
            state: viewportState,
          },
        ],
      };

      return { layout: replaceNode(state.layout, id, newSplit) };
    }),

  closeViewport: (id) =>
    set((state) => {
      const result = removeNode(state.layout, id);
      if (!result) return state;
      return {
        layout: result,
        activeViewportId:
          state.activeViewportId === id ? null : state.activeViewportId,
      };
    }),

  mergeViewport: (sourceId, targetId) =>
    set((state) => {
      if (!areSiblings(state.layout, sourceId, targetId)) return state;
      const result = removeNode(state.layout, sourceId);
      if (!result) return state;
      return {
        layout: result,
        activeViewportId: targetId,
      };
    }),

  resizeSplit: (id, ratio) =>
    set((state) => {
      const clamped = Math.max(0.1, Math.min(0.9, ratio));
      const node = findNode(state.layout, id);
      if (!node || node.type !== "split") return state;
      return {
        layout: replaceNode(state.layout, id, { ...node, ratio: clamped }),
      };
    }),

  setViewportType: (id, type) =>
    set((state) => {
      const node = findNode(state.layout, id);
      if (!node || node.type !== "viewport") return state;
      if (node.viewport === type) return state;
      // State is type-scoped (explorer's objectId, chat's chatId, …).
      // Carrying it across a type switch makes the new viewport interpret
      // a foreign id — e.g. an explorer dataset objectId arriving in the
      // artifacts viewport gets injected as a fake markdown artifact.
      return {
        layout: replaceNode(state.layout, id, {
          ...node,
          viewport: type,
          state: undefined,
        }),
      };
    }),

  setViewportState: (id, partial) =>
    set((s) => {
      // The popped-out pane lives beside the layout tree, so its state has to be
      // written where it actually lives. Resolving it through findNode found
      // nothing and dropped the write, which left a popped-out chat's
      // conversation unrecorded (artifacts stamped untagged, artifacts pane
      // saying "select a chat" while that chat streamed).
      if (id === FLOATING_VIEWPORT_ID) {
        if (!s.floatingViewport) return s;
        return {
          floatingViewport: {
            ...s.floatingViewport,
            state: { ...s.floatingViewport.state, ...partial },
          },
        };
      }
      const node = findNode(s.layout, id);
      if (!node || node.type !== "viewport") return s;
      return {
        layout: replaceNode(s.layout, id, {
          ...node,
          state: { ...node.state, ...partial },
        }),
      };
    }),

  setViewportStateByType: (viewportType, newState) =>
    set((state) => {
      const node = findViewportByType(state.layout, viewportType);
      if (!node || node.type !== "viewport") return state;
      return {
        layout: replaceNode(state.layout, node.id, { ...node, state: { ...node.state, ...newState } }),
      };
    }),

  loadPreset: (name) => {
    const preset = PRESET_LAYOUTS[name];
    if (preset) {
      set({
        layout: JSON.parse(JSON.stringify(preset)),
        activeViewportId: null,
        maximizedViewportId: null,
      });
    }
  },

  maximizeViewport: (id) => set({ maximizedViewportId: id, activeViewportId: id }),
  unmaximizeViewport: () => set({ maximizedViewportId: null }),

  popOutViewport: (type, state) => set({ floatingViewport: { type, state } }),
  closeFloatingViewport: () => set({ floatingViewport: null }),

  // Per-map presentation state

  addMapLayer: (viewportId, datasetId, style = "points") =>
    set((s) => {
      if (!datasetId || isKnownNonSpatial(datasetId)) return s;
      const layout = updateMapNodeState(s.layout, viewportId, (prev) => {
        const idx = prev.layers.findIndex((l) => l.datasetId === datasetId);
        if (idx === -1) return { layers: [...prev.layers, { datasetId, style }] };
        // Showing a layer that is already there but hidden re-shows it.
        if (prev.layers[idx].visible !== false) return null;
        const layers = [...prev.layers];
        layers[idx] = applyMapLayerPatch(layers[idx], { visible: true });
        return { layers };
      });
      return layout ? { layout } : s;
    }),

  removeMapLayer: (viewportId, datasetId) =>
    set((s) => {
      const layout = updateMapNodeState(s.layout, viewportId, (prev) => {
        if (!prev.layers.some((l) => l.datasetId === datasetId)) return null;
        return { layers: prev.layers.filter((l) => l.datasetId !== datasetId) };
      });
      return layout ? { layout } : s;
    }),

  reorderMapLayer: (viewportId, fromIndex, toIndex) =>
    set((s) => {
      const layout = updateMapNodeState(s.layout, viewportId, (prev) => {
        if (
          fromIndex < 0 ||
          fromIndex >= prev.layers.length ||
          toIndex < 0 ||
          toIndex >= prev.layers.length ||
          fromIndex === toIndex
        ) {
          return null;
        }
        const layers = [...prev.layers];
        const [moved] = layers.splice(fromIndex, 1);
        layers.splice(toIndex, 0, moved);
        return { layers };
      });
      return layout ? { layout } : s;
    }),

  setMapLayerStyle: (viewportId, datasetId, style) =>
    set((s) => {
      if (!datasetId || isKnownNonSpatial(datasetId)) return s;
      const layout = updateMapNodeState(s.layout, viewportId, (prev) => {
        const idx = prev.layers.findIndex((l) => l.datasetId === datasetId);
        if (idx === -1 || prev.layers[idx].style === style) return null;
        const layers = [...prev.layers];
        layers[idx] = { ...layers[idx], style };
        return { layers };
      });
      return layout ? { layout } : s;
    }),

  updateMapLayer: (viewportId, datasetId, patch) =>
    set((s) => {
      const layout = updateMapNodeState(s.layout, viewportId, (prev) => {
        const idx = prev.layers.findIndex((l) => l.datasetId === datasetId);
        if (idx === -1) return null;
        const updated = applyMapLayerPatch(prev.layers[idx], patch);
        if (updated === prev.layers[idx]) return null;
        const layers = [...prev.layers];
        layers[idx] = updated;
        return { layers };
      });
      return layout ? { layout } : s;
    }),

  setMapLayerVisible: (viewportId, datasetId, visible) =>
    get().updateMapLayer(viewportId, datasetId, { visible }),

  soloMapLayer: (viewportId, datasetId) =>
    set((s) => {
      const layout = updateMapNodeState(s.layout, viewportId, (prev) => {
        if (!prev.layers.some((l) => l.datasetId === datasetId)) return null;
        const layers = prev.layers.map((l) =>
          applyMapLayerPatch(l, { visible: l.datasetId === datasetId }),
        );
        if (layers.every((l, i) => l === prev.layers[i])) return null;
        return { layers };
      });
      return layout ? { layout } : s;
    }),

  clearMapLayers: (viewportId, keepDatasetId) =>
    set((s) => {
      const layout = updateMapNodeState(s.layout, viewportId, (prev) => {
        // The kept layer is the one the user (or agent) wants to see: show it.
        const layers = prev.layers
          .filter((l) => l.datasetId === keepDatasetId)
          .map((l) => applyMapLayerPatch(l, { visible: true }));
        if (layers.length === prev.layers.length && layers.every((l, i) => l === prev.layers[i])) {
          return null;
        }
        return { layers };
      });
      return layout ? { layout } : s;
    }),

  setMapLayers: (viewportId, layers) =>
    set((s) => {
      // Collapse to one layer per datasetId (first wins) so this wholesale
      // replace can't break the one-layer-per-dataset invariant that
      // addMapLayer and normalizeLayers enforce — callers build this list
      // from id lists that may repeat a dataset (e.g. same-named datasets).
      const seen = new Set<string>();
      const filtered = layers.filter(
        (l) =>
          l.datasetId &&
          !isKnownNonSpatial(l.datasetId) &&
          !seen.has(l.datasetId) &&
          (seen.add(l.datasetId), true),
      );
      const layout = updateMapNodeState(s.layout, viewportId, () => ({
        layers: filtered,
      }));
      return layout ? { layout } : s;
    }),

  setMapCamera: (viewportId, camera) =>
    set((s) => {
      if (!isValidCamera(camera)) return s;
      const layout = updateMapNodeState(s.layout, viewportId, (prev) => {
        const p = prev.camera;
        // pitch/bearing are optional and default to 0; deck.gl always reports
        // them, so an absent value must compare equal to an explicit 0 or an
        // untouched map persists a "changed" camera on mount.
        if (
          p.longitude === camera.longitude &&
          p.latitude === camera.latitude &&
          p.zoom === camera.zoom &&
          (p.pitch ?? 0) === (camera.pitch ?? 0) &&
          (p.bearing ?? 0) === (camera.bearing ?? 0)
        ) {
          return null;
        }
        return { camera };
      });
      return layout ? { layout } : s;
    }),
}));

// Target-map resolution

/**
 * Resolve the map viewport that callers without an explicit map ID
 * (Explorer "show on map", plugin operators, agent UI actions) should
 * mutate. Deterministic rule:
 *
 *   1. the active viewport, when it is a map;
 *   2. otherwise the first map in layout order;
 *   3. otherwise null — a map is created only via `ensure_viewport`
 *      (see `resolveOrCreateTargetMapId`), never as a silent side effect.
 */
export function resolveTargetMapId(
  state: Pick<ViewportState, "layout" | "activeViewportId"> = useViewportStore.getState(),
): string | null {
  const maps = collectMapNodes(state.layout);
  if (maps.length === 0) return null;
  if (state.activeViewportId) {
    const active = maps.find((m) => m.id === state.activeViewportId);
    if (active) return active.id;
  }
  return maps[0].id;
}

/**
 * Resolve the target map, creating one only through the caller-supplied
 * creation command (e.g. ui-action `ensure_viewport`) when none exists.
 * `createMap` must synchronously add a map viewport to the layout when
 * the current command permits creation; afterwards the layout is re-read.
 */
export function resolveOrCreateTargetMapId(createMap: () => void): string | null {
  const existing = resolveTargetMapId();
  if (existing) return existing;
  createMap();
  return resolveTargetMapId();
}

/**
 * Legacy plugin-facing map presentation snapshot, derived from the resolved
 * target map. Keeps the public `SelectionState` field names without
 * a second writable source of truth.
 */
export interface LegacyMapPresentationSnapshot {
  visibleDatasetIds: string[];
  datasetLayerStyles: Record<string, string>;
  datasetOrder: string[];
}

export function deriveLegacyMapPresentation(
  state: Pick<ViewportState, "layout" | "activeViewportId"> = useViewportStore.getState(),
): LegacyMapPresentationSnapshot {
  const targetId = resolveTargetMapId(state);
  if (!targetId) {
    return { visibleDatasetIds: [], datasetLayerStyles: {}, datasetOrder: [] };
  }
  const layers = readMapState(findNode(state.layout, targetId)).layers;
  const ids = layers.map((l) => l.datasetId);
  const styles: Record<string, string> = {};
  for (const l of layers) styles[l.datasetId] = l.style;
  return { visibleDatasetIds: ids, datasetLayerStyles: styles, datasetOrder: ids };
}

/**
 * One-time migration: when live legacy global layer state exists and
 * no map in the hydrated layout carries v1 state, seed only the resolved
 * target map with it. Never creates a map. Returns true when seeded.
 */
export function seedLegacyMapLayers(legacy: {
  visibleDatasetIds?: unknown;
  datasetOrder?: unknown;
  datasetLayerStyles?: unknown;
}): boolean {
  const visible = Array.isArray(legacy.visibleDatasetIds)
    ? legacy.visibleDatasetIds.filter((id): id is string => typeof id === "string" && !!id)
    : [];
  if (visible.length === 0) return false;

  const state = useViewportStore.getState();
  if (collectMapNodes(state.layout).length === 0) return false;
  if (anyMapHasV1State(state.layout)) return false;

  const targetId = resolveTargetMapId(state);
  if (!targetId) return false;

  const order = Array.isArray(legacy.datasetOrder)
    ? legacy.datasetOrder.filter((id): id is string => typeof id === "string")
    : [];
  const styles =
    legacy.datasetLayerStyles && typeof legacy.datasetLayerStyles === "object"
      ? (legacy.datasetLayerStyles as Record<string, unknown>)
      : {};
  const orderedIds = [
    ...order.filter((id) => visible.includes(id)),
    ...visible.filter((id) => !order.includes(id)),
  ];
  state.setMapLayers(
    targetId,
    orderedIds.map((datasetId) => ({
      datasetId,
      style: typeof styles[datasetId] === "string" ? (styles[datasetId] as string) : "points",
    })),
  );
  return true;
}
