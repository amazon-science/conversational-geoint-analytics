/**
 * Contract for components/viewport/viewport-registry.tsx
 *
 * Exports:
 *  - ViewportProps { id, state? }
 *  - <ViewportContent type id state?> — resolves the component registered
 *    for `type` and renders it with { id, state }.
 *
 * Observable contract (from exports, types, and call sites):
 *  1. Resolution order: the PluginRegistryContext registry's viewport
 *     contributions for the caller's scope (default "workspace") win; if the
 *     registry is absent or does not provide the type in that scope, a
 *     built-in static registry of dynamic imports is used
 *     (chat -> ChatViewport, explorer -> DataTableViewport, map ->
 *     MapViewport, plan, artifacts, timeline, data-sources, properties,
 *     alerts, iframe, mlflow, capabilities, lineage). Every platform-scoped
 *     viewport (grafana, mcp-registry, llm-control, skills, context-blocks,
 *     system-prompt) has no static entry: the
 *     fallback has no scope concept, so it must not serve a platform surface's
 *     viewport.
 *  2. If neither source knows the type — including a type that exists only in
 *     ANOTHER scope's registry, e.g. a stale persisted workspace layout
 *     referencing "grafana" — a plain-language message is shown: the type
 *     name plus "is not available" and a hint to use the viewport menu —
 *     never a spinner or a "coming soon" promise.
 *  3. Plugin contributions may be either a React component (rendered
 *     directly) or a zero-arg lazy loader returning
 *     Promise<{ default: Component }> (wrapped in React.lazy, so it renders
 *     through a Suspense boundary). A zero-arg function that is clearly a
 *     component (has displayName/render/$$typeof) must NOT be lazy-wrapped.
 *  4. The lazy() wrapper is cached per type: re-mounting the same type must
 *     not re-create the lazy component (the loader promise is reused).
 *  5. The resolved component receives { id, state } as props.
 *  6. The hook subscribes to registry changes: when the registry notifies
 *     its listeners, a newly contributed viewport type replaces the
 *     "not available" message (and vice versa lookups re-run).
 */
import React, { Suspense } from "react";
import { render, screen, act } from "@testing-library/react";
import "@testing-library/jest-dom";

// The static registry code-splits entire viewport applications (map, chat,
// mlflow, ...) via next/dynamic. Those imports are the module's loading
// boundary — stub each target module with a marker component that proves
// (a) which module the type key maps to and (b) that the correctly-NAMED
// export is picked, and that props are forwarded.
const stub = (testId: string) =>
    function StubViewport({ id, state }: { id: string; state?: Record<string, unknown> }) {
        return (
            <div data-testid={testId}>
                {`id=${id};state=${JSON.stringify(state ?? null)}`}
            </div>
        );
    };

jest.mock("@/components/viewports/chat-viewport", () => ({
    ChatViewport: stub("static-chat"),
}));
jest.mock("@/components/viewports/data-table-viewport", () => ({
    DataTableViewport: stub("static-explorer"),
}));
jest.mock("@/components/viewports/map-viewport", () => ({
    MapViewport: stub("static-map"),
}));
jest.mock("@/components/viewports/plan-viewport", () => ({
    PlanViewport: stub("static-plan"),
}));
jest.mock("@/components/viewports/artifacts-viewport", () => ({
    ArtifactsViewport: stub("static-artifacts"),
}));
jest.mock("@/components/viewports/timeline-viewport", () => ({
    TimelineViewport: stub("static-timeline"),
}));
jest.mock("@/components/viewports/data-sources-viewport", () => ({
    DataSourcesViewport: stub("static-data-sources"),
}));
jest.mock("@/components/viewports/properties-viewport", () => ({
    PropertiesViewport: stub("static-properties"),
}));
jest.mock("@/components/viewports/alerts-viewport", () => ({
    AlertsViewport: stub("static-alerts"),
}));
jest.mock("@/components/viewports/iframe-viewport", () => ({
    IFrameViewport: stub("static-iframe"),
}));
jest.mock("@/components/viewports/mlflow-viewport", () => ({
    MLFlowViewport: stub("static-mlflow"),
}));
jest.mock("@/components/viewports/capabilities-viewport", () => ({
    CapabilitiesViewport: stub("static-capabilities"),
}));
jest.mock("@/components/viewports/lineage/lineage-viewport", () => ({
    LineageViewport: stub("static-lineage"),
}));

import { ViewportContent, type ViewportProps } from "@/components/viewport/viewport-registry";
import type { ViewportType } from "@/lib/types/viewport-types";
import { PluginRegistryContext } from "@fangorn/plugins";
import type { PluginRegistry, ViewportContribution } from "@fangorn/plugins";
import type { ComponentType } from "react";

