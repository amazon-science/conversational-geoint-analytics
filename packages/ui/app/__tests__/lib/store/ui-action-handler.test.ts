/**
 * Contract for lib/store/ui-action-handler.ts — handleUIAction({ action, params })
 *
 * handleUIAction is the dispatcher for typed UI commands emitted by the chat
 * model. Observable contract (derived from exports + call sites):
 *
 * - "batch": executes each entry of params.actions as its own action, using
 *   the entry's `action` field as the action name and the remaining fields as
 *   params; entries without an action name are skipped; missing/empty
 *   `actions` is a no-op.
 * - "set_active_dataset": for a non-empty dataset_id, shows it on the
 *   resolved target map (#492 — active map, else first map in layout order,
 *   else a map created via ensure_viewport), focuses it, and fires window
 *   events "fangorn:refresh-datasets" and "fangorn:invalidate-dataset-data"
 *   (detail.datasetId = id). Empty id is a no-op.
 * - "select_features": splits comma-separated feature_ids (trimming, dropping
 *   empties) and sets them as the selection; no-op if the list is empty.
 * - "set_temporal_range": sets [start, end] only when both are non-empty.
 * - "clear_selection": clears selected feature ids.
 * - "filter_dataset": stores {dataset_id, column, value, operator(default
 *   "equals")} as the spatial filter; when dataset_id present also shows the
 *   dataset on the target map and focuses it.
 * - "set_layer_style": sets the dataset's layer style string on the target
 *   map, appending ":<weight_field>" when weight_field provided or
 *   ":color=<color_field>" when color_field provided; no-op
 *   without dataset_id or when no map exists (never creates a map).
 * - "set_map_view": sets mapView {longitude, latitude, zoom(default 12),
 *   transitionDuration 1500} unless both lon and lat are 0.
 * - "fit_to_data": sets mapView with zoom 0 sentinel (lon/lat 0).
 * - "draw_annotation": appends an annotation to the annotations store with
 *   defaults (type polygon, color #5f8a6f, opacity 0.4, source "chat");
 *   failures are caught and warned, never thrown.
 * - "refresh_datasets": fires window event "fangorn:refresh-datasets".
 * - "open_viewport"/"ensure_viewport": validates viewport_type against
 *   VIEWPORT_LABELS (plus alias "data-table" -> "explorer"); invalid types
 *   log console.error and leave layout untouched. If the type is missing
 *   from the layout, splits the shallowest (largest) viewport horizontally
 *   and retypes the new pane; if already present, layout is unchanged.
 * - "open_plan"/"open_alert": ensure their viewport exists and set that
 *   viewport's state to { viewMode: "detail", planId|alertId }; empty id is
 *   a no-op.
 * - "open_chat": sets the chat viewport's state.chatId (no ensure).
 * - "open_dataset": ensures the explorer viewport, focuses the dataset and
 *   writes its detail ({ viewMode: "detail", objectId, tab: "rows" }) into the
 *   explorer's state unless it already shows that dataset, and shows it on the target map only when a map already exists (this command
 *   only permits explorer creation).
 * - "open_document": ensures the artifacts viewport and sets its state to the
 *   document (objectId), page, extracted-text table (blocksDatasetId) and
 *   block_ids (blockIds), clearing any earlier citationId / blockRowIds; a
 *   missing document_id is a no-op; each request carries a fresh requestId (even
 *   for an identical target) and clears an earlier request's syncSelection; non-numeric page / non-array block_ids are
 *   dropped rather than passed through.
 * - "close_viewport": finds the first viewport node of viewport_type in the
 *   layout and closes it; no-op when type absent or empty.
 * - "load_layout": loads the named preset layout when it exists.
 * - unknown actions: console.warn, no state change, no throw.
 */

import { useSelectionStore } from "@/lib/store/selection-slice";
import {
  useViewportStore,
  findNode,
  resolveTargetMapId,
} from "@/lib/store/viewport-slice";
import { readMapState } from "@/lib/store/map-state";
import { useAnnotationsStore } from "@/lib/store/annotations-slice";
import {
  useCapabilityStore,
  type ObjectCapabilities,
} from "@/lib/store/capability-slice";
import { showErrorToast } from "@/lib/services/notification-service";
import {
  handleUIAction,
  showDatasetOnTargetMapOrCreate,
} from "@/lib/store/ui-action-handler";
import type { LayoutNode } from "@/lib/types/viewport-types";

// The dataset-bearing action guard surfaces rejections through a toast; mock it
// so the test can assert on the user-facing message without a DOM toast host.
jest.mock("@/lib/services/notification-service", () => ({
  showErrorToast: jest.fn(),
}));
const mockShowErrorToast = showErrorToast as jest.MockedFunction<
  typeof showErrorToast
>;

/** Full ObjectCapabilities with all flags false, overridable per-field. */
function makeCaps(overrides: Partial<ObjectCapabilities> = {}): ObjectCapabilities {
  return {
    isSpatial: false,
    isTemporal: false,
    isQueryable: false,
    isManaged: false,
    isStreaming: false,
    isProcessable: false,
    structure: null,
    dimensions: null,
    annotations: null,
    ...overrides,
  };
}

/** Dataset IDs visible on the resolved target map (#492). */
function targetMapIds(): string[] {
  const state = useViewportStore.getState();
  const targetId = resolveTargetMapId(state);
  if (!targetId) return [];
  return readMapState(findNode(state.layout, targetId)).layers.map(
    (l) => l.datasetId,
  );
}

/** Style of one layer on the resolved target map, if present. */
function targetLayers() {
  const state = useViewportStore.getState();
  const targetId = resolveTargetMapId(state);
  if (!targetId) return [];
  return readMapState(findNode(state.layout, targetId)).layers;
}

