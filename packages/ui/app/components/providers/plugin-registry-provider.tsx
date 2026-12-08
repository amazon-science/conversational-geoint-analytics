"use client";

/**
 * PluginRegistryProvider — initializes the PluginRegistry, activates
 * core plugins, and provides the registry to the component tree.
 *
 * Bridges app-level Zustand stores into the PluginContext so that
 * plugins can read state without importing store internals.
 */

import React, { useMemo, useRef, useState } from "react";
import { useFangorn } from "@fangorn/react";
import type { EntityFocus } from "@fangorn/react";
import {
    PluginRegistry,
    PluginRegistryContext,
    type PluginManifest,
} from "@fangorn/plugins";
import type {
  WorkspaceObject,
  Workspace,
  ObjectCapabilities,
} from "@fangorn/core";
import { useWorkspaceStore } from "@/lib/store/workspace-slice";
import { useSelectionStore } from "@/lib/store/selection-slice";
import {
    useCapabilityStore,
    objectDimensions,
    objectAnnotations,
} from "@/lib/store/capability-slice";
import {
    useViewportStore,
    deriveLegacyMapPresentation,
} from "@/lib/store/viewport-slice";
import { useSettingsStore } from "@/lib/store/settings-slice";
import { queryClient as globalQueryClient } from "@/lib/react-query";
import {
    cachedWorkspaceObjects,
    flattenWorkspaceObjectPages,
    isActiveWorkspaceObjectsKey,
    type WorkspaceObjectPages,
} from "@/hooks/use-workspace-objects";

import { onStreamingEvent } from "@/lib/store/message/streaming-event-bus";
import type { StreamingEvent } from "@fangorn/core";
import { coreViewportsPlugin } from "@/lib/plugins/core-viewports-plugin";
import { coreRenderersPlugin } from "@/lib/plugins/core-renderers-plugin";
import { coreOperatorsPlugin } from "@/lib/plugins/core-operators-plugin";
import { buildOperatorContext } from "@/lib/plugins/operator-context";

interface PluginRegistryProviderProps {
    /** Additional plugins to activate alongside the core set. */
    plugins?: PluginManifest[];
    children: React.ReactNode;
}

