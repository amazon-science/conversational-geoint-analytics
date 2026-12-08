/**
 * SDK-level selection types.
 *
 * The app-level Zustand store (`selection-slice.ts`) implements the richer version;
 * the PluginRegistryProvider bridges Zustand state into these SDK types.
 */

// ---------------------------------------------------------------------------
// Entity Focus — what the analyst is currently inspecting
// ---------------------------------------------------------------------------

export type EntityFocus =
    | { kind: "dataset"; datasetId: string }
    | { kind: "feature"; featureId: string; datasetId: string }
    | { kind: "chat"; chatId: string }
    | { kind: "artifact"; artifactId: string }
    | { kind: "annotation"; annotationId: string }
    | null;

// ---------------------------------------------------------------------------
// Selection State — the canonical type plugins see via PluginContext.state.selection()
// ---------------------------------------------------------------------------

export interface SelectionState {
    selectedFeatureIds: string[];
    visibleDatasetIds: string[];
    focus: EntityFocus;
    hoveredFeatureId: string | null;
    temporalRange: [string, string] | null;
    temporalField: string | null;
    datasetLayerStyles: Record<string, string>;
    datasetOrder: string[];
}