/**
 * Minimal in-memory registry implementing the surface viewport-registry
 * consumes (subscribe + getViewportTypes). The context is the boundary;
 * the real PluginRegistry needs a FangornClient (network boundary).
 */
class FakeRegistry {
    private listeners = new Set<() => void>();
    private viewports = new Map<string, ViewportContribution>();

    subscribe = (cb: () => void) => {
        this.listeners.add(cb);
        return () => {
            this.listeners.delete(cb);
        };
    };

    // Scope-aware, mirroring PluginRegistry: no argument returns the full
    // map; a scope returns only that surface's contributions (missing scope
    // defaults to "workspace").
    getViewportTypes = (scope?: "workspace" | "platform") => {
        if (scope === undefined) return this.viewports;
        const filtered = new Map<string, ViewportContribution>();
        for (const [type, c] of this.viewports) {
            if ((c.scope ?? "workspace") === scope) filtered.set(type, c);
        }
        return filtered;
    };

    contribute(
        type: string,
        component: ViewportContribution["component"],
        scope?: "workspace" | "platform",
    ) {
        // New Map instance so useSyncExternalStore consumers can't rely on
        // mutation — mirrors PluginRegistry's snapshot rebuild.
        this.viewports = new Map(this.viewports);
        this.viewports.set(type, { type, label: type, component, scope });
        this.listeners.forEach((l) => l());
    }
}

function renderContent(
    type: string,
    registry: FakeRegistry | null,
    props: {
        id?: string;
        state?: Record<string, unknown>;
        scope?: "workspace" | "platform";
    } = {},
) {
    return render(
        <PluginRegistryContext.Provider value={registry as unknown as PluginRegistry | null}>
            <Suspense fallback={<div data-testid="suspense-fallback" />}>
                <ViewportContent
                    type={type as ViewportType}
                    id={props.id ?? "vp-1"}
                    state={props.state}
                    scope={props.scope}
                />
            </Suspense>
        </PluginRegistryContext.Provider>,
    );
}

/**
 * Every platform-scoped viewport type (see lib/plugins/core-viewports-plugin).
 * None may have a static-registry entry: the fallback takes no scope, so a
 * static entry would defeat cross-scope isolation for that type.
 */
const PLATFORM_SCOPED_TYPES = [
    "grafana",
    "mcp-registry",
    "llm-control",
    "skills",
    "context-blocks",
    "system-prompt",
];

describe("ViewportContent — unknown types", () => {
    it("explains that an unknown type is unavailable and points at the viewport menu", () => {
        renderContent("time-machine", null);
        const msg = screen.getByText(/is not available/);
        expect(msg).toHaveTextContent("time-machine");
        expect(msg).toHaveTextContent(/viewport menu/i);
    });

    it("treats a registry that lacks the type and no static entry as unknown", () => {
        renderContent("time-machine", new FakeRegistry());
        expect(screen.getByText(/is not available/)).toBeInTheDocument();
    });

    it.each(PLATFORM_SCOPED_TYPES)(
        "refuses %s without a registry — no scopeless static fallback for a platform viewport",
        (type) => {
            renderContent(type, null);
            const msg = screen.getByText(/is not available/);
            expect(msg).toHaveTextContent(type);
            expect(msg).toHaveTextContent(/viewport menu/i);
        },
    );
});

describe("ViewportContent — scope-aware resolution", () => {
    it("resolves a platform-scoped contribution when rendered with platform scope", () => {
        const registry = new FakeRegistry();
        registry.contribute("grafana", stub("plugin-grafana"), "platform");
        renderContent("grafana", registry, { scope: "platform" });
        expect(screen.getByTestId("plugin-grafana")).toBeInTheDocument();
    });

    it.each(PLATFORM_SCOPED_TYPES)(
        "refuses a platform-scoped %s contribution under the default workspace scope (stale persisted layout)",
        (type) => {
            const registry = new FakeRegistry();
            registry.contribute(type, stub(`plugin-${type}`), "platform");
            // A stale persisted workspace layout still referencing a platform
            // type gets the unknown-type refusal, not a rendered pane.
            renderContent(type, registry);
            const msg = screen.getByText(/is not available/);
            expect(msg).toHaveTextContent(type);
            expect(screen.queryByTestId(`plugin-${type}`)).not.toBeInTheDocument();
        },
    );
});