function targetMapStyle(datasetId: string): string | undefined {
  const state = useViewportStore.getState();
  const targetId = resolveTargetMapId(state);
  if (!targetId) return undefined;
  return readMapState(findNode(state.layout, targetId)).layers.find(
    (l) => l.datasetId === datasetId,
  )?.style;
}

const SINGLE_CHAT_LAYOUT: LayoutNode = {
  type: "viewport",
  id: "v1",
  viewport: "chat",
};

function collectViewports(node: LayoutNode): { id: string; viewport: string }[] {
  if (node.type === "viewport") {
    return [{ id: node.id, viewport: node.viewport }];
  }
  return node.children.flatMap(collectViewports);
}

function findByType(node: LayoutNode, type: string): LayoutNode | null {
  if (node.type === "viewport") return node.viewport === type ? node : null;
  for (const c of node.children) {
    const f = findByType(c, type);
    if (f) return f;
  }
  return null;
}

let logSpy: jest.SpyInstance;
let warnSpy: jest.SpyInstance;
let errorSpy: jest.SpyInstance;

beforeEach(() => {
  logSpy = jest.spyOn(console, "log").mockImplementation(() => {});
  warnSpy = jest.spyOn(console, "warn").mockImplementation(() => {});
  errorSpy = jest.spyOn(console, "error").mockImplementation(() => {});
  useSelectionStore.getState().reset();
  useViewportStore.setState({
    layout: JSON.parse(JSON.stringify(SINGLE_CHAT_LAYOUT)) as LayoutNode,
    activeViewportId: null,
    maximizedViewportId: null,
  });
  useAnnotationsStore.setState({ annotations: [] });
  useCapabilityStore.setState({ capabilities: {} });
  mockShowErrorToast.mockClear();
});

afterEach(() => {
  logSpy.mockRestore();
  warnSpy.mockRestore();
  errorSpy.mockRestore();
});

describe("set_active_dataset", () => {
  it("makes the dataset visible, focuses it, and fires refresh + invalidate events", () => {
    const events: { type: string; detail?: unknown }[] = [];
    const onRefresh = (e: Event) => events.push({ type: e.type });
    const onInvalidate = (e: Event) =>
      events.push({ type: e.type, detail: (e as CustomEvent).detail });
    window.addEventListener("fangorn:refresh-datasets", onRefresh);
    window.addEventListener("fangorn:invalidate-dataset-data", onInvalidate);

    handleUIAction({ action: "set_active_dataset", params: { dataset_id: "ds-9" } });

    window.removeEventListener("fangorn:refresh-datasets", onRefresh);
    window.removeEventListener("fangorn:invalidate-dataset-data", onInvalidate);

    const sel = useSelectionStore.getState();
    // A map was created via ensure_viewport and received the layer (#492)
    expect(targetMapIds()).toContain("ds-9");
    expect(sel.focus).toEqual({ kind: "dataset", datasetId: "ds-9" });
    expect(events).toEqual(
      expect.arrayContaining([
        { type: "fangorn:refresh-datasets" },
        { type: "fangorn:invalidate-dataset-data", detail: { datasetId: "ds-9" } },
      ]),
    );
  });

  it("targets an existing map instead of creating a second one", () => {
    handleUIAction({ action: "ensure_viewport", params: { viewport_type: "map" } });
    const mapId = resolveTargetMapId();
    expect(mapId).not.toBeNull();

    handleUIAction({ action: "set_active_dataset", params: { dataset_id: "ds-9" } });

    const vps = collectViewports(useViewportStore.getState().layout);
    expect(vps.filter((v) => v.viewport === "map")).toHaveLength(1);
    expect(resolveTargetMapId()).toBe(mapId);
    expect(targetMapIds()).toEqual(["ds-9"]);
  });

  it("is a no-op for an empty dataset_id", () => {
    handleUIAction({ action: "set_active_dataset", params: {} });
    expect(targetMapIds()).toEqual([]);
    expect(useSelectionStore.getState().focus).toBeNull();
  });
});

describe("showDatasetOnTargetMapOrCreate (Explorer 'Show on Map' parity #492)", () => {
  it("creates a map when none is open and adds the layer (no dead click)", () => {
    // Explorer layout with no map — the button used to be a silent no-op.
    expect(findByType(useViewportStore.getState().layout, "map")).toBeNull();

    showDatasetOnTargetMapOrCreate("ds-explorer");

    const layout = useViewportStore.getState().layout;
    expect(findByType(layout, "map")).not.toBeNull();
    expect(targetMapIds()).toEqual(["ds-explorer"]);
  });

  it("reuses the existing map instead of creating a second one", () => {
    handleUIAction({ action: "ensure_viewport", params: { viewport_type: "map" } });
    const mapId = resolveTargetMapId();

    showDatasetOnTargetMapOrCreate("ds-explorer");

    const maps = collectViewports(useViewportStore.getState().layout).filter(
      (v) => v.viewport === "map",
    );
    expect(maps).toHaveLength(1);
    expect(resolveTargetMapId()).toBe(mapId);
    expect(targetMapIds()).toEqual(["ds-explorer"]);
  });
});

describe("select_features", () => {
  it("parses a comma-separated list, trimming whitespace and dropping empties", () => {
    handleUIAction({
      action: "select_features",
      params: { feature_ids: " f1 , f2,, f3 " },
    });
    expect(useSelectionStore.getState().selectedFeatureIds).toEqual([
      "f1",
      "f2",
      "f3",
    ]);
  });

  it("does not clobber an existing selection when the id list is empty", () => {
    useSelectionStore.getState().setSelection(["keep-me"]);
    handleUIAction({ action: "select_features", params: { feature_ids: " , " } });
    expect(useSelectionStore.getState().selectedFeatureIds).toEqual(["keep-me"]);
  });
});

