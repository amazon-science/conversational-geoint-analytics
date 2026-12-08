/**
 * Unit tests for lib/store/selection-slice.ts
 *
 * CONTRACT (derived from exports / SelectionState interface / call sites):
 * - focusedDatasetId(state): returns the datasetId when focus is a "dataset"
 *   or "feature" focus; null for chat/artifact/annotation focus or no focus.
 * - useSelectionStore holds CROSS-map interaction state only (#492 moved
 *   map presentation — layer visibility, order, styles — to per-map
 *   viewport state; see map-state.test.ts / viewport-map-state.test.ts):
 *   - setFocus(focus) stores the focus object verbatim.
 *   - setSelection replaces selectedFeatureIds; addToSelection appends
 *     without duplicating; removeFromSelection removes one id;
 *     clearSelection empties selection AND clears hoveredFeatureId.
 *   - setHoveredFeature sets/clears hoveredFeatureId.
 *   - setSpatialFilter stores the filter object; setSpatialExtent stores the
 *     extent and makes it visible (extent=null hides it);
 *     setSpatialExtentVisible toggles visibility only;
 *     setDatasetExtentOverlay stores/clears the overlay.
 *   - setMapView stores the addressed fly-to command; clearMapView nulls it.
 *   - reset() restores every field to its initial value (workspace switch).
 */

import {
  useSelectionStore,
  focusedDatasetId,
  type SelectionState,
  type SpatialExtent,
  type MapViewState,
} from "@/lib/store/selection-slice";
import { useCapabilityStore } from "@/lib/store/capability-slice";

const initialSnapshot = { ...useSelectionStore.getState() };

beforeEach(() => {
  useSelectionStore.setState({ ...initialSnapshot }, true);
  useCapabilityStore.setState({ capabilities: {} });
});

function stateWithFocus(focus: SelectionState["focus"]): SelectionState {
  return { ...useSelectionStore.getState(), focus };
}

// ---------------------------------------------------------------------------
// focusedDatasetId
// ---------------------------------------------------------------------------

