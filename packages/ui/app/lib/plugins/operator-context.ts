"use client";

/**
 * The one OperatorContext builder. The plugin registry provider's
 * `ops.invoke` and the command palette's listing both read app state
 * through it, so an operator sees the same context whoever runs it.
 */

import type { FangornClient } from "@fangorn/core";
import type { OperatorContext } from "@fangorn/plugins";
import { useWorkspaceStore } from "@/lib/store/workspace-slice";
import { useSelectionStore } from "@/lib/store/selection-slice";
import { useCapabilityStore } from "@/lib/store/capability-slice";
import {
    useViewportStore,
    deriveLegacyMapPresentation,
    findNode,
} from "@/lib/store/viewport-slice";
import { queryClient as globalQueryClient } from "@/lib/react-query";
import { cachedWorkspaceObjects } from "@/hooks/use-workspace-objects";

/** Build an OperatorContext from the current store state. */
export function buildOperatorContext(client: FangornClient): OperatorContext {
    const ws = useWorkspaceStore.getState().activeWorkspace;
    const sel = useSelectionStore.getState();
    const vp = useViewportStore.getState();
    // Map presentation derives from the resolved target map
    const map = deriveLegacyMapPresentation(vp);
    const objects = cachedWorkspaceObjects(globalQueryClient);
    const caps = useCapabilityStore.getState().capabilities;
    const active = vp.activeViewportId
        ? findNode(vp.layout, vp.activeViewportId)
        : null;
    return {
        client,
        workspace: ws,
        selection: {
            selectedFeatureIds: sel.selectedFeatureIds,
            visibleDatasetIds: map.visibleDatasetIds,
            focus: sel.focus,
            hoveredFeatureId: sel.hoveredFeatureId,
            temporalRange: sel.temporalRange,
            temporalField: sel.temporalField,
            datasetLayerStyles: map.datasetLayerStyles,
            datasetOrder: map.datasetOrder,
        },
        workspaceObjects: objects,
        objectCapabilities: caps,
        spatialObjects: objects.filter((o) => caps[o.id]?.isSpatial),
        temporalObjects: objects.filter((o) => caps[o.id]?.isTemporal),
        datasets: objects,
        activeViewport: vp.activeViewportId
            ? {
                  id: vp.activeViewportId,
                  type:
                      active?.type === "viewport"
                          ? String(active.viewport)
                          : "unknown",
              }
            : null,
        layout: vp.layout,
    };
}