describe("set_temporal_range / clear_selection", () => {
  it("sets the temporal range when both bounds are present", () => {
    handleUIAction({
      action: "set_temporal_range",
      params: { start: "2024-01-01", end: "2024-02-01" },
    });
    expect(useSelectionStore.getState().temporalRange).toEqual([
      "2024-01-01",
      "2024-02-01",
    ]);
  });

  it("ignores a range missing an end bound", () => {
    handleUIAction({ action: "set_temporal_range", params: { start: "2024-01-01" } });
    expect(useSelectionStore.getState().temporalRange).toBeNull();
  });

  it("clear_selection empties the selected feature ids", () => {
    useSelectionStore.getState().setSelection(["a", "b"]);
    handleUIAction({ action: "clear_selection", params: {} });
    expect(useSelectionStore.getState().selectedFeatureIds).toEqual([]);
  });
});

describe("filter_dataset", () => {
  it("stores the filter with default operator 'equals' and focuses the dataset", () => {
    handleUIAction({
      action: "filter_dataset",
      params: { dataset_id: "ds-1", column: "speed", value: 5 },
    });
    const sel = useSelectionStore.getState();
    expect(sel.spatialFilter).toEqual({
      dataset_id: "ds-1",
      column: "speed",
      value: 5,
      operator: "equals",
    });
    expect(targetMapIds()).toContain("ds-1");
    expect(sel.focus).toEqual({ kind: "dataset", datasetId: "ds-1" });
  });

  it("honors an explicit operator and skips focus without dataset_id", () => {
    handleUIAction({
      action: "filter_dataset",
      params: { column: "speed", value: 5, operator: "gt" },
    });
    const sel = useSelectionStore.getState();
    expect(sel.spatialFilter).toMatchObject({ operator: "gt" });
    expect(sel.focus).toBeNull();
    expect(targetMapIds()).toEqual([]);
  });
});

describe("set_layer_style", () => {
  beforeEach(() => {
    // Style targets an existing map — this command never creates one.
    handleUIAction({ action: "ensure_viewport", params: { viewport_type: "map" } });
  });

  it("sets the style for the dataset on the target map", () => {
    handleUIAction({
      action: "set_layer_style",
      params: { dataset_id: "ds-1", style: "heatmap" },
    });
    expect(targetMapStyle("ds-1")).toBe("heatmap");
  });

  it("appends the weight field when provided", () => {
    handleUIAction({
      action: "set_layer_style",
      params: { dataset_id: "ds-1", style: "heatmap", weight_field: "tonnage" },
    });
    expect(targetMapStyle("ds-1")).toBe("heatmap:tonnage");
  });

  it("records the color field as points:color=<field>", () => {
    handleUIAction({
      action: "set_layer_style",
      params: { dataset_id: "ds-1", style: "points", color_field: "cluster_id" },
    });
    expect(targetMapStyle("ds-1")).toBe("points:color=cluster_id");
  });

  it("returns a colored layer to one color when color_field is omitted", () => {
    handleUIAction({
      action: "set_layer_style",
      params: { dataset_id: "ds-1", style: "points", color_field: "cluster_id" },
    });
    handleUIAction({
      action: "set_layer_style",
      params: { dataset_id: "ds-1", style: "points" },
    });
    expect(targetMapStyle("ds-1")).toBe("points");
  });

  it("defaults style to 'points' and ignores calls without dataset_id", () => {
    handleUIAction({ action: "set_layer_style", params: { dataset_id: "ds-2" } });
    expect(targetMapStyle("ds-2")).toBe("points");

    handleUIAction({ action: "set_layer_style", params: { style: "heatmap" } });
    expect(targetMapIds()).toEqual(["ds-2"]);
  });

  it("updates the style of an already-visible layer in place", () => {
    handleUIAction({ action: "set_active_dataset", params: { dataset_id: "ds-1" } });
    handleUIAction({
      action: "set_layer_style",
      params: { dataset_id: "ds-1", style: "heatmap" },
    });
    expect(targetMapIds()).toEqual(["ds-1"]);
    expect(targetMapStyle("ds-1")).toBe("heatmap");
  });

  it("does not create a map when none exists", () => {
    useViewportStore.setState({
      layout: JSON.parse(JSON.stringify(SINGLE_CHAT_LAYOUT)) as LayoutNode,
    });
    handleUIAction({
      action: "set_layer_style",
      params: { dataset_id: "ds-1", style: "heatmap" },
    });
    expect(
      collectViewports(useViewportStore.getState().layout).map((v) => v.viewport),
    ).toEqual(["chat"]);
  });
});

