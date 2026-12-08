import { create } from "zustand";

// Entity Focus — what the analyst is currently inspecting

export type EntityFocus =
  | { kind: "dataset"; datasetId: string }
  | { kind: "feature"; featureId: string; datasetId: string }
  | { kind: "chat"; chatId: string }
  | { kind: "artifact"; artifactId: string }
  | { kind: "annotation"; annotationId: string }
  | null;

/**
 * Derive the focused dataset ID from the current focus state.
 * Returns null when focus is on a chat, artifact, or nothing.
 */
export function focusedDatasetId(state: SelectionState): string | null {
  if (!state.focus) return null;
  if (state.focus.kind === "dataset") return state.focus.datasetId;
  if (state.focus.kind === "feature") return state.focus.datasetId;
  return null;
}

// Spatial Extent — user-defined bounding box for spatial filtering

export interface SpatialExtent {
  west: number;
  south: number;
  east: number;
  north: number;
}

export interface DatasetExtentOverlay {
  extent: SpatialExtent;
  datasetId: string;
}

/**
 * A one-shot camera command addressed to ONE map viewport. Producers resolve
 * the target (see lib/store/map-target.ts) so a mounted map only has to check
 * whether the command names it.
 */
export interface MapViewState {
  viewportId: string;
  longitude: number;
  latitude: number;
  zoom: number;
  transitionDuration?: number;
  bounds?: [[number, number], [number, number]];
}

// NOTE: map presentation (layer visibility, order, styles) is owned
// per map viewport in the layout tree — see lib/store/map-state.ts and the
// map helpers on the viewport store. This slice keeps only CROSS-map
// interaction state: focus, feature selection, hover, temporal range,
// filters, and the transient fly-to command channel (mapView).

export interface SelectionState {
  // === Focus (single entity being inspected in table/timeline/properties) ===
  focus: EntityFocus;

  // === Feature selection (multi-select, cross-viewport highlight) ===
  selectedFeatureIds: string[];

  // === Hover (single, cross-viewport) ===
  hoveredFeatureId: string | null;

  temporalRange: [string, string] | null;
  temporalField: string | null;
  spatialFilter: Record<string, unknown> | null;
  spatialExtent: SpatialExtent | null;
  spatialExtentVisible: boolean;
  datasetExtentOverlay: DatasetExtentOverlay | null;

  // === Map fly-to command (transient — consumed by the map it names) ===
  mapView: MapViewState | null;

  setFocus: (focus: EntityFocus) => void;

  setSelection: (featureIds: string[]) => void;
  addToSelection: (featureId: string) => void;
  removeFromSelection: (featureId: string) => void;
  clearSelection: () => void;

  setHoveredFeature: (id: string | null) => void;

  setTemporalRange: (range: [string, string] | null) => void;
  setTemporalField: (field: string | null) => void;
  setSpatialFilter: (filter: Record<string, unknown> | null) => void;
  setSpatialExtent: (extent: SpatialExtent | null) => void;
  setSpatialExtentVisible: (visible: boolean) => void;
  setDatasetExtentOverlay: (overlay: DatasetExtentOverlay | null) => void;

  setMapView: (view: MapViewState) => void;
  clearMapView: () => void;

  // Reset (workspace switch)
  reset: () => void;

}

export const useSelectionStore = create<SelectionState>((set) => ({
  focus: null,
  selectedFeatureIds: [],
  hoveredFeatureId: null,
  temporalRange: null,
  temporalField: null,
  spatialFilter: null,
  spatialExtent: null,
  spatialExtentVisible: true,
  datasetExtentOverlay: null,
  mapView: null,

  setFocus: (focus) => set({ focus }),

  setSelection: (featureIds) =>
    set({ selectedFeatureIds: featureIds }),

  addToSelection: (featureId) =>
    set((s) => ({
      selectedFeatureIds: s.selectedFeatureIds.includes(featureId)
        ? s.selectedFeatureIds
        : [...s.selectedFeatureIds, featureId],
    })),

  removeFromSelection: (featureId) =>
    set((s) => ({
      selectedFeatureIds: s.selectedFeatureIds.filter((id) => id !== featureId),
    })),

  clearSelection: () =>
    set({ selectedFeatureIds: [], hoveredFeatureId: null }),

  setHoveredFeature: (id) => set({ hoveredFeatureId: id }),

  // The time column and range are view state, not dataset metadata: the
  // Timeline's active column (declared, picked or detected) filters the map
  // whether or not the dataset declares one. Only Save writes the declaration.
  setTemporalRange: (range) => set({ temporalRange: range }),
  setTemporalField: (field) => set({ temporalField: field }),
  setSpatialFilter: (filter) => set({ spatialFilter: filter }),
  setSpatialExtent: (extent) => set({ spatialExtent: extent, spatialExtentVisible: extent !== null }),
  setSpatialExtentVisible: (visible) => set({ spatialExtentVisible: visible }),
  setDatasetExtentOverlay: (overlay) => set({ datasetExtentOverlay: overlay }),

  setMapView: (view) => set({ mapView: view }),
  clearMapView: () => set({ mapView: null }),

  // Reset (workspace switch)
  reset: () =>
    set({
      focus: null,
      selectedFeatureIds: [],
      hoveredFeatureId: null,
      temporalRange: null,
      temporalField: null,
      spatialFilter: null,
      spatialExtent: null,
      spatialExtentVisible: true,
      datasetExtentOverlay: null,
      mapView: null,
    }),

}));