export function PluginRegistryProvider({
    plugins: extraPlugins,
    children,
}: PluginRegistryProviderProps) {
    const client = useFangorn();
    const activatedRef = useRef<true | null>(null);

    // Operator-executed listeners. State, not a ref: contextDeps captures
    // the set and is handed to the registry during render.
    const [opListeners] = useState(
        () => new Set<(id: string, params: unknown) => void>(),
    );

    // Build the context deps that bridge Zustand stores → PluginContext
    const contextDeps = useMemo(() => {
        // State getters — always read latest store state
        const getState = {
            workspace: () => useWorkspaceStore.getState().activeWorkspace,
            selection: () => {
                const s = useSelectionStore.getState();
                // Map presentation is derived from the resolved target map;
                // the public SelectionState shape is unchanged.
                const map = deriveLegacyMapPresentation();
                return {
                    selectedFeatureIds: s.selectedFeatureIds,
                    visibleDatasetIds: map.visibleDatasetIds,
                    focus: s.focus,
                    hoveredFeatureId: s.hoveredFeatureId,
                    temporalRange: s.temporalRange,
                    temporalField: s.temporalField,
                    datasetLayerStyles: map.datasetLayerStyles,
                    datasetOrder: map.datasetOrder,
                };
            },
            viewport: () => {
                const v = useViewportStore.getState();
                return {
                    layout: v.layout,
                    activeId: v.activeViewportId,
                };
            },
            settings: () => {
                const s = useSettingsStore.getState();
                return {
                    modelId: s.selectedModelId,
                    taskHandler: s.selectedAgentId ?? 'chat',
                };
            },
            datasets: () => {
                return cachedWorkspaceObjects(globalQueryClient);
            },
            workspaceObjects: () => {
                return cachedWorkspaceObjects(globalQueryClient);
            },
            objectCapabilities: () => {
                return useCapabilityStore.getState().capabilities;
            },
            objectDimensions: (id: string) => {
                return objectDimensions(useCapabilityStore.getState(), id);
            },
            objectAnnotations: (id: string) => {
                return objectAnnotations(useCapabilityStore.getState(), id);
            },
        };

        // Ops — delegates to the registry's OperatorRegistry (set after registry creation)
        const registryBox = { current: null as PluginRegistry | null };

        const ops = {
            invoke: async (operatorId: string, params?: unknown) => {
                if (!registryBox.current) {
                    return { status: "error" as const, message: "Registry not initialized" };
                }
                const ctx = buildOperatorContext(client);
                const result = await registryBox.current.operators.invoke(operatorId, ctx, params);
                // The operator already ran: a throwing listener must neither
                // reject the caller nor starve the remaining listeners.
                for (const listener of opListeners) {
                    try {
                        listener(operatorId, params);
                    } catch (err) {
                        console.error("Operator-executed listener error:", err);
                    }
                }
                return result;
            },
            list: (category?: string) => registryBox.current?.operators.list(category) ?? [],
            get: (operatorId: string) => registryBox.current?.operators.get(operatorId),
        };

        // On — subscriptions to store changes and operator events
        const on = {
            event: (type: string, handler: (event: StreamingEvent) => void) => {
                return onStreamingEvent(type, handler);
            },
            selectionChange: (handler: (ids: string[]) => void) => {
                return useSelectionStore.subscribe((state, prev) => {
                    if (state.selectedFeatureIds !== prev.selectedFeatureIds) {
                        handler(state.selectedFeatureIds);
                    }
                });
            },
            focusChange: (handler: (focus: EntityFocus) => void) => {
                return useSelectionStore.subscribe((state, prev) => {
                    if (state.focus !== prev.focus) {
                        handler(state.focus);
                    }
                });
            },
            visibilityChange: (handler: (ids: string[]) => void) => {
                // Visibility lives on map nodes in the layout tree: fire when
                // the target map's dataset set changes.
                let last = deriveLegacyMapPresentation().visibleDatasetIds;
                return useViewportStore.subscribe((state, prev) => {
                    if (
                        state.layout === prev.layout &&
                        state.activeViewportId === prev.activeViewportId
                    ) {
                        return;
                    }
                    const ids = deriveLegacyMapPresentation(state).visibleDatasetIds;
                    if (
                        ids.length !== last.length ||
                        ids.some((id, i) => id !== last[i])
                    ) {
                        last = ids;
                        handler(ids);
                    }
                });
            },
            hoverChange: (handler: (featureId: string | null) => void) => {
                return useSelectionStore.subscribe((state, prev) => {
                    if (state.hoveredFeatureId !== prev.hoveredFeatureId) {
                        handler(state.hoveredFeatureId);
                    }
                });
            },
            datasetChange: (handler: (objects: WorkspaceObject[]) => void) => {
                return globalQueryClient.getQueryCache().subscribe((event) => {
                    if (
                        event.type === "updated" &&
                        isActiveWorkspaceObjectsKey(event.query.queryKey)
                    ) {
                        handler(
                            flattenWorkspaceObjectPages(
                                event.query.state.data as
                                    | WorkspaceObjectPages
                                    | undefined,
                            ),
                        );
                    }
                });
            },
            workspaceChange: (handler: (workspace: Workspace | null) => void) => {
                return useWorkspaceStore.subscribe((state, prev) => {
                    if (state.activeWorkspace !== prev.activeWorkspace) {
                        handler(state.activeWorkspace);
                    }
                });
            },
            operatorExecuted: (handler: (operatorId: string, params: unknown) => void) => {
                opListeners.add(handler);
                return () => { opListeners.delete(handler); };
            },
            capabilityChange: (handler: (caps: Record<string, ObjectCapabilities>) => void) => {
                return useCapabilityStore.subscribe((state, prev) => {
                    if (state.capabilities !== prev.capabilities) {
                        handler(state.capabilities);
                    }
                });
            },
        };

        return {
            getState,
            ops,
            on,
            _setRegistry: (r: PluginRegistry) => { registryBox.current = r; },
        };
    }, [client, opListeners]);

    // Create registry once, then backfill the registryBox.current

    const registry = useMemo(() => {
        const r = new PluginRegistry(client, contextDeps);
        contextDeps._setRegistry(r);
        return r;
    }, [client, contextDeps]);


    // Activate core plugins once (ref-guarded, no useEffect needed)
    if (activatedRef.current == null) {
        activatedRef.current = true;

        const allPlugins: PluginManifest[] = [
            coreOperatorsPlugin,
            coreViewportsPlugin,
            coreRenderersPlugin,
            ...(extraPlugins ?? []),
        ];

        registry.activateAll(allPlugins).catch((err) => {
            console.error("Failed to activate core plugins:", err);
        });
    }

    return (
        <PluginRegistryContext.Provider value={registry}>
            {children}
        </PluginRegistryContext.Provider>
    );
}