describe("layer appearance and layer actions", () => {
  beforeEach(() => {
    handleUIAction({ action: "ensure_viewport", params: { viewport_type: "map" } });
    for (const id of ["ds-1", "ds-2", "ds-3"]) {
      handleUIAction({ action: "set_active_dataset", params: { dataset_id: id } });
    }
  });

  it("set_layer_style without a style patches appearance and keeps the style", () => {
    handleUIAction({
      action: "set_layer_style",
      params: { dataset_id: "ds-2", style: "points", color_field: "mmsi" },
    });
    handleUIAction({
      action: "set_layer_style",
      params: { dataset_id: "ds-2", color: "#e41a1c", width: 4, label_field: "mmsi" },
    });
    expect(targetLayers()[1]).toEqual({
      datasetId: "ds-2",
      style: "points:color=mmsi",
      color: "#e41a1c",
      width: 4,
      labelField: "mmsi",
    });
  });

  it("set_layer_style resets color and label with ''", () => {
    handleUIAction({
      action: "set_layer_style",
      params: { dataset_id: "ds-1", color: "#e41a1c", label_field: "mmsi", opacity: 0.4 },
    });
    handleUIAction({
      action: "set_layer_style",
      params: { dataset_id: "ds-1", color: "", label_field: "" },
    });
    expect(targetLayers()[0]).toEqual({ datasetId: "ds-1", style: "points", opacity: 0.4 });
  });

  it("set_layer_style on a layer not yet on the map adds it, then styles it", () => {
    handleUIAction({
      action: "set_layer_style",
      params: { dataset_id: "ds-9", color: "#4daf4a" },
    });
    expect(targetLayers()[3]).toEqual({ datasetId: "ds-9", style: "points", color: "#4daf4a" });
  });

  it("set_layer_visibility hides and re-shows; set_active_dataset re-shows too", () => {
    handleUIAction({ action: "set_layer_visibility", params: { dataset_id: "ds-1", visible: false } });
    expect(targetLayers()[0].visible).toBe(false);
    handleUIAction({ action: "set_layer_visibility", params: { dataset_id: "ds-1", visible: true } });
    expect(targetLayers()[0].visible).toBeUndefined();

    handleUIAction({ action: "set_layer_visibility", params: { dataset_id: "ds-1", visible: false } });
    handleUIAction({ action: "set_active_dataset", params: { dataset_id: "ds-1" } });
    expect(targetLayers()[0].visible).toBeUndefined();
  });

  it("set_layer_visibility without a boolean does nothing", () => {
    handleUIAction({ action: "set_layer_visibility", params: { dataset_id: "ds-1", visible: "no" } });
    expect(targetLayers()[0].visible).toBeUndefined();
  });

  it("remove_layer removes only that layer", () => {
    handleUIAction({ action: "remove_layer", params: { dataset_id: "ds-2" } });
    expect(targetMapIds()).toEqual(["ds-1", "ds-3"]);
  });

  it("hide_other_layers hides the rest, keeping them on the map", () => {
    handleUIAction({ action: "hide_other_layers", params: { dataset_id: "ds-3" } });
    expect(targetLayers().map((l) => [l.datasetId, l.visible !== false])).toEqual([
      ["ds-1", false],
      ["ds-2", false],
      ["ds-3", true],
    ]);
  });

  it("hide_other_layers adds a dataset not yet on the map, then solos it", () => {
    handleUIAction({ action: "hide_other_layers", params: { dataset_id: "ds-9" } });
    expect(targetLayers().map((l) => [l.datasetId, l.visible !== false])).toEqual([
      ["ds-1", false],
      ["ds-2", false],
      ["ds-3", false],
      ["ds-9", true],
    ]);
  });

  it("clear_layers removes everything, or everything but the kept layer", () => {
    handleUIAction({ action: "clear_layers", params: { keep_dataset_id: "ds-2" } });
    expect(targetMapIds()).toEqual(["ds-2"]);
    handleUIAction({ action: "clear_layers", params: {} });
    expect(targetMapIds()).toEqual([]);
  });

  it("the agent's highlight flow: hide the context, highlight the answer", () => {
    handleUIAction({
      action: "batch",
      params: {
        actions: [
          { action: "hide_other_layers", dataset_id: "ds-3" },
          { action: "set_layer_style", dataset_id: "ds-3", color: "#e41a1c", width: 5 },
        ],
      },
    });
    const layers = targetLayers();
    expect(layers.filter((l) => l.visible !== false).map((l) => l.datasetId)).toEqual(["ds-3"]);
    expect(layers[2]).toMatchObject({ color: "#e41a1c", width: 5 });
  });
});

describe("dataset-bearing actions (Xylem owns validation)", () => {
  // Xylem's UIAction tool validates dataset existence + spatial capability
  // against hydrated Iceberg metadata, and the SDK emits an event only for the
  // actions it accepted. The handler is therefore a pure applicator: it must
  // NOT re-decide legality from the capability cache, which lags ~10s behind
  // ListWorkspaceObjects. Re-deciding vetoed correct actions on datasets the
  // agent had just created while telling the agent they had succeeded.
  it("applies a just-created dataset absent from a loaded cache", () => {
    // The regression: a populated cache that predates the new dataset. The old
    // guard read this cache miss as "not found" and dropped the action.
    useCapabilityStore.setState({
      capabilities: { "ds-known": makeCaps({ isSpatial: true }) },
    });

    handleUIAction({
      action: "set_active_dataset",
      params: { dataset_id: "ds-brand-new" },
    });

    expect(mockShowErrorToast).not.toHaveBeenCalled();
    expect(targetMapIds()).toContain("ds-brand-new");
    expect(useSelectionStore.getState().focus).toEqual({
      kind: "dataset",
      datasetId: "ds-brand-new",
    });
  });

  it("applies an unknown dataset while the cache is still empty", () => {
    handleUIAction({
      action: "set_active_dataset",
      params: { dataset_id: "ds-9" },
    });

    expect(mockShowErrorToast).not.toHaveBeenCalled();
    expect(targetMapIds()).toContain("ds-9");
  });

  it("applies a spatial dataset normally", () => {
    useCapabilityStore.setState({
      capabilities: { "ds-geo": makeCaps({ isSpatial: true }) },
    });

    handleUIAction({
      action: "set_active_dataset",
      params: { dataset_id: "ds-geo" },
    });

    expect(mockShowErrorToast).not.toHaveBeenCalled();
    expect(targetMapIds()).toContain("ds-geo");
  });

  it("filter_dataset and set_layer_style are no longer cache-gated", () => {
    useCapabilityStore.setState({
      capabilities: { "ds-known": makeCaps({ isSpatial: true }) },
    });
    handleUIAction({ action: "ensure_viewport", params: { viewport_type: "map" } });

    handleUIAction({
      action: "filter_dataset",
      params: { dataset_id: "ds-fresh", column: "speed", value: 5 },
    });
    handleUIAction({
      action: "set_layer_style",
      params: { dataset_id: "ds-fresh", style: "heatmap" },
    });

    expect(mockShowErrorToast).not.toHaveBeenCalled();
    expect(useSelectionStore.getState().focus).toEqual({
      kind: "dataset",
      datasetId: "ds-fresh",
    });
    expect(targetMapStyle("ds-fresh")).toBe("heatmap");
  });

  it("still drops a known-non-spatial dataset via addMapLayer's permissive guard", () => {
    // isKnownNonSpatial (viewport-slice) remains as the one client-side check:
    // it fires only on a positive cache hit saying non-spatial, so it cannot
    // false-reject a fresh dataset. No error toast — the agent already got
    // Xylem's rejection reason through the tool result.
    useCapabilityStore.setState({
      capabilities: { "ds-flat": makeCaps({ isSpatial: false }) },
    });

    handleUIAction({
      action: "set_active_dataset",
      params: { dataset_id: "ds-flat" },
    });

    expect(targetMapIds()).not.toContain("ds-flat");
  });

  it("applies every sub-action of a batch of fresh datasets", () => {
    useCapabilityStore.setState({
      capabilities: { "ds-known": makeCaps({ isSpatial: true }) },
    });

    handleUIAction({
      action: "batch",
      params: {
        actions: [
          { action: "set_active_dataset", dataset_id: "ds-fresh-a" },
          { action: "select_features", feature_ids: "f1,f2" },
          { action: "set_active_dataset", dataset_id: "ds-fresh-b" },
        ],
      },
    });

    expect(mockShowErrorToast).not.toHaveBeenCalled();
    expect(targetMapIds()).toEqual(["ds-fresh-a", "ds-fresh-b"]);
    expect(useSelectionStore.getState().selectedFeatureIds).toEqual(["f1", "f2"]);
  });
});