describe("focusedDatasetId", () => {
  it("returns null when nothing is focused", () => {
    expect(focusedDatasetId(stateWithFocus(null))).toBeNull();
  });

  it("returns the datasetId for a dataset focus", () => {
    expect(
      focusedDatasetId(stateWithFocus({ kind: "dataset", datasetId: "ds-1" })),
    ).toBe("ds-1");
  });

  it("returns the owning datasetId for a feature focus", () => {
    expect(
      focusedDatasetId(
        stateWithFocus({ kind: "feature", featureId: "f-9", datasetId: "ds-2" }),
      ),
    ).toBe("ds-2");
  });

  it("returns null for chat, artifact, and annotation focus", () => {
    expect(
      focusedDatasetId(stateWithFocus({ kind: "chat", chatId: "c-1" })),
    ).toBeNull();
    expect(
      focusedDatasetId(stateWithFocus({ kind: "artifact", artifactId: "a-1" })),
    ).toBeNull();
    expect(
      focusedDatasetId(
        stateWithFocus({ kind: "annotation", annotationId: "an-1" }),
      ),
    ).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// Focus
// ---------------------------------------------------------------------------

describe("setFocus", () => {
  it("stores the focus entity and can clear it", () => {
    useSelectionStore
      .getState()
      .setFocus({ kind: "artifact", artifactId: "art-1" });
    expect(useSelectionStore.getState().focus).toEqual({
      kind: "artifact",
      artifactId: "art-1",
    });

    useSelectionStore.getState().setFocus(null);
    expect(useSelectionStore.getState().focus).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// Feature selection
// ---------------------------------------------------------------------------

describe("feature selection", () => {
  it("setSelection replaces the selection wholesale", () => {
    useSelectionStore.setState({ selectedFeatureIds: ["old"] });
    useSelectionStore.getState().setSelection(["f1", "f2"]);
    expect(useSelectionStore.getState().selectedFeatureIds).toEqual([
      "f1",
      "f2",
    ]);
  });

  it("addToSelection appends a new id", () => {
    useSelectionStore.getState().addToSelection("f1");
    useSelectionStore.getState().addToSelection("f2");
    expect(useSelectionStore.getState().selectedFeatureIds).toEqual([
      "f1",
      "f2",
    ]);
  });

  it("addToSelection does not duplicate an already-selected id", () => {
    useSelectionStore.getState().addToSelection("f1");
    useSelectionStore.getState().addToSelection("f1");
    expect(useSelectionStore.getState().selectedFeatureIds).toEqual(["f1"]);
  });

  it("removeFromSelection removes only the given id", () => {
    useSelectionStore.setState({ selectedFeatureIds: ["f1", "f2", "f3"] });
    useSelectionStore.getState().removeFromSelection("f2");
    expect(useSelectionStore.getState().selectedFeatureIds).toEqual([
      "f1",
      "f3",
    ]);
  });

  it("clearSelection empties selection and clears hover", () => {
    useSelectionStore.setState({
      selectedFeatureIds: ["f1"],
      hoveredFeatureId: "f1",
    });
    useSelectionStore.getState().clearSelection();
    const s = useSelectionStore.getState();
    expect(s.selectedFeatureIds).toEqual([]);
    expect(s.hoveredFeatureId).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// Hover
// ---------------------------------------------------------------------------

describe("setHoveredFeature", () => {
  it("sets and clears the hovered feature", () => {
    useSelectionStore.getState().setHoveredFeature("f-1");
    expect(useSelectionStore.getState().hoveredFeatureId).toBe("f-1");
    useSelectionStore.getState().setHoveredFeature(null);
    expect(useSelectionStore.getState().hoveredFeatureId).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// Filters
// ---------------------------------------------------------------------------

describe("spatial filters and extents", () => {
  const extent: SpatialExtent = { west: -10, south: -5, east: 10, north: 5 };

  it("setSpatialFilter stores and clears the filter", () => {
    useSelectionStore.getState().setSpatialFilter({ type: "bbox" });
    expect(useSelectionStore.getState().spatialFilter).toEqual({
      type: "bbox",
    });
    useSelectionStore.getState().setSpatialFilter(null);
    expect(useSelectionStore.getState().spatialFilter).toBeNull();
  });

  it("setSpatialExtent stores the extent and makes it visible", () => {
    useSelectionStore.setState({ spatialExtentVisible: false });
    useSelectionStore.getState().setSpatialExtent(extent);
    const s = useSelectionStore.getState();
    expect(s.spatialExtent).toEqual(extent);
    expect(s.spatialExtentVisible).toBe(true);
  });

  it("setSpatialExtent(null) clears the extent and hides it", () => {
    useSelectionStore.setState({
      spatialExtent: extent,
      spatialExtentVisible: true,
    });
    useSelectionStore.getState().setSpatialExtent(null);
    const s = useSelectionStore.getState();
    expect(s.spatialExtent).toBeNull();
    expect(s.spatialExtentVisible).toBe(false);
  });

  it("setSpatialExtentVisible toggles visibility without touching the extent", () => {
    useSelectionStore.setState({ spatialExtent: extent });
    useSelectionStore.getState().setSpatialExtentVisible(false);
    const s = useSelectionStore.getState();
    expect(s.spatialExtentVisible).toBe(false);
    expect(s.spatialExtent).toEqual(extent);
  });

  it("setDatasetExtentOverlay stores and clears the overlay", () => {
    useSelectionStore
      .getState()
      .setDatasetExtentOverlay({ extent, datasetId: "ds-1" });
    expect(useSelectionStore.getState().datasetExtentOverlay).toEqual({
      extent,
      datasetId: "ds-1",
    });
    useSelectionStore.getState().setDatasetExtentOverlay(null);
    expect(useSelectionStore.getState().datasetExtentOverlay).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// Map camera
// ---------------------------------------------------------------------------

describe("map camera", () => {
  const view: MapViewState = {
    viewportId: "map-1",
    longitude: -122.4,
    latitude: 37.8,
    zoom: 9,
    transitionDuration: 500,
  };

  it("setMapView stores the camera and clearMapView nulls it", () => {
    useSelectionStore.getState().setMapView(view);
    expect(useSelectionStore.getState().mapView).toEqual(view);
    useSelectionStore.getState().clearMapView();
    expect(useSelectionStore.getState().mapView).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// reset
// ---------------------------------------------------------------------------

describe("reset", () => {
  it("restores every field to its initial value", () => {
    useSelectionStore.setState({
      focus: { kind: "dataset", datasetId: "a" },
      selectedFeatureIds: ["f1"],
      hoveredFeatureId: "f1",
      temporalRange: ["2026-01-01", "2026-02-01"],
      temporalField: "ts",
      spatialFilter: { type: "bbox" },
      spatialExtent: { west: 0, south: 0, east: 1, north: 1 },
      spatialExtentVisible: false,
      datasetExtentOverlay: {
        extent: { west: 0, south: 0, east: 1, north: 1 },
        datasetId: "a",
      },
      mapView: { viewportId: "map-1", longitude: 0, latitude: 0, zoom: 2 },
    });

    useSelectionStore.getState().reset();
    const s = useSelectionStore.getState();

    expect(s.focus).toBeNull();
    expect(s.selectedFeatureIds).toEqual([]);
    expect(s.hoveredFeatureId).toBeNull();
    expect(s.temporalRange).toBeNull();
    expect(s.temporalField).toBeNull();
    expect(s.spatialFilter).toBeNull();
    expect(s.spatialExtent).toBeNull();
    expect(s.spatialExtentVisible).toBe(true);
    expect(s.datasetExtentOverlay).toBeNull();
    expect(s.mapView).toBeNull();
  });

  it("does not carry map presentation state (#492 — moved to map nodes)", () => {
    const s = useSelectionStore.getState() as unknown as Record<string, unknown>;
    expect(s.visibleDatasetIds).toBeUndefined();
    expect(s.datasetOrder).toBeUndefined();
    expect(s.datasetLayerStyles).toBeUndefined();
  });
});
