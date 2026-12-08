/**
 * The map-state payload the agent reads.
 *
 * Joins the persisted layout (which maps are open, their layers in draw order
 * and styles) with what each mounted map renders (`map-runtime-store.ts`:
 * size, live camera, visible bounds, feature counts, colors, titles) into the
 * `UIStateSnapshot` Entmoot renders as a `<map_state>` block. Sent with every
 * chat turn and, mid-turn, after UI actions apply (`ui-state-reporter.ts`).
 *
 * Adding a layer field: see `src/entmoot/fangorn/entmoot/domain/models/map_state.py`.
 */

import type { LayoutNode } from "@/lib/types/viewport-types";
import type { MapLayerState, MapViewportState, UIStateSnapshot } from "@fangorn/core";
import { collectMapNodes, readMapStateFromRecord } from "@/lib/store/map-state";
import {
  FLOATING_VIEWPORT_ID,
  resolveTargetMapId,
  useViewportStore,
  type FloatingViewportState,
} from "@/lib/store/viewport-slice";
import { parseLayerStyle } from "@/lib/map/layer-style";
import {
  useMapRuntimeStore,
  type MapLayerRuntime,
  type MapRuntime,
} from "@/lib/map/map-runtime-store";

/** The slice of the viewport store the snapshot reads. */
export interface SnapshotLayoutInput {
  layout: LayoutNode;
  activeViewportId: string | null;
  maximizedViewportId: string | null;
  floatingViewport: FloatingViewportState | null;
}

function layerState(
  datasetId: string,
  rawStyle: string,
  runtime: MapRuntime | undefined,
): MapLayerState {
  const { style, weightField, colorField } = parseLayerStyle(rawStyle);
  const facts: MapLayerRuntime | undefined = runtime?.layers[datasetId];
  return {
    dataset_id: datasetId,
    title: facts?.title ?? null,
    style,
    weight_field: weightField ?? null,
    color_field: colorField ?? null,
    // A heatmap draws a density ramp, not the layer color.
    color: style === "heatmap" ? null : (facts?.color ?? null),
    feature_count: facts?.featureCount ?? null,
    drawn_count: facts?.drawnCount ?? null,
    truncated: facts?.truncated ?? false,
    // A mounted map that has not reported a layer yet has not drawn it yet.
    loading: facts ? facts.loading : runtime !== undefined,
  };
}

function viewportState(
  viewportId: string,
  state: Record<string, unknown> | undefined,
  input: SnapshotLayoutInput,
  targetId: string | null,
  runtime: MapRuntime | undefined,
): MapViewportState {
  const persisted = readMapStateFromRecord(state);
  const view = runtime?.view ?? null;
  const camera = view ?? persisted.camera;
  return {
    viewport_id: viewportId,
    active: viewportId === targetId,
    visible: !input.maximizedViewportId || input.maximizedViewportId === viewportId,
    width: view ? Math.round(view.width) : null,
    height: view ? Math.round(view.height) : null,
    center: [camera.longitude, camera.latitude],
    zoom: camera.zoom,
    bounds: view?.bounds ?? null,
    layers: persisted.layers.map((l) => layerState(l.datasetId, l.style, runtime)),
  };
}

/**
 * Describe every open map viewport.
 *
 * @param input - Layout state; defaults to the live viewport store.
 * @param runtime - Mounted maps' facts; defaults to the live runtime store.
 */
export function buildMapStateSnapshot(
  input: SnapshotLayoutInput = useViewportStore.getState(),
  runtime: Record<string, MapRuntime> = useMapRuntimeStore.getState().maps,
): UIStateSnapshot {
  const targetId = resolveTargetMapId(input);
  const maps = collectMapNodes(input.layout).map((node) =>
    viewportState(node.id, node.state, input, targetId, runtime[node.id]),
  );
  if (input.floatingViewport?.type === "map") {
    maps.push(
      viewportState(
        FLOATING_VIEWPORT_ID,
        input.floatingViewport.state,
        input,
        targetId,
        runtime[FLOATING_VIEWPORT_ID],
      ),
    );
  }
  return { maps };
}

/** True while any layer of any open map is still loading. */
export function isSnapshotLoading(snapshot: UIStateSnapshot): boolean {
  return (snapshot.maps ?? []).some((m) => (m.layers ?? []).some((l) => l.loading));
}