describe("set_map_view / fit_to_data", () => {
  // Camera commands carry no map id, so the handler resolves ONE target map and
  // addresses the command to it — the same resolution target-map layers use.
  // A mounted map therefore only checks whether a command names it.
  const CHAT_AND_MAP: LayoutNode = {
    type: "split",
    id: "root",
    direction: "horizontal",
    ratio: 0.5,
    children: [
      { type: "viewport", id: "v1", viewport: "chat" },
      { type: "viewport", id: "map-1", viewport: "map" },
    ],
  };

  beforeEach(() => {
    useViewportStore.setState({
      layout: JSON.parse(JSON.stringify(CHAT_AND_MAP)) as LayoutNode,
      activeViewportId: "v1",
    });
  });

  it("addresses the target map with default zoom 12 and a 1500ms transition", () => {
    handleUIAction({
      action: "set_map_view",
      params: { longitude: -122.4, latitude: 37.8 },
    });
    expect(useSelectionStore.getState().mapView).toEqual({
      viewportId: "map-1",
      longitude: -122.4,
      latitude: 37.8,
      zoom: 12,
      transitionDuration: 1500,
    });
  });

  it("uses an explicit zoom when given", () => {
    handleUIAction({
      action: "set_map_view",
      params: { longitude: 10, latitude: 20, zoom: 4 },
    });
    expect(useSelectionStore.getState().mapView?.zoom).toBe(4);
  });

  it("treats (0, 0) as a no-op", () => {
    handleUIAction({
      action: "set_map_view",
      params: { longitude: 0, latitude: 0 },
    });
    expect(useSelectionStore.getState().mapView).toBeNull();
  });

  it("allows a view where only one coordinate is 0", () => {
    handleUIAction({
      action: "set_map_view",
      params: { longitude: 0, latitude: 45 },
    });
    expect(useSelectionStore.getState().mapView?.latitude).toBe(45);
  });

  it("fit_to_data addresses the target map with the zoom-0 sentinel", () => {
    handleUIAction({ action: "fit_to_data", params: {} });
    expect(useSelectionStore.getState().mapView).toEqual({
      viewportId: "map-1",
      longitude: 0,
      latitude: 0,
      zoom: 0,
      transitionDuration: 1500,
    });
  });

  it("prefers the active map when one is focused", () => {
    useViewportStore.setState({
      layout: {
        type: "split",
        id: "root",
        direction: "horizontal",
        ratio: 0.5,
        children: [
          { type: "viewport", id: "map-1", viewport: "map" },
          { type: "viewport", id: "map-2", viewport: "map" },
        ],
      } as LayoutNode,
      activeViewportId: "map-2",
    });
    handleUIAction({
      action: "set_map_view",
      params: { longitude: 5, latitude: 6, zoom: 7 },
    });
    expect(useSelectionStore.getState().mapView?.viewportId).toBe("map-2");
  });

  it("issues no camera command when the layout has no map to address", () => {
    useViewportStore.setState({
      layout: JSON.parse(JSON.stringify(SINGLE_CHAT_LAYOUT)) as LayoutNode,
    });
    handleUIAction({
      action: "set_map_view",
      params: { longitude: 1, latitude: 2 },
    });
    handleUIAction({ action: "fit_to_data", params: {} });
    expect(useSelectionStore.getState().mapView).toBeNull();
  });

  it("fit_to_bounds addresses the target map with the explicit box on the sentinel", () => {
    handleUIAction({
      action: "fit_to_bounds",
      params: { bbox: [-10, -5, 10, 5] },
    });
    expect(useSelectionStore.getState().mapView).toEqual({
      viewportId: "map-1",
      longitude: 0,
      latitude: 0,
      zoom: 0,
      transitionDuration: 1500,
      bounds: [
        [-10, -5],
        [10, 5],
      ],
    });
  });

  it("fit_to_bounds ignores a bbox that is not four finite numbers", () => {
    handleUIAction({ action: "fit_to_bounds", params: { bbox: [1, 2, 3] } });
    expect(useSelectionStore.getState().mapView).toBeNull();
    handleUIAction({
      action: "fit_to_bounds",
      params: { bbox: [1, 2, 3, Number.NaN] },
    });
    expect(useSelectionStore.getState().mapView).toBeNull();
    handleUIAction({ action: "fit_to_bounds", params: {} });
    expect(useSelectionStore.getState().mapView).toBeNull();
  });
});