describe("ViewportContent — static fallback registry", () => {
    const staticMapping: Array<[string, string]> = [
        ["chat", "static-chat"],
        ["explorer", "static-explorer"],
        ["map", "static-map"],
        ["plan", "static-plan"],
        ["artifacts", "static-artifacts"],
        ["timeline", "static-timeline"],
        ["data-sources", "static-data-sources"],
        ["properties", "static-properties"],
        ["alerts", "static-alerts"],
        ["iframe", "static-iframe"],
        ["mlflow", "static-mlflow"],
        ["capabilities", "static-capabilities"],
        ["lineage", "static-lineage"],
    ];

    it.each(staticMapping)(
        "resolves %s from the static registry when no plugin registry exists",
        async (type, testId) => {
            renderContent(type, null);
            expect(await screen.findByTestId(testId)).toBeInTheDocument();
        },
    );

    it("falls back to the static registry when the plugin registry has no entry for the type", async () => {
        const registry = new FakeRegistry();
        registry.contribute("something-else", stub("plugin-other"));
        renderContent("timeline", registry);
        expect(await screen.findByTestId("static-timeline")).toBeInTheDocument();
    });

    it("forwards id and state to the resolved component", async () => {
        renderContent("properties", null, {
            id: "pane-9",
            state: { datasetId: "ds-1" },
        });
        expect(await screen.findByTestId("static-properties")).toHaveTextContent(
            'id=pane-9;state={"datasetId":"ds-1"}',
        );
    });
});

describe("ViewportContent — plugin registry resolution", () => {
    it("renders a directly-contributed component with id and state", () => {
        const registry = new FakeRegistry();
        function PluginViewport({ id, state }: ViewportProps) {
            return (
                <div data-testid="plugin-direct">
                    {`id=${id};state=${JSON.stringify(state ?? null)}`}
                </div>
            );
        }
        registry.contribute("custom-pane", PluginViewport);
        renderContent("custom-pane", registry, { id: "vp-7", state: { a: 1 } });
        expect(screen.getByTestId("plugin-direct")).toHaveTextContent(
            'id=vp-7;state={"a":1}',
        );
    });

    it("a plugin contribution overrides the static registry for the same type", () => {
        const registry = new FakeRegistry();
        registry.contribute("chat", stub("plugin-chat-override"));
        renderContent("chat", registry);
        expect(screen.getByTestId("plugin-chat-override")).toBeInTheDocument();
        expect(screen.queryByTestId("static-chat")).not.toBeInTheDocument();
    });

    it("wraps a zero-arg lazy loader in lazy() and renders it through Suspense", async () => {
        const registry = new FakeRegistry();
        const loader = jest.fn(() =>
            Promise.resolve({ default: stub("plugin-lazy") as ComponentType<ViewportProps> }),
        );
        registry.contribute("lazy-pane", loader);
        renderContent("lazy-pane", registry, { id: "vp-lazy" });
        expect(await screen.findByTestId("plugin-lazy")).toHaveTextContent(
            "id=vp-lazy",
        );
    });

    it("reuses the cached lazy wrapper across unmount/remount (loader runs once)", async () => {
        const registry = new FakeRegistry();
        const loader = jest.fn(() =>
            Promise.resolve({ default: stub("plugin-cached") as ComponentType<ViewportProps> }),
        );
        registry.contribute("cached-pane", loader);

        const first = renderContent("cached-pane", registry);
        expect(await screen.findByTestId("plugin-cached")).toBeInTheDocument();
        first.unmount();

        renderContent("cached-pane", registry);
        // Cached lazy component resolves from the already-settled promise.
        expect(await screen.findByTestId("plugin-cached")).toBeInTheDocument();
        expect(loader).toHaveBeenCalledTimes(1);
    });

    it("does NOT lazy-wrap a zero-arg function that is identifiable as a component", () => {
        const registry = new FakeRegistry();
        const ZeroArg = () => <div data-testid="zero-arg-component" />;
        ZeroArg.displayName = "ZeroArgViewport";
        registry.contribute("zero-arg-pane", ZeroArg);
        renderContent("zero-arg-pane", registry);
        // Rendered synchronously — no Suspense fallback pass required.
        expect(screen.getByTestId("zero-arg-component")).toBeInTheDocument();
        expect(screen.queryByTestId("suspense-fallback")).not.toBeInTheDocument();
    });
});

describe("ViewportContent — registry subscription", () => {
    it("picks up a viewport type contributed after mount", () => {
        const registry = new FakeRegistry();
        renderContent("late-pane", registry);
        expect(screen.getByText(/is not available/)).toBeInTheDocument();

        act(() => {
            registry.contribute("late-pane", stub("plugin-late"));
        });

        expect(screen.getByTestId("plugin-late")).toBeInTheDocument();
        expect(screen.queryByText(/is not available/)).not.toBeInTheDocument();
    });
});
