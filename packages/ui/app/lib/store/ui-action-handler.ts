/**
 * Handles UI action events emitted by the chat model.
 * These are typed commands that control the workspace UI.
 */

import { useSelectionStore } from "@/lib/store/selection-slice";
import {
  useViewportStore,
  findViewportByType,
  resolveOrCreateTargetMapId,
} from "@/lib/store/viewport-slice";
import {
  showDatasetOnTargetMap,
  updateLayerOnTargetMap,
  hideDatasetFromTargetMap,
  setTargetMapLayerVisible,
  soloTargetMapLayer,
  clearTargetMapLayers,
  flyTargetMapTo,
  fitTargetMapToData,
  fitTargetMapBounds,
} from "@/lib/store/map-target";
import { VIEWPORT_LABELS } from "@/lib/types/viewport-types";
import { openDocumentInArtifacts } from "@/lib/viewports/open-document";
import { explorerDetailState } from "@/lib/viewports/explorer-detail-state";
import { layerPatchFromAction } from "@/lib/map/layer-patch";

// Backwards-compat aliases for renamed viewport types
const VIEWPORT_ALIASES: Record<string, string> = {
  "data-table": "explorer",
};

// Valid viewport types = keys from VIEWPORT_LABELS + any registered aliases
function resolveViewportType(type: string): string | null {
  if (type in VIEWPORT_LABELS) return type;
  if (type in VIEWPORT_ALIASES) return VIEWPORT_ALIASES[type];
  return null;
}

export interface UIAction {
  action: string;
  params: Record<string, unknown>;
}

/**
 * Show a dataset on the resolved target map, creating a map when none
 * exists. The shared resolver picks active map → first map in layout order;
 * when no map is open, one is created through the `ensure_viewport` command
 * (`resolveOrCreateTargetMapId`), keeping targeting deterministic.
 *
 * Exported so the Explorer "Show on Map" button gets the same create-capable
 * behavior as the agent's `set_active_dataset` — no dead click when the layout
 * has no map yet. The no-create facade lives in `map-target.ts`; this is the
 * create-capable counterpart (map creation stays an explicit command here,
 * never a silent side effect of a target-map mutation).
 */
export function showDatasetOnTargetMapOrCreate(datasetId: string): void {
  const targetId = resolveOrCreateTargetMapId(() => {
    handleUIAction({ action: "ensure_viewport", params: { viewport_type: "map" } });
  });
  if (targetId) {
    useViewportStore.getState().addMapLayer(targetId, datasetId);
  }
}

/**

 * Apply one UI action to the workspace.
 *
 * This is a pure applicator: it does NOT re-validate whether a dataset exists
 * or is spatial. Xylem owns that decision — `UIAction` validates against
 * hydrated Iceberg metadata and the SDK emits a `UIActionEvent` only for
 * actions it accepted (see `sdk/ui.py`), so anything arriving here has already
 * passed the authoritative check. An earlier version re-validated against the
 * `useCapabilityStore` cache, which lags ~10s behind
 * ListWorkspaceObjects — that vetoed correct actions on datasets the agent had
 * just created, while the agent was told the action succeeded.
 *
 * The one remaining client-side guard is `isKnownNonSpatial` in
 * `viewport-slice.ts`, which is permissive-on-unknown (it rejects only ids the
 * cache positively knows are non-spatial) and so cannot false-reject a
 * freshly-created dataset.
 */