describe("draw_annotation", () => {
  it("adds an annotation with provided values and source 'chat'", () => {
    handleUIAction({
      action: "draw_annotation",
      params: {
        shape_type: "circle",
        coordinates: [[1, 2]],
        label: "AOI",
        color: "#ff0000",
        opacity: 0.9,
      },
    });
    const anns = useAnnotationsStore.getState().annotations;
    expect(anns).toHaveLength(1);
    expect(anns[0]).toMatchObject({
      type: "circle",
      coordinates: [[1, 2]],
      label: "AOI",
      color: "#ff0000",
      opacity: 0.9,
      source: "chat",
    });
    expect(anns[0].id).toMatch(/^ann-/);
  });

  it("applies defaults: polygon, #5f8a6f, opacity 0.4, empty coords, no label", () => {
    handleUIAction({ action: "draw_annotation", params: {} });
    const anns = useAnnotationsStore.getState().annotations;
    expect(anns).toHaveLength(1);
    expect(anns[0]).toMatchObject({
      type: "polygon",
      coordinates: [],
      color: "#5f8a6f",
      opacity: 0.4,
      source: "chat",
    });
    expect(anns[0].label).toBeUndefined();
  });

  it("catches store failures and warns instead of throwing", () => {
    const original = useAnnotationsStore.getState().addAnnotation;
    useAnnotationsStore.setState({
      addAnnotation: () => {
        throw new Error("boom");
      },
    });
    expect(() =>
      handleUIAction({ action: "draw_annotation", params: {} }),
    ).not.toThrow();
    expect(warnSpy).toHaveBeenCalledWith(
      "Failed to add annotation:",
      expect.any(Error),
    );
    useAnnotationsStore.setState({ addAnnotation: original });
  });
});

describe("refresh_datasets", () => {
  it("fires the fangorn:refresh-datasets window event", () => {
    let fired = 0;
    const onRefresh = () => fired++;
    window.addEventListener("fangorn:refresh-datasets", onRefresh);
    handleUIAction({ action: "refresh_datasets", params: {} });
    window.removeEventListener("fangorn:refresh-datasets", onRefresh);
    expect(fired).toBe(1);
  });
});

describe("open_document", () => {
  const artifactsState = () =>
    (findByType(useViewportStore.getState().layout, "artifacts") as
      | { state?: Record<string, unknown> }
      | null)?.state;

  it("creates the artifacts viewport and points it at the document", () => {
    handleUIAction({
      action: "open_document",
      params: {
        document_id: "doc-1",
        page: 4,
        dataset_id: "chunks-1",
        block_ids: ["b1", "b2"],
      },
    });

    expect(collectViewports(useViewportStore.getState().layout).map((v) => v.viewport).sort()).toEqual(
      ["artifacts", "chat"],
    );
    expect(artifactsState()).toMatchObject({
      objectId: "doc-1",
      page: 4,
      blocksDatasetId: "chunks-1",
      blockIds: ["b1", "b2"],
    });
  });

  it("reuses an open artifacts viewport and clears the previous request", () => {
    handleUIAction({ action: "ensure_viewport", params: { viewport_type: "artifacts" } });
    useViewportStore.getState().setViewportStateByType("artifacts", {
      objectId: "old",
      citationId: "c9",
      blockRowIds: ["row-1"],
    });

    handleUIAction({ action: "open_document", params: { document_id: "doc-2" } });

    expect(collectViewports(useViewportStore.getState().layout)).toHaveLength(2);
    const state = artifactsState();
    expect(state).toMatchObject({ objectId: "doc-2" });
    expect(state?.citationId).toBeUndefined();
    expect(state?.blockRowIds).toBeUndefined();
    expect(state?.blocksDatasetId).toBeUndefined();
  });

  it("gives every request a fresh requestId, even for an identical target", () => {
    const params = { document_id: "doc-1", page: 4, dataset_id: "chunks-1", block_ids: ["b1"] };

    handleUIAction({ action: "open_document", params });
    const first = artifactsState()?.requestId;
    handleUIAction({ action: "open_document", params });
    const second = artifactsState()?.requestId;

    // Nothing else differs, which is exactly why the id is needed: without it the
    // view stays on the page the reader paged to and a pane that went Back to the
    // list stays there.
    expect(first).toEqual(expect.any(String));
    expect(second).toEqual(expect.any(String));
    expect(second).not.toBe(first);
  });

  it("clears row/box selection sync left by an earlier explorer request", () => {
    handleUIAction({ action: "ensure_viewport", params: { viewport_type: "artifacts" } });
    useViewportStore.getState().setViewportStateByType("artifacts", {
      objectId: "doc-1",
      blocksDatasetId: "ds-1",
      blockRowIds: ["row-2"],
      syncSelection: true,
    });

    handleUIAction({
      action: "open_document",
      params: { document_id: "doc-1", dataset_id: "chunks-1", block_ids: ["b1"] },
    });

    // The agent may open a table the explorer isn't showing; a leftover true
    // would make the view write a selection for a dataset that isn't on screen.
    expect(artifactsState()?.syncSelection).toBe(false);
    expect(artifactsState()?.blockRowIds).toBeUndefined();
  });

  it("drops a malformed page and block_ids", () => {
    handleUIAction({
      action: "open_document",
      params: { document_id: "doc-1", page: "3", block_ids: "b1" },
    });

    const state = artifactsState();
    expect(state?.objectId).toBe("doc-1");
    expect(state?.page).toBeUndefined();
    expect(state?.blockIds).toBeUndefined();
  });

  it("does nothing without a document_id", () => {
    const before = JSON.stringify(useViewportStore.getState().layout);

    handleUIAction({ action: "open_document", params: {} });

    expect(JSON.stringify(useViewportStore.getState().layout)).toBe(before);
  });
});

