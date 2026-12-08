"use client";

/**
 * Viewport registry — resolves viewport components from the PluginRegistry.
 *
 * The static registry is kept as a fallback while the plugin system
 * bootstraps. Once plugins are active, all lookups go through the
 * PluginRegistry's viewport contributions.
 */

import dynamic from "next/dynamic";
import React, { useCallback, useContext, lazy, useSyncExternalStore, type ComponentType } from "react";
import type { ViewportType } from "@/lib/types/viewport-types";
import { PluginRegistryContext, type ViewportScope } from "@fangorn/plugins";

export interface ViewportProps {
    id: string;
    state?: Record<string, unknown>;
}

/**
 * Static fallback registry — used before plugin activation completes.
 * Identical to the original registry so the app works during bootstrap.
 */
const staticRegistry: Record<string, ComponentType<ViewportProps>> = {
    chat: dynamic(() =>
        import("@/components/viewports/chat-viewport").then(
            (m) => m.ChatViewport,
        ),
    ),
    explorer: dynamic(() =>
        import("@/components/viewports/data-table-viewport").then(
            (m) => m.DataTableViewport,
        ),
    ),
    map: dynamic(
        () =>
            import("@/components/viewports/map-viewport").then(
                (m) => m.MapViewport,
            ),
        { ssr: false },
    ),
    plan: dynamic(() =>
        import("@/components/viewports/plan-viewport").then(
            (m) => m.PlanViewport,
        ),
    ),
    artifacts: dynamic(() =>
        import("@/components/viewports/artifacts-viewport").then(
            (m) => m.ArtifactsViewport,
        ),
    ),
    timeline: dynamic(() =>
        import("@/components/viewports/timeline-viewport").then(
            (m) => m.TimelineViewport,
        ),
    ),
    "data-sources": dynamic(() =>
        import("@/components/viewports/data-sources-viewport").then(
            (m) => m.DataSourcesViewport,
        ),
    ),
    documents: dynamic(() =>
        import("@/components/viewports/documents-viewport").then(
            (m) => m.DocumentsViewport,
        ),
    ),
    properties: dynamic(() =>
        import("@/components/viewports/properties-viewport").then(
            (m) => m.PropertiesViewport,
        ),
    ),
    alerts: dynamic(() =>
        import("@/components/viewports/alerts-viewport").then(
            (m) => m.AlertsViewport,
        ),
    ),
    iframe: dynamic(() =>
        import("@/components/viewports/iframe-viewport").then(
            (m) => m.IFrameViewport,
        ),
    ),
    mlflow: dynamic(() =>
        import("@/components/viewports/mlflow-viewport").then(
            (m) => m.MLFlowViewport,
        ),
    ),
    // Every platform-scoped viewport type is deliberately absent — grafana,
    // mcp-registry and llm-control: the static fallback has no scope concept,
    // so a scopeless bootstrap fallback must not serve a platform-scoped
    // viewport.
    capabilities: dynamic(() =>
        import("@/components/viewports/capabilities-viewport").then(
            (m) => m.CapabilitiesViewport,
        ),
    ),
    lineage: dynamic(() =>
        import("@/components/viewports/lineage/lineage-viewport").then(
            (m) => m.LineageViewport,
        ),
    ),
};

/** Cache for lazy-wrapped components so we don't create new lazy() on each render. */
const lazyCache = new Map<string, ComponentType<ViewportProps>>();

/**
 * Resolve a viewport component from the plugin registry, falling back
 * to the static registry if no plugin provides this type.
 */
function useViewportComponent(
    type: ViewportType,
    scope: ViewportScope = "workspace",
): ComponentType<ViewportProps> | null {
    const registry = useContext(PluginRegistryContext);

    const subscribe = useCallback(
        (cb: () => void) => registry?.subscribe(cb) ?? (() => {}),
        [registry],
    );

    const getSnapshot = useCallback(() => {
        if (registry) {
            // Scope-filtered lookup: a scoped miss falls through to the static
            // registry below, so cross-scope isolation holds only for types with
            // no static entry. Every platform-scoped type ("grafana",
            // "mcp-registry", "llm-control") has none, so a stale workspace
            // layout naming one resolves to nothing and gets the unknown-type
            // message.
            const viewports = registry.getViewportTypes(scope);
            const contribution = viewports.get(type);
            if (contribution) {
                const { component } = contribution;
                // If component is a lazy loader (function returning Promise), wrap it
                if (typeof component === "function" && component.length === 0) {
                    const asAny = component as unknown as Record<string, unknown>;
                    if (!asAny.$$typeof && !asAny.render && !asAny.displayName) {
                        if (!lazyCache.has(type)) {
                            lazyCache.set(
                                type,
                                lazy(component as () => Promise<{ default: ComponentType<ViewportProps> }>),
                            );
                        }
                        return lazyCache.get(type)!;
                    }
                }
                return component as ComponentType<ViewportProps>;
            }
        }

        return staticRegistry[type] ?? null;
    }, [registry, type, scope]);

    return useSyncExternalStore(subscribe, getSnapshot, () => staticRegistry[type] ?? null);
}

export function ViewportContent({
    type,
    id,
    state,
    scope = "workspace",
}: {
    type: ViewportType;
    id: string;
    state?: Record<string, unknown>;
    scope?: ViewportScope;
}) {
    const Component = useViewportComponent(type, scope);
    if (!Component) {
        // Unknown type — e.g. a stale persisted layout referencing a viewport
        // this deployment doesn't provide. Say so plainly; never promise
        // future features ("coming soon") the user can't act on.
        return (
            <div className="flex-1 flex items-center justify-center text-muted-foreground">
                <p className="text-[12px]">
                    Viewport type &ldquo;{type}&rdquo; is not available. Use the
                    viewport menu to switch this pane to another view.
                </p>
            </div>
        );
    }
    // Render via createElement to avoid React Compiler static-components warning
    // (Component is dynamic — resolved from the plugin registry at runtime)
    return React.createElement(Component, { id, state });
}