export function handleUIAction({ action, params }: UIAction) {

  console.log(`[handleUIAction] ${action}`, params);
  const selection = useSelectionStore.getState();
  const viewport = useViewportStore.getState();

  switch (action) {
    case "batch": {
      const actions = (params.actions ?? []) as Array<Record<string, unknown>>;
      for (const a of actions) {
        const subAction = String(a.action ?? "");
        const subParams = { ...a };
        delete subParams.action;
        if (subAction) {
          handleUIAction({ action: subAction, params: subParams });
        }
      }
      break;
    }

    case "set_active_dataset": {
      const id = String(params.dataset_id ?? "");
      if (id) {
        showDatasetOnTargetMapOrCreate(id);
        selection.setFocus({ kind: "dataset", datasetId: id });
        if (typeof window !== "undefined") {
          window.dispatchEvent(new CustomEvent("fangorn:refresh-datasets"));
          window.dispatchEvent(new CustomEvent("fangorn:invalidate-dataset-data", { detail: { datasetId: id } }));
        }
      }
      break;
    }

    case "select_features": {
      const ids = String(params.feature_ids ?? "")
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      if (ids.length > 0) selection.setSelection(ids);
      break;
    }

    case "set_temporal_range": {
      const start = String(params.start ?? "");
      const end = String(params.end ?? "");

      if (start && end) selection.setTemporalRange([start, end]);
      break;
    }

    case "clear_selection": {
      selection.clearSelection();
      break;
    }

    case "filter_dataset": {
      // Store filter in selection state for data table to pick up
      const filter = {
        dataset_id: params.dataset_id,
        column: params.column,
        value: params.value,
        operator: params.operator ?? "equals",
      };
      selection.setSpatialFilter(filter as Record<string, unknown>);
      if (params.dataset_id) {
        const dsId = String(params.dataset_id);
        showDatasetOnTargetMapOrCreate(dsId);
        selection.setFocus({ kind: "dataset", datasetId: dsId });
      }
      break;
    }

    case "set_layer_style": {
      const dsId = String(params.dataset_id ?? "");
      if (dsId) updateLayerOnTargetMap(dsId, layerPatchFromAction(params));
      break;
    }

    case "set_layer_visibility": {
      const dsId = String(params.dataset_id ?? "");
      if (dsId && typeof params.visible === "boolean") {
        setTargetMapLayerVisible(dsId, params.visible);
      }
      break;
    }

    case "remove_layer": {
      const dsId = String(params.dataset_id ?? "");
      if (dsId) hideDatasetFromTargetMap(dsId);
      break;
    }

    case "hide_other_layers": {
      const dsId = String(params.dataset_id ?? "");
      if (dsId) soloTargetMapLayer(dsId);
      break;
    }

    case "clear_layers": {
      const keep = params.keep_dataset_id ? String(params.keep_dataset_id) : undefined;
      clearTargetMapLayers(keep);
      break;
    }

    case "set_map_view": {
      const lon = Number(params.longitude ?? 0);
      const lat = Number(params.latitude ?? 0);
      const z = Number(params.zoom ?? 12);
      if (lon !== 0 || lat !== 0) {
        flyTargetMapTo({ longitude: lon, latitude: lat, zoom: z });
      }
      break;
    }

    case "fit_to_data": {
      fitTargetMapToData();
      break;
    }

    case "fit_to_bounds": {
      const raw = params.bbox;
      if (Array.isArray(raw) && raw.length === 4) {
        const nums = raw.map(Number);
        if (nums.every((n) => Number.isFinite(n))) {
          fitTargetMapBounds(nums as [number, number, number, number]);
        } else {
          console.warn("[handleUIAction] fit_to_bounds bbox is not four finite numbers", raw);
        }
      } else {
        console.warn("[handleUIAction] fit_to_bounds requires bbox=[minLon,minLat,maxLon,maxLat]", raw);
      }
      break;
    }

    case "draw_annotation": {
      // Add annotation from chat-driven draw_on_map tool
      try {
        const { useAnnotationsStore } = require("@/lib/store/annotations-slice");
        const store = useAnnotationsStore.getState();
        store.addAnnotation({
          id: `ann-${Date.now()}`,
          type: String(params.shape_type ?? "polygon") as "polygon" | "rectangle" | "circle" | "line" | "marker" | "freehand",
          coordinates: (params.coordinates as number[][] | number[]) ?? [],
          label: params.label ? String(params.label) : undefined,
          color: String(params.color ?? "#5f8a6f"),
          opacity: Number(params.opacity ?? 0.4),
          createdAt: new Date().toISOString(),
          source: "chat",
        });
      } catch (e) {
        console.warn("Failed to add annotation:", e);
      }
      break;
    }

    case "refresh_datasets": {
      if (typeof window !== "undefined") {
        window.dispatchEvent(new CustomEvent("fangorn:refresh-datasets"));
      }
      break;
    }

    case "open_viewport": {
      // Use ensure_viewport logic — never replace, always split if needed
      handleUIAction({ action: "ensure_viewport", params });
      break;
    }

    case "ensure_viewport": {
      // Ensure a viewport of the given type exists.
      // If not, split the largest viewport horizontally and set the new pane to the target type.
      const rawType = String(params.viewport_type ?? "");
      const type = rawType ? resolveViewportType(rawType) : null;
      if (!type) {
        const valid = Object.keys(VIEWPORT_LABELS).join(", ");
        console.error(`[handleUIAction] Invalid viewport_type "${rawType}". Valid types: ${valid}`);
        break;
      }
      {
        const layoutStr = JSON.stringify(viewport.layout);
        const alreadyExists = layoutStr.includes(`"viewport":"${type}"`);
        if (!alreadyExists) {
          // Find the largest viewport by counting its depth (shallower = larger)
          const viewportIds: { id: string; vpType: string; depth: number }[] = [];
          const findViewports = (node: unknown, depth = 0) => {
            if (!node || typeof node !== "object") return;
            const n = node as Record<string, unknown>;
            if (n.type === "viewport" && typeof n.id === "string" && typeof n.viewport === "string") {
              viewportIds.push({ id: n.id, vpType: n.viewport, depth });
            }
            if (Array.isArray(n.children)) {
              for (const child of n.children) findViewports(child, depth + 1);
            }
          };
          findViewports(viewport.layout);

          viewportIds.sort((a, b) => a.depth - b.depth);
          const largest = viewportIds[0];
          if (largest) {
            viewport.splitViewport(largest.id, "horizontal");

            // Re-read store after split to get the updated layout
            const updatedState = useViewportStore.getState();
            const newViewportIds: { id: string; vpType: string }[] = [];
            const findNew = (node: unknown) => {
              if (!node || typeof node !== "object") return;
              const n = node as Record<string, unknown>;
              if (n.type === "viewport" && typeof n.id === "string" && typeof n.viewport === "string") {
                newViewportIds.push({ id: n.id, vpType: n.viewport });
              }
              if (Array.isArray(n.children)) {
                for (const child of n.children) findNew(child);
              }
            };
            findNew(updatedState.layout);

            // The new viewport is the one not in the original list
            const originalIds = new Set(viewportIds.map((v) => v.id));
            const newVp = newViewportIds.find((v) => !originalIds.has(v.id));
            if (newVp) {
              updatedState.setViewportType(newVp.id, type as Parameters<typeof updatedState.setViewportType>[1]);
            }
          }
        }
      }
      break;
    }

    case "open_plan": {
      const planId = String(params.plan_id ?? "");
      if (planId) {
        handleUIAction({ action: "ensure_viewport", params: { viewport_type: "plan" } });
        viewport.setViewportStateByType("plan", { viewMode: "detail", planId });
      }
      break;
    }

    case "open_alert": {
      const alertId = String(params.alert_id ?? "");
      if (alertId) {
        handleUIAction({ action: "ensure_viewport", params: { viewport_type: "alerts" } });
        viewport.setViewportStateByType("alerts", { viewMode: "detail", alertId });
      }
      break;
    }

    case "open_chat": {
      const chatId = String(params.chat_id ?? "");
      if (chatId) {
        viewport.setViewportStateByType("chat", { chatId });
      }
      break;
    }

    case "open_dataset": {
      const datasetId = String(params.dataset_id ?? "");
      if (datasetId) {
        handleUIAction({ action: "ensure_viewport", params: { viewport_type: "explorer" } });
        // Write the detail into the pane's state, as open_plan does: an
        // Explorer this call just created mounts after the focus is set and
        // reads focus as initial state, so focus alone leaves it on its list.
        // Skipped when the pane already shows this dataset, keeping its tab.
        const explorer = findViewportByType(useViewportStore.getState().layout, "explorer");
        const isShowing =
          explorer?.type === "viewport" &&
          explorer.state?.viewMode === "detail" &&
          explorer.state?.objectId === datasetId;
        if (!isShowing) {
          viewport.setViewportStateByType("explorer", explorerDetailState(datasetId));
        }
        selection.setFocus({ kind: "dataset", datasetId });
        // This command only permits explorer creation — show on the target
        // map when one already exists, never create one here.
        showDatasetOnTargetMap(datasetId);
      }
      break;
    }

    case "open_document": {
      // Written by openDocumentInArtifacts, the one owner of this pane's request
      // state, so the explorer's row action and this can't leave each other's
      // keys behind. The agent has no source viewport: ensure the pane first.
      // Selection sync stays off: the agent may open a table the explorer isn't
      // showing.
      const documentId = String(params.document_id ?? "");
      if (documentId) {
        handleUIAction({ action: "ensure_viewport", params: { viewport_type: "artifacts" } });
        openDocumentInArtifacts(null, {
          documentId,
          page: typeof params.page === "number" ? params.page : undefined,
          blocksDatasetId: typeof params.dataset_id === "string" ? params.dataset_id : undefined,
          blockIds: Array.isArray(params.block_ids) ? (params.block_ids as string[]) : undefined,
        });
      }
      break;
    }

    case "close_viewport": {
      const type = String(params.viewport_type ?? "");
      if (type) {
        const layoutStr = JSON.stringify(viewport.layout);
        if (layoutStr.includes(`"viewport":"${type}"`)) {
          const findId = (node: unknown): string | null => {
            if (!node || typeof node !== "object") return null;
            const n = node as Record<string, unknown>;
            if (n.type === "viewport" && n.viewport === type) return n.id as string;
            if (Array.isArray(n.children)) {
              for (const c of n.children) {
                const found = findId(c);
                if (found) return found;
              }
            }
            return null;
          };
          const id = findId(viewport.layout);
          if (id) viewport.closeViewport(id);
        }
      }
      break;
    }

    case "load_layout": {
      const preset = String(params.preset ?? "");
      if (preset) viewport.loadPreset(preset);
      break;
    }

    default:

      console.warn(`Unknown UI action: ${action}`, params);
  }
}