describe("ensure_viewport / open_viewport", () => {
  it("splits the layout and retypes the new pane when the type is absent", () => {
    handleUIAction({ action: "ensure_viewport", params: { viewport_type: "map" } });

    const layout = useViewportStore.getState().layout;
    const vps = collectViewports(layout);
    expect(vps).toHaveLength(2);
    expect(vps.map((v) => v.viewport).sort()).toEqual(["chat", "map"]);
    // The original chat viewport keeps its id
    expect(vps.find((v) => v.viewport === "chat")?.id).toBe("v1");
    expect(errorSpy).not.toHaveBeenCalled();
  });

  it("leaves the layout unchanged when the type already exists", () => {
    const before = JSON.stringify(useViewportStore.getState().layout);
    handleUIAction({ action: "ensure_viewport", params: { viewport_type: "chat" } });
    expect(JSON.stringify(useViewportStore.getState().layout)).toBe(before);
  });

  it("rejects an unknown viewport_type with a console.error listing valid types", () => {
    const before = JSON.stringify(useViewportStore.getState().layout);
    handleUIAction({
      action: "ensure_viewport",
      params: { viewport_type: "bogus" },
    });
    expect(errorSpy).toHaveBeenCalledWith(
      expect.stringContaining('Invalid viewport_type "bogus"'),
    );
    expect(errorSpy).toHaveBeenCalledWith(expect.stringContaining("map"));
    expect(JSON.stringify(useViewportStore.getState().layout)).toBe(before);
  });

  it("resolves the 'data-table' alias to 'explorer'", () => {
    handleUIAction({
      action: "open_viewport",
      params: { viewport_type: "data-table" },
    });
    const vps = collectViewports(useViewportStore.getState().layout);
    expect(vps.map((v) => v.viewport)).toContain("explorer");
    expect(errorSpy).not.toHaveBeenCalled();
  });

  it("splits the shallowest (largest) viewport in a nested layout", () => {
    useViewportStore.setState({
      layout: {
        type: "split",
        id: "root",
        direction: "horizontal",
        ratio: 0.5,
        children: [
          { type: "viewport", id: "shallow", viewport: "chat" },
          {
            type: "split",
            id: "inner",
            direction: "vertical",
            ratio: 0.5,
            children: [
              { type: "viewport", id: "deep-a", viewport: "explorer" },
              { type: "viewport", id: "deep-b", viewport: "properties" },
            ],
          },
        ],
      },
    });

    handleUIAction({ action: "ensure_viewport", params: { viewport_type: "map" } });

    const layout = useViewportStore.getState().layout;
    // The shallow "chat" pane was the split target: it is no longer a direct
    // child viewport of root, but lives inside a new split with the map pane.
    expect(layout.type).toBe("split");
    const root = layout as Extract<LayoutNode, { type: "split" }>;
    const replaced = root.children[0];
    expect(replaced.type).toBe("split");
    const newSplit = replaced as Extract<LayoutNode, { type: "split" }>;
    const childTypes = collectViewports(newSplit).map((v) => v.viewport).sort();
    expect(childTypes).toEqual(["chat", "map"]);
    // Deep panes untouched
    expect(findByType(layout, "explorer")?.id).toBe("deep-a");
    expect(findByType(layout, "properties")?.id).toBe("deep-b");
  });
});

describe("open_plan / open_alert / open_chat / open_dataset", () => {
  it("open_plan ensures a plan viewport and sets detail state", () => {
    handleUIAction({ action: "open_plan", params: { plan_id: "plan-7" } });
    const node = findByType(useViewportStore.getState().layout, "plan");
    expect(node).not.toBeNull();
    expect(node?.type === "viewport" && node.state).toEqual({
      viewMode: "detail",
      planId: "plan-7",
    });
  });

  it("open_plan with empty plan_id changes nothing", () => {
    handleUIAction({ action: "open_plan", params: {} });
    expect(findByType(useViewportStore.getState().layout, "plan")).toBeNull();
  });

  it("open_alert ensures an alerts viewport and sets detail state", () => {
    handleUIAction({ action: "open_alert", params: { alert_id: "al-3" } });
    const node = findByType(useViewportStore.getState().layout, "alerts");
    expect(node).not.toBeNull();
    expect(node?.type === "viewport" && node.state).toEqual({
      viewMode: "detail",
      alertId: "al-3",
    });
  });

  it("open_alert with empty alert_id changes nothing", () => {
    handleUIAction({ action: "open_alert", params: {} });
    expect(findByType(useViewportStore.getState().layout, "alerts")).toBeNull();
  });

  it("open_chat sets chatId on the existing chat viewport without splitting", () => {
    handleUIAction({ action: "open_chat", params: { chat_id: "chat-42" } });
    const layout = useViewportStore.getState().layout;
    expect(collectViewports(layout)).toHaveLength(1);
    const node = findByType(layout, "chat");
    expect(node?.type === "viewport" && node.state).toEqual({ chatId: "chat-42" });
  });

  it("open_chat with empty chat_id changes nothing", () => {
    const before = JSON.stringify(useViewportStore.getState().layout);
    handleUIAction({ action: "open_chat", params: {} });
    expect(JSON.stringify(useViewportStore.getState().layout)).toBe(before);
  });

  it("open_dataset ensures the explorer viewport and focuses the dataset", () => {
    handleUIAction({ action: "open_dataset", params: { dataset_id: "ds-5" } });
    expect(findByType(useViewportStore.getState().layout, "explorer")).not.toBeNull();
    const sel = useSelectionStore.getState();
    expect(sel.focus).toEqual({ kind: "dataset", datasetId: "ds-5" });
    // The detail lives in the pane's own state, so an Explorer created here
    // opens on ds-5 when it mounts (focus alone is read as initial state).
    const explorer = findByType(useViewportStore.getState().layout, "explorer");
    expect(explorer?.type === "viewport" && explorer.state).toEqual({
      viewMode: "detail",
      objectId: "ds-5",
      tab: "rows",
    });
    // open_dataset only permits explorer creation — no map appears (#492)
    expect(findByType(useViewportStore.getState().layout, "map")).toBeNull();
  });

  it("open_dataset keeps the tab of an Explorer already showing the dataset", () => {
    handleUIAction({ action: "ensure_viewport", params: { viewport_type: "explorer" } });
    const explorer = findByType(useViewportStore.getState().layout, "explorer");
    useViewportStore.getState().setViewportState(explorer!.id, {
      viewMode: "detail",
      objectId: "ds-5",
      tab: "schema",
    });

    handleUIAction({ action: "open_dataset", params: { dataset_id: "ds-5" } });

    const after = findByType(useViewportStore.getState().layout, "explorer");
    expect(after?.type === "viewport" && after.state).toEqual({
      viewMode: "detail",
      objectId: "ds-5",
      tab: "schema",
    });
  });

  it("open_dataset moves an Explorer showing another dataset to this one", () => {
    handleUIAction({ action: "open_dataset", params: { dataset_id: "ds-1" } });
    handleUIAction({ action: "open_dataset", params: { dataset_id: "ds-2" } });
    const explorer = findByType(useViewportStore.getState().layout, "explorer");
    expect(explorer?.type === "viewport" && explorer.state).toEqual({
      viewMode: "detail",
      objectId: "ds-2",
      tab: "rows",
    });
  });

  it("open_dataset shows the dataset on an already-existing map", () => {
    handleUIAction({ action: "ensure_viewport", params: { viewport_type: "map" } });
    handleUIAction({ action: "open_dataset", params: { dataset_id: "ds-5" } });
    expect(targetMapIds()).toContain("ds-5");
  });

  it("open_dataset with empty dataset_id changes nothing", () => {
    handleUIAction({ action: "open_dataset", params: {} });
    expect(findByType(useViewportStore.getState().layout, "explorer")).toBeNull();
    expect(useSelectionStore.getState().focus).toBeNull();
  });
});

describe("close_viewport", () => {
  it("closes the viewport of the requested type", () => {
    // Build a two-pane layout first
    handleUIAction({ action: "ensure_viewport", params: { viewport_type: "map" } });
    expect(collectViewports(useViewportStore.getState().layout)).toHaveLength(2);

    handleUIAction({ action: "close_viewport", params: { viewport_type: "map" } });

    const vps = collectViewports(useViewportStore.getState().layout);
    expect(vps).toHaveLength(1);
    expect(vps[0].viewport).toBe("chat");
  });

  it("is a no-op when the type is not present or empty", () => {
    const before = JSON.stringify(useViewportStore.getState().layout);
    handleUIAction({ action: "close_viewport", params: { viewport_type: "map" } });
    expect(JSON.stringify(useViewportStore.getState().layout)).toBe(before);

    handleUIAction({ action: "close_viewport", params: {} });
    expect(JSON.stringify(useViewportStore.getState().layout)).toBe(before);
  });
});

describe("load_layout", () => {
  it("loads a known preset", () => {
    handleUIAction({ action: "load_layout", params: { preset: "analysis" } });
    const layout = useViewportStore.getState().layout;
    expect(layout.type).toBe("split");
    expect(collectViewports(layout).length).toBeGreaterThan(1);
  });

  it("ignores an empty preset name", () => {
    const before = JSON.stringify(useViewportStore.getState().layout);
    handleUIAction({ action: "load_layout", params: {} });
    expect(JSON.stringify(useViewportStore.getState().layout)).toBe(before);
  });
});

describe("batch", () => {
  it("executes each sub-action with its remaining fields as params", () => {
    handleUIAction({
      action: "batch",
      params: {
        actions: [
          { action: "set_active_dataset", dataset_id: "ds-a" },
          { action: "select_features", feature_ids: "f1,f2" },
          { action: "set_map_view", longitude: 5, latitude: 6, zoom: 3 },
        ],
      },
    });
    const sel = useSelectionStore.getState();
    expect(targetMapIds()).toContain("ds-a");
    expect(sel.selectedFeatureIds).toEqual(["f1", "f2"]);
    expect(sel.mapView).toMatchObject({ longitude: 5, latitude: 6, zoom: 3 });
  });

  it("skips entries without an action name but runs the rest", () => {
    handleUIAction({
      action: "batch",
      params: {
        actions: [
          { dataset_id: "ignored" },
          { action: "select_features", feature_ids: "f9" },
        ],
      },
    });
    const sel = useSelectionStore.getState();
    expect(sel.selectedFeatureIds).toEqual(["f9"]);
    expect(targetMapIds()).toEqual([]);
  });

  it("strips the action name from the sub-params it forwards", () => {
    // The unknown-action path warns with the exact params object it received,
    // which is the only place the forwarded sub-params are fully observable.
    // If `action` leaked into sub-params, the warned payload would include it.
    handleUIAction({
      action: "batch",
      params: {
        actions: [{ action: "not_a_real_action", to: "moon" }],
      },
    });
    expect(warnSpy).toHaveBeenCalledWith("Unknown UI action: not_a_real_action", {
      to: "moon",
    });
  });

  it("treats a missing actions array as a no-op", () => {
    expect(() => handleUIAction({ action: "batch", params: {} })).not.toThrow();
    expect(useSelectionStore.getState().selectedFeatureIds).toEqual([]);
  });
});

describe("unknown actions", () => {
  it("warns and does not throw or mutate state", () => {
    const selBefore = useSelectionStore.getState();
    expect(() =>
      handleUIAction({ action: "teleport", params: { to: "moon" } }),
    ).not.toThrow();
    expect(warnSpy).toHaveBeenCalledWith("Unknown UI action: teleport", {
      to: "moon",
    });
    expect(useSelectionStore.getState()).toBe(selBefore);
  });
});
